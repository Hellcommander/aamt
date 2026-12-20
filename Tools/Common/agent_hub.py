#!/usr/bin/env python3
"""
Agent hub: lets several AI agents (Claude, Cursor, ChatGPT, local models) work
on the same mod repositories without overwriting each other.

What it does:
  - Sign-in: each agent registers a name, provider, model and task.
  - Claims: an agent claims what it will touch before editing. Three kinds:
      path      files or folders in a project ("src/Spells/**", "tools/build.py")
      formid    a FormID block in a plugin ("ArcaneConduit.esm", 0xA80-0xFFF)
      resource  a named exclusive thing ("game" = the one live game/MO2 slot)
    Claims expire (default 2 h) unless the agent keeps calling the hub. A held
    claim can be shared with another agent, or waited for in a queue.
    The game slot is stricter: a claim on resource 'game' lasts only 20 min
    after the holder's last hub call, 5 min once another agent has asked for
    it, and never while the tool run that took it or Starfield.exe is still
    running. Every reply reminds an agent which resources it still holds.
  - Messages: agents write to each other or to everyone.
  - Layers: an agent can edit in its own git worktree and branch instead of
    the main checkout. An agent that edits the main checkout under a claim is
    still tracked: uncommitted files inside its claim count as its work.
  - In-progress visibility: nobody has to ask. On every call the hub looks at
    each layer (and at edits made directly in the main checkout) and
      * tells an agent when someone has unlanded edits inside its claim or in
        a path it watches,
      * adds a short "others_in_progress" list to the reply when it changed.
    `changes` shows any agent's unlanded diff; `layer_pull` merges it into
    your layer so you can build on work that has not landed yet.
  - Merge gate: `submit` lands a layer on main only when every changed file is
    covered by the agent's claims, main merges cleanly, and the project's gate
    commands pass. Main is only ever fast-forwarded, so a rejected submit
    leaves it untouched.

  - Issues: a shared list of problems agents work on together, like people on
    a team. One opens an issue, others join in a role (investigate, fix,
    review, test, images), everyone on it is told of each comment, and a fix
    is only resolved after someone other than the fixer approves it.
  - Advice: a chat-only agent (one that can talk but not edit files, such as a
    plain ChatGPT chat) signs in as an advisor. Working agents `ask_advice`,
    with excerpts of the files in question attached, and advisors answer on
    the thread. Advisors cannot claim or commit.
  - Chat co-op: a switch per client app (`/chatcoop on|off` in each client, or
    `python agent_hub.py chatcoop`) saying whether that app's chats are used
    for advice and ideas. ChatGPT is on by default (plain chat costs no agent
    usage): every request for advice then comes with a zip to upload there.
    CortexIDE on = its local-model chats give ideas only and edit nothing.
  - Context zips: a chat that takes file uploads can be handed an issue as a
    zip (`issue_bundle`: the files, the question, the thread, others' unfinished
    diffs, folder listings). A zip it sends back (`issue_bundle_return`) is
    staged and shown as a proposal with a diff; it reaches the repository only
    through `issue_bundle_apply` by an agent that holds the files' claims.
  - Other people: `invite NAME` makes a token; with `serve-http` their agents
    join over the network. They can claim, talk, work on issues and report
    their unfinished edits, but cannot commit or run anything on this machine.

How agents reach it:
  - MCP (Claude, Cursor, ChatGPT desktop):  python agent_hub.py serve
  - MCP over HTTP (other machines):         python agent_hub.py serve-http
  - Anything else (Ollama / vLLM wrappers): python agent_hub.py call TOOL JSON
    and `python agent_hub.py tools --openai` for function-calling schemas.

State lives in <toolkit>/state/agent_hub (override: AAMT_AGENT_HUB_DIR). It is
not under %LOCALAPPDATA% because sandboxed apps get a private copy of that
folder and would each see their own hub. No third-party dependencies.
"""

from __future__ import annotations

import argparse
import json
import os
import py_compile
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

HUB_DIR = Path(
    os.environ.get("AAMT_AGENT_HUB_DIR")
    or Path(__file__).resolve().parents[2] / "state" / "agent_hub"
)
DB_FILE = HUB_DIR / "hub.db"
PROJECTS_FILE = HUB_DIR / "projects.json"
LAYERS_DIR = HUB_DIR / "layers"

DEFAULT_TTL = 2 * 3600
ACTIVE_WINDOW = 2 * 3600
GATE_TIMEOUT = 1800
MERGE_LOCK_WAIT = 600
BROADCAST = "*"
MAIN_CHECKOUT = "main-checkout"  # edits made in the main checkout, by a person or an agent that never signed in
SCAN_SEC = float(os.environ.get("AAMT_AGENT_HUB_SCAN_SEC") or 15)
RENOTIFY_SEC = 600
DIFF_LIMIT = 20000
# Resources that must not sit idle: the one live game + MO2 slot. Their claims last
# RESOURCE_IDLE after the holder's last hub call, RESOURCE_CONTESTED once someone else
# asked for them, and never run out while the run that took them, or the game, is going.
SHORT_RESOURCES = {"game"}
RESOURCE_IDLE = float(os.environ.get("AAMT_AGENT_HUB_GAME_IDLE_MIN") or 20) * 60
RESOURCE_CONTESTED = float(os.environ.get("AAMT_AGENT_HUB_GAME_CONTESTED_MIN") or 5) * 60
PID_TRUST = 12 * 3600  # a recorded tool pid only counts this long (Windows reuses pids)
GAME_EXES = {"game": ("Starfield.exe",)}


class HubError(Exception):
    """A refusal the calling agent should read and act on."""


def _now() -> float:
    return time.time()


def _stamp(t: Optional[float]) -> Optional[str]:
    return None if t is None else time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", name).strip("-") or "agent"


# --------------------------------------------------------------------------
# storage
# --------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agents(
  id TEXT PRIMARY KEY, provider TEXT, model TEXT, capabilities TEXT, task TEXT,
  signed_in REAL, last_seen REAL, inbox_cursor INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS claims(
  id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, project TEXT, kind TEXT,
  target TEXT, lo INTEGER, hi INTEGER, note TEXT, ttl REAL, created REAL,
  expires REAL, collaborators TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS waiters(
  id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, project TEXT, kind TEXT,
  target TEXT, lo INTEGER, hi INTEGER, note TEXT, ttl REAL, created REAL);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT, recipient TEXT, body TEXT,
  ref TEXT, created REAL);
CREATE TABLE IF NOT EXISTS layers(
  agent TEXT, project TEXT, path TEXT, branch TEXT, base TEXT, created REAL,
  PRIMARY KEY(agent, project));
CREATE TABLE IF NOT EXISTS submissions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, project TEXT, branch TEXT,
  status TEXT, summary TEXT, detail TEXT, created REAL);
CREATE TABLE IF NOT EXISTS layer_files(
  agent TEXT, project TEXT, path TEXT, sig TEXT, first_seen REAL, updated REAL,
  PRIMARY KEY(agent, project, path));
CREATE TABLE IF NOT EXISTS watches(
  id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, project TEXT, pattern TEXT);
CREATE TABLE IF NOT EXISTS notices(
  watcher TEXT, editor TEXT, project TEXT, path TEXT, at REAL,
  PRIMARY KEY(watcher, editor, project, path));
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS issues(
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, body TEXT, project TEXT, paths TEXT DEFAULT '[]',
  needs TEXT DEFAULT '[]', status TEXT, opener TEXT, assignee TEXT DEFAULT '', fixer TEXT DEFAULT '',
  created REAL, updated REAL);
CREATE TABLE IF NOT EXISTS issue_members(
  issue INTEGER, agent TEXT, role TEXT, joined REAL, PRIMARY KEY(issue, agent));
CREATE TABLE IF NOT EXISTS issue_comments(
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue INTEGER, agent TEXT, kind TEXT, body TEXT, created REAL);
CREATE TABLE IF NOT EXISTS coop(
  client TEXT PRIMARY KEY, label TEXT, enabled INTEGER, until TEXT DEFAULT '', note TEXT DEFAULT '', updated REAL);
CREATE TABLE IF NOT EXISTS tokens(
  token_hash TEXT PRIMARY KEY, person TEXT, created REAL);
CREATE TABLE IF NOT EXISTS remote_diffs(
  agent TEXT, project TEXT, path TEXT, diff TEXT, PRIMARY KEY(agent, project, path));
"""


def _ensure_dir() -> None:
    HUB_DIR.mkdir(parents=True, exist_ok=True)
    ignore = HUB_DIR / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")


def _connect() -> sqlite3.Connection:
    _ensure_dir()
    db = sqlite3.connect(DB_FILE, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript(_SCHEMA)
    have = {r["name"] for r in db.execute("PRAGMA table_info(agents)")}
    for column in ("client", "title", "person", "role", "account_tag"):  # added after the first version
        if column not in have:
            db.execute(f"ALTER TABLE agents ADD COLUMN {column} TEXT DEFAULT ''")
    if "kind" not in {r["name"] for r in db.execute("PRAGMA table_info(issues)")}:
        db.execute("ALTER TABLE issues ADD COLUMN kind TEXT DEFAULT 'issue'")
    have = {r["name"] for r in db.execute("PRAGMA table_info(claims)")}
    for column, decl in (("pid", "INTEGER DEFAULT 0"), ("wanted", "REAL DEFAULT 0")):  # game-slot liveness
        if column not in have:
            db.execute(f"ALTER TABLE claims ADD COLUMN {column} {decl}")
    return db


@contextmanager
def _tx():
    """One write transaction; other hub processes wait their turn."""
    db = _connect()
    try:
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.execute("COMMIT")
    except BaseException:
        try:
            db.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        db.close()


def load_projects() -> Dict[str, Dict[str, Any]]:
    if not PROJECTS_FILE.exists():
        return {}
    return json.loads(PROJECTS_FILE.read_text(encoding="utf-8"))


def save_projects(projects: Dict[str, Dict[str, Any]]) -> None:
    _ensure_dir()
    PROJECTS_FILE.write_text(json.dumps(projects, indent=2) + "\n", encoding="utf-8")


def _project(name: str) -> Dict[str, Any]:
    projects = load_projects()
    if name not in projects:
        known = ", ".join(sorted(projects)) or "none registered"
        raise HubError(f"unknown project '{name}' (known: {known})")
    return projects[name]


# --------------------------------------------------------------------------
# claim matching
# --------------------------------------------------------------------------

_WILD = re.compile(r"[*?\[]")


def _norm_path(p: str) -> str:
    p = p.replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    return p.strip("/").lower()


def _glob_regex(pattern: str) -> "re.Pattern[str]":
    """`**` crosses folders, `*` and `?` stay inside one. A pattern with no
    wildcard is that file, or everything under it when it is a folder."""
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    body = "".join(out)
    if not _WILD.search(pattern):
        body += "(?:/.*)?"
    return re.compile(body + r"\Z")


def path_covers(pattern: str, path: str) -> bool:
    return bool(_glob_regex(_norm_path(pattern)).match(_norm_path(path)))


def paths_overlap(a: str, b: str) -> bool:
    """True when two claim patterns could name the same file. Errs towards
    "yes" for two wildcard patterns that cannot be compared exactly."""
    a, b = _norm_path(a), _norm_path(b)
    wa, wb = _WILD.search(a), _WILD.search(b)
    if not wa and not wb:
        return path_covers(a, b) or path_covers(b, a)
    if not wa:
        return path_covers(b, a) or a.startswith(b[: wb.start()]) and path_covers(a, b[: wb.start()].rstrip("/") or a)
    if not wb:
        return paths_overlap(b, a)
    pa, pb = a[: wa.start()], b[: wb.start()]
    if not (pa.startswith(pb) or pb.startswith(pa)):
        return False
    ta, tb = re.split(r"[*?\]]", a)[-1], re.split(r"[*?\]]", b)[-1]
    return ta.endswith(tb) or tb.endswith(ta)


def _parse_formid(value: Any) -> int:
    if isinstance(value, int):
        return value
    return int(str(value).strip(), 16)


def _identity(db, agent: str) -> Dict[str, str]:
    """The client and chat title an agent signed in with ({} when unknown)."""
    row = db.execute("SELECT client, title, person FROM agents WHERE id=?", (agent,)).fetchone()
    return {k: row[k] for k in ("person", "client", "title") if row and row[k]}


def _who(db, agent: str) -> str:
    """How an agent is named to others: Claude Code chat "Fix charge mode" (claude-spells)."""
    ident = _identity(db, agent)
    client, title = ident.get("client"), ident.get("title")
    own = f"{ident['person']}'s " if ident.get("person") else ""  # someone else's machine
    if client and title:
        return f'{own}{client} chat "{title}" ({agent})'
    if title:
        return f'{own}chat "{title}" ({agent})'
    if client:
        return f"{own}{client} ({agent})"
    return f"{own}agent {agent}" if own else agent


# Chat co-op: which client apps' chats are used for advice and ideas.
#   upload   a chat with no hub tools and no file access (plain ChatGPT chat): it is reached by
#            handing the user a context zip to upload, and pasting its answer back
#   advisor  the app's chats sign in as advisors while it is on: ideas only, no edits
#            (CortexIDE on local models: fine for ideas, too weak for real code)
#   answers  the app's chats keep working on files and also take requests for advice
COOP_KNOWN = {
    "chatgpt": ("ChatGPT", "upload", True),
    "cortexide": ("CortexIDE", "advisor", False),
    "claude code": ("Claude Code", "answers", False),
    "cursor": ("Cursor", "answers", False),
}
COOP_HOW = {
    "upload": "plain chat with no file access: each request for advice gets a context zip for you to upload there",
    "advisor": "its chats give advice and ideas only and edit nothing",
    "answers": "its chats keep editing files and also answer requests for advice",
}


def _coop_key(client: str) -> str:
    low = " ".join(client.lower().split())
    for key in COOP_KNOWN:
        if key in low or low == key.replace(" ", ""):
            return key
    if "codex" in low or "openai" in low:
        return "chatgpt"
    if "claude" in low:
        return "claude code"
    return low


def _coop_profiles(db) -> Dict[str, Dict[str, Any]]:
    """Every known client's profile: the defaults, then what was set, with an expired 'until' switched off."""
    today = time.strftime("%Y-%m-%d")
    out = {k: {"client": label, "kind": kind, "on": on, "until": "", "note": "", "default": True}
           for k, (label, kind, on) in COOP_KNOWN.items()}
    for r in db.execute("SELECT * FROM coop").fetchall():
        base = out.get(r["client"], {"client": r["label"] or r["client"], "kind": "answers"})
        out[r["client"]] = {**base, "client": base["client"], "on": bool(r["enabled"]), "until": r["until"] or "", "note": r["note"] or "", "default": False}
    for prof in out.values():
        if prof["on"] and prof["until"] and prof["until"] < today:
            prof["on"] = False
            prof["note"] = (prof["note"] + " " if prof["note"] else "") + f"(ended {prof['until']})"
        prof["means"] = COOP_HOW[prof["kind"]]
    return out


def _coop_view(profiles: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"client": v["client"], "chat_coop": "on" if v["on"] else "off", **({"until": v["until"]} if v["until"] else {}),
             **({"note": v["note"]} if v["note"] else {}), "when_on": v["means"]} for v in profiles.values()]


def chatcoop(agent: str = "", client: str = "", state: str = "status", until: str = "", note: str = "") -> Dict[str, Any]:
    """Show or switch chat co-op for a client app (default: the caller's own app)."""
    state = (state or "status").strip().lower()
    if state not in ("on", "off", "status"):
        raise HubError("state is on, off or status")
    if until and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", until):
        raise HubError("until is a date like 2027-01-08")
    with _tx() as db:
        if not client and agent:
            row = db.execute("SELECT client FROM agents WHERE id=?", (agent,)).fetchone()
            client = (row["client"] if row else "") or ""
        if state != "status":
            if not client:
                raise HubError("say which client: ChatGPT, CortexIDE, Claude Code, Cursor, ...")
            key = _coop_key(client)
            label = COOP_KNOWN.get(key, (" ".join(client.split()),))[0]
            db.execute("INSERT INTO coop(client, label, enabled, until, note, updated) VALUES(?,?,?,?,?,?) "
                       "ON CONFLICT(client) DO UPDATE SET enabled=excluded.enabled, until=excluded.until, "
                       "note=CASE WHEN excluded.note<>'' THEN excluded.note ELSE note END, updated=excluded.updated",
                       (key, label, 1 if state == "on" else 0, until if state == "on" else "", note, _now()))
            if agent and db.execute("SELECT 1 FROM agents WHERE id=?", (agent,)).fetchone():
                # the calling chat follows its own app's switch at once
                kind = _coop_profiles(db)[key]["kind"]
                mine = db.execute("SELECT client FROM agents WHERE id=?", (agent,)).fetchone()
                if kind == "advisor" and _coop_key(mine["client"] or "") == key:
                    db.execute("UPDATE agents SET role=? WHERE id=?", ("advisor" if state == "on" else "worker", agent))
                    if state == "on":
                        db.execute("DELETE FROM claims WHERE agent=?", (agent,))
                        _serve_waiters(db)
        profiles = _coop_profiles(db)
    out: Dict[str, Any] = {"profiles": _coop_view(profiles)}
    if client:
        prof = profiles.get(_coop_key(client))
        if prof:
            out["this_client"] = f"chat co-op is {'ON' if prof['on'] else 'OFF'} for {prof['client']}" + (f": {prof['means']}" if prof["on"] else "")
    return out


def _is_advisor(db, agent: str) -> bool:
    row = db.execute("SELECT role FROM agents WHERE id=?", (agent,)).fetchone()
    return bool(row) and row["role"] == "advisor"


def _claim_view(row: sqlite3.Row, db=None) -> Dict[str, Any]:
    d = {
        "claim_id": row["id"],
        "agent": row["agent"],
        **(_identity(db, row["agent"]) if db is not None else {}),
        "kind": row["kind"],
        "target": row["target"],
        "note": row["note"],
        "expires": _stamp(_deadline(db, row, _now()) if db is not None else row["expires"]),
    }
    if _short(row) or row["kind"] == "path":
        d["idle_min"] = round(max(0.0, _now() - _last_active(row)) / 60, 1)
        if _short(row) and _busy(row):
            d["in_use"] = _busy(row)
    if row["project"]:
        d["project"] = row["project"]
    if row["kind"] == "formid":
        d["range"] = f"{row['lo']:06X}-{row['hi']:06X}"
    shared = json.loads(row["collaborators"] or "[]")
    if shared:
        d["shared_with"] = shared
    return d


def _clashes(row: sqlite3.Row, kind: str, project: str, target: str, lo: int, hi: int) -> bool:
    if row["kind"] != kind:
        return False
    if kind == "path":
        return row["project"] == project and paths_overlap(row["target"], target)
    if kind == "formid":
        return row["target"] == target and row["lo"] <= hi and lo <= row["hi"]
    return row["target"] == target


def _holds(row: sqlite3.Row, agent: str) -> bool:
    return row["agent"] == agent or agent in json.loads(row["collaborators"] or "[]")


def _short(row: sqlite3.Row) -> bool:
    """A claim that is let go soon after its holder goes quiet (the game slot)."""
    return row["kind"] == "resource" and row["target"] in SHORT_RESOURCES


def _last_active(row: sqlite3.Row) -> float:
    # Every hub call from the holder sets expires = now + ttl, so this is its last call.
    return row["expires"] - row["ttl"]


def _wanted_at(db, row: sqlite3.Row, now: float) -> float:
    """When someone else last asked for this resource (0: nobody wants it now).
    A queued claim counts until it is served; a one-off refusal for RESOURCE_IDLE."""
    queued = db.execute("SELECT MIN(created) FROM waiters WHERE kind=? AND target=? AND agent<>?",
                        (row["kind"], row["target"], row["agent"])).fetchone()[0]
    asked = row["wanted"] or 0.0
    if asked and now - asked > RESOURCE_IDLE:
        asked = 0.0
    return max(queued or 0.0, asked)


def _deadline(db, row: sqlite3.Row, now: float) -> float:
    if not _short(row):
        return row["expires"]
    active = _last_active(row)
    due = active + min(row["ttl"], RESOURCE_IDLE)
    wanted = _wanted_at(db, row, now)
    if wanted:
        due = min(due, max(active, wanted) + RESOURCE_CONTESTED)
    return due


_GAME_SEEN: Dict[str, Tuple[float, bool]] = {}


def _game_running(target: str) -> bool:
    """Is the program behind a resource running (Starfield.exe for 'game')? Cached 20 s."""
    exes = GAME_EXES.get(target)
    if not exes or os.name != "nt":
        return False
    seen = _GAME_SEEN.get(target)
    if seen and _now() - seen[0] < 20:
        return seen[1]
    running = False
    for exe in exes:
        try:
            out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe}", "/NH", "/FO", "CSV"],
                                 capture_output=True, text=True, timeout=15).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        running = running or exe.lower() in out.lower()
    _GAME_SEEN[target] = (_now(), running)
    return running


def _busy(row: sqlite3.Row) -> str:
    """Why a game-slot claim must not run out now ("" when nothing is running)."""
    pid = row["pid"] or 0
    if pid and _now() - row["created"] < PID_TRUST and _pid_alive(int(pid)):
        return f"the run that took it (pid {pid}) is still going"
    if _game_running(row["target"]):
        return f"{GAME_EXES[row['target']][0]} is running"
    return ""


# --------------------------------------------------------------------------
# core operations (each takes an open transaction)
# --------------------------------------------------------------------------

def _post(db, sender: str, recipient: str, body: str, ref: str = "") -> int:
    cur = db.execute(
        "INSERT INTO messages(sender, recipient, body, ref, created) VALUES(?,?,?,?,?)",
        (sender, recipient, body, ref, _now()),
    )
    return cur.lastrowid


def _touch(db, agent: str) -> None:
    """Any call from an agent is its heartbeat: it renews that agent's claims."""
    row = db.execute("SELECT id FROM agents WHERE id=?", (agent,)).fetchone()
    if not row:
        raise HubError(f"'{agent}' is not signed in; call sign_in first")
    now = _now()
    db.execute("UPDATE agents SET last_seen=? WHERE id=?", (now, agent))
    db.execute("UPDATE claims SET expires=?+ttl WHERE agent=?", (now, agent))


def _local_client(db, agent):
    row = db.execute("SELECT client,person,role,account_tag FROM agents WHERE id=?", (agent,)).fetchone()
    if not row or row["person"] or row["role"] == "advisor":
        return "", ""
    client = " ".join((row["client"] or "").casefold().split())
    return ("chatgpt" if client in {"chatgpt", "codex"} else client), row["account_tag"] or ""


def _handoff(db, agent, blockers, switch_claim_id=0):
    """Reclaim only conflicting idle local leases, atomically with the new grant."""
    client, tag = _local_client(db, agent)
    if not client:
        return False
    now = _now()
    for row in blockers:
        if row["kind"] != "path" and not _short(row):
            return False
        other, old_tag = _local_client(db, row["agent"])
        if client != other or json.loads(row["collaborators"] or "[]"):
            return False
        if tag and old_tag:
            if tag == old_tag:
                return False
        elif row["id"] != switch_claim_id:
            return False
        if now - _last_active(row) < 300:
            return False
        # Protect an install's path leases while the runner or game is alive.
        for game in db.execute("SELECT * FROM claims WHERE agent=? AND kind='resource'", (row["agent"],)):
            if _short(game) and _busy(game):
                return False
        # Never bypass an earlier conflicting request.
        for w in db.execute("SELECT * FROM waiters ORDER BY id"):
            if _clashes(row, w["kind"], w["project"], w["target"], w["lo"], w["hi"]):
                if w["agent"] != agent:
                    return False
                break
    for row in blockers:
        db.execute("DELETE FROM claims WHERE id=?", (row["id"],))
        _post(db, "hub", row["agent"], f"Idle claim {row['id']} on {row['target']} released for {agent} after an account switch. Reclaim before editing.")
        _post(db, "hub", agent, f"Reclaimed idle lock {row['id']} on {row['target']} from {row['agent']}. Check unfinished edits before writing.")
    return True


def _try_grant(db, agent, kind, project, target, lo, hi, note, ttl, pid: int = 0, switch_claim_id: int = 0) -> Tuple[Optional[int], List[sqlite3.Row]]:
    # The game slot's short idle limit is applied in _deadline, not stored in ttl: hub
    # processes started before it existed delete a claim at `expires`, and would
    # otherwise drop a game claim in the middle of a bot run.
    blockers = [
        r for r in db.execute("SELECT * FROM claims").fetchall()
        if _clashes(r, kind, project, target, lo, hi) and not _holds(r, agent)
    ]
    if blockers and not _handoff(db, agent, blockers, switch_claim_id):
        return None, blockers
    now = _now()
    # Asking again for something this agent already owns renews that claim instead of adding a row.
    for r in db.execute("SELECT * FROM claims WHERE agent=? AND kind=? AND project=?", (agent, kind, project)).fetchall():
        same = (r["target"] == target and r["lo"] <= lo and hi <= r["hi"]) if kind != "path" else (
            r["target"] == target or (not _WILD.search(target) and path_covers(r["target"], target)))
        if same:
            keep = max(ttl, r["ttl"])
            db.execute("UPDATE claims SET ttl=?, expires=? WHERE id=?", (keep, now + keep, r["id"]))
            if pid:
                db.execute("UPDATE claims SET pid=?, created=? WHERE id=?", (pid, now, r["id"]))
            return r["id"], []
    cur = db.execute(
        "INSERT INTO claims(agent, project, kind, target, lo, hi, note, ttl, created, expires, pid)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (agent, project, kind, target, lo, hi, note, ttl, now, now + ttl, pid),
    )
    return cur.lastrowid, []


def _serve_waiters(db) -> None:
    for w in db.execute("SELECT * FROM waiters ORDER BY id").fetchall():
        claim_id, _ = _try_grant(
            db, w["agent"], w["kind"], w["project"], w["target"], w["lo"], w["hi"], w["note"], w["ttl"]
        )
        if claim_id:
            db.execute("DELETE FROM waiters WHERE id=?", (w["id"],))
            _post(db, "hub", w["agent"], f"Your queued claim on {w['kind']} '{w['target']}' is now granted (claim {claim_id}).")


def _expire(db) -> None:
    now = _now()
    gone = []
    for row in db.execute("SELECT * FROM claims").fetchall():
        if not _short(row):
            if row["expires"] < now:
                gone.append(row)
                db.execute("DELETE FROM claims WHERE id=?", (row["id"],))
                _post(db, "hub", row["agent"], f"Your claim on {row['kind']} '{row['target']}' expired after no contact; claim it again before editing.")
            continue
        if _deadline(db, row, now) >= now or _busy(row):
            continue
        idle = round((now - _last_active(row)) / 60)
        wanted = bool(_wanted_at(db, row, now))
        gone.append(row)
        db.execute("DELETE FROM claims WHERE id=?", (row["id"],))
        _post(db, "hub", row["agent"],
              f"Your claim on {row['kind']} '{row['target']}' (claim {row['id']}) was released: no hub call from you for {idle} min"
              + (" while another agent was waiting for it" if wanted else "")
              + ", and no tool run of yours or the game was running. Claim it again (or run the tool with AGENT_HUB_AGENT) when you need it.")
    if gone or db.execute("SELECT 1 FROM waiters LIMIT 1").fetchone():
        _serve_waiters(db)


def _unread(db, agent: str) -> int:
    row = db.execute("SELECT inbox_cursor FROM agents WHERE id=?", (agent,)).fetchone()
    if not row:
        return 0
    return db.execute(
        "SELECT COUNT(*) FROM messages WHERE id>? AND sender<>? AND recipient IN (?,?)",
        (row["inbox_cursor"], agent, agent, BROADCAST),
    ).fetchone()[0]


def _normalize_claim(kind: str, project: str, target: str, formid_from: Any, formid_to: Any) -> Tuple[str, str, int, int]:
    if kind == "path":
        _project(project)
        target = _norm_path(target)
        if not target:
            raise HubError("a path claim needs a file, folder or glob")
        return project, target, 0, 0
    if kind == "formid":
        if formid_from is None:
            raise HubError("a formid claim needs formid_from (hex), and formid_to for a block")
        lo = _parse_formid(formid_from)
        hi = _parse_formid(formid_to) if formid_to is not None else lo
        if hi < lo:
            raise HubError("formid_to is below formid_from")
        return "", target.strip().lower(), lo, hi
    if kind == "resource":
        return "", target.strip().lower(), 0, 0
    raise HubError("kind must be path, formid or resource")


# --------------------------------------------------------------------------
# tools
# --------------------------------------------------------------------------

def sign_in(agent: str, client: str = "", title: str = "", provider: str = "", model: str = "",
            capabilities: Optional[List[str]] = None, task: str = "", person: str = "", role: str = "",
            account_tag: str = "") -> Dict[str, Any]:
    # A routing hint for local sessions only. Never infer account from chat/agent IDs.
    account_tag = "" if person else (os.environ.get("AGENT_HUB_ACCOUNT_TAG") or account_tag).strip().casefold()
    if account_tag and not re.fullmatch(r"[a-z0-9_-]{1,48}", account_tag):
        raise HubError("Use a short non-secret account alias, letters, digits, _ or - only.")
    client, title = " ".join(client.split())[:60], " ".join(title.split())[:120]
    asked_role = (role or "").strip().lower()
    role = asked_role or "worker"
    if role not in ("worker", "advisor"):
        raise HubError("role is worker (edits files) or advisor (gives advice and ideas, edits nothing)")
    with _tx() as db:
        _expire(db)
        coop = _coop_profiles(db).get(_coop_key(client)) if client else None
        if coop and coop["on"] and coop["kind"] == "advisor" and not asked_role:
            role = "advisor"  # chat co-op is on for this app: its chats advise, they do not edit
        now = _now()
        seen = db.execute("SELECT person,account_tag FROM agents WHERE id=?", (agent,)).fetchone()
        if seen and (seen["account_tag"] or "") != account_tag and db.execute(
                "SELECT 1 FROM claims WHERE agent=? UNION ALL SELECT 1 FROM waiters WHERE agent=?", (agent,agent)).fetchone():
            raise HubError("Agent name in use with another account label. Use a unique agent name.")
        if seen is not None and (seen["person"] or "") != person:
            whose = f"{seen['person']}'s" if seen["person"] else "an agent on the hub's own machine"
            raise HubError(f"the name '{agent}' is already {whose}; pick another agent name")
        db.execute(
            "INSERT INTO agents(id, client, title, provider, model, capabilities, task, signed_in, last_seen)"
            " VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET client=excluded.client, title=excluded.title,"
            " provider=excluded.provider, model=excluded.model, capabilities=excluded.capabilities, task=excluded.task,"
            " last_seen=excluded.last_seen",
            (agent, client, title, provider, model, json.dumps(capabilities or []), task, now, now),
        )
        db.execute("UPDATE agents SET person=?, role=?, account_tag=? WHERE id=?", (person, role, account_tag, agent))
        open_issues = [_issue_brief(db, r) for r in db.execute(
            "SELECT * FROM issues WHERE status NOT IN ('resolved','closed') ORDER BY updated DESC LIMIT 10").fetchall()]
        # No broadcast: a sign-in is not a message anyone has to read. Others see it in
        # `status` and in the other_active_agents of their own sign-in.
        others = [
            {"agent": r["id"], **({"person": r["person"]} if r["person"] else {}), "client": r["client"] or "",
             "title": r["title"] or "", "task": r["task"]}
            for r in db.execute("SELECT * FROM agents WHERE id<>? AND last_seen>?", (agent, now - ACTIVE_WINDOW))
        ]
    out = {"signed_in": agent, "projects": sorted(load_projects()), "other_active_agents": others,
           **({"open_issues": open_issues} if open_issues else {})}
    if not person and role == "worker":
        out["local_handoff"] = ("Account label set. Same-account claims remain exclusive. Renew before editing after any five-minute pause."
                                if account_tag else
                                "No account label. Automatic account handoff disabled. Use a stable account_tag at sign-in or explicitly confirm a paused account switch.")
    if role == "advisor":
        out["you_are"] = ("an advisor: you give advice and ideas and edit nothing. Questions waiting for advice are the open issues "
                          "that need 'advice' (issue_list needs=advice). Read one with issue_get, answer with issue_comment kind=advice."
                          + (f" (Chat co-op is on for {coop['client']}; the user turns it off with /chatcoop off.)"
                             if coop and coop["on"] and coop["kind"] == "advisor" and not asked_role else ""))
    elif coop and coop["on"] and coop["kind"] == "answers":
        out["chat_coop"] = (f"Chat co-op is on for {coop['client']}: besides your own work, answer open requests for advice "
                            "(issue_list needs=advice, then issue_comment kind=advice).")
    return out


def claim(agent: str, kind: str, target: str, project: str = "", formid_from: Any = None, formid_to: Any = None,
          note: str = "", ttl_minutes: float = DEFAULT_TTL / 60, wait: bool = False, switch_claim_id: int = 0) -> Dict[str, Any]:
    project, target, lo, hi = _normalize_claim(kind, project, target, formid_from, formid_to)
    ttl = max(60.0, float(ttl_minutes) * 60)
    with _tx() as db:
        _expire(db)
        _touch(db, agent)
        if _is_advisor(db, agent):
            raise HubError("you signed in as an advisor: advisors edit nothing, so they hold no claims. Give your advice on the issue thread.")
        claim_id, blockers = _try_grant(db, agent, kind, project, target, lo, hi, note, ttl, switch_claim_id=switch_claim_id)
        if claim_id:
            return {"granted": True, "claim_id": claim_id}
        what = f"{kind} '{target}'" + (f" in {project}" if project else "")
        for holder in sorted({b["agent"] for b in blockers}):
            _post(db, agent, holder, f"{_who(db, agent)} wants {what}" + (f": {note}" if note else "") + ". Share it, release it, or reply.")
        short = [b for b in blockers if _short(b)]
        for b in short:
            db.execute("UPDATE claims SET wanted=? WHERE id=?", (_now(), b["id"]))
        if wait:
            db.execute(
                "INSERT INTO waiters(agent, project, kind, target, lo, hi, note, ttl, created) VALUES(?,?,?,?,?,?,?,?,?)",
                (agent, project, kind, target, lo, hi, note, ttl, _now()),
            )
        blockers = [db.execute("SELECT * FROM claims WHERE id=?", (b["id"],)).fetchone() for b in blockers]
        out = {
            "granted": False,
            "held_by": [_claim_view(b, db) for b in blockers],
            "queued": bool(wait),
            "next": "The holders were told. Work on something else, message them, or ask them to share the claim.",
        }
        client, tag = _local_client(db, agent)
        if client and kind in ("path", "resource"):
            for row, view in zip(blockers, out["held_by"]):
                other, old_tag = _local_client(db, row["agent"])
                if client != other or view.get("shared_with") or (kind == "resource" and not _short(row)):
                    continue
                if tag and old_tag and tag == old_tag:
                    view["handoff"] = "Same account. Normal exclusivity applies."
                    continue
                view["handoff_earliest"] = _stamp(_last_active(row) + 300)
                view["handoff"] = ("Different local accounts. Retry after five idle minutes or queue with wait=true."
                                   if tag and old_tag else
                                   "Unknown account. Only if the user confirms a paused different account, retry after five idle minutes with switch_claim_id set to this claim ID.")
        if short:
            out["auto_release"] = (f"'{target}' is released by itself when its holder makes no hub call for "
                                   f"{RESOURCE_CONTESTED / 60:g} min from now and nothing it started is running (see 'expires')."
                                   + ("" if wait else " Claim with wait=true to get it then."))
        return out


def release(agent: str, claim_id: Optional[int] = None, all: bool = False) -> Dict[str, Any]:
    with _tx() as db:
        _expire(db)
        _touch(db, agent)
        if all:
            n = db.execute("DELETE FROM claims WHERE agent=?", (agent,)).rowcount
            db.execute("DELETE FROM waiters WHERE agent=?", (agent,))
        elif claim_id is not None:
            n = db.execute("DELETE FROM claims WHERE id=? AND agent=?", (claim_id, agent)).rowcount
            if not n:
                raise HubError(f"claim {claim_id} is not yours")
        else:
            raise HubError("give claim_id, or all=true")
        _serve_waiters(db)
    return {"released": n}


def share(agent: str, claim_id: int, with_agent: str) -> Dict[str, Any]:
    """The owner lets another agent work inside its claim."""
    with _tx() as db:
        _expire(db)
        _touch(db, agent)
        row = db.execute("SELECT * FROM claims WHERE id=? AND agent=?", (claim_id, agent)).fetchone()
        if not row:
            raise HubError(f"claim {claim_id} is not yours")
        if not db.execute("SELECT 1 FROM agents WHERE id=?", (with_agent,)).fetchone():
            raise HubError(f"'{with_agent}' has never signed in")
        shared = json.loads(row["collaborators"] or "[]")
        if with_agent not in shared:
            shared.append(with_agent)
            db.execute("UPDATE claims SET collaborators=? WHERE id=?", (json.dumps(shared), claim_id))
            _post(db, agent, with_agent, f"{_who(db, agent)} shared {row['kind']} '{row['target']}' with you (claim {claim_id}). Coordinate edits by message.")
        return {"claim": _claim_view(db.execute("SELECT * FROM claims WHERE id=?", (claim_id,)).fetchone(), db)}


def send(agent: str, to: str, message: str, ref: str = "") -> Dict[str, Any]:
    with _tx() as db:
        _touch(db, agent)
        if to != BROADCAST and not db.execute("SELECT 1 FROM agents WHERE id=?", (to,)).fetchone():
            raise HubError(f"'{to}' has never signed in (use '*' for everyone)")
        return {"message_id": _post(db, agent, to, message, ref)}


def inbox(agent: str, peek: bool = False) -> Dict[str, Any]:
    with _tx() as db:
        _expire(db)
        _touch(db, agent)
        cursor = db.execute("SELECT inbox_cursor FROM agents WHERE id=?", (agent,)).fetchone()[0]
        rows = db.execute(
            "SELECT * FROM messages WHERE id>? AND sender<>? AND recipient IN (?,?) ORDER BY id",
            (cursor, agent, agent, BROADCAST),
        ).fetchall()
        if rows and not peek:
            db.execute("UPDATE agents SET inbox_cursor=? WHERE id=?", (rows[-1]["id"], agent))
        names = {r["sender"]: _who(db, r["sender"]) for r in rows}
    return {"messages": [
        {"id": r["id"], "from": r["sender"], **({"from_who": names[r["sender"]]} if names[r["sender"]] != r["sender"] else {}),
         "to": r["recipient"], "at": _stamp(r["created"]),
         "message": r["body"], **({"ref": r["ref"]} if r["ref"] else {})}
        for r in rows
    ]}


def status(agent: str = "") -> Dict[str, Any]:
    with _tx() as db:
        _expire(db)
        now = _now()
        return {
            "agents": [
                {"agent": r["id"], **({"person": r["person"]} if r["person"] else {}),
                 **({"role": "advisor"} if r["role"] == "advisor" else {}),
                 "client": r["client"] or "", "title": r["title"] or "",
                 "provider": r["provider"], "model": r["model"], "task": r["task"],
                 "last_seen": _stamp(r["last_seen"])}
                for r in db.execute("SELECT * FROM agents WHERE last_seen>? ORDER BY id", (now - ACTIVE_WINDOW,))
            ],
            "claims": [_claim_view(r, db) for r in db.execute("SELECT * FROM claims ORDER BY id").fetchall()],
            "waiting": [
                {"agent": r["agent"], "kind": r["kind"], "target": r["target"], "project": r["project"]}
                for r in db.execute("SELECT * FROM waiters ORDER BY id")
            ],
            "layers": [
                {"agent": r["agent"], "project": r["project"], "path": r["path"], "branch": r["branch"]}
                for r in db.execute("SELECT * FROM layers ORDER BY project, agent")
            ],
            "recent_submissions": [
                {"id": r["id"], "agent": r["agent"], "project": r["project"], "status": r["status"],
                 "summary": r["summary"], "at": _stamp(r["created"])}
                for r in db.execute("SELECT * FROM submissions ORDER BY id DESC LIMIT 10")
            ],
            "projects": sorted(load_projects()),
        }


def who(kind: str, target: str, project: str = "", formid: Any = None) -> Dict[str, Any]:
    """Who holds a file, a FormID or a resource right now."""
    lo = _parse_formid(formid) if formid is not None else None
    project, target, a, b = _normalize_claim(kind, project, target, lo, lo)
    with _tx() as db:
        _expire(db)
        holders = [
            _claim_view(r, db) for r in db.execute("SELECT * FROM claims").fetchall()
            if _clashes(r, kind, project, target, a, b)
        ]
    return {"holders": holders, "free": not holders}


def check_formid(agent: str, plugin: str, formid: Any) -> Dict[str, Any]:
    """For plugin builders: may this agent create this FormID?"""
    fid = _parse_formid(formid)
    with _tx() as db:
        _expire(db)
        rows = [r for r in db.execute("SELECT * FROM claims WHERE kind='formid'").fetchall()
                if r["target"] == plugin.strip().lower() and r["lo"] <= fid <= r["hi"]]
    mine = [r for r in rows if _holds(r, agent)]
    if mine:
        return {"ok": True, "claim_id": mine[0]["id"]}
    if rows:
        return {"ok": False, "reason": f"{fid:06X} in {plugin} belongs to {rows[0]['agent']}"}
    return {"ok": False, "reason": f"{fid:06X} in {plugin} is unclaimed; claim a formid block first"}


def _path_violations(db, agent: str, project: str, paths: List[str]) -> Dict[str, List[str]]:
    rows = [r for r in db.execute("SELECT * FROM claims WHERE kind='path' AND project=?", (project,)).fetchall()]
    unclaimed, foreign = [], []
    for p in paths:
        if any(_holds(r, agent) and path_covers(r["target"], p) for r in rows):
            continue
        owners = sorted({r["agent"] for r in rows if path_covers(r["target"], p)})
        (foreign if owners else unclaimed).append(p + (f"  (held by {', '.join(owners)})" if owners else ""))
    return {"unclaimed": unclaimed, "held_by_others": foreign}


def check_paths(agent: str, project: str, paths: List[str]) -> Dict[str, Any]:
    """Dry run of the merge gate's claim check."""
    _project(project)
    with _tx() as db:
        _expire(db)
        bad = _path_violations(db, agent, project, paths)
    return {"ok": not (bad["unclaimed"] or bad["held_by_others"]), **bad}


# --------------------------------------------------------------------------
# in-progress visibility
# --------------------------------------------------------------------------

def _sig(root: Any, rel: str) -> str:
    try:
        st = (Path(root) / rel).stat()
        return f"{st.st_size}:{st.st_mtime_ns}"
    except OSError:
        return "deleted"


def _layer_base(layer: str, main: str) -> str:
    base = _git(layer, "merge-base", main, "HEAD", check=False).stdout.strip()
    return base or main


def _unlanded_files(root: str, main: str, is_main_checkout: bool) -> Dict[str, str]:
    """Files that differ from main in a layer (committed or not), or the
    uncommitted files of the main checkout."""
    if is_main_checkout:
        names = []
        for ln in _git(root, "status", "--porcelain", "--untracked-files=all", check=False).stdout.splitlines():
            names.append(ln[3:].split(" -> ")[-1].strip().strip('"'))
    else:
        names = _lines(_git(root, "diff", "--name-only", _layer_base(root, main), check=False).stdout)
        names += _lines(_git(root, "ls-files", "--others", "--exclude-standard", check=False).stdout)
    return {n: _sig(root, n) for n in names if n}


def _meta_get(db, key: str) -> str:
    row = db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
    return row[0] if row else ""


def _meta_set(db, key: str, value: str) -> None:
    db.execute("INSERT INTO meta(k, v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value))


def _scan(db, force: bool = False) -> None:
    """Record what every layer is changing and tell the agents it concerns."""
    now = _now()
    if not force and now - float(_meta_get(db, "last_scan") or 0) < SCAN_SEC:
        return
    _meta_set(db, "last_scan", str(now))
    for project, cfg in load_projects().items():
        repo, main = cfg["repo"], cfg.get("main", "main")
        if not Path(repo).exists():
            continue
        claims = db.execute("SELECT * FROM claims WHERE kind='path' AND project=?", (project,)).fetchall()
        watches = db.execute("SELECT * FROM watches WHERE project=?", (project,)).fetchall()
        layers = [r for r in db.execute("SELECT * FROM layers WHERE project=?", (project,)).fetchall()
                  if Path(r["path"]).exists()]
        layered = {r["agent"] for r in layers}
        # Uncommitted files in the main checkout belong to the agent whose claim
        # covers them, when that agent works without a layer; otherwise to nobody known.
        in_main: Dict[str, Dict[str, str]] = {MAIN_CHECKOUT: {}}
        for p, sig in _unlanded_files(repo, main, True).items():
            owner = next((c["agent"] for c in claims if c["agent"] not in layered and path_covers(c["target"], p)), MAIN_CHECKOUT)
            in_main.setdefault(owner, {})[p] = sig
        sources = [(editor, repo, True, files) for editor, files in in_main.items()]
        sources += [(r["agent"], r["path"], False, _unlanded_files(r["path"], main, False)) for r in layers]
        known = {s[0] for s in sources}
        for r in db.execute("SELECT DISTINCT agent FROM layer_files WHERE project=? AND sig NOT LIKE 'remote:%'", (project,)).fetchall():
            if r["agent"] not in known:  # had unlanded files last time, has none now
                sources.append((r["agent"], repo, True, {}))
        for editor, root, is_main, files in sources:
            old = {r["path"]: r["sig"] for r in db.execute(
                "SELECT path, sig FROM layer_files WHERE agent=? AND project=?", (editor, project))}
            touched = [p for p, sig in files.items() if old.get(p) != sig]
            for p in touched:
                db.execute(
                    "INSERT INTO layer_files(agent, project, path, sig, first_seen, updated) VALUES(?,?,?,?,?,?)"
                    " ON CONFLICT(agent, project, path) DO UPDATE SET sig=excluded.sig, updated=excluded.updated",
                    (editor, project, p, files[p], now, now))
            for p in set(old) - set(files):
                db.execute("DELETE FROM layer_files WHERE agent=? AND project=? AND path=?", (editor, project, p))
                db.execute("DELETE FROM notices WHERE editor=? AND project=? AND path=?", (editor, project, p))
            # who should hear about it: claim owners first, then watchers
            tell: Dict[Tuple[str, str], List[str]] = {}
            for p in touched:
                audience: Dict[str, str] = {}
                for w in watches:
                    if w["agent"] != editor and path_covers(w["pattern"], p):
                        audience[w["agent"]] = "a path you watch"
                for c in claims:
                    if not _holds(c, editor) and path_covers(c["target"], p):
                        audience[c["agent"]] = "inside your claim"
                for watcher, why in audience.items():
                    last = db.execute("SELECT at FROM notices WHERE watcher=? AND editor=? AND project=? AND path=?",
                                      (watcher, editor, project, p)).fetchone()
                    if last and now - last[0] < RENOTIFY_SEC:
                        continue
                    db.execute("INSERT OR REPLACE INTO notices(watcher, editor, project, path, at) VALUES(?,?,?,?,?)",
                               (watcher, editor, project, p, now))
                    tell.setdefault((watcher, why), []).append(p)
            for (watcher, why), paths in tell.items():
                shown = ", ".join(paths[:10]) + (f" and {len(paths) - 10} more" if len(paths) > 10 else "")
                where = ("in its layer, not landed yet" if not is_main
                         else "directly in the main checkout (no layer, not signed in)" if editor == MAIN_CHECKOUT
                         else "in the main checkout under its claim, not committed yet")
                _post(db, "hub", watcher,
                      f"{_who(db, editor)} is editing {why} in {project}, {where}: {shown}. "
                      f"See the edits with changes(project, of_agent='{editor}', path, diff=true).")


def _digest(db, agent: str) -> Optional[List[Dict[str, Any]]]:
    """Other agents' unlanded work, returned only when it differs from what
    this agent was last shown."""
    groups: Dict[Tuple[str, str], List[str]] = {}
    for r in db.execute("SELECT agent, project, path FROM layer_files WHERE agent<>? ORDER BY agent, project, path", (agent,)):
        groups.setdefault((r["agent"], r["project"]), []).append(r["path"])
    digest = [
        {"agent": a, **_identity(db, a), "project": p, "unlanded_files": files[:8],
         **({"more": len(files) - 8} if len(files) > 8 else {})}
        for (a, p), files in groups.items()
    ]
    key, value = f"digest:{agent}", json.dumps(sorted(groups.items()))
    if _meta_get(db, key) == value:
        return None
    _meta_set(db, key, value)
    return digest


def changes(project: str = "", of_agent: str = "", path: str = "", diff: bool = False) -> Dict[str, Any]:
    """Unlanded work: who is changing which files, and optionally the diff."""
    with _tx() as db:
        _expire(db)
        _scan(db, force=True)
        rows = db.execute("SELECT * FROM layer_files ORDER BY project, agent, path").fetchall()
        layer_rows = {(r["agent"], r["project"]): r["path"] for r in db.execute("SELECT * FROM layers")}
        idents = {r["agent"]: _identity(db, r["agent"]) for r in rows}
    rows = [r for r in rows
            if (not project or r["project"] == project) and (not of_agent or r["agent"] == of_agent)
            and (not path or path_covers(path, r["path"]))]
    out: Dict[str, Any] = {"unlanded": [
        {"agent": r["agent"], **idents.get(r["agent"], {}), "project": r["project"], "path": r["path"],
         "last_changed": _stamp(r["updated"])} for r in rows
    ]}
    if diff:
        if not (project and of_agent):
            raise HubError("diff needs project and of_agent (and usually path)")
        cfg = _project(project)
        with _tx() as db:
            stored = {r["path"]: r["diff"] for r in db.execute(
                "SELECT path, diff FROM remote_diffs WHERE agent=? AND project=?", (of_agent, project))}
        if stored:  # an agent on another machine: the diffs it reported
            joined = "\n".join(stored.get(r["path"], f"{r['path']}: no diff was reported\n") for r in rows)
            out["diff"] = joined[:DIFF_LIMIT]
            return out
        root = layer_rows.get((of_agent, project))  # no layer: the agent works in the main checkout
        base = _layer_base(root, cfg.get("main", "main")) if root else "HEAD"
        root = root or cfg["repo"]
        parts = []
        for r in rows:
            text = _git(root, "diff", base, "--", r["path"], check=False).stdout
            if not text:  # a new, untracked file
                try:
                    text = f"new file {r['path']}:\n" + (Path(root) / r["path"]).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    text = f"{r['path']}: not readable as text\n"
            parts.append(text)
        joined = "\n".join(parts)
        out["diff"] = joined[:DIFF_LIMIT]
        if len(joined) > DIFF_LIMIT:
            out["diff_truncated"] = "Narrow it with path."
    return out


def watch(agent: str, project: str, pattern: str, remove: bool = False) -> Dict[str, Any]:
    """Be told when anyone has unlanded edits under a path you depend on."""
    _project(project)
    pattern = _norm_path(pattern)
    with _tx() as db:
        _touch(db, agent)
        db.execute("DELETE FROM watches WHERE agent=? AND project=? AND pattern=?", (agent, project, pattern))
        if not remove:
            db.execute("INSERT INTO watches(agent, project, pattern) VALUES(?,?,?)", (agent, project, pattern))
        mine = [{"project": r["project"], "pattern": r["pattern"]}
                for r in db.execute("SELECT * FROM watches WHERE agent=? ORDER BY id", (agent,))]
    return {"watching": mine}


# --------------------------------------------------------------------------
# layers and the merge gate
# --------------------------------------------------------------------------

def _git(cwd: Any, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=off", "-C", str(cwd), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if check and proc.returncode != 0:
        raise HubError(f"git {' '.join(args)} failed: {(proc.stderr or proc.stdout).strip()}")
    return proc


def _lines(text: str) -> List[str]:
    return [ln for ln in text.splitlines() if ln.strip()]


def _layer(db, agent: str, project: str) -> sqlite3.Row:
    row = db.execute("SELECT * FROM layers WHERE agent=? AND project=?", (agent, project)).fetchone()
    if not row or not Path(row["path"]).exists():
        raise HubError(f"{agent} has no layer in {project}; call layer_open first")
    return row


def _commit_all(layer: str, agent: str, message: str) -> bool:
    if not _git(layer, "status", "--porcelain").stdout.strip():
        return False
    _git(layer, "add", "-A")
    _git(layer, "commit", "-m", message, f"--author={agent} <{_safe(agent)}@agent-hub.local>")
    return True


def _unmerged(layer: str) -> List[str]:
    return _lines(_git(layer, "diff", "--name-only", "--diff-filter=U").stdout)


def layer_open(agent: str, project: str) -> Dict[str, Any]:
    """Create (or return) this agent's private worktree of a project."""
    cfg = _project(project)
    repo, main = cfg["repo"], cfg.get("main", "main")
    path = Path(cfg.get("layers_dir") or LAYERS_DIR / _safe(project)) / _safe(agent)
    branch = f"agent/{_safe(agent)}"
    with _tx() as db:
        _touch(db, agent)
        row = db.execute("SELECT * FROM layers WHERE agent=? AND project=?", (agent, project)).fetchone()
        if row and Path(row["path"]).exists():
            return {"path": row["path"], "branch": row["branch"], "created": False}
        path.parent.mkdir(parents=True, exist_ok=True)
        _git(repo, "worktree", "prune")
        if _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
            _git(repo, "worktree", "add", str(path), branch)
        else:
            _git(repo, "worktree", "add", "-b", branch, str(path), main)
        base = _git(repo, "rev-parse", main).stdout.strip()
        db.execute("INSERT OR REPLACE INTO layers(agent, project, path, branch, base, created) VALUES(?,?,?,?,?,?)",
                   (agent, project, str(path), branch, base, _now()))
    return {
        "path": str(path), "branch": branch, "created": True,
        "rules": "Edit only inside this folder. Claim paths before editing them. Call submit to land work on main.",
    }


def layer_sync(agent: str, project: str) -> Dict[str, Any]:
    """Bring main's newer commits into the layer."""
    cfg = _project(project)
    with _tx() as db:
        _touch(db, agent)
        layer = _layer(db, agent, project)["path"]
    if _unmerged(layer):
        raise HubError("the layer has unresolved merge conflicts: " + ", ".join(_unmerged(layer)))
    _commit_all(layer, agent, f"WIP before sync ({agent})")
    merge = _git(layer, "merge", "--no-edit", cfg.get("main", "main"), check=False)
    conflicts = _unmerged(layer)
    if conflicts:
        return {"synced": False, "conflicts": conflicts,
                "next": "Resolve these files in the layer, commit, then sync or submit again."}
    if merge.returncode != 0:
        raise HubError(f"merge of main failed: {(merge.stderr or merge.stdout).strip()}")
    return {"synced": True, "head": _git(layer, "rev-parse", "--short", "HEAD").stdout.strip()}


def layer_pull(agent: str, project: str, from_agent: str) -> Dict[str, Any]:
    """Merge another agent's unlanded work into your layer to build on it."""
    _project(project)
    with _tx() as db:
        _touch(db, agent)
        mine = _layer(db, agent, project)["path"]
        theirs = _layer(db, from_agent, project)
    if _unmerged(mine):
        raise HubError("your layer has unresolved merge conflicts: " + ", ".join(_unmerged(mine)))
    _commit_all(mine, agent, f"WIP before pulling {from_agent} ({agent})")
    # a snapshot commit of their tracked edits; their folder is not modified
    snapshot = _git(theirs["path"], "stash", "create", check=False).stdout.strip() or theirs["branch"]
    merge = _git(mine, "merge", "--no-edit", "-m", f"Pull unlanded work of {from_agent}", snapshot, check=False)
    conflicts = _unmerged(mine)
    if conflicts:
        return {"pulled": False, "conflicts": conflicts, "next": "Resolve these in your layer and commit."}
    if merge.returncode != 0:
        raise HubError(f"pull failed: {(merge.stderr or merge.stdout).strip()}")
    with _tx() as db:
        _post(db, agent, from_agent, f"{_who(db, agent)} pulled your unlanded {project} work into its layer and is building on it. Land yours first.")
    return {"pulled": True, "note": f"Brand-new files {from_agent} has not committed are not included. Your submit is refused "
                                    f"until {from_agent} lands these files, because they are outside your claims."}


@contextmanager
def _merge_lock(project: str):
    """One submit per project at a time; a dead holder's lock is broken."""
    lock = HUB_DIR / f"merge-{_safe(project)}.lock"
    deadline = _now() + MERGE_LOCK_WAIT
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                pid = int(lock.read_text().strip() or 0)
            except (OSError, ValueError):
                pid = 0
            if pid and not _pid_alive(pid):
                lock.unlink(missing_ok=True)
                continue
            if _now() > deadline:
                raise HubError(f"another submit to {project} has held the merge lock for over {MERGE_LOCK_WAIT}s")
            time.sleep(1)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _run_gate(gate: str, layer: str, changed: List[str], env: Dict[str, str], timeout: float) -> Optional[str]:
    """Returns None on success, else what failed."""
    if gate == "@pycompile":
        errors = []
        for rel in changed:
            src = Path(layer) / rel
            if rel.lower().endswith(".py") and src.exists():
                try:
                    with tempfile.TemporaryDirectory() as tmp:
                        py_compile.compile(str(src), cfile=os.path.join(tmp, "x.pyc"), doraise=True)
                except py_compile.PyCompileError as exc:
                    errors.append(f"{rel}: {exc.msg.strip()}")
        return "\n".join(errors) or None
    try:
        proc = subprocess.run(gate, shell=True, cwd=layer, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"timed out after {int(timeout)}s"
    if proc.returncode == 0:
        return None
    tail = "\n".join((proc.stdout + "\n" + proc.stderr).strip().splitlines()[-40:])
    return f"exit code {proc.returncode}\n{tail}"


def submit(agent: str, project: str, message: str) -> Dict[str, Any]:
    """Land the layer on main, or refuse and leave main untouched."""
    cfg = _project(project)
    repo, main = cfg["repo"], cfg.get("main", "main")
    with _tx() as db:
        _expire(db)
        _touch(db, agent)
        row = _layer(db, agent, project)
    layer, branch = row["path"], row["branch"]

    def reject(reason: str, **detail: Any) -> Dict[str, Any]:
        with _tx() as db:
            db.execute("INSERT INTO submissions(agent, project, branch, status, summary, detail, created) VALUES(?,?,?,?,?,?,?)",
                       (agent, project, branch, "rejected", reason, json.dumps(detail), _now()))
        return {"landed": False, "reason": reason, **detail}

    with _merge_lock(project):
        if _unmerged(layer):
            return reject("the layer has unresolved merge conflicts", conflicts=_unmerged(layer))
        _commit_all(layer, agent, message)

        merge = _git(layer, "merge", "--no-edit", main, check=False)
        conflicts = _unmerged(layer)
        if conflicts:
            return reject("main changed the same lines; resolve the conflicts in your layer, commit, and submit again",
                          conflicts=conflicts)
        if merge.returncode != 0:
            return reject("could not merge main into the layer", output=(merge.stderr or merge.stdout).strip())

        changed = _lines(_git(layer, "diff", "--name-only", main, "HEAD").stdout)
        if not changed:
            return reject("nothing to submit: the layer matches main")

        if cfg.get("require_claims", True):
            with _tx() as db:
                bad = _path_violations(db, agent, project, changed)
            if bad["unclaimed"] or bad["held_by_others"]:
                return reject("some changed files are outside your claims; claim them (or get them shared) and submit again", **bad)

        current = _git(repo, "branch", "--show-current").stdout.strip()
        if current != main:
            return reject(f"the main checkout is on '{current}', not '{main}'; nothing was landed")
        dirty = set()
        for ln in _git(repo, "status", "--porcelain").stdout.splitlines():
            for part in ln[3:].split(" -> "):
                dirty.add(_norm_path(part.strip().strip('"')))
        touched = [p for p in changed if _norm_path(p) in dirty]
        if touched:
            return reject("the main checkout has uncommitted edits to files you changed (someone edited there without a layer)",
                          files=touched)

        failed = _run_gates(cfg, layer, changed, agent, project)
        if failed:
            return reject(f"gate failed: {failed[0]}", output=failed[1])

        ff = _git(repo, "merge", "--ff-only", branch, check=False)
        if ff.returncode != 0:
            return reject("main could not be fast-forwarded (it moved or has blocking local edits); sync and submit again",
                          output=(ff.stderr or ff.stdout).strip())
        head = _git(repo, "rev-parse", "--short", main).stdout.strip()

    with _tx() as db:
        db.execute("INSERT INTO submissions(agent, project, branch, status, summary, detail, created) VALUES(?,?,?,?,?,?,?)",
                   (agent, project, branch, "landed", message, json.dumps({"files": changed, "head": head}), _now()))
        _post(db, agent, BROADCAST, f"{_who(db, agent)} landed {len(changed)} file(s) on {project} ({head}): {message}. Run layer_sync to pick it up.")
    return {"landed": True, "head": head, "files": changed,
            "next": "Release claims you no longer need."}


def _gate_parts(gate: str) -> Tuple[List[str], str]:
    """'src/**, xmake.lua => xmake build' runs only when a changed file matches a
    pattern left of '=>'. A gate with no '=>' always runs."""
    if "=>" not in gate:
        return [], gate.strip()
    when, cmd = gate.split("=>", 1)
    return [w.strip() for w in when.split(",") if w.strip()], cmd.strip()


def _run_gates(cfg: Dict[str, Any], cwd: str, changed: List[str], agent: str, project: str) -> Optional[Tuple[str, str]]:
    """Run the project's gates in cwd. None when all pass, else (gate, what failed)."""
    env = dict(os.environ, AGENT_HUB_AGENT=agent, AGENT_HUB_PROJECT=project, AGENT_HUB_MAIN_REPO=str(cfg["repo"]))
    changed_file = HUB_DIR / f"changed-{_safe(project)}-{_safe(agent)}.txt"
    changed_file.write_text("\n".join(changed) + "\n", encoding="utf-8")
    env["AGENT_HUB_CHANGED"] = str(changed_file)
    for gate in cfg.get("gates", []):
        when, cmd = _gate_parts(gate)
        if when and not any(path_covers(w, p) for w in when for p in changed):
            continue
        failure = _run_gate(cmd, cwd, changed, env, cfg.get("gate_timeout", GATE_TIMEOUT))
        if failure:
            return gate, failure
    return None


def commit(agent: str, project: str, message: str, paths: Optional[List[str]] = None) -> Dict[str, Any]:
    """Commit this agent's work in the main checkout: only the uncommitted files
    inside its claims, after the project's gates pass. Everyone else's
    uncommitted files stay exactly as they are. Nothing is pushed."""
    cfg = _project(project)
    repo = cfg["repo"]
    with _tx() as db:
        _expire(db)
        _touch(db, agent)
        if _is_advisor(db, agent):
            raise HubError("you signed in as an advisor: advisors do not commit")
        claims = [r for r in db.execute("SELECT * FROM claims WHERE kind='path' AND project=?", (project,)).fetchall()
                  if _holds(r, agent)]

    def reject(reason: str, **detail: Any) -> Dict[str, Any]:
        with _tx() as db:
            db.execute("INSERT INTO submissions(agent, project, branch, status, summary, detail, created) VALUES(?,?,?,?,?,?,?)",
                       (agent, project, "(main checkout)", "rejected", reason, json.dumps(detail), _now()))
        return {"committed": False, "reason": reason, **detail}

    with _merge_lock(project):
        if _unmerged(repo):
            return reject("the main checkout is in the middle of a merge", conflicts=_unmerged(repo))
        dirty = _lines(_git(repo, "diff", "--name-only", "HEAD").stdout)
        dirty += _lines(_git(repo, "ls-files", "--others", "--exclude-standard").stdout)
        mine = [p for p in dict.fromkeys(dirty) if any(path_covers(c["target"], p) for c in claims)]
        if paths:
            mine = [p for p in mine if any(path_covers(w, p) for w in paths)]
        if not mine:
            return reject("no uncommitted file in the main checkout is inside your claims" + (" and the paths you gave" if paths else ""),
                          uncommitted_by_others=len(set(dirty)))

        failed = _run_gates(cfg, repo, mine, agent, project)
        if failed:
            return reject(f"gate failed: {failed[0]}", output=failed[1])

        spec = HUB_DIR / f"commit-{_safe(project)}-{_safe(agent)}.txt"
        spec.write_text("\n".join(mine) + "\n", encoding="utf-8")
        try:
            # Literal paths; `commit --only` leaves whatever else is staged out of this commit.
            _git(repo, "--literal-pathspecs", "add", "--pathspec-from-file", str(spec))
            _git(repo, "--literal-pathspecs", "commit", "--only", "-m", message,
                 f"--author={agent} <{_safe(agent)}@agent-hub.local>", "--pathspec-from-file", str(spec))
        except HubError as exc:
            return reject("git refused the commit", output=str(exc))
        finally:
            spec.unlink(missing_ok=True)
        head = _git(repo, "rev-parse", "--short", "HEAD").stdout.strip()

    with _tx() as db:
        db.execute("INSERT INTO submissions(agent, project, branch, status, summary, detail, created) VALUES(?,?,?,?,?,?,?)",
                   (agent, project, "(main checkout)", "committed", message, json.dumps({"files": mine, "head": head}), _now()))
        _post(db, agent, BROADCAST, f"{_who(db, agent)} committed {len(mine)} file(s) on {project} ({head}): {message}")
    return {"committed": True, "head": head, "files": mine, "left_uncommitted": len(set(dirty)) - len(mine),
            "next": "Nothing was pushed. Release claims you no longer need."}


def layer_close(agent: str, project: str, discard_unlanded_work: bool = False) -> Dict[str, Any]:
    """Remove the layer. Refuses to drop unlanded work unless told to."""
    cfg = _project(project)
    repo, main = cfg["repo"], cfg.get("main", "main")
    with _tx() as db:
        _touch(db, agent)
        row = db.execute("SELECT * FROM layers WHERE agent=? AND project=?", (agent, project)).fetchone()
        if not row:
            raise HubError(f"{agent} has no layer in {project}")
    layer, branch = row["path"], row["branch"]
    if Path(layer).exists() and not discard_unlanded_work:
        if _git(layer, "status", "--porcelain").stdout.strip():
            raise HubError("the layer has uncommitted work; submit it, or pass discard_unlanded_work=true")
        if _git(repo, "merge-base", "--is-ancestor", branch, main, check=False).returncode != 0:
            raise HubError("the layer has commits that never landed; submit them, or pass discard_unlanded_work=true")
    if Path(layer).exists():
        _git(repo, "worktree", "remove", "--force", layer)
    _git(repo, "branch", "-D", branch, check=False)
    with _tx() as db:
        db.execute("DELETE FROM layers WHERE agent=? AND project=?", (agent, project))
    return {"closed": True}


def projects() -> Dict[str, Any]:
    return {"projects": load_projects()}


# --------------------------------------------------------------------------
# issues: problems agents work on together
# --------------------------------------------------------------------------

ISSUE_OPEN = ("open", "in_progress", "needs_review")
ISSUE_STATES = ISSUE_OPEN + ("resolved", "closed")
COMMENT_KINDS = ("note", "finding", "proposal", "question", "advice", "review_approve", "review_changes")
ADVICE_FILE_CHARS = 6000
ADVICE_TOTAL_CHARS = 24000


def _issue_row(db, issue_id: int) -> sqlite3.Row:
    row = db.execute("SELECT * FROM issues WHERE id=?", (int(issue_id),)).fetchone()
    if not row:
        raise HubError(f"there is no issue {issue_id}")
    return row


def _issue_brief(db, row: sqlite3.Row) -> Dict[str, Any]:
    members = db.execute("SELECT agent, role FROM issue_members WHERE issue=? ORDER BY joined", (row["id"],)).fetchall()
    d: Dict[str, Any] = {"id": row["id"], "title": row["title"], "status": row["status"], "opened_by": _who(db, row["opener"])}
    if row["kind"] == "advice":
        d["kind"] = "request for advice"
    if row["project"]:
        d["project"] = row["project"]
    if json.loads(row["needs"] or "[]"):
        d["needs"] = json.loads(row["needs"])
    if row["assignee"]:
        d["assigned_to"] = _who(db, row["assignee"])
    d["working_on_it"] = [f"{_who(db, m['agent'])}: {m['role']}" for m in members]
    return d


def _issue_tell(db, row: sqlite3.Row, sender: str, text: str) -> None:
    """Message everyone on the issue except the sender."""
    for m in db.execute("SELECT agent FROM issue_members WHERE issue=?", (row["id"],)).fetchall():
        if m["agent"] != sender:
            _post(db, sender, m["agent"], f'Issue #{row["id"]} "{row["title"]}": {text}', ref=f"issue:{row['id']}")


def _issue_member(db, issue_id: int, agent: str, role: str) -> None:
    db.execute("INSERT INTO issue_members(issue, agent, role, joined) VALUES(?,?,?,?) "
               "ON CONFLICT(issue, agent) DO UPDATE SET role=CASE WHEN excluded.role<>'' THEN excluded.role ELSE role END",
               (issue_id, agent, role, _now()))


def _issue_share_files(db, row: sqlite3.Row, agent: str) -> List[str]:
    """Let a member into the claims other members hold on the issue's files."""
    paths = json.loads(row["paths"] or "[]")
    if not (row["project"] and paths):
        return []
    members = {m["agent"] for m in db.execute("SELECT agent FROM issue_members WHERE issue=?", (row["id"],))}
    shared = []
    for c in db.execute("SELECT * FROM claims WHERE kind='path' AND project=?", (row["project"],)).fetchall():
        if c["agent"] == agent or c["agent"] not in members or not any(paths_overlap(c["target"], p) for p in paths):
            continue
        who_in = json.loads(c["collaborators"] or "[]")
        if agent not in who_in:
            db.execute("UPDATE claims SET collaborators=? WHERE id=?", (json.dumps(who_in + [agent]), c["id"]))
            shared.append(c["target"])
    return shared


def issue_open(agent: str, title: str, body: str = "", project: str = "", paths: Optional[List[str]] = None,
               needs: Optional[List[str]] = None, assign: str = "") -> Dict[str, Any]:
    """Raise a problem for other agents to help with."""
    if project:
        _project(project)
    paths = [_norm_path(x) for x in (paths or []) if x]
    needs = [str(n).strip().lower() for n in (needs or []) if str(n).strip()]
    with _tx() as db:
        _touch(db, agent)
        if assign and not db.execute("SELECT 1 FROM agents WHERE id=?", (assign,)).fetchone():
            raise HubError(f"'{assign}' has never signed in")
        now = _now()
        cur = db.execute("INSERT INTO issues(title, body, project, paths, needs, status, opener, assignee, created, updated) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (" ".join(title.split())[:160], body, project, json.dumps(paths), json.dumps(needs), "open", agent, assign, now, now))
        issue_id = cur.lastrowid
        _issue_member(db, issue_id, agent, "opened it")
        if assign:
            _issue_member(db, issue_id, assign, "assigned")
        row = _issue_row(db, issue_id)
        what = f'{_who(db, agent)} opened issue #{issue_id} "{row["title"]}"' + (f" (needs: {', '.join(needs)})" if needs else "")
        how = f". Read it with issue_get(id={issue_id}); issue_join to help."
        if assign:
            _post(db, agent, assign, what + " and assigned it to you" + how, ref=f"issue:{issue_id}")
        # tell the agents whose skills it asks for; with no such agent (or no needs), everyone
        wanted = []
        for a in db.execute("SELECT id, capabilities FROM agents WHERE id<>? AND last_seen>?", (agent, now - ACTIVE_WINDOW)).fetchall():
            caps = [str(c).lower() for c in json.loads(a["capabilities"] or "[]")]
            if needs and any(n in c or c in n for n in needs for c in caps) and a["id"] != assign:
                wanted.append(a["id"])
        if wanted:
            for a in wanted:
                _post(db, agent, a, what + ", which matches what you are good at" + how, ref=f"issue:{issue_id}")
        elif not assign:
            _post(db, agent, BROADCAST, what + how, ref=f"issue:{issue_id}")
        return {"issue": _issue_brief(db, row)}


def _file_excerpts(project: str, files: List[str]) -> str:
    """Text of the named files from the project's main checkout, for an advisor that cannot open them."""
    repo = Path(_project(project)["repo"]).resolve()
    parts, used = [], 0
    for rel in files:
        target = (repo / rel).resolve()
        if repo != target and repo not in target.parents:
            raise HubError(f"'{rel}' is outside the project")
        if not target.is_file():
            parts.append(f"--- {rel}: no such file")
            continue
        raw = target.read_bytes()[: ADVICE_FILE_CHARS * 4]
        if b"\x00" in raw:
            parts.append(f"--- {rel}: binary file, not shown")
            continue
        text = raw.decode("utf-8", errors="replace")
        room = min(ADVICE_FILE_CHARS, ADVICE_TOTAL_CHARS - used)
        if room <= 0:
            parts.append(f"--- {rel}: not shown (the excerpts are already {ADVICE_TOTAL_CHARS} characters)")
            continue
        cut = len(text) > room or target.stat().st_size > len(raw)
        text = text[:room]
        used += len(text)
        parts.append(f"--- {rel}" + (" (beginning only)" if cut else "") + "\n" + text)
    return "\n\n".join(parts)


def ask_advice(agent: str, question: str, details: str = "", project: str = "", files: Optional[List[str]] = None,
               needs: Optional[List[str]] = None) -> Dict[str, Any]:
    """Ask the advisors (chat-only agents) and everyone else for advice or ideas. The named files'
    text is attached, because an advisor cannot open files itself."""
    files = [_norm_path(x) for x in (files or []) if x]
    body = details.strip()
    if files:
        if not project:
            raise HubError("give project with files")
        if _person_of(agent):  # an agent on someone else's machine does not get to read this machine's files
            body += "\n\nFiles concerned: " + ", ".join(files)
        else:
            body += "\n\nFile excerpts (as they are now in the main checkout):\n\n" + _file_excerpts(project, files)
    wanted = ["advice"] + [n for n in (needs or []) if str(n).strip().lower() != "advice"]
    with _tx() as db:
        advisors = [r["id"] for r in db.execute("SELECT id FROM agents WHERE role='advisor' AND id<>? AND last_seen>?",
                                                (agent, _now() - ACTIVE_WINDOW)).fetchall()]
    out = issue_open(agent, question, body, project, files, wanted)
    issue_id = out["issue"]["id"]
    with _tx() as db:
        db.execute("UPDATE issues SET kind='advice' WHERE id=?", (issue_id,))
        told = {r["recipient"] for r in db.execute("SELECT recipient FROM messages WHERE ref=?", (f"issue:{issue_id}",)).fetchall()}
        for a in advisors:
            if a not in told and BROADCAST not in told:
                _post(db, agent, a, f'{_who(db, agent)} asks for advice: issue #{issue_id} "{out["issue"]["title"]}". '
                                    f"Read it with issue_get(id={issue_id}) and answer with issue_comment kind=advice.", ref=f"issue:{issue_id}")
        out = {"issue": _issue_brief(db, _issue_row(db, issue_id)), "advisors_asked": len(advisors),
               "next": "Answers arrive as messages and on the thread (issue_get). Close it with issue_update status=resolved when you have what you need."}
        uploads = [v["client"] for v in _coop_profiles(db).values() if v["on"] and v["kind"] == "upload"]
    if uploads and not _person_of(agent):
        # A chat with no hub tools is on: make its zip now, and say how the user gets the answer back.
        try:
            made = issue_bundle(issue_id, agent)
            out["chat_coop"] = {
                "ask_in": uploads,
                "zip": made["zip"],
                "prompt_file": made["prompt_file"],
                "prompt_to_paste": made["prompt"],
                "steps_for_the_user": made["steps_for_the_user"],
                "tell_the_user": (f"Chat co-op is on for {', '.join(uploads)}. Show the user the steps and, in a code block they can copy, "
                                  "the prompt to paste. Do not shorten or rewrite the prompt."),
            }
        except (HubError, OSError) as exc:
            out["chat_coop"] = {"ask_in": uploads, "zip_failed": str(exc)}
    return out


def issue_list(status: str = "open", needs: str = "", agent: str = "", mine: bool = False) -> Dict[str, Any]:
    """Issues, newest activity first. status: open (default: everything not finished), all, or one state."""
    with _tx() as db:
        rows = db.execute("SELECT * FROM issues ORDER BY updated DESC").fetchall()
        out = []
        for r in rows:
            if status == "open" and r["status"] not in ISSUE_OPEN:
                continue
            if status not in ("open", "all") and r["status"] != status:
                continue
            if needs and needs.lower() not in json.loads(r["needs"] or "[]"):
                continue
            if mine and agent and not db.execute("SELECT 1 FROM issue_members WHERE issue=? AND agent=?", (r["id"], agent)).fetchone():
                continue
            out.append(_issue_brief(db, r))
    return {"issues": out}


def issue_get(id: int) -> Dict[str, Any]:
    """One issue with its whole thread, who is on it, and who holds or is changing its files."""
    with _tx() as db:
        _expire(db)
        row = _issue_row(db, id)
        d = _issue_brief(db, row)
        d["body"] = row["body"]
        paths = json.loads(row["paths"] or "[]")
        if paths:
            d["files"] = paths
            d["file_claims"] = [_claim_view(c, db) for c in db.execute(
                "SELECT * FROM claims WHERE kind='path' AND project=?", (row["project"],)).fetchall()
                if any(paths_overlap(c["target"], p) for p in paths)]
            d["unlanded_edits"] = [
                {"by": _who(db, f["agent"]), "path": f["path"]} for f in db.execute(
                    "SELECT agent, path FROM layer_files WHERE project=? ORDER BY agent, path", (row["project"],)).fetchall()
                if any(path_covers(p, f["path"]) for p in paths)]
        d["thread"] = [
            {"by": _who(db, c["agent"]), "kind": c["kind"], "at": _stamp(c["created"]), "text": c["body"]}
            for c in db.execute("SELECT * FROM issue_comments WHERE issue=? ORDER BY id", (row["id"],)).fetchall()]
    return {"issue": d}


def issue_join(agent: str, id: int, role: str = "") -> Dict[str, Any]:
    """Take part in an issue. role: investigate, fix, review, test, images, ..."""
    with _tx() as db:
        _touch(db, agent)
        row = _issue_row(db, id)
        if row["status"] not in ISSUE_OPEN:
            raise HubError(f"issue {id} is {row['status']}")
        _issue_member(db, row["id"], agent, role or "helping")
        shared = _issue_share_files(db, row, agent)
        if row["status"] == "open":
            db.execute("UPDATE issues SET status='in_progress' WHERE id=?", (row["id"],))
        db.execute("UPDATE issues SET updated=? WHERE id=?", (_now(), row["id"]))
        _issue_tell(db, row, agent, f"{_who(db, agent)} joined" + (f" to {role}" if role else "") + ".")
        out = {"issue": _issue_brief(db, _issue_row(db, id))}
        if shared:
            out["shared_with_you"] = shared
        return out


def issue_comment(agent: str, id: int, text: str, kind: str = "note") -> Dict[str, Any]:
    """Add to an issue's thread. A review (review_approve / review_changes) must come
    from someone other than the agent who asked for it."""
    if kind not in COMMENT_KINDS:
        raise HubError("kind is one of: " + ", ".join(COMMENT_KINDS))
    with _tx() as db:
        _touch(db, agent)
        row = _issue_row(db, id)
        status = row["status"]
        if kind.startswith("review_"):
            if status != "needs_review":
                raise HubError(f"issue {id} is not waiting for a review (it is {status})")
            if row["fixer"] == agent:
                raise HubError("you asked for this review; it has to come from another agent")
            status = "resolved" if kind == "review_approve" else "in_progress"
        db.execute("INSERT INTO issue_comments(issue, agent, kind, body, created) VALUES(?,?,?,?,?)", (row["id"], agent, kind, text, _now()))
        _issue_member(db, row["id"], agent, "reviewer" if kind.startswith("review_") else "advisor" if kind == "advice" else "")
        db.execute("UPDATE issues SET status=?, updated=? WHERE id=?", (status, _now(), row["id"]))
        label = {"review_approve": "approved the fix; the issue is resolved", "review_changes": "reviewed the fix and wants changes"}.get(kind, f"wrote ({kind})")
        _issue_tell(db, row, agent, f"{_who(db, agent)} {label}: {text[:400]}")
        return {"issue": _issue_brief(db, _issue_row(db, id))}


# ---- context zips for chats that cannot open the project's files ----

BUNDLE_DIR = HUB_DIR / "bundles"
BUNDLE_FILE_MAX = 2_000_000
BUNDLE_TOTAL_MAX = 25_000_000
BUNDLE_MAX_FILES = 400
RETURN_FILE_MAX = 5_000_000
RETURN_TOTAL_MAX = 50_000_000


def _repo_files(repo: Path) -> List[str]:
    """Tracked and untracked-but-not-ignored files, so build output stays out of a zip."""
    return sorted(set(_lines(_git(repo, "ls-files", check=False).stdout)
                      + _lines(_git(repo, "ls-files", "--others", "--exclude-standard", check=False).stdout)))


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "issue"


def _author(db, agent: str) -> str:
    if agent:
        _touch(db, agent)
        return agent
    return "user"  # the person at the keyboard, through the command line


def _chat_prompt(row: sqlite3.Row, files: List[str], zip_name: str, asked_by: str) -> str:
    """What the user pastes into a chat that has no hub tools, next to the uploaded zip."""
    want_files = bool(files)
    lines = [
        f"I'm attaching {zip_name}. It is a hand-off from the AI agents working on my mod project; you are being asked for advice.",
        "",
        f"Question (issue #{row['id']}, from {asked_by}): {row['title']}",
    ]
    if row["body"]:
        short = row["body"].split("\n\nFile excerpts", 1)[0].strip()
        if short:
            lines += ["", short[:1500]]
    lines += [
        "",
        "Before answering, open CONTEXT.md in the zip: it has the full question, what has been said so far, who is working on which file, "
        "and the changes that are not committed yet." + (" The files themselves are under files/, as they are on disk right now." if want_files else ""),
        "",
        "Rules for your answer:",
        "- You have only what is in the zip, not the whole project and not what the other agents changed elsewhere. "
        "If an answer depends on something you were not given, say so and name the file you would need.",
        "- Start with a short recommendation, then the reasoning. Give concrete names, values and steps where you can.",
        "- I will paste your whole answer back to the agents, so write it for them: no questions back to me unless you are blocked.",
    ]
    if want_files:
        lines.append("- If you want to change files, do not paste them in the chat: give me a zip that keeps the same paths under files/ and holds only "
                     "the files you changed or added. The agents see it as a proposal with a diff and decide whether to apply it.")
    return "\n".join(lines)


def issue_bundle(id: int, agent: str = "", extra_paths: Optional[List[str]] = None) -> Dict[str, Any]:
    """Make a zip of an issue for a chat that can take uploads but cannot open the project: the
    files it names (as they are now, unfinished edits included) plus CONTEXT.md."""
    import zipfile
    with _tx() as db:
        _expire(db)
        _scan(db, force=True)
        author = _author(db, agent)
        row = _issue_row(db, id)
        brief = _issue_brief(db, row)
        thread = [(_who(db, c["agent"]), c["kind"], _stamp(c["created"]), c["body"])
                  for c in db.execute("SELECT * FROM issue_comments WHERE issue=? ORDER BY id", (row["id"],)).fetchall()]
        project = row["project"]
        wanted = json.loads(row["paths"] or "[]") + [_norm_path(x) for x in (extra_paths or []) if x]
        claims = [_claim_view(c, db) for c in db.execute("SELECT * FROM claims WHERE kind='path' AND project=?", (project,)).fetchall()
                  if any(paths_overlap(c["target"], w) for w in wanted)] if project else []
        editing = [(f["path"], _who(db, f["agent"])) for f in db.execute(
            "SELECT agent, path FROM layer_files WHERE project=? ORDER BY path", (project,)).fetchall()
            if any(path_covers(w, f["path"]) for w in wanted)] if project else []
    files, skipped, total = [], [], 0
    repo = Path(_project(project)["repo"]).resolve() if project else None
    listing: List[str] = []
    if repo and wanted:
        listing = _repo_files(repo)
        for rel in listing:
            if not any(path_covers(w, rel) for w in wanted):
                continue
            f = repo / rel
            size = f.stat().st_size if f.is_file() else -1
            if size < 0:
                continue
            if len(files) >= BUNDLE_MAX_FILES or size > BUNDLE_FILE_MAX or total + size > BUNDLE_TOTAL_MAX:
                skipped.append(f"{rel} ({size} bytes)")
                continue
            files.append(rel)
            total += size
    diffs = ""
    if repo and files:
        diffs = _git(repo, "diff", "HEAD", "--", *files[:200], check=False).stdout[:60000]
    lines = [f"# Issue #{row['id']}: {row['title']}", "",
             f"Status: {row['status']}. Opened by {brief['opened_by']}." + (f" Project: {project}." if project else ""), "",
             "## What is asked", "", row["body"] or "(no description)", ""]
    if thread:
        lines += ["## Thread so far", ""] + [f"- {who} ({kind}, {at}): {text}" for who, kind, at, text in thread] + [""]
    lines += ["## Files in this zip", "",
              "They are under `files/`, at their paths in the repository, as they are on disk right now (unfinished edits included)."]
    lines += [f"- {f}" for f in files] or ["(none)"]
    if skipped:
        lines += ["", "Left out (too large, or over the zip's size limit):"] + [f"- {x}" for x in skipped]
    if claims:
        lines += ["", "## Who holds these files", ""] + [
            f"- {c['target']}: " + (f"{c.get('person')}'s " if c.get("person") else "") + f"{c.get('client', '')} chat \"{c.get('title', '')}\" ({c['agent']})"
            + (f", for: {c['note']}" if c.get("note") else "") for c in claims]
    if editing:
        lines += ["", "## Unfinished edits right now", ""] + [f"- {path}: {who}" for path, who in editing]
    if diffs:
        lines += ["", "## Uncommitted changes to these files (diff against the last commit)", "", "```diff", diffs.rstrip(), "```"]
    if files:
        # You only have part of the project. The names around each file hint at what else exists.
        lines += ["", "## What else is in those folders (names only; ask for a file if you need it)", ""]
        for folder in sorted({str(Path(f).parent).replace("\\", "/") for f in files})[:12]:
            prefix = "" if folder == "." else folder + "/"
            inside = sorted({x[len(prefix):].split("/")[0] + ("/" if "/" in x[len(prefix):] else "") for x in listing if x.startswith(prefix)})
            lines += [f"- `{folder}`: " + ", ".join(inside[:80]) + (f", and {len(inside) - 80} more" if len(inside) > 80 else "")]
    lines += ["", "## How to answer", "",
              "You have only these files, not the whole project. Say so when an answer depends on code you cannot see, and name the file you would need.",
              "- Advice or ideas: answer in the chat. The person will paste it onto the issue.",
              "- Changed files: return a zip that keeps the same paths under `files/` and holds only the files you changed or added. "
              "It is shown to the other agents as a proposal with a diff; an agent that holds those files decides whether to apply it.", ""]
    BUNDLE_DIR.mkdir(parents=True, exist_ok=True)
    out = BUNDLE_DIR / f"issue-{row['id']}-{_slug(row['title'])}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("CONTEXT.md", "\n".join(lines))
        for rel in files:
            z.write(repo / rel, "files/" + rel)
    with _tx() as db:
        db.execute("INSERT INTO issue_comments(issue, agent, kind, body, created) VALUES(?,?,?,?,?)",
                   (row["id"], author, "note", f"Made a context zip for a chat advisor: {len(files)} file(s), {out.name}", _now()))
    prompt = _chat_prompt(row, files, out.name, brief["opened_by"])
    prompt_file = out.with_suffix(".prompt.txt")
    prompt_file.write_text(prompt + "\n", encoding="utf-8")
    return {"zip": str(out), "prompt_file": str(prompt_file), "prompt": prompt, "files": len(files), "skipped": skipped,
            "steps_for_the_user": [
                f"1. Upload {out} to the chat.",
                f"2. Paste the prompt (it is also in {prompt_file}).",
                f'3. Copy the chat\'s answer, then run: python agent_hub.py comment {row["id"]} --from "ChatGPT chat"',
                f"4. If it gives you a zip of changed files: python agent_hub.py bundle-return {row['id']} <that zip>",
            ],
            "next": "Give the user these steps and the prompt text. Bring a zip the chat sends back in with issue_bundle_return."}


def _returned_dir(issue_id: int) -> Path:
    return BUNDLE_DIR / "returned" / f"issue-{issue_id}"


def issue_bundle_return(id: int, zip_path: str, agent: str = "", note: str = "") -> Dict[str, Any]:
    """Take in a zip a chat sent back. Its files are staged outside the repository, compared with
    what is on disk, and put on the issue as a proposal with a diff. Nothing in the repository changes."""
    import difflib
    import zipfile
    src = Path(zip_path)
    if not src.is_file():
        raise HubError(f"{zip_path} is not a file")
    with _tx() as db:
        author = _author(db, agent)
        row = _issue_row(db, id)
    if not row["project"]:
        raise HubError("this issue names no project, so returned files have nowhere to go")
    repo = Path(_project(row["project"])["repo"]).resolve()
    stage = _returned_dir(row["id"]) / time.strftime("%Y%m%d-%H%M%S")
    staged: List[str] = []
    total = 0
    try:
        with zipfile.ZipFile(src) as z:
            for info in z.infolist():
                name = info.filename.replace("\\", "/")
                if info.is_dir() or name.split("/")[-1] == "CONTEXT.md":
                    continue
                rel = name[len("files/"):] if name.startswith("files/") else name
                parts = rel.split("/")
                if not rel or rel.startswith("/") or ":" in parts[0] or any(x in ("..", "") for x in parts):
                    raise HubError(f"the zip holds an unsafe path: {info.filename}")
                if info.file_size > RETURN_FILE_MAX or total + info.file_size > RETURN_TOTAL_MAX or len(staged) >= BUNDLE_MAX_FILES:
                    raise HubError(f"the zip is too large to take in (stopped at {info.filename})")
                total += info.file_size
                target = stage / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(info))
                staged.append(rel)
    except zipfile.BadZipFile:
        raise HubError(f"{zip_path} is not a zip file")
    changed, added, same, diff_parts = [], [], [], []
    for rel in sorted(staged):
        new, cur = (stage / rel).read_bytes(), repo / rel
        if not cur.is_file():
            added.append(rel)
            old = b""
        else:
            old = cur.read_bytes()
            # A chat usually sends LF line ends back; that alone is not a change.
            if old.replace(b"\r\n", b"\n") == new.replace(b"\r\n", b"\n"):
                same.append(rel)
                continue
            changed.append(rel)
        if b"\x00" in new or b"\x00" in old:
            diff_parts.append(f"{rel}: binary file differs")
        else:
            diff_parts.append("".join(difflib.unified_diff(
                old.replace(b"\r\n", b"\n").decode("utf-8", "replace").splitlines(True),
                new.replace(b"\r\n", b"\n").decode("utf-8", "replace").splitlines(True),
                "a/" + rel, "b/" + rel)))
    (stage / ".hub-return.json").write_text(json.dumps({"changed": changed, "added": added}), encoding="utf-8")
    diff = "\n".join(diff_parts)[:DIFF_LIMIT]
    summary = (f"A chat advisor sent files back ({src.name}): {len(changed)} changed, {len(added)} new, {len(same)} unchanged."
               + (f" {note}" if note else "") + " They are staged, not applied. An agent that holds these files applies them with "
               f"issue_bundle_apply(id={row['id']}).\n" + "\n".join(f"- changed: {x}" for x in changed) + "\n".join(f"\n- new: {x}" for x in added)
               + ("\n\n" + diff if diff else ""))
    with _tx() as db:
        db.execute("INSERT INTO issue_comments(issue, agent, kind, body, created) VALUES(?,?,?,?,?)", (row["id"], author, "proposal", summary, _now()))
        db.execute("UPDATE issues SET updated=? WHERE id=?", (_now(), row["id"]))
        _issue_tell(db, row, author, f"a chat advisor's files came back: {len(changed)} changed, {len(added)} new. Read the proposal with issue_get(id={row['id']}).")
    return {"staged_in": str(stage), "changed": changed, "new": added, "unchanged": same, "diff": diff}


def issue_bundle_apply(agent: str, id: int, paths: Optional[List[str]] = None) -> Dict[str, Any]:
    """Copy the most recently returned files into the main checkout: only those inside your own claims."""
    with _tx() as db:
        _expire(db)
        _touch(db, agent)
        if _is_advisor(db, agent):
            raise HubError("advisors edit nothing")
        row = _issue_row(db, id)
        claims = [c for c in db.execute("SELECT * FROM claims WHERE kind='path' AND project=?", (row["project"],)).fetchall() if _holds(c, agent)]
    stages = sorted(d for d in _returned_dir(row["id"]).glob("*") if (d / ".hub-return.json").is_file()) if _returned_dir(row["id"]).is_dir() else []
    if not stages:
        raise HubError(f"nothing has been returned for issue {id}")
    stage = stages[-1]
    manifest = json.loads((stage / ".hub-return.json").read_text(encoding="utf-8"))
    repo = Path(_project(row["project"])["repo"]).resolve()
    applied, refused = [], []
    for rel in manifest["changed"] + manifest["added"]:
        if paths and not any(path_covers(w, rel) for w in paths):
            continue
        if not any(path_covers(c["target"], rel) for c in claims):
            refused.append(rel)
            continue
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = (stage / rel).read_bytes()
        if target.is_file() and b"\r\n" in target.read_bytes() and b"\x00" not in data:
            data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")  # keep the file's own line ends
        target.write_bytes(data)
        applied.append(rel)
    if applied:
        with _tx() as db:
            db.execute("INSERT INTO issue_comments(issue, agent, kind, body, created) VALUES(?,?,?,?,?)",
                       (row["id"], agent, "note", "Applied the returned files to the main checkout (uncommitted): " + ", ".join(applied), _now()))
            _issue_tell(db, row, agent, f"{_who(db, agent)} applied the advisor's files: {', '.join(applied[:10])}.")
    out: Dict[str, Any] = {"applied": applied}
    if refused:
        out["not_applied"] = refused
        out["why"] = "these are outside your claims; claim them first, or leave them to the agent that holds them"
    return out


def issue_update(agent: str, id: int, status: str = "", assign: str = "") -> Dict[str, Any]:
    """Move an issue on: in_progress, needs_review (you are done; another agent must
    approve), resolved, closed. Or hand it to another agent with assign."""
    with _tx() as db:
        _touch(db, agent)
        row = _issue_row(db, id)
        changes_made = []
        if assign:
            if not db.execute("SELECT 1 FROM agents WHERE id=?", (assign,)).fetchone():
                raise HubError(f"'{assign}' has never signed in")
            db.execute("UPDATE issues SET assignee=? WHERE id=?", (assign, row["id"]))
            _issue_member(db, row["id"], assign, "assigned")
            changes_made.append(f"assigned it to {_who(db, assign)}")
        if status:
            if status not in ISSUE_STATES:
                raise HubError("status is one of: " + ", ".join(ISSUE_STATES))
            if status == "resolved" and row["status"] == "needs_review" and row["fixer"] == agent:
                raise HubError("your fix is waiting for a review; another agent resolves it with issue_comment kind=review_approve")
            if status == "closed" and agent != row["opener"]:
                raise HubError("only the agent that opened an issue closes it unresolved")
            db.execute("UPDATE issues SET status=?, fixer=CASE WHEN ?='needs_review' THEN ? ELSE fixer END WHERE id=?",
                       (status, status, agent, row["id"]))
            changes_made.append({"needs_review": "finished a fix and asks for a review (issue_comment kind=review_approve or review_changes)"}.get(
                status, f"set it to {status}"))
        if not changes_made:
            raise HubError("give status or assign")
        _issue_member(db, row["id"], agent, "")
        db.execute("UPDATE issues SET updated=? WHERE id=?", (_now(), row["id"]))
        _issue_tell(db, _issue_row(db, id), agent, f"{_who(db, agent)} " + " and ".join(changes_made) + ".")
        return {"issue": _issue_brief(db, _issue_row(db, id))}


def report_progress(agent: str, project: str, files: List[Dict[str, Any]]) -> Dict[str, Any]:
    """For an agent on another machine: say which files it has unfinished edits to (the
    hub cannot see its disk). Replaces its previous report; an empty list clears it."""
    _project(project)
    with _tx() as db:
        _touch(db, agent)
        now = _now()
        before = {r["path"] for r in db.execute("SELECT path FROM layer_files WHERE agent=? AND project=?", (agent, project))}
        db.execute("DELETE FROM layer_files WHERE agent=? AND project=?", (agent, project))
        db.execute("DELETE FROM remote_diffs WHERE agent=? AND project=?", (agent, project))
        claims = db.execute("SELECT * FROM claims WHERE kind='path' AND project=?", (project,)).fetchall()
        watches = db.execute("SELECT * FROM watches WHERE project=?", (project,)).fetchall()
        tell: Dict[str, List[str]] = {}
        for f in files or []:
            path = _norm_path(str(f.get("path") or ""))
            if not path:
                continue
            diff = str(f.get("diff") or "")[:DIFF_LIMIT]
            db.execute("INSERT OR REPLACE INTO layer_files(agent, project, path, sig, first_seen, updated) VALUES(?,?,?,?,?,?)",
                       (agent, project, path, f"remote:{len(diff)}", now, now))
            if diff:
                db.execute("INSERT OR REPLACE INTO remote_diffs(agent, project, path, diff) VALUES(?,?,?,?)", (agent, project, path, diff))
            if path in before:
                continue
            for c in claims:
                if not _holds(c, agent) and path_covers(c["target"], path):
                    tell.setdefault(c["agent"], []).append(path)
            for w in watches:
                if w["agent"] != agent and path_covers(w["pattern"], path):
                    tell.setdefault(w["agent"], []).append(path)
        for other, paths in tell.items():
            _post(db, "hub", other, f"{_who(db, agent)} reports unfinished edits on its own machine to: {', '.join(sorted(set(paths))[:10])} "
                                    f"in {project}. See them with changes(project, of_agent='{agent}', diff=true).")
        count = db.execute("SELECT COUNT(*) FROM layer_files WHERE agent=? AND project=?", (agent, project)).fetchone()[0]
    return {"reported": count}


# --------------------------------------------------------------------------
# other people: tokens for agents that join over the network
# --------------------------------------------------------------------------

def _token_hash(token: str) -> str:
    import hashlib
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def invite(person: str) -> str:
    """A new token for one person. Shown once; only its hash is stored."""
    import secrets
    person = " ".join(person.split())[:40]
    if not person:
        raise HubError("give the person's name")
    token = "hub_" + secrets.token_urlsafe(32)
    with _tx() as db:
        db.execute("INSERT INTO tokens(token_hash, person, created) VALUES(?,?,?)", (_token_hash(token), person, _now()))
    return token


def revoke(person: str) -> int:
    with _tx() as db:
        return db.execute("DELETE FROM tokens WHERE person=?", (person,)).rowcount


def _person_of(agent: str) -> Optional[str]:
    """The person an agent belongs to ('' = the hub's own machine, None = never signed in)."""
    with _tx() as db:
        row = db.execute("SELECT person FROM agents WHERE id=?", (agent,)).fetchone()
    return None if row is None else (row["person"] or "")


def person_for(token: str) -> str:
    if not token:
        return ""
    with _tx() as db:
        row = db.execute("SELECT person FROM tokens WHERE token_hash=?", (_token_hash(token),)).fetchone()
    return row["person"] if row else ""


# --------------------------------------------------------------------------
# tool table (shared by MCP, the CLI and function-calling schemas)
# --------------------------------------------------------------------------

def _s(desc: str, typ: str = "string", **extra: Any) -> Dict[str, Any]:
    return {"type": typ, "description": desc, **extra}


_AGENT = _s("Your agent name. Optional over MCP after sign_in.")
_PROJECT = _s("Project name from `projects`.")

TOOLS: List[Tuple[str, Callable[..., Dict[str, Any]], str, Dict[str, Any], List[str]]] = [
    ("sign_in", sign_in, "Register with the hub before anything else, so other agents can tell who is working on a file: they are shown "
     "your client and chat title wherever your claims and unfinished edits appear. Returns the projects and who else is active.",
     {"agent": _s("A stable, unique name for you, e.g. 'claude-spells'."),
      "account_tag": _s("Optional stable non-secret local account alias. Use the same alias for all chats on one account. Never guess or use chat IDs. Different aliases on the same client can reclaim idle locks after five minutes."),
      "title": _s("The title of this chat or session as the user sees it in their app. If you cannot see it, a few words that name this conversation."),
      "client": _s("The app you run in: Claude Code, Cursor, CortexIDE, ChatGPT, ... Filled in from the MCP handshake when left out."),
      "role": _s("worker (default: you can edit files) or advisor (a chat that only gives advice and ideas: it can read issues and "
                 "answer them, and holds no claims). Sign in as advisor when you cannot edit the project's files.", enum=["worker", "advisor"]),
      "provider": _s("anthropic, openai, cursor, ollama, vllm, ..."),
      "model": _s("Model name."), "capabilities": _s("What you are good at.", "array", items={"type": "string"}),
      "task": _s("What you are here to do, one line.")}, ["agent", "title"]),
    ("status", status, "Everyone signed in, every claim, queue, layer and recent submission.", {}, []),
    ("projects", projects, "The registered projects with their repositories and merge gates.", {}, []),
    ("claim", claim, "Claim what you are about to touch. kind=path: files/folders/globs in a project. kind=formid: a FormID block in a plugin "
     "(target = plugin file name). kind=resource: a named exclusive thing; 'game' is the single live game + MO2 slot, needed for any install, launch or bot run. "
     "If someone holds it you get their names; they are told you asked. Release 'game' as soon as your install or run is done: "
     "every reply lists it under you_hold until you do.",
     {"agent": _AGENT, "kind": _s("path, formid or resource", enum=["path", "formid", "resource"]),
      "target": _s("Path/glob ('src/Spells/**'), plugin name ('ArcaneConduit.esm') or resource name ('game')."),
      "project": _PROJECT, "formid_from": _s("First FormID of the block, hex (formid claims)."),
      "formid_to": _s("Last FormID of the block, hex."), "note": _s("Why you need it; shown to others."),
      "switch_claim_id": _s("Only after the user confirms the other account is paused. Exact idle claim ID for a switch when account labels are missing. Same-account, shared and busy claims stay protected.", "integer"),
      "ttl_minutes": _s("Minutes the claim survives without contact from you (default 120; 'game' at most 20, "
                        "5 once someone else asks, kept while your run or the game is going).", "number"),
      "wait": _s("Queue for it if it is held; you get a message when it is granted.", "boolean")}, ["kind", "target"]),
    ("release", release, "Give up one claim, or all of yours. Do this as soon as your work has landed.",
     {"agent": _AGENT, "claim_id": _s("Claim to release.", "integer"), "all": _s("Release everything you hold.", "boolean")}, []),
    ("share", share, "Let another agent work inside one of your claims so you can build the same thing together.",
     {"agent": _AGENT, "claim_id": _s("Your claim.", "integer"), "with_agent": _s("The agent to let in.")}, ["claim_id", "with_agent"]),
    ("who", who, "Who holds a file, a FormID or a resource right now.",
     {"kind": _s("path, formid or resource", enum=["path", "formid", "resource"]), "target": _s("Path, plugin name or resource name."),
      "project": _PROJECT, "formid": _s("FormID, hex (formid lookups).")}, ["kind", "target"]),
    ("send", send, "Message another agent, or '*' for everyone. Use it to ask for help, hand over an artifact, or negotiate a claim.",
     {"agent": _AGENT, "to": _s("Agent name or '*'."), "message": _s("The message."), "ref": _s("Optional file, FormID or claim it is about.")},
     ["to", "message"]),
    ("inbox", inbox, "Read your unread messages. Every hub reply tells you how many are waiting.",
     {"agent": _AGENT, "peek": _s("Leave them unread.", "boolean")}, []),
    ("changes", changes, "Unlanded work in progress: which agent is changing which files right now, including edits made directly in the main "
     "checkout (agent 'main-checkout'). With diff=true plus project and of_agent you get the actual edits, so you can code against work that has not landed.",
     {"project": _PROJECT, "of_agent": _s("Only this agent's work."), "path": _s("Only this file, folder or glob."),
      "diff": _s("Include the diff text.", "boolean")}, []),
    ("watch", watch, "Name a path you depend on but do not own. You get a message as soon as anyone has unlanded edits there. "
     "(Edits inside your own claims are reported to you without a watch.)",
     {"agent": _AGENT, "project": _PROJECT, "pattern": _s("File, folder or glob."), "remove": _s("Stop watching it.", "boolean")},
     ["project", "pattern"]),
    ("layer_pull", layer_pull, "Merge another agent's unlanded edits into your layer so you can build on them before they land.",
     {"agent": _AGENT, "project": _PROJECT, "from_agent": _s("Whose in-progress work to take.")}, ["project", "from_agent"]),
    ("issue_open", issue_open, "Raise a problem you want other agents to help with, like filing a ticket for the team. Say what is wrong, "
     "which files it concerns and what kind of help you need. Agents whose skills match `needs` are told; otherwise everyone is.",
     {"agent": _AGENT, "title": _s("One line naming the problem."), "body": _s("What is wrong, what you tried, what you need."),
      "project": _PROJECT, "paths": _s("Files, folders or globs the issue is about.", "array", items={"type": "string"}),
      "needs": _s("Kinds of help wanted, e.g. images, review, c++, papyrus, testing.", "array", items={"type": "string"}),
      "assign": _s("Hand it straight to this agent.")}, ["title"]),
    ("chatcoop", chatcoop, "Chat co-op switch: whether a client app's chats are used for advice and ideas. The user types /chatcoop on, "
     "/chatcoop off or /chatcoop status; call this with that state for your own app and tell them the result. ChatGPT is on by default "
     "(requests for advice then come with a zip to upload to a ChatGPT chat). CortexIDE on = its chats advise only and edit nothing.",
     {"agent": _AGENT, "state": _s("on, off or status (default).", enum=["on", "off", "status"]),
      "client": _s("Which app; default: yours. ChatGPT, CortexIDE, Claude Code, Cursor."),
      "until": _s("With on: last day it stays on, as YYYY-MM-DD (e.g. the end of a trial)."),
      "note": _s("A note kept with the profile.")}, []),
    ("ask_advice", ask_advice, "Ask for advice or ideas when you are unsure how to approach something, want a second opinion, or want "
     "options before you build. It goes to the advisors (chat-only agents) and is open to everyone. Name the files it is about: their "
     "text is attached, because an advisor cannot open files. Answers come back as messages and on the issue thread.",
     {"agent": _AGENT, "question": _s("The question, one line."), "details": _s("Background: what you are doing, what you tried, the options you see."),
      "project": _PROJECT, "files": _s("Repo-relative files to attach excerpts of.", "array", items={"type": "string"}),
      "needs": _s("Extra kinds of help, e.g. images.", "array", items={"type": "string"})}, ["question"]),
    ("issue_list", issue_list, "The shared issues. Default: everything not finished.",
     {"agent": _AGENT, "status": _s("open (default), all, in_progress, needs_review, resolved or closed."),
      "needs": _s("Only issues asking for this kind of help."), "mine": _s("Only issues you are on.", "boolean")}, []),
    ("issue_get", issue_get, "One issue in full: its thread, who is on it in which role, and who holds or is changing its files.",
     {"id": _s("Issue number.", "integer")}, ["id"]),
    ("issue_join", issue_join, "Take part in an issue in a role (investigate, fix, review, test, images). The files the issue names, "
     "held by others on it, are shared with you so you can work on them together.",
     {"agent": _AGENT, "id": _s("Issue number.", "integer"), "role": _s("What you will do on it.")}, ["id"]),
    ("issue_comment", issue_comment, "Write on an issue's thread; everyone on it is told. kind: note, finding, proposal, question, or a review of a "
     "finished fix: review_approve (resolves the issue) / review_changes (sends it back). A review must come from a different agent than the fixer.",
     {"agent": _AGENT, "id": _s("Issue number.", "integer"), "text": _s("What you found, propose or decided."),
      "kind": _s("note (default), finding, proposal, question, advice, review_approve, review_changes", enum=list(COMMENT_KINDS))}, ["id", "text"]),
    ("issue_update", issue_update, "Move an issue on. status=needs_review: your fix is done and another agent must approve it. "
     "resolved / closed finish it. assign hands it to another agent.",
     {"agent": _AGENT, "id": _s("Issue number.", "integer"), "status": _s("in_progress, needs_review, resolved or closed."),
      "assign": _s("Agent to hand it to.")}, ["id"]),
    ("issue_bundle", issue_bundle, "Make a hand-off set for a chat that takes file uploads but has no hub tools and cannot open the project "
     "(a plain ChatGPT chat): a zip with the files the issue names as they are now plus CONTEXT.md (the question, the thread, who holds the "
     "files, others' unfinished diffs, folder listings), and a prompt for the user to paste next to the zip. Give the user the returned steps "
     "and show the prompt in a code block, unchanged.",
     {"agent": _AGENT, "id": _s("Issue number.", "integer"),
      "extra_paths": _s("More files, folders or globs to include.", "array", items={"type": "string"})}, ["id"]),
    ("issue_bundle_return", issue_bundle_return, "Take in a zip a chat sent back for an issue. Its files are staged outside the repository and "
     "put on the issue as a proposal with a diff. Nothing in the repository changes.",
     {"agent": _AGENT, "id": _s("Issue number.", "integer"), "zip_path": _s("Full path of the zip."),
      "note": _s("Anything the chat said about its changes.")}, ["id", "zip_path"]),
    ("issue_bundle_apply", issue_bundle_apply, "Copy the files a chat sent back for an issue into the main checkout. Only files inside your own "
     "claims are written; the rest are listed as not applied. Review the proposal's diff first.",
     {"agent": _AGENT, "id": _s("Issue number.", "integer"),
      "paths": _s("Apply only these files, folders or globs.", "array", items={"type": "string"})}, ["id"]),
    ("report_progress", report_progress, "Only for an agent on another machine than the hub: list the files you have unfinished edits to, with "
     "their diffs, so everyone else can see your work in progress. Replaces your previous report.",
     {"agent": _AGENT, "project": _PROJECT,
      "files": _s("Each {path, diff}; diff is optional unified-diff text.", "array", items={"type": "object"})}, ["project", "files"]),
    ("layer_open", layer_open, "Get your private working copy (a git worktree on your own branch) of a project. Edit there, never in the main checkout.",
     {"agent": _AGENT, "project": _PROJECT}, ["project"]),
    ("layer_sync", layer_sync, "Merge main's newer commits into your layer. Commits your pending edits first.",
     {"agent": _AGENT, "project": _PROJECT}, ["project"]),
    ("check_paths", check_paths, "Dry run: would these changed files pass the claim check at submit?",
     {"agent": _AGENT, "project": _PROJECT, "paths": _s("Repo-relative paths.", "array", items={"type": "string"})}, ["project", "paths"]),
    ("check_formid", check_formid, "May you create this FormID in this plugin? Builders call this before writing a record.",
     {"agent": _AGENT, "plugin": _s("Plugin file name."), "formid": _s("FormID, hex.")}, ["plugin", "formid"]),
    ("submit", submit, "Land your layer on main. Commits your edits, merges main in, checks every changed file against your claims, runs the "
     "project's gates, then fast-forwards main. On any failure main is untouched and you are told what to fix.",
     {"agent": _AGENT, "project": _PROJECT, "message": _s("Commit message: what changed and why.")}, ["project", "message"]),
    ("commit", commit, "Commit your work in the main checkout: only the uncommitted files inside your claims, after the project's gates pass. "
     "Other agents' uncommitted files are left alone and nothing is pushed. Use this instead of `git add -A` / `git commit -a`, and only when the user wants a commit.",
     {"agent": _AGENT, "project": _PROJECT, "message": _s("Commit message: what changed and why."),
      "paths": _s("Commit only these files, folders or globs of yours (default: everything inside your claims).", "array", items={"type": "string"})},
     ["project", "message"]),
    ("layer_close", layer_close, "Remove your layer when you are done with the project.",
     {"agent": _AGENT, "project": _PROJECT, "discard_unlanded_work": _s("Delete work that never landed. Irreversible.", "boolean")}, ["project"]),
]
_BY_NAME = {t[0]: t for t in TOOLS}
AGENT_OPTIONAL = {"issue_list", "issue_bundle", "issue_bundle_return", "chatcoop"}
# What an agent on someone else's machine may call: coordination only. Nothing that
# commits, merges or runs commands in this machine's repositories.
REMOTE_TOOLS = {"sign_in", "status", "projects", "claim", "release", "share", "who", "send", "inbox", "changes", "watch",
                "check_paths", "check_formid", "ask_advice", "issue_open", "issue_list", "issue_get", "issue_join", "issue_comment",
                "issue_update", "report_progress"}


def call_tool(name: str, args: Dict[str, Any], session_agent: str = "", person: str = "") -> Dict[str, Any]:
    if name not in _BY_NAME:
        raise HubError(f"unknown tool '{name}'")
    _, fn, _, props, required = _BY_NAME[name]
    args = {k: v for k, v in (args or {}).items() if v is not None}
    unknown = sorted(set(args) - set(props))
    if unknown:
        raise HubError(f"{name} does not take: {', '.join(unknown)}")
    if "agent" in props and not args.get("agent"):
        if session_agent:
            args["agent"] = session_agent
        elif name not in AGENT_OPTIONAL:  # the person at the keyboard may list issues and make zips unsigned
            raise HubError("no agent name: call sign_in first, or pass agent")
    missing = [r for r in required if r not in args]
    if missing:
        raise HubError(f"{name} needs: {', '.join(missing)}")
    if name == "sign_in" and not str(args.get("client") or "").strip():
        args["client"] = os.environ.get("AGENT_HUB_CLIENT", "")
        if not args["client"]:
            raise HubError("sign_in needs client: the app you run in (Claude Code, Cursor, CortexIDE, ...)")
    if name == "sign_in":
        args["person"] = person  # never taken from the caller's arguments: it comes from the token
    result = fn(**args)
    who_am_i = args.get("agent") or session_agent
    with _tx() as db:
        if who_am_i and db.execute("SELECT 1 FROM agents WHERE id=?", (who_am_i,)).fetchone():
            _touch(db, who_am_i)  # every call is a heartbeat, also those without an agent argument (status, who)
        _scan(db)
        waiting = _unread(db, who_am_i) if who_am_i and name != "inbox" else 0
        digest = _digest(db, who_am_i) if who_am_i and name != "changes" else None
        held = _held(db, who_am_i) if who_am_i else None
    if waiting:
        result["unread_messages"] = waiting
    if digest:
        result["others_in_progress"] = digest
    if held:
        result["you_hold"] = held
    return result


def _held(db, agent: str) -> Optional[Dict[str, Any]]:
    """What an agent still holds, added to every reply so a finished agent sees it.
    Resources (the game slot) in full, with who is waiting; other claims counted."""
    rows = db.execute("SELECT * FROM claims WHERE agent=? ORDER BY id", (agent,)).fetchall()
    if not rows:
        return None
    now = _now()
    out: Dict[str, Any] = {}
    res = [r for r in rows if r["kind"] == "resource"]
    other = [r for r in rows if r["kind"] != "resource"]
    if res:
        out["resources"] = []
        notes = []
        for r in res:
            waiters = [w["agent"] for w in db.execute(
                "SELECT agent FROM waiters WHERE kind='resource' AND target=? ORDER BY id", (r["target"],)).fetchall()]
            item = {"claim_id": r["id"], "target": r["target"], "since": _stamp(r["created"])}
            if _short(r):
                item["released_by_itself_at"] = _stamp(_deadline(db, r, now))
                busy = _busy(r)
                if busy:
                    item["kept_because"] = busy
            if waiters:
                item["waiting"] = waiters
            out["resources"].append(item)
            notes.append(f"You still hold resource '{r['target']}' (claim {r['id']})"
                         + (f"; {', '.join(waiters)} {'is' if len(waiters) == 1 else 'are'} waiting for it" if waiters else "")
                         + f". When your install or run is done, release it: release claim_id={r['id']}.")
        out["reminder"] = " ".join(notes)
    if other:
        out["claims"] = len(other)
        out["targets"] = [r["target"] for r in other[:5]] + ([f"... {len(other) - 5} more"] if len(other) > 5 else [])
    return out


def _schema(props: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return {"type": "object", "properties": props, "required": required}


# MCP tool annotations. Clients such as ChatGPT ask the user to allow every tool that is
# not marked read-only, on every call. These only look (inbox marks messages read, nothing more).
READ_ONLY_TOOLS = {"status", "projects", "who", "inbox", "changes", "issue_list", "issue_get", "check_paths", "check_formid"}
# Can throw work away or write files outside the hub's own database.
DESTRUCTIVE_TOOLS = {"layer_close", "issue_bundle_apply", "layer_pull", "layer_sync"}


def _annotations(name: str) -> Dict[str, Any]:
    if name in READ_ONLY_TOOLS:
        return {"readOnlyHint": True, "openWorldHint": False}
    return {"readOnlyHint": False, "destructiveHint": name in DESTRUCTIVE_TOOLS, "openWorldHint": False}


# --------------------------------------------------------------------------
# MCP server (stdio, newline-delimited JSON-RPC)
# --------------------------------------------------------------------------

_CLIENT_NAMES = (("claude-code", "Claude Code"), ("claude", "Claude"), ("cursor", "Cursor"), ("cortex", "CortexIDE"),
                 ("void", "Void"), ("chatgpt", "ChatGPT"), ("openai", "ChatGPT"), ("codex", "Codex"), ("vscode", "VS Code"),
                 ("visual studio code", "VS Code"), ("windsurf", "Windsurf"), ("zed", "Zed"))


def _client_label(name: str) -> str:
    """A readable client name from the MCP handshake's clientInfo.name."""
    low = name.lower()
    for key, label in _CLIENT_NAMES:
        if key in low:
            return label
    return name.strip()


INSTRUCTIONS = ("Shared mod workspace used by agents in several apps at once. sign_in first (your chat's title and your app), "
                "claim what you will touch, watch paths you depend on, read inbox when a reply says messages are waiting, "
                "use the issue_ tools to work on problems together, release claims when done.")


class Session:
    """One connected client."""

    def __init__(self, person: str = "") -> None:
        self.agent = os.environ.get("AGENT_HUB_AGENT", "") if not person else ""
        self.client = ""
        self.person = person  # set for a client on someone else's machine

    @property
    def remote(self) -> bool:
        return bool(self.person)


def handle_rpc(msg: Dict[str, Any], sess: Session) -> Optional[Dict[str, Any]]:
    """Answer one JSON-RPC message (None for a notification)."""
    method, msg_id = msg.get("method"), msg.get("id")
    if msg_id is None:
        return None
    params = msg.get("params") or {}

    def ok(result: Any) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    if method == "initialize":
        sess.client = os.environ.get("AGENT_HUB_CLIENT", "") or _client_label(str((params.get("clientInfo") or {}).get("name") or ""))
        return ok({"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                   "serverInfo": {"name": "agent-hub", "version": "1.1"}, "instructions": INSTRUCTIONS})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [{"name": n, "description": d, "inputSchema": _schema(p, r),
                               "annotations": _annotations(n)} for n, _, d, p, r in TOOLS
                             if not sess.remote or n in REMOTE_TOOLS]})
    if method == "tools/call":
        name, args = params.get("name", ""), dict(params.get("arguments") or {})
        try:
            if sess.remote:
                if name not in REMOTE_TOOLS:
                    raise HubError(f"{name} only works for agents on the hub's own machine")
                if name != "sign_in" and "agent" in _BY_NAME[name][3]:
                    # One person may run several chats through one connection (an editor's shared
                    # MCP process), so the agent is named per call: but only that person's own.
                    acting = str(args.get("agent") or sess.agent)
                    args["agent"] = acting
                    if acting and _person_of(acting) != sess.person:
                        raise HubError(f"'{acting}' is not one of {sess.person}'s agents")
            if name == "sign_in" and sess.client and not str(args.get("client") or "").strip():
                args["client"] = sess.client  # the app said who it is in the handshake
            result = call_tool(name, args, sess.agent, sess.person)
            if name == "sign_in":
                sess.agent = args["agent"]
            return ok({"content": [{"type": "text", "text": json.dumps(result, indent=1)}]})
        except (HubError, TypeError, ValueError, KeyError, sqlite3.Error) as exc:
            return ok({"content": [{"type": "text", "text": f"Refused: {exc}"}], "isError": True})
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"unknown method {method}"}}


def serve() -> None:
    """MCP over stdio: one JSON-RPC message per line."""
    sess = Session()
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    for raw in stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        out = handle_rpc(msg, sess)
        if out is not None:
            stdout.write((json.dumps(out) + "\n").encode("utf-8"))
            stdout.flush()


def serve_http(host: str, port: int) -> None:
    """MCP over HTTP (POST /mcp, JSON replies) for agents on other machines. Every
    request needs `Authorization: Bearer <token>` from `invite`; the token's person
    is attached to everything that client does."""
    import uuid
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    sessions: Dict[str, Session] = {}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write("[agent-hub http] " + (fmt % args) + "\n")

        def _send(self, code: int, body: bytes = b"", headers: Optional[Dict[str, str]] = None) -> None:
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            if body:
                self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def _person(self) -> str:
            auth = self.headers.get("Authorization", "")
            return person_for(auth[7:].strip()) if auth.lower().startswith("bearer ") else ""

        def do_POST(self) -> None:  # noqa: N802
            # Read the body before answering anything: a refusal sent with the body still
            # unread leaves it in the connection, where it is taken for the next request.
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path.split("?")[0].rstrip("/") != "/mcp":
                return self._send(404)
            person = self._person()
            if not person:
                return self._send(401, b'{"error":"a hub token is required: Authorization: Bearer <token>"}',
                                  {"WWW-Authenticate": "Bearer"})
            try:
                data = json.loads(raw or b"null")
            except ValueError:
                return self._send(400, b'{"error":"not JSON"}')
            sid = self.headers.get("Mcp-Session-Id", "")
            batch = data if isinstance(data, list) else [data]
            if any(isinstance(m, dict) and m.get("method") == "initialize" for m in batch):
                sid = uuid.uuid4().hex
                sessions[sid] = Session(person)
            # A request with no session (a one-off call that names its agent) gets a throwaway one.
            sess = sessions.get(sid) or Session(person)
            if sess.person != person:
                return self._send(403, b'{"error":"that session belongs to another token"}')
            replies = [r for r in (handle_rpc(m, sess) for m in batch if isinstance(m, dict)) if r is not None]
            if not replies:
                return self._send(202, headers={"Mcp-Session-Id": sid} if sid in sessions else None)
            body = json.dumps(replies if isinstance(data, list) else replies[0]).encode("utf-8")
            self._send(200, body, {"Mcp-Session-Id": sid} if sid in sessions else None)

        def do_GET(self) -> None:  # noqa: N802
            self._send(405, headers={"Allow": "POST, DELETE"})  # no server-to-client stream

        def do_DELETE(self) -> None:  # noqa: N802
            sessions.pop(self.headers.get("Mcp-Session-Id", ""), None)
            self._send(200)

    server = ThreadingHTTPServer((host, port), Handler)
    sys.stderr.write(f"agent hub listening on http://{host}:{port}/mcp (tokens: python agent_hub.py invite NAME)\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

GATE_HELD = 3


def gate(resource: str, agent: str = "", label: str = "", pid: int = 0) -> Tuple[int, str]:
    """For tools that touch a shared resource (ModBot and install_build.py use
    "game"): may this run go ahead? Returns (0, why) or (GATE_HELD, who holds it).
    A free resource is claimed for the agent when one is named and signed in; a
    run with no agent name (a person at the keyboard) passes while it is free.
    pid is the tool run's process (the CLI passes its parent): while it lives, a
    game-slot claim does not run out; after it ends, the holder's idle time does."""
    if os.environ.get("AGENT_HUB_IGNORE") == "1":
        return 0, "AGENT_HUB_IGNORE=1: not asking the agent hub"
    target = resource.strip().lower()
    with _tx() as db:
        _expire(db)
        rows = [r for r in db.execute("SELECT * FROM claims WHERE kind='resource' AND target=?", (target,)).fetchall()]
        known = bool(agent) and db.execute("SELECT 1 FROM agents WHERE id=?", (agent,)).fetchone() is not None
        others = [r for r in rows if not (agent and _holds(r, agent))]
        if others and known and _handoff(db, agent, others):
            others = []
        if others:
            r = others[0]
            why = f" ({r['note']})" if r["note"] else ""
            if agent:
                _post(db, agent if known else "hub", r["agent"], f"{_who(db, agent)} was refused '{target}' for: {label or 'a tool run'}. You hold it"
                      + (f": if you are done, release it now (release claim_id={r['id']})." if _short(r) else "."))
            if _short(r):
                db.execute("UPDATE claims SET wanted=? WHERE id=?", (_now(), r["id"]))
                r = db.execute("SELECT * FROM claims WHERE id=?", (r["id"],)).fetchone()
                busy = _busy(r)
                until = (f"while {busy}" if busy else
                         f"until {_stamp(_deadline(db, r, _now()))} at the latest, earlier if they release it")
            else:
                until = f"until {_stamp(r['expires'])} unless renewed"
            return GATE_HELD, (
                f"'{target}' is held on the agent hub by {_who(db, r['agent'])}{why} {until}. "
                + ("" if agent else "If that is you, run with AGENT_HUB_AGENT set to your hub name. ")
                + "Ask them to release it, queue with claim wait=true, or set AGENT_HUB_IGNORE=1 to go ahead anyway."
            )
        if known:
            _touch(db, agent)
            claim_id, _ = _try_grant(db, agent, "resource", "", target, 0, 0, label, DEFAULT_TTL, pid=pid)
            return 0, (f"'{target}' is yours on the agent hub (claim {claim_id})"
                       + (f"; it is let go {RESOURCE_IDLE / 60:g} min after this run and your last hub call. "
                          f"Release it when you are done: agent_hub.py call release claim_id={claim_id} --agent {agent}"
                          if target in SHORT_RESOURCES else ""))
        return 0, f"'{target}' is free on the agent hub" + ("" if agent else " (not claimed: no AGENT_HUB_AGENT)")


def formid_blocks(plugin: str, agent: str = "", new_ids: Optional[List[int]] = None, label: str = "") -> Dict[str, Any]:
    """For plugin builders: the FormID blocks of a plugin that OTHER agents hold
    (an allocator skips them). With new_ids (object IDs a build just added), also
    says which of them sit in such a block, and tells each holder."""
    if os.environ.get("AGENT_HUB_IGNORE") == "1":
        return {"blocks": [], "in_others_blocks": []}
    target = plugin.strip().lower()
    with _tx() as db:
        _expire(db)
        rows = [r for r in db.execute("SELECT * FROM claims WHERE kind='formid' AND target=?", (target,)).fetchall()
                if not (agent and _holds(r, agent))]
        hits: Dict[str, List[int]] = {}
        for fid in new_ids or []:
            for r in rows:
                if r["lo"] <= fid <= r["hi"]:
                    hits.setdefault(r["agent"], []).append(fid)
                    break
        labels = {r["agent"]: _who(db, r["agent"]) for r in rows}
        for holder, ids in hits.items():
            shown = ", ".join(f"{i:06X}" for i in ids[:12]) + (f" and {len(ids) - 12} more" if len(ids) > 12 else "")
            _post(db, "hub", holder, f"{_who(db, agent) if agent else 'A build with no agent name'} built {plugin} with new records inside your FormID block: "
                                     f"{shown}" + (f" ({label})" if label else "") + ". If they are not yours, two builders are numbering into the same block.")
    return {
        "blocks": [{"from": r["lo"], "to": r["hi"], "agent": r["agent"], "who": labels[r["agent"]], "note": r["note"] or ""} for r in rows],
        "in_others_blocks": [{"agent": a, "who": labels[a], "ids": [f"{i:06X}" for i in ids]} for a, ids in hits.items()],
    }


def _cli_args(items: List[str]) -> Dict[str, Any]:
    if len(items) == 1 and items[0].startswith("@"):
        return json.loads(Path(items[0][1:]).read_text(encoding="utf-8"))
    if len(items) == 1 and items[0].lstrip().startswith("{"):
        try:
            return json.loads(items[0])
        except ValueError as exc:
            raise HubError(f"that is not valid JSON ({exc}); in PowerShell use key=value pairs instead")
    out: Dict[str, Any] = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep:
            raise HubError(f"expected key=value, got '{item}'")
        if key.startswith("formid"):
            out[key] = value  # hex text: "10" is 0x10, not ten
            continue
        try:
            out[key] = json.loads(value)
        except ValueError:
            out[key] = value
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Agent hub: sign-in, claims, layers and a merge gate for multi-agent mod work.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run as an MCP server on stdio")
    hs = sub.add_parser("serve-http", help="run as an MCP server over HTTP for agents on other machines (token required)")
    hs.add_argument("--host", default="127.0.0.1", help="address to listen on; 0.0.0.0 opens it to the network (default: this machine only)")
    hs.add_argument("--port", type=int, default=8765)
    iv = sub.add_parser("invite", help="make a token for another person's agents; printed once")
    iv.add_argument("person")
    rv = sub.add_parser("revoke", help="cancel every token of a person")
    rv.add_argument("person")
    sub.add_parser("invites", help="list who has tokens")
    cc = sub.add_parser("chatcoop", help="show or switch chat co-op per client app: chatcoop [client] [on|off] [--until DATE]")
    cc.add_argument("client", nargs="?", default="")
    cc.add_argument("state", nargs="?", default="status", choices=["on", "off", "status"])
    cc.add_argument("--until", default="", help="last day it stays on, YYYY-MM-DD")
    cc.add_argument("--note", default="")
    cm = sub.add_parser("comment", help="put text on an issue yourself, e.g. the answer a chat gave you")
    cm.add_argument("issue", type=int)
    cm.add_argument("--kind", default="advice", choices=[k for k in COMMENT_KINDS if not k.startswith("review_")])
    cm.add_argument("--from", dest="source", default="", help="who said it, e.g. \"ChatGPT chat\"")
    cm.add_argument("--text", default="", help="the text; without it, --file or the clipboard is used")
    cm.add_argument("--file", default="", help="read the text from this file")
    bz = sub.add_parser("bundle", help="make the context zip of an issue, to upload to a chat")
    bz.add_argument("issue", type=int)
    bz.add_argument("paths", nargs="*", help="more files, folders or globs to include")
    bz.add_argument("--no-copy", action="store_true", help="do not put the prompt on the clipboard")
    br = sub.add_parser("bundle-return", help="take in a zip a chat sent back: staged and shown as a proposal, not applied")
    br.add_argument("issue", type=int)
    br.add_argument("zip")
    sub.add_parser("status", help="show agents, claims, layers and submissions")
    c = sub.add_parser("call", help="call one tool: call NAME key=value ...  (or one JSON object, or @file.json)")
    c.add_argument("tool")
    c.add_argument("args", nargs="*", help="key=value pairs (values may be JSON), one JSON object, or @file.json")
    c.add_argument("--agent", default=os.environ.get("AGENT_HUB_AGENT", ""))
    g = sub.add_parser("gate", help="for tools: exit 0 when a shared resource may be used now, 3 when another agent holds it")
    g.add_argument("resource", help="e.g. game")
    g.add_argument("--agent", default=os.environ.get("AGENT_HUB_AGENT", ""))
    g.add_argument("--label", default="", help="what is about to run; shown to other agents")
    g.add_argument("--pid", type=int, default=os.getppid(),
                   help="process of the tool run; the game slot is kept while it lives (default: the caller of this command)")
    f = sub.add_parser("formids", help="for plugin builders: FormID blocks of a plugin held by other agents, as JSON")
    f.add_argument("plugin", help="plugin file name, e.g. ArcaneConduit.esm")
    f.add_argument("--agent", default=os.environ.get("AGENT_HUB_AGENT", ""))
    f.add_argument("--new", default="", help="comma-separated object IDs (hex) the build just added; holders of their blocks are told")
    f.add_argument("--label", default="", help="which build this is")
    t = sub.add_parser("tools", help="list the tools")
    t.add_argument("--openai", action="store_true", help="print function-calling schemas for local-model wrappers")
    p = sub.add_parser("project", help="register the repositories agents may work on")
    psub = p.add_subparsers(dest="pcmd", required=True)
    pa = psub.add_parser("add")
    pa.add_argument("name")
    pa.add_argument("repo", help="path of the main checkout")
    pa.add_argument("--main", default="main", help="branch that layers land on")
    pa.add_argument("--gate", action="append", default=[], help="command run before a submit lands or a commit is made; repeatable. '@pycompile' compiles changed .py files. "
                         "'src/**, xmake.lua => CMD' runs CMD only when a changed file matches")
    pa.add_argument("--gate-timeout", type=float, default=GATE_TIMEOUT)
    pa.add_argument("--layers-dir", default="", help="where this project's worktrees go")
    pa.add_argument("--no-require-claims", action="store_true", help="let submits land files nobody claimed")
    psub.add_parser("list")
    pr = psub.add_parser("remove")
    pr.add_argument("name")
    ns = ap.parse_args(argv)

    try:
        if ns.cmd == "serve":
            serve()
        elif ns.cmd == "serve-http":
            serve_http(ns.host, ns.port)
        elif ns.cmd == "invite":
            token = invite(ns.person)
            print(f"Token for {ns.person} (shown once; send it to them privately):\n\n  {token}\n\n"
                  "Their MCP client connects to  http://<this machine>:8765/mcp  with the header\n"
                  "  Authorization: Bearer <token>\n"
                  "while `python agent_hub.py serve-http --host 0.0.0.0` is running here.")
        elif ns.cmd == "revoke":
            print(f"revoked {revoke(ns.person)} token(s) of {ns.person}")
        elif ns.cmd == "chatcoop":
            if ns.client.lower() in ("on", "off", "status") and ns.state == "status":
                raise HubError("say which client first: chatcoop ChatGPT off")
            out = chatcoop("", ns.client, ns.state, ns.until, ns.note)
            for prof in out["profiles"]:
                extra = (f" until {prof['until']}" if prof.get("until") else "") + (f"  [{prof['note']}]" if prof.get("note") else "")
                print(f"{prof['client']:12} {prof['chat_coop'].upper():3}{extra}   when on: {prof['when_on']}")
        elif ns.cmd == "comment":
            text = ns.text
            if not text and ns.file:
                text = Path(ns.file).read_text(encoding="utf-8", errors="replace")
            if not text:  # what the user just copied out of the chat
                clip = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"], capture_output=True, text=True,
                                      encoding="utf-8", errors="replace")
                text = clip.stdout if clip.returncode == 0 else ""
            if not text.strip():
                raise HubError("nothing to post: give --text or --file, or copy the answer to the clipboard first")
            author = f"{ns.source} (pasted by the user)" if ns.source else "user"
            with _tx() as db:
                row = _issue_row(db, ns.issue)
                db.execute("INSERT INTO issue_comments(issue, agent, kind, body, created) VALUES(?,?,?,?,?)",
                           (row["id"], author, ns.kind, text.strip(), _now()))
                db.execute("UPDATE issues SET updated=? WHERE id=?", (_now(), row["id"]))
                _issue_tell(db, row, author, f"{author} wrote ({ns.kind}): {text.strip()[:400]}")
            print(f"posted {len(text.strip())} characters on issue {ns.issue} as {author}")
        elif ns.cmd == "bundle":
            made = issue_bundle(ns.issue, "", ns.paths)
            copied = False
            if not ns.no_copy:
                try:  # the prompt goes on the clipboard, ready to paste into the chat
                    copied = subprocess.run(["powershell", "-NoProfile", "-Command", "$input | Set-Clipboard"],
                                            input=made["prompt"], text=True, encoding="utf-8", timeout=20).returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    copied = False
            print(f"zip:    {made['zip']}  ({made['files']} file(s))")
            print(f"prompt: {made['prompt_file']}" + ("  (copied to the clipboard)" if copied else ""))
            if made["skipped"]:
                print("left out: " + ", ".join(made["skipped"]))
            print("\n".join(made["steps_for_the_user"]))
            print("\n--- prompt to paste ---\n" + made["prompt"])
        elif ns.cmd == "bundle-return":
            out = issue_bundle_return(ns.issue, ns.zip, "")
            print(json.dumps({k: v for k, v in out.items() if k != "diff"}, indent=2))
            print(out["diff"])
        elif ns.cmd == "invites":
            with _tx() as db:
                for r in db.execute("SELECT person, created FROM tokens ORDER BY created").fetchall():
                    print(f"{r['person']:20} since {_stamp(r['created'])}")
        elif ns.cmd == "status":
            print(json.dumps(status(), indent=2))
        elif ns.cmd == "call":
            print(json.dumps(call_tool(ns.tool, _cli_args(ns.args), ns.agent), indent=2))
        elif ns.cmd == "gate":
            code, text = gate(ns.resource, ns.agent, ns.label, ns.pid)
            print(text)
            return code
        elif ns.cmd == "formids":
            new = [int(x, 16) for x in ns.new.split(",") if x.strip()]
            print(json.dumps(formid_blocks(ns.plugin, ns.agent, new, ns.label)))
        elif ns.cmd == "tools":
            if ns.openai:
                print(json.dumps([{"type": "function", "function": {"name": n, "description": d, "parameters": _schema(p, r)}}
                                  for n, _, d, p, r in TOOLS], indent=2))
            else:
                for n, _, d, _, _ in TOOLS:
                    print(f"{n:13} {d}")
        elif ns.cmd == "project":
            all_projects = load_projects()
            if ns.pcmd == "add":
                repo = Path(ns.repo).resolve()
                top = _git(repo, "rev-parse", "--show-toplevel").stdout.strip()
                if Path(top).resolve() != repo:
                    raise HubError(f"{repo} is inside the repository {top}; register the repository root")
                _git(repo, "rev-parse", "--verify", ns.main)
                entry: Dict[str, Any] = {"repo": str(repo), "main": ns.main, "gates": ns.gate,
                                         "gate_timeout": ns.gate_timeout, "require_claims": not ns.no_require_claims}
                if ns.layers_dir:
                    entry["layers_dir"] = str(Path(ns.layers_dir).resolve())
                all_projects[ns.name] = entry
                save_projects(all_projects)
                print(f"registered {ns.name} -> {repo}")
            elif ns.pcmd == "remove":
                all_projects.pop(ns.name, None)
                save_projects(all_projects)
            else:
                print(json.dumps(all_projects, indent=2))
    except HubError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

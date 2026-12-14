#!/usr/bin/env python3
"""End-to-end test of agent_hub.py against a throwaway git repository.

    python test_agent_hub.py

Uses a temp hub directory, so it never touches the real hub state.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TMP = Path(tempfile.mkdtemp(prefix="agent_hub_test_"))
os.environ["AAMT_AGENT_HUB_DIR"] = str(TMP / "hub")
os.environ["AAMT_AGENT_HUB_SCAN_SEC"] = "0"
sys.path.insert(0, str(HERE))
import agent_hub as hub  # noqa: E402

REPO = TMP / "repo"
checks = 0


def git(*args, cwd=REPO):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def ok(cond, what):
    global checks
    checks += 1
    if not cond:
        raise AssertionError(what)
    print(f"  ok  {what}")


def call(who, tool, **args):
    return hub.call_tool(tool, args, who)


def refused(who, tool, **args):
    try:
        call(who, tool, **args)
    except hub.HubError as exc:
        return str(exc)
    raise AssertionError(f"{tool} should have been refused")


def messages(agent):
    return [m["message"] for m in call(agent, "inbox")["messages"]]


# ---- a small repository ---------------------------------------------------
REPO.mkdir(parents=True)
git("init", "-b", "main")
git("config", "user.name", "tester")
git("config", "user.email", "tester@example.invalid")
(REPO / "src").mkdir()
(REPO / "src" / "damage.py").write_text("DAMAGE = 10\n")
(REPO / "src" / "dust.py").write_text("DUST = 'green'\n")
(REPO / "shared.py").write_text("A = 1\nB = 2\nC = 3\n")
git("add", "-A")
git("commit", "-m", "base")
ok(hub.main(["project", "add", "demo", str(REPO), "--gate", "@pycompile"]) == 0, "project registered")

print("claims")
hub.sign_in(agent="alice", provider="anthropic", task="damage")  # no client or title: named by id alone
hub.sign_in(agent="bob", provider="ollama", task="dust")
ok(messages("alice") == [] and "unread_messages" not in call("alice", "status"), "signing in sends nobody a message")
a1 = call("alice", "claim", kind="path", project="demo", target="src/damage.py")
ok(a1["granted"], "alice claims damage.py")
ok(call("alice", "claim", kind="path", project="demo", target="src/damage.py")["claim_id"] == a1["claim_id"], "claiming it again returns the same claim")
ok(not call("bob", "claim", kind="path", project="demo", target="src/**", wait=True)["granted"], "bob's overlapping glob is refused and queued")
ok(any("bob wants" in m for m in messages("alice")), "alice is told bob asked")
ok(call("bob", "claim", kind="path", project="demo", target="src/dust.py")["granted"], "bob claims a disjoint file")
ok(hub.paths_overlap("src/*.cpp", "src/*.h") is False, "disjoint globs do not overlap")
ok(hub.paths_overlap("src", "src/a/b.py"), "a folder claim covers files under it")

ok(call("alice", "claim", kind="formid", target="Mod.esm", formid_from="A80", formid_to="AFF")["granted"], "alice claims a FormID block")
ok(not call("bob", "claim", kind="formid", target="mod.esm", formid_from="AF0", formid_to="B10")["granted"], "bob's overlapping block is refused")
ok(call("bob", "claim", kind="formid", target="Mod.esm", formid_from="B00", formid_to="B10")["granted"], "bob's next block is granted")
ok(call("alice", "check_formid", plugin="Mod.esm", formid="A90")["ok"], "alice may create A90")
ok(not call("bob", "check_formid", plugin="Mod.esm", formid="A90")["ok"], "bob may not create A90")
ok(call("alice", "claim", kind="resource", target="game")["granted"], "alice takes the game slot")
ok(not call("bob", "claim", kind="resource", target="game")["granted"], "bob cannot take the game slot")

print("FormID blocks for builders")
fb = hub.formid_blocks("Mod.esm", "bob")
ok([(b["from"], b["to"], b["agent"]) for b in fb["blocks"]] == [(0xA80, 0xAFF, "alice")], "a builder run by bob sees alice's block, not his own")
ok(len(hub.formid_blocks("MOD.ESM")["blocks"]) == 2, "a run with no agent name sees every block")
fb = hub.formid_blocks("Mod.esm", "bob", [0xA90, 0xB05, 0x900], "build.py")
ok(fb["in_others_blocks"] == [{"agent": "alice", "who": "alice", "ids": ["000A90"]}], "new records inside alice's block are reported")
ok(any("bob built Mod.esm with new records inside your FormID block: 000A90" in m for m in messages("alice")), "and alice is told")

ok(hub._cli_args(["formid_from=10", "wait=true"]) == {"formid_from": "10", "wait": True}, "the CLI keeps FormIDs as hex text")

print("gate for tools")
ok(hub.gate("game", "alice", "bot run")[0] == 0, "the holder passes the gate")
code, text = hub.gate("game", "bob", "bot run")
ok(code == hub.GATE_HELD and "held on the agent hub by alice" in text, "another agent is refused and told who holds it")
ok(hub.gate("game", "", "by hand")[0] == hub.GATE_HELD, "a run with no agent name is refused while it is held")
ok(any("bob was refused 'game'" in m for m in messages("alice")), "the holder hears about the refused run")
ok(hub.gate("ba2:main", "", "by hand")[0] == 0, "a free resource passes with no agent name")
ok(hub.gate("ba2:main", "bob", "repack")[0] == 0 and not call("alice", "who", kind="resource", target="ba2:main")["free"], "a free resource is claimed for a named agent")
os.environ["AGENT_HUB_IGNORE"] = "1"
ok(hub.gate("game", "bob")[0] == 0, "AGENT_HUB_IGNORE=1 passes")
del os.environ["AGENT_HUB_IGNORE"]
ok(hub.main(["gate", "game", "--agent", "bob"]) == hub.GATE_HELD, "the CLI exits 3 when held")

print("layers and in-progress visibility")
la = Path(call("alice", "layer_open", project="demo")["path"])
lb = Path(call("bob", "layer_open", project="demo")["path"])
ok(la.exists() and lb.exists() and la != lb, "each agent has its own worktree")
call("bob", "watch", project="demo", pattern="src/damage.py")
messages("bob")
(la / "src" / "damage.py").write_text("DAMAGE = 25\n")
reply = call("bob", "status")
ok(reply.get("unread_messages"), "bob's next call says a message is waiting")
ok(any("alice is editing a path you watch" in m for m in messages("bob")), "bob is told alice is editing the watched file")
ok(any(d["agent"] == "alice" for d in reply.get("others_in_progress", [])), "the reply lists alice's unlanded files")
ok("others_in_progress" not in call("bob", "status"), "the list is not repeated while unchanged")
diff = call("bob", "changes", project="demo", of_agent="alice", path="src/damage.py", diff=True)["diff"]
ok("+DAMAGE = 25" in diff, "bob can read alice's unlanded diff")

(lb / "src" / "damage.py").write_text("DAMAGE = 99\n")  # bob strays into alice's claim
call("bob", "status")
ok(any("inside your claim" in m for m in messages("alice")), "alice is told bob is editing inside her claim")
git("checkout", "--", "src/damage.py", cwd=lb)

(REPO / "src" / "damage.py").write_text("DAMAGE = 11\n")  # someone edits main directly
call("bob", "status")
ok(any("main checkout" in m for m in messages("alice")), "alice is told about a direct edit in the main checkout")
r = call("alice", "submit", project="demo", message="raise damage")
ok(not r["landed"] and "uncommitted edits" in r["reason"], "submit refuses to run over uncommitted main edits")
git("checkout", "--", "src/damage.py")

print("merge gate")
(la / "shared.py").write_text("A = 100\nB = 2\nC = 3\n")
r = call("alice", "submit", project="demo", message="raise damage")
ok(not r["landed"] and r["unclaimed"] == ["shared.py"], "submit is refused for an unclaimed file")
ok("DAMAGE = 10" in (REPO / "src" / "damage.py").read_text(), "main is untouched after a refusal")
call("alice", "claim", kind="path", project="demo", target="shared.py")
(la / "src" / "damage.py").write_text("DAMAGE = = 25\n")
r = call("alice", "submit", project="demo", message="raise damage")
ok(not r["landed"] and "gate failed" in r["reason"], "submit is refused when the gate fails")
(la / "src" / "damage.py").write_text("DAMAGE = 25\n")
r = call("alice", "submit", project="demo", message="raise damage")
ok(r["landed"], "a clean submit lands")
ok("DAMAGE = 25" in (REPO / "src" / "damage.py").read_text(), "main has alice's change")
ok(any("alice landed" in m for m in messages("bob")), "bob is told it landed")

print("working together")
c = call("alice", "claim", kind="path", project="demo", target="shared.py")
call("alice", "share", claim_id=c["claim_id"], with_agent="bob")
(lb / "shared.py").write_text("A = 1\nB = 2\nC = 300\n")
(lb / "src" / "dust.py").write_text("DUST = 'purple'\n")
r = call("bob", "submit", project="demo", message="dust and C")
ok(r["landed"], "bob lands in a shared claim, merged with alice's earlier change")
ok((REPO / "shared.py").read_text() == "A = 100\nB = 2\nC = 300\n", "both agents' edits to the same file survive")

call("alice", "layer_sync", project="demo")
(la / "src" / "damage.py").write_text("DAMAGE = 30\nCRIT = 2\n")
ok(call("bob", "layer_pull", project="demo", from_agent="alice")["pulled"], "bob pulls alice's unlanded work")
ok("CRIT = 2" in (lb / "src" / "damage.py").read_text(), "bob's layer has alice's unlanded edit")
ok("CRIT" not in (REPO / "src" / "damage.py").read_text(), "main still does not")
r = call("bob", "submit", project="demo", message="built on alice")
ok(not r["landed"] and r["held_by_others"], "bob cannot land alice's files for her")
ok(call("alice", "submit", project="demo", message="crit")["landed"], "alice lands it herself")

print("working in the main checkout under a claim")
hub.sign_in(agent="dave", task="edits main directly")
(REPO / "notes.py").write_text("N = 1\n")
git("add", "-A")
git("commit", "-m", "notes")
ok(call("dave", "claim", kind="path", project="demo", target="notes.py")["granted"], "dave claims a file without opening a layer")
call("bob", "watch", project="demo", pattern="notes.py")
messages("bob"); messages("dave")
(REPO / "notes.py").write_text("N = 2\n")
reply = call("bob", "status")
ok(any("dave is editing a path you watch" in m and "under its claim" in m for m in messages("bob")), "bob is told dave is editing in main under his claim")
ok(not any("inside your claim" in m for m in messages("dave")), "dave is not warned about his own edit")
ok("+N = 2" in call("bob", "changes", project="demo", of_agent="dave", diff=True)["diff"], "bob can read dave's uncommitted main edit")
git("checkout", "--", "notes.py")
call("bob", "status")
ok(not call("bob", "changes", project="demo", of_agent="dave")["unlanded"], "the entry clears when the edit is gone")

print("commit in the main checkout")


def head_files():
    out = subprocess.run(["git", "-C", str(REPO), "show", "--name-only", "--format=%an", "HEAD"], capture_output=True, text=True).stdout.split()
    return out[0], sorted(out[1:])


def dirty_files():
    out = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain"], capture_output=True, text=True).stdout
    return sorted(ln[3:] for ln in out.splitlines())


call("dave", "claim", kind="path", project="demo", target="dave/**")
(REPO / "dave").mkdir()
(REPO / "dave" / "tool.py").write_text("T = 1\n")            # new file inside dave's claim
(REPO / "notes.py").write_text("N = 3\n")                    # dave's claimed file
(REPO / "src" / "dust.py").write_text("DUST = 'someone else, mid-edit'\n")   # not dave's
(REPO / "scratch.txt").write_text("unclaimed\n")
git("add", "src/dust.py")                                    # and already staged by that someone
r = call("dave", "commit", project="demo", message="notes and tool")
ok(r["committed"] and r["files"] == ["notes.py", "dave/tool.py"], f"dave commits exactly his claimed files ({r.get('files')})")
ok(head_files() == ("dave", ["dave/tool.py", "notes.py"]), "the commit holds only those files, authored as dave")
ok(dirty_files() == ["scratch.txt", "src/dust.py"], "everyone else's uncommitted files are untouched")
ok(subprocess.run(["git", "-C", str(REPO), "diff", "--cached", "--name-only"], capture_output=True, text=True).stdout.split() == ["src/dust.py"],
   "a file someone else had staged stays staged, out of dave's commit")
ok(any("dave committed 2 file(s) on demo" in m for m in messages("bob")), "the others are told")
ok(not call("dave", "commit", project="demo", message="again")["committed"], "nothing of his left: refused")

(REPO / "notes.py").write_text("N = = 4\n")
r = call("dave", "commit", project="demo", message="broken")
ok(not r["committed"] and "gate failed" in r["reason"], "a failing gate stops the commit")
ok("notes.py" in dirty_files(), "and the file stays uncommitted")
(REPO / "notes.py").write_text("N = 4\n")
(REPO / "dave" / "tool.py").unlink()
r = call("dave", "commit", project="demo", message="only notes", paths=["notes.py"])
ok(r["committed"] and r["files"] == ["notes.py"] and r["left_uncommitted"] == 3, "paths narrows the commit")
r = call("dave", "commit", project="demo", message="drop tool")
ok(r["committed"] and r["files"] == ["dave/tool.py"], "a deleted file is committed as a deletion")
git("reset", "-q")
git("checkout", "--", "src/dust.py")
(REPO / "scratch.txt").unlink()

ok(hub._gate_parts("src/**, x.lua => build it") == (["src/**", "x.lua"], "build it") and hub._gate_parts("@pycompile") == ([], "@pycompile"),
   "a gate can be limited to changed paths")
projects = hub.load_projects()
projects["demo"]["gates"] = ["src/** => python -c \"import sys; sys.exit(7)\"", "@pycompile"]
hub.save_projects(projects)
(REPO / "notes.py").write_text("N = 5\n")
ok(call("dave", "commit", project="demo", message="notes 5")["committed"], "a gate for src/** does not run for a notes.py change")
call("dave", "claim", kind="path", project="demo", target="src/extra.py")
(REPO / "src" / "extra.py").write_text("E = 1\n")
r = call("dave", "commit", project="demo", message="extra")
ok(not r["committed"] and "exit code 7" in r["output"], "and runs (and fails) when a src file changed")
(REPO / "src" / "extra.py").unlink()
projects["demo"]["gates"] = ["@pycompile"]
hub.save_projects(projects)
call("dave", "release", all=True)

print("who is working: client and chat title")
ok("needs: title" in refused("", "sign_in", agent="erin", client="Cursor"), "sign_in without a chat title is refused")
ok("needs client" in refused("", "sign_in", agent="erin", title="Charge mode rework"), "and without a client")
call("", "sign_in", agent="erin", client="Cursor", title="Charge  mode\nrework", task="charge mode")
ok(any(a["agent"] == "erin" and a["client"] == "Cursor" and a["title"] == "Charge mode rework" for a in call("bob", "status")["agents"]),
   "status lists each agent's client and chat title")
call("erin", "claim", kind="path", project="demo", target="erin/**", note="charge mode")
r = call("bob", "claim", kind="path", project="demo", target="erin/spell.py")
ok(r["held_by"][0]["client"] == "Cursor" and r["held_by"][0]["title"] == "Charge mode rework", "a refused claim says which client and chat hold the file")
call("bob", "watch", project="demo", pattern="erin/**")
call("", "sign_in", agent="bob", client="Claude Code", title="Dust effects", task="dust")
call("bob", "claim", kind="path", project="demo", target="erin/spell.py")
ok(any('Claude Code chat "Dust effects" (bob) wants path' in m for m in messages("erin")), "the holder is told which client and chat asked")
(REPO / "erin").mkdir()
(REPO / "erin" / "spell.py").write_text("S = 1\n")
reply = call("bob", "status")
ok(any(g["agent"] == "erin" and g.get("title") == "Charge mode rework" and g.get("client") == "Cursor" for g in reply.get("others_in_progress", [])),
   "unfinished work is listed with its client and chat title")
got = call("bob", "inbox")["messages"]
ok(any('Cursor chat "Charge mode rework" (erin) is editing a path you watch' in m["message"] for m in got), "an edit notice names the client and chat")
ok(call("bob", "changes", project="demo", of_agent="erin")["unlanded"][0]["title"] == "Charge mode rework", "changes shows whose chat each file belongs to")
call("erin", "send", to="bob", message="almost done")
ok(call("bob", "inbox")["messages"][0]["from_who"] == 'Cursor chat "Charge mode rework" (erin)', "a message shows who it is from")
call("erin", "claim", kind="resource", target="printer")
ok('held on the agent hub by Cursor chat "Charge mode rework" (erin)' in hub.gate("printer", "bob")[1], "a tool refusal names the client and chat")
(REPO / "erin" / "spell.py").unlink()
(REPO / "erin").rmdir()
call("erin", "release", all=True)
hub.sign_in(agent="bob", provider="ollama", task="dust")

print("queue, expiry, MCP")
call("alice", "release", all=True)
ok(any("now granted" in m for m in messages("bob")), "bob's queued claim is granted on release")
with hub._tx() as db:
    db.execute("UPDATE claims SET expires=0 WHERE agent='bob'")
ok(call("alice", "claim", kind="path", project="demo", target="src/dust.py")["granted"], "an expired claim can be taken")
(lb / "src" / "dust.py").write_text("DUST = 'red'\n")
ok("uncommitted" in refused("bob", "layer_close", project="demo"), "layer_close refuses to drop unlanded work")
ok(call("alice", "layer_close", project="demo")["closed"] and not la.exists(), "a landed layer closes")

requests = "\n".join(json.dumps(m) for m in [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "claude-code", "version": "9"}}},
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "sign_in", "arguments": {"agent": "carol", "title": "Rift cave lighting"}}},
    {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "claim", "arguments": {"kind": "resource", "target": "ba2:main"}}},
    {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "submit", "arguments": {"project": "demo", "message": "x"}}},
]) + "\n"
proc = subprocess.run([sys.executable, str(HERE / "agent_hub.py"), "serve"], input=requests.encode(), capture_output=True, env=os.environ)
out = [json.loads(ln) for ln in proc.stdout.decode().splitlines()]
ok([m["id"] for m in out] == [1, 2, 3, 4, 5], "the MCP server answers every request and no notification")
ok(len(out[1]["result"]["tools"]) == len(hub.TOOLS), "tools/list returns every tool")
ok('"granted": true' in out[3]["result"]["content"][0]["text"], "the MCP session remembers who signed in")
ok(any(a["agent"] == "carol" and a["client"] == "Claude Code" for a in hub.status()["agents"]), "the client is taken from the MCP handshake")
ok(out[4]["result"].get("isError"), "a refusal comes back as a tool error")

print("issues: agents working on a problem together")
call("", "sign_in", agent="fixer", client="Claude Code", title="Crash on load", task="fix the crash")
call("", "sign_in", agent="artist", client="ChatGPT", title="Concept art", capabilities=["images", "ui"], task="images")
call("", "sign_in", agent="checker", client="Cursor", title="Review queue", task="reviews")
for a in ("fixer", "artist", "checker", "bob", "alice"):
    messages(a)
call("fixer", "claim", kind="path", project="demo", target="src/damage.py")
r = call("fixer", "issue_open", title="Damage  is negative\nafter load", body="see src/damage.py", project="demo", paths=["src/damage.py"])
num = r["issue"]["id"]
ok(r["issue"]["title"] == "Damage is negative after load" and r["issue"]["status"] == "open", "an issue is opened")
ok(any(f'Claude Code chat "Crash on load" (fixer) opened issue #{num}' in m for m in messages("checker")), "with nobody singled out, everyone is told")
r2 = call("fixer", "issue_open", title="Need a splash image", needs=["images"], project="demo", paths=["art/**"])
ok(any("matches what you are good at" in m for m in messages("artist")), "an issue that needs images goes to the agent that does images")
ok(not any("Need a splash image" in m for m in messages("checker")), "and not to everyone")
ok([i["id"] for i in call("artist", "issue_list", needs="images")["issues"]] == [r2["issue"]["id"]], "issue_list filters by the help wanted")
ok("open_issues" in hub.sign_in(agent="bob", provider="ollama", task="dust"), "signing in shows the open issues")

r = call("checker", "issue_join", id=num, role="review")
ok(r["shared_with_you"] == ["src/damage.py"], "joining shares the issue's files held by others on it")
ok(call("checker", "claim", kind="path", project="demo", target="src/damage.py")["granted"], "so the joiner can work on them too")
ok(r["issue"]["status"] == "in_progress" and any("joined to review" in m for m in messages("fixer")), "the issue moves on and the opener is told")
call("checker", "issue_comment", id=num, text="the sign flips in load()", kind="finding")
ok(any('Cursor chat "Review queue" (checker) wrote (finding): the sign flips' in m for m in messages("fixer")), "a comment reaches the others on the issue")
ok("not waiting for a review" in refused("checker", "issue_comment", id=num, text="ok", kind="review_approve"), "no review before a fix is offered")
call("fixer", "issue_update", id=num, status="needs_review")
ok("another agent" in refused("fixer", "issue_comment", id=num, text="looks fine to me", kind="review_approve"), "the fixer cannot approve its own fix")
ok("another agent resolves it" in refused("fixer", "issue_update", id=num, status="resolved"), "nor resolve it directly")
r = call("checker", "issue_comment", id=num, text="still negative for crits", kind="review_changes")
ok(r["issue"]["status"] == "in_progress", "a review can send it back")
call("fixer", "issue_update", id=num, status="needs_review")
r = call("checker", "issue_comment", id=num, text="verified", kind="review_approve")
ok(r["issue"]["status"] == "resolved" and any("approved the fix" in m for m in messages("fixer")), "another agent's approval resolves it")
full = call("bob", "issue_get", id=num)["issue"]
ok([c["kind"] for c in full["thread"]] == ["finding", "review_changes", "review_approve"] and full["file_claims"][0]["agent"] == "fixer",
   "issue_get shows the thread and who holds the files")
ok(call("bob", "issue_list")["issues"][0]["id"] == r2["issue"]["id"] and len(call("bob", "issue_list", status="all")["issues"]) == 2,
   "resolved issues leave the default list")
ok("only the agent that opened" in refused("checker", "issue_update", id=r2["issue"]["id"], status="closed"), "only the opener closes an issue unresolved")
call("fixer", "release", all=True)
call("checker", "release", all=True)

print("other people's agents, over HTTP")
import socket
import threading
import time
import urllib.error
import urllib.request

with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
threading.Thread(target=hub.serve_http, args=("127.0.0.1", port), daemon=True).start()
token = hub.invite("Sam")
session = {}


def http(method, params=None, tok=token, msg_id=1):
    body = json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if tok:
        headers["Authorization"] = "Bearer " + tok
    if session.get("id"):
        headers["Mcp-Session-Id"] = session["id"]
    req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=body, headers=headers)
    for _ in range(50):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                session["id"] = resp.headers.get("Mcp-Session-Id") or session.get("id")
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as exc:
            return exc.code, None
        except (ConnectionError, urllib.error.URLError):
            time.sleep(0.1)  # the server thread is still starting
    raise AssertionError("the HTTP server never answered")


def tool(name, **args):
    status, reply = http("tools/call", {"name": name, "arguments": args})
    text = reply["result"]["content"][0]["text"]
    return text if reply["result"].get("isError") else json.loads(text)


ok(http("initialize", tok="")[0] == 401 and http("initialize", tok="hub_wrong")[0] == 401, "no token or a wrong token is turned away")
status, reply = http("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "cursor-vscode"}})
ok(status == 200 and reply["result"]["serverInfo"]["name"] == "agent-hub" and session.get("id"), "a token gets a session")
names = {t["name"] for t in http("tools/list")[1]["result"]["tools"]}
ok("claim" in names and "issue_open" in names and not names & {"commit", "submit", "layer_open", "layer_close"},
   "a remote agent is offered coordination tools, nothing that changes this machine's repositories")
ok("only works for agents on the hub's own machine" in tool("commit", project="demo", message="x"), "and calling one anyway is refused")
ok("already an agent on the hub's own machine" in tool("sign_in", agent="bob", title="hijack"), "a remote agent cannot take a local agent's name")
ok("does not take: person" in tool("sign_in", agent="sam-quests", title="Quest rewrite", person="Mallory"), "a caller cannot name the person it acts for")
tool("sign_in", agent="sam-quests", title="Quest rewrite")
me = next(a for a in hub.status()["agents"] if a["agent"] == "sam-quests")
ok(me["person"] == "Sam" and me["client"] == "Cursor", "the person comes from the token, not from the caller")
ok(tool("claim", kind="path", project="demo", target="quests/**")["granted"], "a remote agent claims files")
ok("'bob' is not one of Sam's agents" in tool("claim", kind="path", project="demo", target="x.py", agent="bob"), "but cannot act as someone else's agent")
tool("sign_in", agent="sam-art", title="Quest portraits")
session.pop("id")  # a one-off request with no session names its agent
ok(tool("claim", kind="path", project="demo", target="portraits/**", agent="sam-art")["granted"], "one person's connection can act for each of that person's chats")
ok("no agent name" in tool("claim", kind="path", project="demo", target="y.py"), "and a call that names no agent is refused")
http("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "cursor-vscode"}})
tool("sign_in", agent="sam-quests", title="Quest rewrite")
r = call("bob", "claim", kind="path", project="demo", target="quests/intro.py")
ok(r["held_by"][0]["person"] == "Sam" and r["held_by"][0]["title"] == "Quest rewrite", "a local agent sees whose machine and chat holds the file")
call("bob", "watch", project="demo", pattern="quests/**")
messages("bob")
ok(tool("report_progress", project="demo", files=[{"path": "quests/intro.py", "diff": "+hello from Sam"}])["reported"] == 1, "a remote agent reports its unfinished edits")
ok(any("Sam's Cursor chat \"Quest rewrite\" (sam-quests) reports unfinished edits" in m for m in messages("bob")), "watchers are told whose they are")
seen = call("bob", "changes", project="demo", of_agent="sam-quests", diff=True)
ok(seen["unlanded"][0]["person"] == "Sam" and "+hello from Sam" in seen["diff"], "and anyone can read the reported diff")
call("bob", "status")
ok(call("bob", "changes", project="demo", of_agent="sam-quests")["unlanded"], "a scan of local folders does not erase a remote report")
ok(tool("issue_open", title="Quest stage 20 never fires")["issue"]["opened_by"].startswith("Sam's Cursor chat"), "remote agents take part in issues")
ok(hub.revoke("Sam") == 1 and http("ping")[0] == 401, "a revoked token stops working at once")

print("advice from chat-only agents, and context zips")
import zipfile

call("", "sign_in", agent="oracle", client="ChatGPT", title="Design ideas", role="advisor")
ok(any(a["agent"] == "oracle" and a.get("role") == "advisor" for a in hub.status()["agents"]), "a chat-only agent signs in as an advisor")
ok("advisors edit nothing" in refused("oracle", "claim", kind="path", project="demo", target="src/dust.py"), "an advisor cannot claim files")
ok("role is worker" in refused("", "sign_in", agent="x", client="c", title="t", role="boss"), "an unknown role is refused")
messages("oracle")
(REPO / "src" / "damage.py").write_text("DAMAGE = 30\nCRIT = 2\n# balance me\n")
call("fixer", "claim", kind="path", project="demo", target="src/damage.py", note="balance pass")
r = call("fixer", "ask_advice", question="How should crit damage scale?", details="Flat multiplier or a curve?", project="demo", files=["src/damage.py"])
ask = r["issue"]["id"]
ok(r["advisors_asked"] == 1 and r["issue"]["kind"] == "request for advice" and "advice" in r["issue"]["needs"], "a working agent asks for advice")
ok(any("asks for advice" in m or "opened issue" in m for m in messages("oracle")), "the advisor is told")
body = call("oracle", "issue_get", id=ask)["issue"]["body"]
ok("--- src/damage.py" in body and "# balance me" in body, "the question carries the text of the files, which an advisor cannot open")
ok("outside the project" in refused("fixer", "ask_advice", question="q", project="demo", files=["../secret.txt"]), "files outside the project are not attached")
call("oracle", "issue_comment", id=ask, text="Use a curve that flattens after 3x.", kind="advice")
ok(any("wrote (advice): Use a curve" in m for m in messages("fixer")), "the advice reaches the asker")

b = call("fixer", "issue_bundle", id=ask, extra_paths=["src/dust.py"])
with zipfile.ZipFile(b["zip"]) as z:
    names = sorted(z.namelist())
    context = z.read("CONTEXT.md").decode()
    packed = z.read("files/src/damage.py").decode()
ok(names == ["CONTEXT.md", "files/src/damage.py", "files/src/dust.py"], f"the context zip holds the issue's files and the extra ones ({names})")
ok("# balance me" in packed, "as they are on disk, unfinished edits included")
ok("How should crit damage scale?" in b["prompt"] and "Flat multiplier or a curve?" in b["prompt"] and "File excerpts" not in b["prompt"]
   and "open CONTEXT.md" in b["prompt"] and "same paths under files/" in b["prompt"] and len(b["steps_for_the_user"]) == 4,
   "the set includes a short prompt to paste: the question, where to look, how to answer, how to send files back")
ok(hub.main(["bundle", str(ask), "--no-copy"]) == 0, "the user makes the same set from the command line")
ok("How should crit damage scale?" in context and "Use a curve that flattens" in context and "balance pass" in context
   and "+# balance me" in context and "What else is in those folders" in context and "extra.py" not in context,
   "CONTEXT.md has the question, the thread, who holds the files, the uncommitted diff and the folder listing")

back = TMP / "from_chat.zip"
with zipfile.ZipFile(back, "w") as z:
    z.writestr("CONTEXT.md", "ignored")
    z.writestr("files/src/damage.py", "DAMAGE = 30\nCRIT = min(3, 1 + LEVEL / 10)\n")
    z.writestr("files/src/dust.py", (REPO / "src" / "dust.py").read_text())
    z.writestr("files/src/curve.py", "def curve(x):\n    return x\n")
r = call("checker", "issue_bundle_return", id=ask, zip_path=str(back), note="curve added")
ok(r["changed"] == ["src/damage.py"] and r["new"] == ["src/curve.py"] and r["unchanged"] == ["src/dust.py"], "a returned zip is compared with what is on disk")
ok("+CRIT = min(3, 1 + LEVEL / 10)" in r["diff"] and "# balance me" in (REPO / "src" / "damage.py").read_text(), "it is staged with a diff; the repository is untouched")
ok(call("bob", "issue_get", id=ask)["issue"]["thread"][-1]["kind"] == "proposal", "and shown on the issue as a proposal")
r = call("checker", "issue_bundle_apply", id=ask)
ok(r["applied"] == [] and sorted(r["not_applied"]) == ["src/curve.py", "src/damage.py"], "an agent that does not hold the files cannot apply them")
r = call("fixer", "issue_bundle_apply", id=ask)
ok(r["applied"] == ["src/damage.py"] and r["not_applied"] == ["src/curve.py"], "the holder applies only what is inside its claims")
ok("CRIT = min(3" in (REPO / "src" / "damage.py").read_text() and not (REPO / "src" / "curve.py").exists(), "and exactly that reaches the checkout")
evil = TMP / "evil.zip"
with zipfile.ZipFile(evil, "w") as z:
    z.writestr("files/../../outside.txt", "x")
ok("unsafe path" in refused("checker", "issue_bundle_return", id=ask, zip_path=str(evil)) and not (TMP / "outside.txt").exists(), "a zip that tries to write outside is refused")
git("checkout", "--", "src/damage.py")
ok(hub.main(["comment", str(ask), "--kind", "advice", "--from", "ChatGPT chat", "--text", "Cap it at 3x."]) == 0
   and call("bob", "issue_get", id=ask)["issue"]["thread"][-1]["by"] == "ChatGPT chat (pasted by the user)", "the user can paste a chat's answer onto the issue")
call("fixer", "release", all=True)

print("chat co-op profiles")
prof = {x["client"]: x["chat_coop"] for x in call("bob", "chatcoop")["profiles"]}
ok(prof == {"ChatGPT": "on", "CortexIDE": "off", "Claude Code": "off", "Cursor": "off"}, f"ChatGPT is on by default, the others off ({prof})")
call("fixer", "claim", kind="path", project="demo", target="src/damage.py")
r = call("fixer", "ask_advice", question="Name for the crit curve?", project="demo", files=["src/damage.py"])
cc = r["chat_coop"]
ok(cc["ask_in"] == ["ChatGPT"] and Path(cc["zip"]).is_file() and any("agent_hub.py comment" in step for step in cc["steps_for_the_user"]),
   "with ChatGPT on, a request for advice comes with the zip to upload and how to bring the answer back")
ok("Name for the crit curve?" in cc["prompt_to_paste"] and Path(cc["zip"]).name in cc["prompt_to_paste"]
   and Path(cc["prompt_file"]).read_text(encoding="utf-8").strip() == cc["prompt_to_paste"],
   "and with the prompt to paste next to it, also saved as a file")
ok(hub.main(["chatcoop", "ChatGPT", "off"]) == 0, "the user switches a client off from the command line")
r = call("fixer", "ask_advice", question="Second question?", project="demo", files=["src/damage.py"])
ok("chat_coop" not in r, "with ChatGPT off, no zip is made")
r = call("fixer", "chatcoop", state="on", client="chatgpt", until="2099-01-31", note="business trial")
ok(any(x["client"] == "ChatGPT" and x["chat_coop"] == "on" and x["until"] == "2099-01-31" and x["note"] == "business trial" for x in r["profiles"]),
   "on again, with an end date and a note")
call("fixer", "chatcoop", state="on", client="ChatGPT", until="2001-01-01")
ok(any(x["client"] == "ChatGPT" and x["chat_coop"] == "off" and "ended 2001-01-01" in x["note"] for x in call("bob", "chatcoop")["profiles"]),
   "a profile switches itself off after its end date")
hub.main(["chatcoop", "ChatGPT", "on"])

call("", "sign_in", agent="kit", client="CortexIDE", title="Local ideas")
ok(call("kit", "claim", kind="path", project="demo", target="kit/**")["granted"], "with co-op off, a CortexIDE chat works on files")
r = call("kit", "chatcoop", state="on")
ok("ON for CortexIDE" in r["this_client"] and "edit nothing" in r["this_client"], "/chatcoop on switches the caller's own app")
ok(call("bob", "who", kind="path", project="demo", target="kit/a.py")["free"], "its claims are dropped at once")
ok("advisors edit nothing" in refused("kit", "claim", kind="path", project="demo", target="kit/**"), "and it can no longer claim files")
r = call("", "sign_in", agent="kit2", client="CortexIDE", title="More ideas")
ok("advisor" in r["you_are"] and "/chatcoop off" in r["you_are"], "a new chat of that app signs in as an advisor")
ok("worker" not in str(r) and call("", "sign_in", agent="kit3", client="CortexIDE", title="Explicit", role="worker").get("you_are") is None,
   "unless it asks to be a worker")
call("kit", "chatcoop", state="off")
ok(call("kit", "claim", kind="path", project="demo", target="kit/**")["granted"], "/chatcoop off makes it a worker again")
call("", "sign_in", agent="cc", client="Claude Code", title="Spells")
call("cc", "chatcoop", state="on")
r = call("", "sign_in", agent="cc", client="Claude Code", title="Spells")
ok("answer open requests for advice" in r["chat_coop"] and call("cc", "claim", kind="path", project="demo", target="cc/**")["granted"],
   "Claude Code on: it keeps editing and also answers advice")
ok("state is on, off or status" in refused("cc", "chatcoop", state="maybe"), "an unknown state is refused")
call("fixer", "release", all=True)

print("game slot: let go when idle, kept while running, reminded in every reply")
for h in call("bob", "who", kind="resource", target="game")["holders"]:
    call(h["agent"], "release", claim_id=h["claim_id"])
clock = [hub._now()]
real_now, real_running = hub._now, hub._game_running
hub._now = lambda: clock[0]
running = [False]
hub._game_running = lambda target: running[0] and target == "game"


def later(minutes):
    clock[0] += minutes * 60


def game_holder():
    holders = call("bob", "who", kind="resource", target="game")["holders"]
    return holders[0]["agent"] if holders else None


for name in ("g1", "g2", "g3"):
    call("", "sign_in", agent=name, client="Claude Code", title=f"game test {name}")
r = call("g1", "claim", kind="resource", target="game", ttl_minutes=120)
ok(r["granted"] and "game" in r["you_hold"]["reminder"] and f"release claim_id={r['claim_id']}" in r["you_hold"]["reminder"],
   "the reply to a game claim already reminds the holder to release it")
g1_claim = r["claim_id"]
ok(call("g1", "watch", project="demo", pattern="x.py")["you_hold"]["resources"][0]["target"] == "game", "and so does every other reply")
call("g1", "claim", kind="path", project="demo", target="g1/**")
ok(call("g1", "status")["you_hold"]["claims"] == 1, "other claims are counted beside it")
later(19)
ok(game_holder() == "g1", "a quiet holder keeps the game for up to 20 min (ttl_minutes=120 is capped)")
call("g1", "status")
later(19)
ok(game_holder() == "g1", "any hub call from the holder renews it")
later(21)
ok(game_holder() is None and call("bob", "who", kind="path", project="demo", target="g1/a.py")["holders"],
   "after 20 min without a hub call the game is let go; path claims keep their 2 h")
ok(any("was released: no hub call from you for 40 min" in m for m in messages("g1")), "the holder is told why")
ok(call("g1", "status").get("you_hold", {}).get("resources") is None, "and its replies stop listing the game")

r = call("g1", "claim", kind="resource", target="game")
later(10)
r = call("g2", "claim", kind="resource", target="game", wait=True)
ok(not r["granted"] and r["queued"] and "5 min" in r["auto_release"], "a queued claim is told when the game will be let go")
ok(call("g1", "inbox") and call("g1", "status")["you_hold"]["resources"][0]["waiting"] == ["g2"]
   and "g2 is waiting for it" in call("g1", "status")["you_hold"]["reminder"], "the holder's replies say who is waiting")
later(4)
ok(game_holder() == "g1", "the holder's own calls give it 5 more minutes")
later(6)
ok(game_holder() == "g2", "5 quiet minutes while someone waits: the game goes to the queue")
ok(any("while another agent was waiting" in m for m in messages("g1")), "the old holder is told it was released for a waiting agent")
ok(any("now granted" in m for m in messages("g2")), "the waiting agent is told it has it")

running[0] = True
later(45)
ok(game_holder() == "g2", "while Starfield.exe runs the game slot is never let go")
ok("Starfield.exe is running" in call("g2", "status")["you_hold"]["resources"][0]["kept_because"], "and the holder is shown why")
code, text = hub.gate("game", "g3", "install")
ok(code == hub.GATE_HELD and "while Starfield.exe is running" in text, "a refused tool run is told it is held while the game runs")
ok(any("release it now (release claim_id=" in m for m in messages("g2")), "the holder is asked to release it if done")
running[0] = False
later(6)
ok(game_holder() is None, "once the game has closed, a wanted slot goes after 5 quiet minutes")

dead = subprocess.Popen([sys.executable, "-c", "pass"])
dead.wait()
code, text = hub.gate("game", "g3", "install_build.py --apply", pid=os.getpid())
ok(code == 0 and "let go 20 min after this run" in text and "release claim_id=" in text, "a tool run takes the free slot and is told how it ends")
later(90)
ok(game_holder() == "g3", "the slot is kept while the tool run that took it is alive")
with hub._tx() as db:
    db.execute("UPDATE claims SET pid=? WHERE agent='g3' AND kind='resource'", (dead.pid,))
ok(game_holder() is None, "once that run has ended and the holder is quiet, it is let go")

call("g3", "claim", kind="resource", target="game")
with hub._tx() as db:  # a claim made by an older hub version: 2 h ttl
    db.execute("UPDATE claims SET ttl=7200, expires=? WHERE agent='g3' AND kind='resource'", (clock[0] + 7200,))
later(21)
ok(game_holder() is None, "old 2 h game claims also go after 20 quiet minutes")

for name in ("g1", "g2", "g3"):
    call(name, "release", all=True)
hub._now, hub._game_running = real_now, real_running

print(f"\nall {checks} checks passed  ({TMP})")

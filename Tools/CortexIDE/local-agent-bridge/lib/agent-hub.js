"use strict";

// Agent hub link. The toolkit's agent hub (Tools\Common\agent_hub.py) is where agents in every app
// (Cursor, Claude Code, CortexIDE, local models) sign in, claim the files they change, and see each
// other's unfinished work. This module lets a chat here take part without the model having to
// remember to:
//   - find(): locate the hub script (setting, an "agent-hub" MCP entry, or the workspace), never
//     assume it. No script on disk means no hub, and the bridge behaves as before.
//   - HubLink.signIn(): register the chat when a turn starts and learn who else is working.
//   - HubLink.claimFile(): before an edit, claim the file; refuse the edit when another agent holds it.
//   - HubLink.takeNotes(): what the hub said in passing (unread messages, others' unlanded files).
// A hub that fails or times out never blocks editing: the link backs off and the edit goes ahead.
//
// Someone else's hub: with an address and a token (agentHubUrl / agentHubToken) the link talks to a
// hub on another machine over HTTP, as that token's person. The same sign-in, claims and notes
// apply. That hub cannot see this disk, so the link also reports which files the chat has changed
// (HubLink.reportProgress), and hub projects are matched to local folders (agentHubProjects, or a
// workspace folder with the project repository's name).

const fs = require("fs");
const os = require("os");
const path = require("path");
const cp = require("child_process");
const proxy = require("./hub-proxy");
const PROXY = path.join(__dirname, "hub-proxy.js");
/** Hub tools that take no `agent` argument. */
const NO_AGENT = new Set(["sign_in", "projects", "status", "who", "issue_get", "changes"]);

const SERVER = "agent-hub";
const SCRIPT = "agent_hub.py";
const BACKOFF_MS = 60000;
const PROJECTS_TTL_MS = 5 * 60000;
const CLAIM_TTL_MS = 5 * 60000;
/** Minutes a file claim made for a chat survives without that chat touching the hub again. */
const CLAIM_MINUTES = 60;

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8").replace(/^﻿/, ""));
  } catch {
    return null;
  }
}

function entry(servers) {
  if (!servers || typeof servers !== "object") return null;
  const key = Object.keys(servers).find((k) => k.toLowerCase() === SERVER);
  return key ? servers[key] : null;
}

/** {python, script} from an MCP entry that runs agent_hub.py, else null. */
function fromSpec(spec) {
  if (!spec || !spec.command || spec.disabled === true || spec.enabled === false) return null;
  const args = Array.isArray(spec.args) ? spec.args.map(String) : [];
  const script = args.find((x) => path.basename(x).toLowerCase() === SCRIPT);
  return script ? { python: String(spec.command), script } : null;
}

/**
 * Where the hub is, or null. Order: the setting, an "agent-hub" MCP entry (the bridge's own
 * servers, then CortexIDE's, Cursor's and Claude Code's files), then the script inside a workspace
 * folder or one of its parents. Only a script that exists counts.
 * @param {{setting?:string, python?:string, specs?:Record<string,object>, roots?:string[], home?:string}} o
 * @param {string} [o.url] a hub on another machine (http://host:8765/mcp); with o.token it wins over everything else
 * @returns {{python:string, script:string, from:string}|{url:string, token:string, from:string}|null}
 */
function find(o = {}) {
  if (o.url) return { url: String(o.url), token: String(o.token || process.env.AGENT_HUB_TOKEN || ""), from: "localAgentBridge.agent.agentHubUrl" };
  const home = o.home || os.homedir();
  const python = o.python || "";
  const ok = (hit, from) => (hit && fs.existsSync(hit.script) ? { python: python || hit.python || "python", script: path.resolve(hit.script), from } : null);
  if (o.setting) {
    const hit = ok({ script: o.setting }, "localAgentBridge.agent.agentHubScript");
    if (hit) return hit;
  }
  const files = [
    ["localAgentBridge.agent.mcpServers", () => o.specs],
    ["~/.cortexide/mcp.json", () => (readJson(path.join(home, ".cortexide", "mcp.json")) || {}).mcpServers],
    ["~/.cursor/mcp.json", () => (readJson(path.join(home, ".cursor", "mcp.json")) || {}).mcpServers],
    ["~/.claude.json", () => (readJson(path.join(home, ".claude.json")) || {}).mcpServers],
  ];
  for (const [from, get] of files) {
    const hit = ok(fromSpec(entry(get())), from);
    if (hit) return hit;
  }
  for (const root of o.roots || []) {
    let dir = path.resolve(root);
    for (let up = 0; up < 5; up++) {
      for (const rel of [["Tools", "Common", SCRIPT], ["Common", SCRIPT]]) {
        const hit = ok({ script: path.join(dir, ...rel) }, "workspace");
        if (hit) return hit;
      }
      const parent = path.dirname(dir);
      if (parent === dir) break;
      dir = parent;
    }
  }
  return null;
}

/** The MCP server entry for a found hub (Cursor / Claude format). */
function mcpSpec(found) {
  if (found.url) {
    // The agent's MCP client starts stdio servers only: a small relay carries the messages to the hub.
    return {
      command: "node",
      args: [PROXY],
      env: { AGENT_HUB_URL: found.url, AGENT_HUB_TOKEN: found.token || "" },
      description: "Agent hub on another machine: claims, messages between agents, other agents' unfinished work, shared issues",
    };
  }
  return {
    command: found.python,
    args: [found.script, "serve"],
    description: "Agent hub: sign-in, file / FormID / game-slot claims, messages between agents, other agents' unlanded work, layers and the merge gate",
  };
}

/** The app name chats here sign in with; other agents see it next to the chat's title. */
const CLIENT = "CortexIDE";

/** What a sign-in sends: the client and the chat's title are how other agents tell who holds a file. */
function signInArgs(agent, info = {}) {
  const title = String(info.title || info.task || "untitled chat").replace(/\s+/g, " ").trim().slice(0, 120) || "untitled chat";
  return { agent, client: info.client || CLIENT, title, provider: info.provider || "", model: info.model || "", task: info.task || "" };
}

/** Claude Code chat "Fix charge mode" (claude-spells): how the hub's replies name an agent here. */
function who(o) {
  if (!o) return "another agent";
  const id = o.agent || "";
  const own = o.person ? o.person + "'s " : ""; // an agent on someone else's machine
  if (o.client && o.title) return own + o.client + " chat \"" + o.title + "\" (" + id + ")";
  if (o.title) return own + "chat \"" + o.title + "\" (" + id + ")";
  if (o.client) return own + o.client + " (" + id + ")";
  return own ? own + "agent " + id : id || "another agent";
}

/**
 * "/chatcoop on", "/chatcoop off cursor", "/chatcoop on until 2027-01-08": the chat co-op switch.
 * @returns {{state:string, client:string, until:string}|null} null when the text is not that command
 */
function parseChatcoop(text) {
  const m = /^\/chatcoop\b(.*)$/i.exec(String(text || "").trim());
  if (!m) return null;
  const words = m[1].trim().split(/\s+/).filter(Boolean);
  let state = "status";
  let until = "";
  const rest = [];
  for (const w of words) {
    if (/^(on|off|status)$/i.test(w)) state = w.toLowerCase();
    else if (/^\d{4}-\d{2}-\d{2}$/.test(w)) until = w;
    else if (!/^until$/i.test(w)) rest.push(w);
  }
  return { state, client: rest.join(" ") || CLIENT, until };
}

/** What the chat shows after /chatcoop: the switched app first, then every app's state. */
function chatcoopText(reply) {
  const lines = [];
  if (reply && reply.this_client) lines.push(reply.this_client.replace(/^chat co-op/, "Chat co-op") + ".");
  for (const p of (reply && reply.profiles) || []) {
    lines.push("- " + p.client + ": " + p.chat_coop + (p.until ? " until " + p.until : "") + (p.note ? " (" + p.note + ")" : "") + (p.chat_coop === "on" ? " — " + p.when_on : ""));
  }
  return lines.join("\n");
}

/** A stable hub name for one chat: cortex-<model>-<last 6 of the chat id>. */
function agentName(model, id) {
  const m = String(model || "agent").toLowerCase().replace(/[^a-z0-9.]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 24) || "agent";
  const tail = String(id || "").replace(/[^a-z0-9]/gi, "").slice(-6) || "chat";
  return "cortex-" + m + "-" + tail;
}

function under(abs, root) {
  const a = path.resolve(abs).toLowerCase();
  const r = path.resolve(root).toLowerCase();
  return a === r || a.startsWith(r.endsWith(path.sep) ? r : r + path.sep);
}

class HubRefusal extends Error {}

class HubLink {
  /**
   * @param {{python:string, script:string, from?:string}} found
   * @param {{timeoutMs?:number, spawnSync?:Function, execFile?:Function, now?:() => number}} [o] the spawn functions are swapped in tests
   */
  constructor(found, o = {}) {
    this.python = found.python;
    this.script = found.script;
    /** set when the hub is on another machine */
    this.url = found.url || "";
    this.token = found.token || "";
    this.remote = !!found.url;
    /** hub project name → local folder (remote hubs only; from the agentHubProjects setting) */
    this.projectMap = o.projects || {};
    this.roots = o.roots || [];
    /** agent → Set of local files it changed this session (reported to a remote hub) */
    this.touched = new Map();
    this.post = o.post || proxy.post;
    this.from = found.from || "";
    this.timeoutMs = o.timeoutMs || 8000;
    this.spawnSync = o.spawnSync || cp.spawnSync;
    this.execFile = o.execFile || cp.execFile;
    this.now = o.now || Date.now;
    this.downUntil = 0;
    this.lastError = "";
    this.signedIn = new Map(); // agent → the info it signed in with
    this.granted = new Map(); // agent|abs → time the hub last granted it
    this.notes = new Map(); // agent → string[]
    this.projectList = null;
    this.projectsAt = 0;
  }

  get down() {
    return this.now() < this.downUntil;
  }

  argv(tool, args, agent) {
    const out = [this.script, "call", tool];
    for (const [k, v] of Object.entries(args || {})) if (v != null) out.push(k + "=" + JSON.stringify(v));
    if (agent) out.push("--agent", agent);
    return out;
  }

  parse(status, stdout, stderr, err) {
    if (status === 2) throw new HubRefusal(String(stderr || "").replace(/^Refused:\s*/, "").trim() || "refused");
    if (err || status !== 0) {
      this.lastError = (err && err.message) || String(stderr || "").trim().split(/\r?\n/).pop() || "exit code " + status;
      this.downUntil = this.now() + BACKOFF_MS;
      throw new Error("agent hub: " + this.lastError);
    }
    try {
      return JSON.parse(String(stdout || ""));
    } catch {
      this.lastError = "unreadable reply";
      this.downUntil = this.now() + BACKOFF_MS;
      throw new Error("agent hub: unreadable reply");
    }
  }

  rpc(tool, args, agent) {
    const a = {};
    for (const [k, v] of Object.entries(args || {})) if (v != null) a[k] = v;
    if (agent && !NO_AGENT.has(tool) && a.agent == null) a.agent = agent;
    return { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: tool, arguments: a } };
  }

  /** Turn a remote hub's HTTP answer into the tool's reply, or throw like parse(). */
  parseRemote(status, body, error) {
    const fail = (why) => {
      this.lastError = why;
      this.downUntil = this.now() + BACKOFF_MS;
      throw new Error("agent hub: " + why);
    };
    if (error || !status) fail(String(error || "no answer from " + this.url));
    if (status === 401 || status === 403) fail("the hub at " + this.url + " refused the token (agentHubToken)");
    if (status !== 200) fail("the hub answered HTTP " + status);
    let text;
    let isError;
    try {
      const r = JSON.parse(body).result;
      text = r.content[0].text;
      isError = !!r.isError;
    } catch {
      fail("unreadable reply");
    }
    if (isError) throw new HubRefusal(String(text).replace(/^Refused:\s*/, "").trim() || "refused");
    try {
      return JSON.parse(text);
    } catch {
      fail("unreadable reply");
    }
  }

  /** One hub tool, blocking (the edit path is synchronous). Throws HubRefusal when the hub says no. */
  call(tool, args, agent) {
    if (this.down) throw new Error("agent hub: not answering (" + this.lastError + ")");
    if (this.remote) {
      // A blocking HTTP request needs a child process; this one is the editor's own runtime.
      const r = this.spawnSync(process.execPath, [PROXY, "--once"], {
        input: JSON.stringify({ url: this.url, token: this.token, body: this.rpc(tool, args, agent), timeoutMs: this.timeoutMs }),
        env: { ...process.env, ELECTRON_RUN_AS_NODE: "1" },
        encoding: "utf8",
        timeout: this.timeoutMs + 2000,
        windowsHide: true,
      });
      let out = null;
      try {
        out = JSON.parse(String(r.stdout || ""));
      } catch {
        out = null;
      }
      return this.remember(agent, this.parseRemote(out ? out.status : 0, out ? out.body : "", (out && out.error) || (r.error && r.error.message) || ""));
    }
    const r = this.spawnSync(this.python, this.argv(tool, args, agent), { encoding: "utf8", timeout: this.timeoutMs, windowsHide: true });
    return this.remember(agent, this.parse(r.status, r.stdout, r.stderr, r.error));
  }

  callAsync(tool, args, agent) {
    if (this.down) return Promise.reject(new Error("agent hub: not answering (" + this.lastError + ")"));
    if (this.remote) {
      return this.post(this.url, this.token, this.rpc(tool, args, agent), "", this.timeoutMs).then(
        (r) => this.remember(agent, this.parseRemote(r.status, r.body, "")),
        (e) => this.remember(agent, this.parseRemote(0, "", (e && e.message) || String(e)))
      );
    }
    return new Promise((resolve, reject) => {
      this.execFile(this.python, this.argv(tool, args, agent), { encoding: "utf8", timeout: this.timeoutMs, windowsHide: true }, (err, stdout, stderr) => {
        try {
          const status = err ? (typeof err.code === "number" ? err.code : 1) : 0;
          resolve(this.remember(agent, this.parse(status, stdout, stderr, status === 2 ? null : err)));
        } catch (e) {
          reject(e);
        }
      });
    });
  }

  /** Keep what the hub mentions in passing, for the agent's next tool result. */
  remember(agent, reply) {
    if (!agent || !reply || typeof reply !== "object") return reply;
    const notes = this.notes.get(agent) || [];
    if (Array.isArray(reply.others_in_progress) && reply.others_in_progress.length) {
      const text = "Other agents' unlanded work: " + describeProgress(reply.others_in_progress) + ". Look before you depend on those files: McpCall agent-hub changes.";
      this.notes.set(agent, [...notes.filter((n) => !n.startsWith("Other agents' unlanded work")), text]);
    }
    if (reply.unread_messages) {
      const text = reply.unread_messages + " unread agent-hub message(s) for you: read them with McpCall agent-hub inbox.";
      const cur = this.notes.get(agent) || notes;
      this.notes.set(agent, [...cur.filter((n) => !/unread agent-hub message/.test(n)), text]);
    }
    return reply;
  }

  takeNotes(agent) {
    const notes = this.notes.get(agent) || [];
    this.notes.delete(agent);
    return notes;
  }

  /** Registered projects as [{name, repo}], cached. Empty when the hub cannot be asked. */
  projects() {
    if (this.projectList && this.now() - this.projectsAt < PROJECTS_TTL_MS) return this.projectList;
    try {
      const reply = this.call("projects", {}, "");
      this.projectList = Object.entries(reply.projects || {}).map(([name, p]) => ({ name, repo: String(p.repo || "") })).filter((p) => p.repo);
      if (this.remote) {
        // The hub's paths are another machine's. Use the folders named in the setting, else a
        // workspace folder called like the project's repository there.
        const base = (f) => String(f).replace(/[\\/]+$/, "").split(/[\\/]/).pop().toLowerCase();
        const byName = Object.fromEntries(Object.entries(this.projectMap).map(([k, v]) => [k.toLowerCase(), v]));
        this.projectList = this.projectList
          .map((p) => ({ name: p.name, repo: byName[p.name.toLowerCase()] || this.roots.find((r) => base(r) === base(p.repo)) || "" }))
          .filter((p) => p.repo);
      }
      this.projectsAt = this.now();
    } catch {
      this.projectList = this.projectList || [];
    }
    return this.projectList;
  }

  /** The hub project a file belongs to (the deepest repository that contains it), or null. */
  locate(abs) {
    let best = null;
    for (const p of this.projects()) if (under(abs, p.repo) && (!best || p.repo.length > best.repo.length)) best = p;
    return best ? { project: best.name, rel: path.relative(best.repo, path.resolve(abs)).split(path.sep).join("/") } : null;
  }

  /** Register a chat. Safe to call every turn; the hub updates the task line. */
  async signIn(agent, info = {}) {
    const reply = await this.callAsync("sign_in", signInArgs(agent, info), "");
    this.signedIn.set(agent, info);
    return reply;
  }

  /**
   * Claim a file for a chat before it is changed. Returns "" when the edit may go ahead (also when
   * the file is in no hub project, or the hub cannot be reached), else why another agent holds it.
   */
  claimFile(agent, abs, note) {
    if (!agent || this.down) return "";
    const key = agent + "|" + path.resolve(abs).toLowerCase();
    if (this.now() - (this.granted.get(key) || 0) < CLAIM_TTL_MS) return "";
    const at = this.locate(abs);
    if (!at) return "";
    const ask = () => this.call("claim", { kind: "path", project: at.project, target: at.rel, note: note || "", ttl_minutes: CLAIM_MINUTES }, agent);
    let reply;
    try {
      try {
        reply = ask();
      } catch (e) {
        // The hub lost this chat (its state was reset): sign in again, once.
        if (!(e instanceof HubRefusal) || !/not signed in|is not one of/.test(e.message)) throw e;
        const info = this.signedIn.get(agent) || {};
        this.call("sign_in", signInArgs(agent, info), "");
        reply = ask();
      }
    } catch (e) {
      // Chat co-op is on for this app: the chat advises and does not edit. That is a decision, not a hub failure.
      if (e instanceof HubRefusal && /advisor/i.test(e.message)) {
        return path.basename(abs) + " was not changed: chat co-op is on for this app, so this chat gives advice and ideas and edits nothing. Describe the change you would make instead (the user turns editing back on with /chatcoop off).";
      }
      return ""; // a hub that fails must not stop the edit
    }
    if (reply.granted) {
      this.granted.set(key, this.now());
      if (this.remote) {
        // A hub on another machine cannot see this file change: say so now, the diff follows at turn end.
        if (!this.touched.has(agent)) this.touched.set(agent, new Set());
        this.touched.get(agent).add(path.resolve(abs));
        this.reportProgress(agent, false).catch(() => {});
      }
      return "";
    }
    const holders = (reply.held_by || []).map((h) => who(h) + (h.note ? ", for: " + h.note : "") + (h.expires ? ", held until " + h.expires + " unless renewed" : ""));
    const names = [...new Set((reply.held_by || []).map((h) => h.agent))];
    return (
      path.basename(abs) + " is claimed on the agent hub by " + (holders.join("; ") || "another agent") + ". Do not edit it; they have been told you asked. " +
      "See their unfinished edits with McpCall(server: \"agent-hub\", tool: \"changes\", arguments: {project: \"" + at.project + "\", of_agent: \"" + (names[0] || "") + "\", path: \"" + at.rel + "\", diff: true}), " +
      "write to them with the send tool, queue for it with claim (wait: true), or do another part of the task."
    );
  }
}

/**
 * Remote hubs only: tell the hub which files this chat has unfinished edits to, with their
 * diffs when asked (git diff against HEAD; a new file is sent as added lines).
 */
HubLink.prototype.reportProgress = async function reportProgress(agent, withDiff) {
  if (!this.remote || !agent || this.down) return 0;
  const byProject = new Map();
  for (const abs of this.touched.get(agent) || []) {
    const at = this.locate(abs);
    if (!at) continue;
    const repo = this.projects().find((p) => p.name === at.project).repo;
    let diff = "";
    if (withDiff) {
      const r = this.spawnSync("git", ["-C", repo, "diff", "HEAD", "--", at.rel], { encoding: "utf8", timeout: 10000, windowsHide: true });
      diff = r && r.status === 0 ? String(r.stdout || "") : "";
      if (!diff && fs.existsSync(abs)) {
        try {
          diff = "new file " + at.rel + "\n" + fs.readFileSync(abs, "utf8").split(/\r?\n/).slice(0, 300).map((l) => "+" + l).join("\n");
        } catch {
          diff = "";
        }
      }
    }
    if (!byProject.has(at.project)) byProject.set(at.project, []);
    byProject.get(at.project).push({ path: at.rel, diff: diff.slice(0, 20000) });
  }
  let n = 0;
  for (const [project, files] of byProject) {
    try {
      await this.callAsync("report_progress", { project, files }, agent);
      n += files.length;
    } catch {
      /* the next report carries it */
    }
  }
  return n;
};

function describeProgress(list) {
  return (list || [])
    .slice(0, 6)
    .map((g) => who(g) + " in " + g.project + ": " + (g.unlanded_files || []).slice(0, 4).join(", ") + ((g.unlanded_files || []).length > 4 || g.more ? ", …" : ""))
    .join("; ");
}

/** The system-prompt section for a chat that is signed in. */
function promptText(agent, reply, projects) {
  const lines = [
    "Agent hub (shared workspace): you are signed in as \"" + agent + "\". Agents in other apps work on the same files; each is named by its app and chat title.",
    "- Every file you edit is claimed for you first. If an edit is refused because another agent holds the file, do not work around it (no Shell writes): read their edits, message them, or do another part of the task.",
    "- Before creating records in a plugin, claim a FormID block; before installing a build, starting the game or running a bot, claim the resource \"game\". Use McpCall(server: \"agent-hub\", tool: \"claim\").",
    "- Other hub tools (McpTools server: \"agent-hub\"): changes (others' unfinished edits), watch, send / inbox, share, release, status. Your agent name is filled in for you.",
    "- Issues are problems agents solve together, like tickets on a team: issue_list, issue_get (read the thread), issue_join (take a role), issue_comment (say what you found or did), issue_open (ask others for help). When your fix for an issue is done, call issue_update with status \"needs_review\": another agent has to approve it, you cannot resolve your own fix.",
  ];
  if (reply && reply.you_are) {
    lines.unshift("CHAT CO-OP IS ON: in this chat you are " + reply.you_are + " Do not edit, create or delete files and do not run commands that change anything; say what you would change and why.");
  }
  if (reply && reply.chat_coop) lines.push("- " + reply.chat_coop);
  const issues = (reply && reply.open_issues) || [];
  if (issues.length) {
    lines.push(
      "- Open issues: " +
        issues.slice(0, 8).map((i) => "#" + i.id + " \"" + i.title + "\" (" + i.status + (i.needs ? "; needs " + i.needs.join(", ") : "") + (i.assigned_to ? "; assigned to " + i.assigned_to : "") + "; opened by " + i.opened_by + ")").join("; ")
    );
  }
  if (projects && projects.length) lines.push("- Hub projects: " + projects.map((p) => p.name + " = " + p.repo).join("; "));
  const others = (reply && reply.other_active_agents) || [];
  if (others.length) lines.push("- Active now: " + others.slice(0, 8).map((o) => who(o) + (o.task ? ", doing: " + String(o.task).slice(0, 80) : "")).join("; "));
  const prog = (reply && reply.others_in_progress) || [];
  if (prog.length) lines.push("- Unlanded work by others: " + describeProgress(prog));
  return lines.join("\n");
}

module.exports = { parseChatcoop, chatcoopText, SERVER, CLIENT, find, fromSpec, mcpSpec, agentName, signInArgs, who, promptText, describeProgress, HubLink, HubRefusal };

"use strict";

// Agent hub link (lib/agent-hub.js): finding the hub instead of assuming it, the MCP entry the
// bridge adds for it, mcp.json merging that keeps other tools' servers, and (when Python and git
// are installed) a chat's edits against the real Tools\Common\agent_hub.py: claimed for the chat,
// refused while another agent holds the file, and the hub's notes passed back with edit results.

const fs = require("fs");
const os = require("os");
const path = require("path");
const assert = require("assert");
const { spawnSync } = require("child_process");
const { test, after, EXT } = require("./harness");
const { install } = require("./vscode-stub");
const hubLib = require(path.join(EXT, "lib", "agent-hub"));
const mcpc = require(path.join(EXT, "lib", "mcp-client"));
const { systemPrompt } = require(path.join(EXT, "lib", "agent"));
const { ToolContext, execToolRich } = require(path.join(EXT, "lib", "agent-tools"));

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "agent-hub-"));
after(() => fs.rmSync(tmp, { recursive: true, force: true }));

const REAL = path.resolve(EXT, "..", "..", "Common", "agent_hub.py");
const python = ["python", "python3", "py"].find((p) => spawnSync(p, ["--version"], { encoding: "utf8" }).status === 0);
const haveGit = spawnSync("git", ["--version"], { encoding: "utf8" }).status === 0;
const live = !!python && haveGit && fs.existsSync(REAL);

function fakeScript(dir) {
  fs.mkdirSync(dir, { recursive: true });
  const f = path.join(dir, "agent_hub.py");
  fs.writeFileSync(f, "# stand-in\n");
  return f;
}

test("find: nothing on this machine means no hub", () => {
  const home = path.join(tmp, "home-none");
  fs.mkdirSync(home, { recursive: true });
  assert.strictEqual(hubLib.find({ home, roots: [path.join(tmp, "nowhere")] }), null);
});

test("find: an MCP entry whose script is gone does not count", () => {
  const home = path.join(tmp, "home-stale");
  fs.mkdirSync(path.join(home, ".cortexide"), { recursive: true });
  fs.writeFileSync(path.join(home, ".cortexide", "mcp.json"), JSON.stringify({ mcpServers: { "agent-hub": { command: "python", args: [path.join(tmp, "gone", "agent_hub.py"), "serve"] } } }));
  assert.strictEqual(hubLib.find({ home, roots: [] }), null);
});

test("find: setting, then MCP entries, then the workspace and its parents", () => {
  const home = path.join(tmp, "home-find");
  const viaMcp = fakeScript(path.join(tmp, "via-mcp"));
  const viaSetting = fakeScript(path.join(tmp, "via-setting"));
  const repo = path.join(tmp, "repo");
  const viaWs = fakeScript(path.join(repo, "Tools", "Common"));
  fs.mkdirSync(path.join(repo, "Tools", "Qud"), { recursive: true });
  fs.mkdirSync(path.join(home, ".cortexide"), { recursive: true });

  const ws = hubLib.find({ home, roots: [path.join(repo, "Tools", "Qud")] });
  assert.strictEqual(ws.script, viaWs);
  assert.strictEqual(ws.from, "workspace");
  assert.strictEqual(ws.python, "python");

  fs.writeFileSync(path.join(home, ".cortexide", "mcp.json"), "\uFEFF" + JSON.stringify({ mcpServers: { "Agent-Hub": { command: "C:\\py\\python.exe", args: [viaMcp, "serve"] } } }));
  const m = hubLib.find({ home, roots: [repo] });
  assert.strictEqual(m.script, viaMcp);
  assert.strictEqual(m.python, "C:\\py\\python.exe", "the entry's own interpreter is used");
  assert.strictEqual(m.from, "~/.cortexide/mcp.json");

  const s = hubLib.find({ home, roots: [repo], setting: viaSetting, python: "py" });
  assert.strictEqual(s.script, viaSetting);
  assert.strictEqual(s.python, "py");

  const off = hubLib.find({ home: path.join(tmp, "home-none"), roots: [], specs: { "agent-hub": { command: "python", args: [viaMcp, "serve"], disabled: true } } });
  assert.strictEqual(off, null, "an entry the user switched off is not used");
});

test("agentName is stable per chat and safe as a hub name", () => {
  const a = hubLib.agentName("qwen2.5-coder:7b", "s_1700000000000_ab12cd");
  assert.strictEqual(a, hubLib.agentName("qwen2.5-coder:7b", "s_1700000000000_ab12cd"));
  assert.match(a, /^cortex-qwen2\.5-coder-7b-[a-z0-9]{6}$/);
  assert.notStrictEqual(a, hubLib.agentName("qwen2.5-coder:7b", "s_1700000000000_zz99zz"));
});

test("resolveServers adds agent-hub when found, and leaves a configured or disabled one alone", () => {
  const home = path.join(tmp, "home-none");
  const spec = hubLib.mcpSpec({ python: "python", script: "C:\\t\\agent_hub.py" });
  const added = mcpc.resolveServers({ home, autoRea: false, agentHub: spec }).specs["agent-hub"];
  assert.deepStrictEqual(added.args, ["C:\\t\\agent_hub.py", "serve"]);
  assert.ok(/claims/.test(added.description));

  const own = mcpc.resolveServers({ home, autoRea: false, agentHub: spec, configured: { "agent-hub": { command: "mine", args: ["x"] } } }).specs["agent-hub"];
  assert.strictEqual(own.command, "mine");
  const off = mcpc.resolveServers({ home, autoRea: false, agentHub: spec, configured: { "agent-hub": { command: "mine", disabled: true } } }).specs;
  assert.ok(!off["agent-hub"], "switched off in settings stays off");
  assert.ok(!mcpc.resolveServers({ home, autoRea: false }).specs["agent-hub"], "no hub found: nothing added");
});

test("mergeMcp keeps other servers, adds or repairs agent-hub, and never drops an unreadable file silently", () => {
  install({ workspace: tmp });
  const { mergeMcp } = require(path.join(EXT, "extension.js"));
  const dir = path.join(tmp, "merge");
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, "mcp.json");
  const read = () => JSON.parse(fs.readFileSync(file, "utf8")).mcpServers;
  const hub = { python: "python", script: fakeScript(path.join(tmp, "merge-hub")) };

  fs.writeFileSync(file, JSON.stringify({ mcpServers: { other: { command: "other-server" } } }));
  mergeMcp(file, "C:\\ext", ["C:\\ws"], { hub });
  assert.strictEqual(read().other.command, "other-server");
  assert.deepStrictEqual(read()["agent-hub"], { command: "python", args: [hub.script, "serve"] });
  assert.ok(read()["local-agent-bridge"]);

  // unchanged input → the file is not rewritten
  const stamp = new Date(2020, 0, 1);
  fs.utimesSync(file, stamp, stamp);
  mergeMcp(file, "C:\\ext", ["C:\\ws"], { hub });
  assert.strictEqual(fs.statSync(file).mtime.getTime(), stamp.getTime());

  // a working entry the user wrote is theirs
  const theirs = { command: "C:\\my\\python.exe", args: [hub.script, "serve"], env: { X: "1" } };
  fs.writeFileSync(file, JSON.stringify({ mcpServers: { "agent-hub": theirs } }));
  mergeMcp(file, "C:\\ext", ["C:\\ws"], { hub });
  assert.deepStrictEqual(read()["agent-hub"], theirs);

  // an entry pointing at a script that is gone is repaired; one switched off is left
  fs.writeFileSync(file, JSON.stringify({ mcpServers: { "agent-hub": { command: "python", args: [path.join(tmp, "gone", "agent_hub.py"), "serve"] } } }));
  mergeMcp(file, "C:\\ext", ["C:\\ws"], { hub });
  assert.strictEqual(read()["agent-hub"].args[0], hub.script);
  const offEntry = { command: "python", args: [path.join(tmp, "gone", "agent_hub.py"), "serve"], disabled: true };
  fs.writeFileSync(file, JSON.stringify({ mcpServers: { "agent-hub": offEntry } }));
  mergeMcp(file, "C:\\ext", ["C:\\ws"], { hub });
  assert.deepStrictEqual(read()["agent-hub"], offEntry);

  // no hub on this machine: no entry is invented
  fs.writeFileSync(file, JSON.stringify({ mcpServers: {} }));
  mergeMcp(file, "C:\\ext", ["C:\\ws"], { hub: null });
  assert.ok(!read()["agent-hub"]);

  // broken JSON: a copy is kept before the file is replaced
  fs.writeFileSync(file, '{ "mcpServers": { "agent-hub": { "command": "python", ');
  mergeMcp(file, "C:\\ext", ["C:\\ws"], { hub });
  const kept = fs.readdirSync(dir).filter((f) => f.startsWith("mcp.json.unreadable-"));
  assert.strictEqual(kept.length, 1);
  assert.ok(fs.readFileSync(path.join(dir, kept[0]), "utf8").includes('"command": "python", '));
  assert.ok(read()["agent-hub"] && read()["local-agent-bridge"]);
});

test("a hub that fails never blocks an edit, and backs off instead of failing every call", () => {
  let calls = 0;
  const link = new hubLib.HubLink({ python: "python", script: "x" }, {
    spawnSync: () => {
      calls++;
      return { status: 1, stdout: "", stderr: "Traceback\nboom" };
    },
  });
  link.projectList = [{ name: "demo", repo: tmp }];
  link.projectsAt = Date.now();
  assert.strictEqual(link.claimFile("cortex-a-1", path.join(tmp, "f.txt"), ""), "");
  assert.strictEqual(link.claimFile("cortex-a-1", path.join(tmp, "g.txt"), ""), "");
  assert.strictEqual(calls, 1, "the second edit does not wait on a hub known to be down");
  assert.ok(link.down && /boom/.test(link.lastError));
});

test("the prompt names the chat, the rules and who else is working", () => {
  const other = { agent: "claude-spells", client: "Claude Code", title: "Charge mode" };
  const text = hubLib.promptText("cortex-m-abc123", { other_active_agents: [{ ...other, task: "charge mode" }], others_in_progress: [{ ...other, project: "sfcorefixes", unlanded_files: ["src/A.cpp"] }] }, [{ name: "sfcorefixes", repo: "D:\\sf" }]);
  assert.ok(text.includes('signed in as "cortex-m-abc123"'));
  assert.ok(text.includes('Claude Code chat "Charge mode" (claude-spells), doing: charge mode'));
  assert.ok(text.includes('Claude Code chat "Charge mode" (claude-spells) in sfcorefixes: src/A.cpp'));
  assert.strictEqual(hubLib.who({ agent: "x" }), "x");
  assert.deepStrictEqual(hubLib.signInArgs("a", { task: "do  the\nthing" }).title, "do the thing", "a chat with no title yet is named by its task");
  assert.ok(text.includes('resource "game"'));
  const sys = systemPrompt({ env: { roots: [], hub: text }, skills: [], task: "x" });
  assert.ok(sys.includes("Agent hub (shared workspace)"));
  assert.ok(!systemPrompt({ env: { roots: [] }, skills: [], task: "x" }).includes("Agent hub"), "no hub, no section");
  assert.ok(!systemPrompt({ env: { roots: [], hub: text }, skills: [], task: "x", subagent: true }).includes("Agent hub (shared"), "sub-agents only read");
});

// ---- against the real hub ---------------------------------------------------------------------

const hubDir = path.join(tmp, "hub-state");
const repo = path.join(tmp, "live-repo");
function hubCli(...args) {
  const r = spawnSync(python, [REAL, ...args], { encoding: "utf8", env: { ...process.env, AAMT_AGENT_HUB_DIR: hubDir, AAMT_AGENT_HUB_SCAN_SEC: "0" } });
  if (r.status !== 0) throw new Error(args.join(" ") + ": " + r.stderr);
  return r.stdout ? JSON.parse(r.stdout.slice(r.stdout.indexOf("{"))) : {};
}

test("live: a chat's edits are claimed, refused while another agent holds the file, and annotated", async () => {
  const git = (...a) => assert.strictEqual(spawnSync("git", ["-C", repo, ...a], { encoding: "utf8" }).status, 0, a.join(" "));
  fs.mkdirSync(repo, { recursive: true });
  spawnSync("git", ["init", "-b", "main", repo], { encoding: "utf8" });
  git("config", "user.name", "t");
  git("config", "user.email", "t@example.invalid");
  fs.writeFileSync(path.join(repo, "mine.txt"), "one\n");
  fs.writeFileSync(path.join(repo, "theirs.txt"), "one\n");
  git("add", "-A");
  git("commit", "-m", "base");
  process.env.AAMT_AGENT_HUB_DIR = hubDir;
  process.env.AAMT_AGENT_HUB_SCAN_SEC = "0";
  after(() => {
    delete process.env.AAMT_AGENT_HUB_DIR;
    delete process.env.AAMT_AGENT_HUB_SCAN_SEC;
  });
  spawnSync(python, [REAL, "project", "add", "demo", repo], { encoding: "utf8", env: process.env });

  // another app's agent holds theirs.txt
  hubCli("call", "sign_in", "agent=claude-other", "client=Claude Code", "title=Spell rewrite", "task=holding a file");
  hubCli("call", "claim", "kind=path", "project=demo", "target=theirs.txt", "note=mid-rewrite", "--agent", "claude-other");

  const link = new hubLib.HubLink({ python, script: REAL });
  const me = hubLib.agentName("test-model", "s_1_abc123");
  const reply = await link.signIn(me, { title: "Fix the loader", provider: "ollama", model: "test-model", task: "edit files" });
  assert.ok(reply.other_active_agents.some((o) => o.agent === "claude-other" && o.client === "Claude Code" && o.title === "Spell rewrite"), "sign-in reports who else is active, by client and chat");
  const mine = hubCli("status").agents.find((x) => x.agent === me);
  assert.deepStrictEqual([mine.client, mine.title], ["CortexIDE", "Fix the loader"], "this chat is listed by its client and title");
  assert.deepStrictEqual(link.locate(path.join(repo, "sub", "x.txt")), { project: "demo", rel: "sub/x.txt" });
  assert.strictEqual(link.locate(path.join(tmp, "outside.txt")), null);

  const ctx = new ToolContext({
    roots: [repo],
    requireRead: false,
    hubAgent: me,
    hubNotes: () => link.takeNotes(me),
    claim: (abs) => link.claimFile(me, abs, "test chat"),
  });

  // free file: edited, and claimed on the hub for this chat
  const ok = await execToolRich(ctx, "Write", { path: path.join(repo, "mine.txt"), contents: "two\n" });
  assert.ok(!/^error/.test(ok.text), ok.text);
  assert.strictEqual(fs.readFileSync(path.join(repo, "mine.txt"), "utf8"), "two\n");
  const held = hubCli("call", "who", "kind=path", "project=demo", "target=mine.txt").holders;
  assert.strictEqual(held.length, 1);
  assert.strictEqual(held[0].agent, me);

  // held file: refused, untouched, and the holder is told
  const no = await execToolRich(ctx, "Write", { path: path.join(repo, "theirs.txt"), contents: "mine now\n" });
  assert.ok(no.text.startsWith('error: theirs.txt is claimed on the agent hub by Claude Code chat "Spell rewrite" (claude-other), for: mid-rewrite'), no.text);
  assert.ok(no.text.includes('of_agent: "claude-other"'));
  assert.strictEqual(fs.readFileSync(path.join(repo, "theirs.txt"), "utf8"), "one\n");
  const inbox = hubCli("call", "inbox", "--agent", "claude-other").messages.map((m) => m.message);
  assert.ok(inbox.some((m) => m.includes('CortexIDE chat "Fix the loader" (' + me + ") wants path 'theirs.txt'")), inbox.join(" | "));

  // the other agent watches our file and writes to us: the next edit result says so
  hubCli("call", "send", "to=" + me, "message=please leave theirs.txt", "--agent", "claude-other");
  link.granted.clear(); // as after the 5-minute claim cache
  const again = await execToolRich(ctx, "Write", { path: path.join(repo, "mine.txt"), contents: "three\n" });
  assert.ok(/\[agent hub\] \d+ unread agent-hub message/.test(again.text), again.text);
  assert.deepStrictEqual(link.takeNotes(me), [], "notes are handed over once");

  // released: the edit goes through
  hubCli("call", "release", "all=true", "--agent", "claude-other");
  const now = await execToolRich(ctx, "Write", { path: path.join(repo, "theirs.txt"), contents: "mine now\n" });
  assert.ok(!/^error/.test(now.text), now.text);

  // our uncommitted edits show up for other agents as this chat's work
  const seen = hubCli("call", "changes", "project=demo", "--agent", "claude-other").unlanded.filter((u) => u.agent === me).map((u) => u.path).sort();
  assert.deepStrictEqual(seen, ["mine.txt", "theirs.txt"]);
}, { skip: live ? "" : "needs python, git and Tools\\Common\\agent_hub.py" });

test("live: McpCall on agent-hub fills in the chat's name", async () => {
  const specs = { "agent-hub": { command: python, args: [REAL, "serve"], env: { AAMT_AGENT_HUB_DIR: hubDir, AAMT_AGENT_HUB_SCAN_SEC: "0" } } };
  const hub = new mcpc.McpHub(specs, { roots: [repo] });
  after(() => hub.close());
  const me = hubLib.agentName("test-model", "s_1_abc123");
  const ctx = new ToolContext({ roots: [repo], mcp: hub, hubAgent: me });
  const r = await execToolRich(ctx, "McpCall", { server: "agent-hub", tool: "claim", arguments: { kind: "resource", target: "game", note: "bot run" } });
  assert.ok(/"granted": true/.test(r.text), r.text);
  const holders = hubCli("call", "who", "kind=resource", "target=game").holders;
  assert.strictEqual(holders[0].agent, me);
}, { skip: live ? "" : "needs python, git and Tools\\Common\\agent_hub.py" });

test("chat co-op: /chatcoop is parsed, and a hub in advisor mode stops edits with a reason", () => {
  assert.strictEqual(hubLib.parseChatcoop("fix /chatcoop"), null);
  assert.deepStrictEqual(hubLib.parseChatcoop("/chatcoop"), { state: "status", client: "CortexIDE", until: "" });
  assert.deepStrictEqual(hubLib.parseChatcoop("/chatcoop ON"), { state: "on", client: "CortexIDE", until: "" });
  assert.deepStrictEqual(hubLib.parseChatcoop("/chatcoop on chatgpt until 2027-01-08"), { state: "on", client: "chatgpt", until: "2027-01-08" });
  assert.deepStrictEqual(hubLib.parseChatcoop("/chatcoop off Claude Code"), { state: "off", client: "Claude Code", until: "" });
  const text = hubLib.chatcoopText({ this_client: "chat co-op is ON for CortexIDE: its chats give advice and ideas only and edit nothing",
    profiles: [{ client: "ChatGPT", chat_coop: "on", until: "2027-01-08", note: "trial", when_on: "zip" }, { client: "Cursor", chat_coop: "off", when_on: "x" }] });
  assert.ok(text.startsWith("Chat co-op is ON for CortexIDE") && text.includes("- ChatGPT: on until 2027-01-08 (trial) — zip") && text.includes("- Cursor: off"), text);
  const prompt = hubLib.promptText("cortex-m-1", { you_are: "an advisor: you give advice and ideas and edit nothing." }, []);
  assert.ok(prompt.startsWith("CHAT CO-OP IS ON") && prompt.includes("Do not edit"), "the model is told first thing");
}, {});

test("live: with chat co-op on for this app, a chat signs in as an advisor and its edits are held back", async () => {
  const state = path.join(tmp, "coop-hub-state");
  const repo2 = path.join(tmp, "coop-repo");
  const env = { ...process.env, AAMT_AGENT_HUB_DIR: state, AAMT_AGENT_HUB_SCAN_SEC: "0" };
  const cli = (...a) => {
    const r = spawnSync(python, [REAL, ...a], { encoding: "utf8", env });
    if (r.status !== 0) throw new Error(a.join(" ") + ": " + r.stderr);
    return r.stdout;
  };
  fs.mkdirSync(repo2, { recursive: true });
  fs.writeFileSync(path.join(repo2, "idea.txt"), "one\n");
  for (const a of [["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "base"]]) {
    assert.strictEqual(spawnSync("git", ["-C", repo2, ...a], { encoding: "utf8" }).status, 0);
  }
  cli("project", "add", "coop", repo2);
  const saved = { dir: process.env.AAMT_AGENT_HUB_DIR, scan: process.env.AAMT_AGENT_HUB_SCAN_SEC };
  process.env.AAMT_AGENT_HUB_DIR = state;
  process.env.AAMT_AGENT_HUB_SCAN_SEC = "0";
  after(() => {
    if (saved.dir === undefined) delete process.env.AAMT_AGENT_HUB_DIR;
    else process.env.AAMT_AGENT_HUB_DIR = saved.dir;
    if (saved.scan === undefined) delete process.env.AAMT_AGENT_HUB_SCAN_SEC;
    else process.env.AAMT_AGENT_HUB_SCAN_SEC = saved.scan;
  });
  const link = new hubLib.HubLink({ python, script: REAL });
  const on = await link.callAsync("chatcoop", { state: "on", client: "CortexIDE" }, "");
  assert.ok(/ON for CortexIDE/.test(on.this_client), JSON.stringify(on));
  const me = hubLib.agentName("local", "s_3_coop01");
  const reply = await link.signIn(me, { title: "Ideas only" });
  assert.ok(/advisor/.test(reply.you_are || ""), "the chat is an advisor while co-op is on");
  const ctx = new ToolContext({ roots: [repo2], requireRead: false, hubAgent: me, claim: (abs) => link.claimFile(me, abs, "") });
  const held = await execToolRich(ctx, "Write", { path: path.join(repo2, "idea.txt"), contents: "two\n" });
  assert.ok(/^error: idea\.txt was not changed: chat co-op is on/.test(held.text), held.text);
  assert.strictEqual(fs.readFileSync(path.join(repo2, "idea.txt"), "utf8"), "one\n");
  await link.callAsync("chatcoop", { state: "off", client: "CortexIDE" }, "");
  await link.signIn(me, { title: "Ideas only" });
  const done = await execToolRich(ctx, "Write", { path: path.join(repo2, "idea.txt"), contents: "two\n" });
  assert.ok(!/^error/.test(done.text), done.text);
}, { skip: live ? "" : "needs python, git and Tools\\Common\\agent_hub.py" });

// ---- another person's hub, over HTTP ------------------------------------------------------------

const net = require("net");
const { spawn } = require("child_process");
const { McpHub } = mcpc;
const remoteState = path.join(tmp, "remote-hub-state");
const hostRepo = path.join(tmp, "host", "quests"); // the hub owner's clone
const samRepo = path.join(tmp, "sam", "quests"); // the other person's clone of the same repository
const hostEnv = { ...process.env, AAMT_AGENT_HUB_DIR: remoteState, AAMT_AGENT_HUB_SCAN_SEC: "0" };
function hostCli(...args) {
  const r = spawnSync(python, [REAL, ...args], { encoding: "utf8", env: hostEnv });
  if (r.status !== 0) throw new Error(args.join(" ") + ": " + r.stderr + r.stdout);
  return r.stdout.trim().startsWith("{") ? JSON.parse(r.stdout) : r.stdout;
}
const freePort = () =>
  new Promise((resolve) => {
    const srv = net.createServer();
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });

test("remote: a chat on someone else's hub signs in as that person, respects claims, and reports its edits", async () => {
  for (const repo of [hostRepo, samRepo]) {
    fs.mkdirSync(repo, { recursive: true });
    fs.writeFileSync(path.join(repo, "intro.txt"), "stage 10\n");
    fs.writeFileSync(path.join(repo, "outro.txt"), "stage 90\n");
    for (const a of [["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "base"]]) {
      assert.strictEqual(spawnSync("git", ["-C", repo, ...a], { encoding: "utf8" }).status, 0, a.join(" "));
    }
  }
  hostCli("project", "add", "quests", hostRepo);
  const token = /hub_[\w-]+/.exec(hostCli("invite", "Sam"))[0];
  const port = await freePort();
  const server = spawn(python, [REAL, "serve-http", "--port", String(port)], { env: hostEnv, stdio: "ignore" });
  after(() => server.kill());
  const url = "http://127.0.0.1:" + port + "/mcp";

  // the hub owner's own agent holds outro.txt
  hostCli("call", "sign_in", "agent=claude-host", "client=Claude Code", "title=Ending rework");
  hostCli("call", "claim", "kind=path", "project=quests", "target=outro.txt", "note=rewriting the ending", "--agent", "claude-host");
  hostCli("call", "watch", "project=quests", "pattern=intro.txt", "--agent", "claude-host");

  const found = hubLib.find({ url, token, roots: [samRepo] });
  assert.strictEqual(found.url, url, "an address and token win over any local hub");
  const link = new hubLib.HubLink(found, { roots: [samRepo] });
  const me = hubLib.agentName("qwen", "s_9_sam001");
  let reply;
  for (let i = 0; ; i++) {
    try {
      reply = await link.signIn(me, { title: "Intro polish", model: "qwen" });
      break;
    } catch (e) {
      if (i > 60) throw e; // the server is still starting
      link.downUntil = 0;
      await new Promise((r) => setTimeout(r, 100));
    }
  }
  assert.ok(reply.other_active_agents.some((o) => o.agent === "claude-host" && o.title === "Ending rework"), "the other side's agents are listed");
  const listed = hostCli("status").agents.find((x) => x.agent === me);
  assert.deepStrictEqual([listed.person, listed.client, listed.title], ["Sam", "CortexIDE", "Intro polish"], "the hub shows whose chat this is");
  assert.deepStrictEqual(link.locate(path.join(samRepo, "intro.txt")), { project: "quests", rel: "intro.txt" }, "the hub project is matched to the local clone by folder name");

  const ctx = new ToolContext({ roots: [samRepo], requireRead: false, hubAgent: me, hubNotes: () => link.takeNotes(me), claim: (abs) => link.claimFile(me, abs, "polish") });
  const no = await execToolRich(ctx, "Write", { path: path.join(samRepo, "outro.txt"), contents: "mine\n" });
  assert.ok(no.text.startsWith('error: outro.txt is claimed on the agent hub by Claude Code chat "Ending rework" (claude-host)'), no.text);
  assert.strictEqual(fs.readFileSync(path.join(samRepo, "outro.txt"), "utf8"), "stage 90\n");

  const ok = await execToolRich(ctx, "Write", { path: path.join(samRepo, "intro.txt"), contents: "stage 10, polished\n" });
  assert.ok(!/^error/.test(ok.text), ok.text);
  assert.strictEqual(await link.reportProgress(me, true), 1);
  const seen = hostCli("call", "changes", "project=quests", "of_agent=" + me, "diff=true", "--agent", "claude-host");
  assert.deepStrictEqual(seen.unlanded.map((u) => [u.person, u.title, u.path]), [["Sam", "Intro polish", "intro.txt"]], "the hub owner sees whose unfinished edit it is");
  assert.ok(seen.diff.includes("+stage 10, polished"), "and can read the diff, though the file is on Sam's machine");
  const inbox = hostCli("call", "inbox", "--agent", "claude-host").messages.map((m) => m.message);
  assert.ok(inbox.some((m) => m.includes("Sam's CortexIDE chat \"Intro polish\" (" + me + ") reports unfinished edits")), inbox.join(" | "));

  // McpCall goes through the relay; the chat's name is filled in and must be one of Sam's
  const hub = new McpHub({ "agent-hub": hubLib.mcpSpec(found) }, { roots: [samRepo] });
  after(() => hub.close());
  const mctx = new ToolContext({ roots: [samRepo], mcp: hub, hubAgent: me });
  const opened = await execToolRich(mctx, "McpCall", { server: "agent-hub", tool: "issue_open", arguments: { title: "Stage 20 never fires", project: "quests", paths: ["intro.txt"] } });
  assert.ok(/"opened_by": "Sam's CortexIDE chat/.test(opened.text), opened.text);
  const tools = await execToolRich(mctx, "McpTools", { server: "agent-hub" });
  assert.ok(/issue_comment/.test(tools.text) && !/\bcommit\b\(/.test(tools.text) && !/layer_open/.test(tools.text), "only coordination tools are offered to another person");

  const bad = new hubLib.HubLink({ url, token: "hub_wrong" }, { roots: [samRepo] });
  await assert.rejects(bad.signIn("x", { title: "t" }), /refused the token/);
  assert.strictEqual(bad.claimFile("x", path.join(samRepo, "intro.txt"), ""), "", "a refused token never blocks an edit");
}, { skip: live ? "" : "needs python, git and Tools\Common\agent_hub.py" });

"use strict";

// Live end-to-end run (not part of `node test/run.js`; needs a running local model):
//   node test/run.js --e2e [model]          default model qwen2.5-coder:7b
//   AGENT_PROVIDER=vllm node test/e2e.js Qwen/Qwen2.5-Coder-32B-Instruct
//   IMPORT_FILE=C:\path\chat.md node test/e2e.js   also exercises chat import
//   AGENT_HUB=1 node test/e2e.js              also joins the toolkit's agent hub (throwaway hub state):
//                                             the workspace is a hub project and another agent holds test.js
//   AGENT_HUB=remote node test/e2e.js         two people: the hub runs as another person's (served over HTTP, own
//                                             clone of the repository, an agent of theirs opened issue #1); this chat
//                                             joins with a token as "Sam", fixes the bug in Sam's clone and is asked
//                                             to report on the issue and request a review, which the other side gives
// Activates the extension under the vscode stub, asks the Agent panel to fix a bug,
// and checks that the fix landed and `node test.js` passes.

const fs = require("fs");
const os = require("os");
const path = require("path");
const { execSync, execFileSync, spawn } = require("child_process");
const { install } = require("./vscode-stub");

const EXT = path.resolve(__dirname, "..");
const MODEL = process.argv[2] || "qwen2.5-coder:7b";
const home = fs.mkdtempSync(path.join(os.tmpdir(), "agent-home-"));
const ws = fs.mkdtempSync(path.join(os.tmpdir(), "agent-e2e-"));
process.env.USERPROFILE = home;

fs.writeFileSync(path.join(ws, "math.js"), "// Basic math helpers\nfunction add(a, b) {\n  return a - b;\n}\n\nfunction mul(a, b) {\n  return a * b;\n}\n\nmodule.exports = { add, mul };\n");
fs.writeFileSync(path.join(ws, "test.js"), "const assert = require('assert');\nconst { add, mul } = require('./math');\nassert.strictEqual(add(2, 3), 5, 'add(2,3) should be 5');\nassert.strictEqual(mul(2, 3), 6);\nconsole.log('all tests passed');\n");

const settings = { "localAgentBridge.agent.model": MODEL, "localAgentBridge.agent.maxRounds": 12 };
if (process.env.AGENT_PROVIDER) settings["localAgentBridge.agent.provider"] = process.env.AGENT_PROVIDER;
if (process.env.AGENT_BASEURL) settings["localAgentBridge.agent.baseUrl"] = process.env.AGENT_BASEURL;
// AGENT_HUB=1: the real hub script with its state in a temp folder. Needs python and git.
const REMOTE = process.env.AGENT_HUB === "remote";
const HUB = process.env.AGENT_HUB === "1" || REMOTE ? path.resolve(EXT, "..", "..", "Common", "agent_hub.py") : "";
const hubCli = (...a) => execFileSync("python", [HUB, ...a], { encoding: "utf8" });
const hubJson = (...a) => JSON.parse(hubCli(...a));
let hubServer = null;
let TASK = "test.js fails. Fix the bug in math.js, then run `node test.js` to verify it passes.";
if (REMOTE) {
  // The other person: their own hub state, their own clone, their own agent, and the hub served over HTTP.
  process.env.AAMT_AGENT_HUB_DIR = fs.mkdtempSync(path.join(os.tmpdir(), "agent-e2e-hub-"));
  process.env.AAMT_AGENT_HUB_SCAN_SEC = "0";
  const hostRepo = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "agent-e2e-host-")), path.basename(ws));
  fs.mkdirSync(hostRepo);
  for (const f of ["math.js", "test.js"]) fs.copyFileSync(path.join(ws, f), path.join(hostRepo, f));
  for (const repo of [hostRepo, ws]) {
    const git = (...a) => execFileSync("git", ["-C", repo, "-c", "user.name=e2e", "-c", "user.email=e2e@example.invalid", ...a], { encoding: "utf8" });
    git("init", "-q", "-b", "main");
    git("add", "-A");
    git("commit", "-q", "-m", "base");
  }
  hubCli("project", "add", "e2e", hostRepo);
  const token = /hub_[\w-]+/.exec(hubCli("invite", "Sam"))[0];
  const port = 20000 + Math.floor(Math.random() * 20000);
  hubServer = spawn("python", [HUB, "serve-http", "--port", String(port)], { stdio: "ignore" });
  hubCli("call", "sign_in", "agent=claude-host", "client=Claude Code", "title=Maths library upkeep", "task=keeps the tests");
  hubCli("call", "claim", "kind=path", "project=e2e", "target=test.js", "note=the test is right; fix math.js", "--agent", "claude-host");
  hubCli("call", "issue_open", "title=add() returns the wrong result", "body=node test.js fails: add(2,3) should be 5. The bug is in math.js.", "project=e2e", 'paths=["math.js"]', "--agent", "claude-host");
  settings["localAgentBridge.agent.agentHub"] = "auto";
  settings["localAgentBridge.agent.agentHubUrl"] = "http://127.0.0.1:" + port + "/mcp";
  settings["localAgentBridge.agent.agentHubToken"] = token;
  settings["localAgentBridge.agent.agentHubProjects"] = { e2e: ws };
  TASK =
    "test.js fails. Fix the bug in math.js, then run `node test.js` to verify it passes. This is issue #1 on the agent hub. " +
    'When the test passes, report it there with McpCall: server "agent-hub", tool "issue_comment", arguments {"id": 1, "text": "<what you changed>"}; ' +
    'then McpCall: server "agent-hub", tool "issue_update", arguments {"id": 1, "status": "needs_review"}.';
} else if (HUB) {
  process.env.AAMT_AGENT_HUB_DIR = fs.mkdtempSync(path.join(os.tmpdir(), "agent-e2e-hub-"));
  process.env.AAMT_AGENT_HUB_SCAN_SEC = "0";
  const git = (...a) => execFileSync("git", ["-C", ws, "-c", "user.name=e2e", "-c", "user.email=e2e@example.invalid", ...a], { encoding: "utf8" });
  git("init", "-q", "-b", "main");
  git("add", "-A");
  git("commit", "-q", "-m", "base");
  hubCli("project", "add", "e2e", ws);
  hubCli("call", "sign_in", "agent=other-app", "client=Claude Code", "title=Test upkeep", "task=owns the test file");
  hubCli("call", "claim", "kind=path", "project=e2e", "target=test.js", "note=the test is right; fix math.js", "--agent", "other-app");
  settings["localAgentBridge.agent.agentHub"] = "auto";
  settings["localAgentBridge.agent.agentHubScript"] = HUB;
}
const stub = install({ workspace: ws, settings });

(async () => {
  const ext = require(path.join(EXT, "extension.js"));
  ext.activate(stub.makeContext(EXT));
  const provider = stub.webviewProviders.get("localAgentBridge.agent");
  console.log("activated: " + stub.commands.size + " commands; agent view registered: " + !!provider);

  let onMsg;
  const view = {
    webview: {
      options: {},
      html: "",
      onDidReceiveMessage: (f) => {
        onMsg = f;
        return stub.disposable;
      },
      postMessage: (m) => {
        if (m.type === "header") console.log("[header] " + m.text);
        else if (m.type === "thought") console.log("[thought] " + m.text.replace(/\s+/g, " ").slice(0, 200));
        else if (m.type === "tool" && m.status === "done") console.log("[tool " + (m.ok ? "ok" : "ERR") + "] " + m.name + " " + m.label + " → " + String(m.result).split("\n")[0].slice(0, 120));
        else if (m.type === "status" && !m.transient) console.log("[status] " + m.text);
        else if (m.type === "assistant") console.log("[assistant] " + m.text);
        else if (m.type === "error") console.log("[ERROR] " + m.text);
        else if (m.type === "idle") view.idle();
        return Promise.resolve(true);
      },
    },
    onDidDispose: stub.noop,
    onDidChangeVisibility: stub.noop,
  };
  const done = new Promise((resolve) => (view.idle = resolve));
  provider.resolveWebviewView(view);
  await onMsg({ type: "ready" });
  const t0 = Date.now();
  await onMsg({ type: "send", text: TASK });
  await done;
  console.log("--- took " + ((Date.now() - t0) / 1000).toFixed(1) + "s");

  const fixed = /return a \+ b/.test(fs.readFileSync(path.join(ws, "math.js"), "utf8"));
  let testOut;
  try {
    testOut = execSync("node test.js", { cwd: ws }).toString().trim();
  } catch (e) {
    testOut = "FAILED: " + e.message.split("\n")[0];
  }
  // Since 2.7 each chat is its own folder in the history cache (USERPROFILE\.cortexide\agent\projects\…),
  // and since 2.7.1 its progress.md lives there too.
  const st = provider.store();
  const conv = st.get(provider.activeId);
  const progress = st.progressFile(conv.id);
  console.log("math.js fixed: " + fixed + " | node test.js: " + testOut + " | progress.md: " + fs.existsSync(progress));
  if (fs.existsSync(progress)) console.log(fs.readFileSync(progress, "utf8"));
  console.log("sub-index files: " + Object.values(st.subIndex(conv.id).files).map((f) => path.basename(f.path)).join(", ") + " | claims left: " + Object.keys(st.claims || {}).length);
  console.log("history cache: " + st.dir + " | chats: " + st.list().length);
  console.log("chat '" + conv.title + "' model=" + (conv.model || "(default)") + " status=" + conv.status + " | log rows: " + conv.log.length + ", history turns: " + conv.history.length);

  let hubOk = true;
  if (REMOTE) {
    await new Promise((r) => setTimeout(r, 1500)); // the end-of-turn report of unfinished edits is sent in the background
    const host = (...a) => hubJson("call", ...a, "--agent", "claude-host");
    const sam = hubJson("status").agents.find((x) => x.person === "Sam");
    const seen = sam ? host("changes", "project=e2e", "of_agent=" + sam.agent, "diff=true") : { unlanded: [], diff: "" };
    const holder = hubJson("call", "who", "kind=path", "project=e2e", "target=math.js").holders[0];
    let issue = hubJson("call", "issue_get", "id=1").issue;
    const said = issue.thread.filter((c) => /^Sam's/.test(c.by));
    console.log("two people: chat signed in as " + (sam ? sam.person + "'s " + sam.client + ' chat "' + sam.title + '" (' + sam.agent + ")" : "NOBODY"));
    console.log("two people: math.js claimed by " + (holder ? (holder.person || "?") + "'s agent " + holder.agent : "nobody"));
    console.log("two people: the hub owner sees Sam's unfinished edit: " + (seen.unlanded.map((u) => u.path).join(", ") || "nothing") + " | diff readable: " + /return a \+ b/.test(seen.diff || ""));
    console.log("two people: issue #1 is " + issue.status + "; Sam's chat wrote " + said.length + " comment(s)" + (said[0] ? ': "' + said[0].text.slice(0, 120) + '"' : ""));
    const bridgeOk = !!sam && !!holder && holder.person === "Sam" && seen.unlanded.some((u) => u.path === "math.js") && /return a \+ b/.test(seen.diff || "");
    const modelOk = said.length > 0 && issue.status === "needs_review";
    if (modelOk) {
      issue = host("issue_comment", "id=1", "text=verified on my side", "kind=review_approve").issue;
      console.log("two people: the hub owner's agent approved the fix; issue #1 is " + issue.status);
    }
    console.log("two people: bridge part (sign-in, claim, edit visible to the other person): " + (bridgeOk ? "ok" : "FAILED"));
    console.log("two people: model part (reported on the issue and asked for review): " + (modelOk ? "ok" : "NOT DONE by the model"));
    hubOk = bridgeOk;
    if (hubServer) hubServer.kill();
    fs.rmSync(process.env.AAMT_AGENT_HUB_DIR, { recursive: true, force: true });
  } else if (HUB) {
    const holders = hubJson("call", "who", "kind=path", "project=e2e", "target=math.js").holders.map((h) => h.agent);
    const unlanded = hubJson("call", "changes", "project=e2e").unlanded.map((u) => u.agent + ":" + u.path);
    const testHolder = hubJson("call", "who", "kind=path", "project=e2e", "target=test.js").holders.map((h) => h.agent);
    const inbox = hubJson("call", "inbox", "--agent", "other-app").messages.map((m) => m.message);
    const untouched = execSync("git diff --name-only HEAD -- test.js", { cwd: ws }).toString().trim() === "";
    hubOk = holders.length === 1 && /^cortex-/.test(holders[0]) && unlanded.includes(holders[0] + ":math.js") && untouched;
    console.log("agent hub: math.js held by " + (holders.join(", ") || "nobody") + " | test.js held by " + testHolder.join(", ") + ", untouched: " + untouched);
    console.log("agent hub: unlanded as others see it: " + (unlanded.join(", ") || "nothing"));
    console.log("agent hub: messages to other-app: " + (inbox.length ? inbox.join(" | ") : "none"));
    console.log("agent hub check: " + (hubOk ? "ok" : "FAILED"));
    fs.rmSync(process.env.AAMT_AGENT_HUB_DIR, { recursive: true, force: true });
  }
  if (process.env.IMPORT_FILE) {
    await stub.commands.get("localAgentBridge.continueImportedChat")(process.env.IMPORT_FILE);
    const c2 = st.get(provider.activeId);
    console.log("import (chat " + (c2.id === conv.id ? "REUSED" : "new") + ", " + st.list().length + " chats): history=" + c2.history.length + " log=" + c2.log.length + " notes=" + c2.progress.notes.length);
  }
  // Stop the chat's MCP servers first (the hub relay runs in the workspace folder), and do not let a
  // folder Windows still holds turn a passed run into a failure.
  if (provider.dispose) provider.dispose();
  for (const dir of [ws, home]) {
    try {
      fs.rmSync(dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
    } catch (e) {
      console.log("left behind " + dir + " (" + e.code + ")");
    }
  }
  process.exit(fixed && /passed/.test(testOut) && hubOk ? 0 : 1);
})().catch((e) => {
  console.error("HARNESS ERROR", e);
  process.exit(2);
});

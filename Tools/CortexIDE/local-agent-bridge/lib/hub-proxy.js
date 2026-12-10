"use strict";

// Talks to an agent hub on another machine (python agent_hub.py serve-http there) for a person
// who joins someone else's hub with a token.
//
//   node hub-proxy.js            MCP stdio server that relays every message to the hub's /mcp
//                                (the agent's McpTools / McpCall only start stdio servers)
//   node hub-proxy.js --once     one request: reads {url, token, body} on stdin, prints {status, body}
//                                (the bridge's file-claim check is synchronous, so it runs this)
//
// Relay mode reads AGENT_HUB_URL and AGENT_HUB_TOKEN from the environment.

const http = require("http");
const https = require("https");

/**
 * POST one JSON-RPC message (or batch) to a hub.
 * @returns {Promise<{status:number, body:string, sid:string}>}
 */
function post(url, token, body, sid, timeoutMs = 8000) {
  return new Promise((resolve, reject) => {
    let u;
    try {
      u = new URL(url);
    } catch {
      return reject(new Error("the hub address is not a URL: " + url));
    }
    const data = Buffer.from(JSON.stringify(body), "utf8");
    const headers = { "Content-Type": "application/json", Accept: "application/json, text/event-stream", "Content-Length": data.length };
    if (token) headers.Authorization = "Bearer " + token;
    if (sid) headers["Mcp-Session-Id"] = sid;
    const req = (u.protocol === "https:" ? https : http).request(u, { method: "POST", headers, timeout: timeoutMs }, (res) => {
      const chunks = [];
      res.on("data", (c) => chunks.push(c));
      res.on("end", () => resolve({ status: res.statusCode || 0, body: Buffer.concat(chunks).toString("utf8"), sid: String(res.headers["mcp-session-id"] || sid || "") }));
    });
    req.on("timeout", () => req.destroy(new Error("the hub did not answer in " + Math.round(timeoutMs / 1000) + " s")));
    req.on("error", reject);
    req.end(data);
  });
}

function readStdin() {
  return new Promise((resolve) => {
    const chunks = [];
    process.stdin.on("data", (c) => chunks.push(c));
    process.stdin.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
  });
}

async function once() {
  let out;
  try {
    const { url, token, body, timeoutMs } = JSON.parse(await readStdin());
    const r = await post(url, token, body, "", timeoutMs);
    out = { status: r.status, body: r.body };
  } catch (e) {
    out = { status: 0, error: String((e && e.message) || e) };
  }
  process.stdout.write(JSON.stringify(out));
}

function relay() {
  const url = process.env.AGENT_HUB_URL || "";
  const token = process.env.AGENT_HUB_TOKEN || "";
  let sid = "";
  let buf = "";
  let chain = Promise.resolve();
  const send = (m) => process.stdout.write(JSON.stringify(m) + "\n");
  const handle = async (line) => {
    let msg;
    try {
      msg = JSON.parse(line);
    } catch {
      return;
    }
    try {
      const r = await post(url, token, msg, sid, 60000);
      sid = r.sid || sid;
      if (r.status === 202 || !r.body) return; // a notification
      if (r.status !== 200) throw new Error(r.status === 401 ? "the hub refused the token" : "the hub answered HTTP " + r.status);
      send(JSON.parse(r.body));
    } catch (e) {
      if (msg && msg.id != null) send({ jsonrpc: "2.0", id: msg.id, error: { code: -32000, message: "agent hub: " + String((e && e.message) || e) } });
    }
  };
  process.stdin.on("data", (d) => {
    buf += d.toString("utf8");
    let i;
    while ((i = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, i).trim();
      buf = buf.slice(i + 1);
      if (line) chain = chain.then(() => handle(line)); // keep replies in request order
    }
  });
  process.stdin.on("end", () => chain.then(() => process.exit(0)));
}

if (require.main === module) {
  if (process.argv.includes("--once")) once();
  else relay();
}

module.exports = { post };

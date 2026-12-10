#!/usr/bin/env python3
"""Starts the toolkit's agent hub as this plugin's MCP server.

The hub itself is not copied into the plugin: every app must talk to the one
hub (its state sits next to the toolkit). This launcher finds that script and
runs `agent_hub.py serve` in this process, with the client named "ChatGPT".

Where it looks, in order:
  1. the AGENT_HUB_SCRIPT environment variable
  2. hub_path.txt next to this file (written by Install-ChatGptPlugin.py)
  3. an "agent-hub" server in ~/.cortexide/mcp.json, ~/.cursor/mcp.json or
     ~/.claude.json
"""
from __future__ import annotations

import json
import os
import runpy
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _from_mcp_file(path: Path) -> str:
    try:
        servers = json.loads(path.read_text(encoding="utf-8-sig")).get("mcpServers") or {}
    except (OSError, ValueError):
        return ""
    for name, spec in servers.items():
        if name.lower() == "agent-hub" and isinstance(spec, dict):
            for arg in spec.get("args") or []:
                if Path(str(arg)).name.lower() == "agent_hub.py":
                    return str(arg)
    return ""


def find_hub() -> str:
    candidates = [os.environ.get("AGENT_HUB_SCRIPT", "")]
    try:
        candidates.append((HERE / "hub_path.txt").read_text(encoding="utf-8").strip())
    except OSError:
        pass
    home = Path.home()
    for rel in ((".cortexide", "mcp.json"), (".cursor", "mcp.json"), (".claude.json",)):
        candidates.append(_from_mcp_file(home.joinpath(*rel)))
    for c in candidates:
        if c and Path(c).is_file():
            return str(Path(c).resolve())
    return ""


def main() -> int:
    hub = find_hub()
    if not hub:
        sys.stderr.write("agent-hub plugin: agent_hub.py was not found. Run Tools/ChatGPT/Install-ChatGptPlugin.py in the "
                         "toolkit, or set AGENT_HUB_SCRIPT to its full path.\n")
        return 1
    os.environ.setdefault("AGENT_HUB_CLIENT", "ChatGPT")
    sys.argv = [hub, "serve"]
    sys.path.insert(0, str(Path(hub).parent))
    runpy.run_path(hub, run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Install the agent-hub plugin into the ChatGPT desktop app (and Codex CLI, which share
their plugin and MCP configuration).

    python Install-ChatGptPlugin.py            install or update
    python Install-ChatGptPlugin.py --remove   uninstall

What it does:
  1. writes the hub's location into the plugin (server/hub_path.txt), so the plugin's
     launcher starts the toolkit's own Tools/Common/agent_hub.py: every app has to use
     the one hub, so the hub is not copied into the plugin;
  2. backs up ~/.codex/config.toml;
  3. registers this folder's marketplace ("aamt-local") and installs "agent-hub" from it
     with the app's own command line (codex plugin marketplace add / codex plugin add).

Restart the ChatGPT desktop app afterwards. In a chat, the plugin's skill tells the model
to sign in to the hub with the chat's title before it touches shared files.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARKET = HERE / "agent-hub-marketplace"
PLUGIN = MARKET / "plugins" / "agent-hub"
HUB = HERE.parent / "Common" / "agent_hub.py"
CONFIG = Path.home() / ".codex" / "config.toml"
NAME = "agent-hub@aamt-local"


def find_cli() -> str:
    """The app's command line: CODEX_CLI_PATH, PATH, or the path the app wrote into its config."""
    for cand in (os.environ.get("CODEX_CLI_PATH", ""), shutil.which("codex") or ""):
        if cand and Path(cand).is_file():
            return cand
    try:
        m = re.search(r"^CODEX_CLI_PATH\s*=\s*'([^']+)'", CONFIG.read_text(encoding="utf-8"), re.M)
    except OSError:
        m = None
    if m and Path(m.group(1)).is_file():
        return m.group(1)
    return ""


def run(cli: str, *args: str) -> int:
    print("> codex " + " ".join(args))
    r = subprocess.run([cli, *args], capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    if out:
        print("  " + out.replace("\n", "\n  "))
    return r.returncode


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--remove", action="store_true", help="uninstall the plugin and forget the marketplace")
    args = ap.parse_args()
    cli = find_cli()
    if not cli:
        print("The ChatGPT / Codex command line was not found. Install the ChatGPT desktop app or Codex, or set CODEX_CLI_PATH.")
        return 1
    if CONFIG.is_file():
        backup = CONFIG.with_name(f"config.toml.bak-agent-hub-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(CONFIG, backup)
        print(f"backed up {CONFIG} -> {backup.name}")
    if args.remove:
        run(cli, "plugin", "remove", NAME)
        run(cli, "plugin", "marketplace", "remove", "aamt-local")
        return 0
    if not HUB.is_file():
        print(f"{HUB} is missing: this script expects to sit in the toolkit's Tools/ChatGPT folder.")
        return 1
    (PLUGIN / "server" / "hub_path.txt").write_text(str(HUB) + "\n", encoding="utf-8")
    print(f"hub: {HUB}")
    # A reinstall has to pick up changed files: drop the old copy first (both may fail harmlessly on a first install).
    run(cli, "plugin", "remove", NAME)
    run(cli, "plugin", "marketplace", "remove", "aamt-local")
    if run(cli, "plugin", "marketplace", "add", str(MARKET)) != 0:
        return 1
    if run(cli, "plugin", "add", NAME) != 0:
        return 1
    print("\nInstalled. Restart the ChatGPT desktop app; the plugin is listed as agent-hub (AAMT (local)).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

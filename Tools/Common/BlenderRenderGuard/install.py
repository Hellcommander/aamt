"""Install, remove or check the Blender render guard.

Copies zz_render_guard.py into <blender>/<version>/scripts/startup of each Blender
install, where Blender loads it on every start, --factory-startup included.

    python install.py                 install into every Blender found
    python install.py --status        show where it is installed
    python install.py --uninstall     remove it
    python install.py --blender "D:/path/blender.exe"   only that install

Re-run after a Blender update: an update replaces the scripts folder.
"""

import argparse
import filecmp
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULE = HERE / "zz_render_guard.py"
SEARCH_ROOTS = [
    Path(r"D:\tools\Blender Foundation"),
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Blender Foundation",
]


def blender_installs(explicit):
    if explicit:
        yield Path(explicit).resolve().parent
        return
    for root in SEARCH_ROOTS:
        if root.is_dir():
            for exe in sorted(root.glob("*/blender.exe")):
                yield exe.parent


def startup_dirs(install):
    # one folder per version shipped with the build, e.g. "5.2/scripts/startup"
    for version in sorted(install.iterdir()):
        startup = version / "scripts" / "startup"
        if version.is_dir() and (startup / "bl_ui").is_dir():
            yield startup


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--blender", help="path to one blender.exe")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true")
    group.add_argument("--uninstall", action="store_true")
    args = parser.parse_args()

    found = False
    for install in blender_installs(args.blender):
        for startup in startup_dirs(install):
            found = True
            target = startup / MODULE.name
            if args.status:
                state = "missing"
                if target.exists():
                    state = "current" if filecmp.cmp(target, MODULE, shallow=False) else "outdated"
                print(f"{state:8} {target}")
            elif args.uninstall:
                if target.exists():
                    target.unlink()
                    print(f"removed  {target}")
            else:
                shutil.copy2(MODULE, target)
                print(f"installed {target}")
    if not found:
        print("no Blender install found; pass --blender", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

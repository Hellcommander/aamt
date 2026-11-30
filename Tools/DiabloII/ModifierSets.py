"""Puts the shared skill-modifier code (ModifierSets.js) into skill-page mods.

    python ModifierSets.py <mod folder> [<mod folder> ...] [--check]

ModifierSets.js makes the hidden option rows, the Lord of Hatred branch nodes, their page cells and
tooltips, and the SkillModifiers plugin's tables (modifiers.txt, branches.txt, combos.txt) from a
mod's own content. D2RMM mods cannot share code, so the block is pasted into each mod.js between
    // <modifier-sets> ... // </modifier-sets>
(in front of `function findRow(` the first time). --check only reports whether the blocks are up to date.
"""
import argparse
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def block():
    code = (HERE / 'ModifierSets.js').read_text(encoding='utf-8').rstrip() + '\n'
    return '// <modifier-sets> written by ModifierSets.py from ModifierSets.js; do not edit here.\n' + code + '// </modifier-sets>\n'


def place(text, new):
    pattern = re.compile(r'// <modifier-sets>.*?// </modifier-sets>\n', re.S)
    if pattern.search(text):
        return pattern.sub(lambda m: new, text, count=1)
    at = text.find('function findRow(')
    if at < 0:
        raise SystemExit('no "function findRow(" to put the block in front of')
    return text[:at] + new + '\n' + text[at:]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('mods', nargs='+')
    ap.add_argument('--check', action='store_true')
    args = ap.parse_args()
    new = block()
    stale = 0
    for mod in args.mods:
        path = Path(mod) / 'mod.js'
        raw = path.read_bytes().decode('utf-8')
        eol = '\r\n' if '\r\n' in raw else '\n'
        text = raw.replace('\r\n', '\n')
        out = place(text, new)
        if out == text:
            print('%s: up to date' % path)
        elif args.check:
            stale += 1
            print('%s: OUT OF DATE' % path)
        else:
            path.write_bytes(out.replace('\n', eol).encode('utf-8'))
            print('%s: written' % path)
    return 1 if stale else 0


if __name__ == '__main__':
    sys.exit(main())

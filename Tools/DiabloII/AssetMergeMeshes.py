"""Adds the AssetMerge 0.3.0 mesh rows (own render layer + bone-binding count per mesh) to mods.

    python AssetMergeMeshes.py <mod folder> [...]          (--check: only report)

AssetMerge adds a model by copying a stock donor's index entry, and the index keeps per mesh its
render layer and bone-binding count; the copy carried the DONOR's, which the game uses (an own body
with another binding count than its donor's was not drawn: the Wild Boar form, 2026-11-30). Plugin
0.3.0 reads global/excel/d2rloader/assetmerge/meshes.txt and sets both from these rows.

For each mod: every model the mod's mod.js writes into models.txt (any generated block, also
custom ones like Baromancy's assetMergeBodyModels) whose files are in the mod folder gets rows from
its own model files (AssetMerge.mesh_rows) in an <assetmerge:meshes> block, and after every
`assetMergeWrite(<models fragment>);` statement a block is added that installs the mesh rows of
exactly the models that statement wrote (same condition, same filter), so a model a mod leaves out
gets no row. Nothing else in mod.js changes. Rerun after a model is rebuilt; it replaces its own
block and does not add a second install block.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import AssetMerge  # noqa: E402

MARK = '// own layer + bone count per mesh (AssetMerge 0.3.0 meshes.txt; AssetMergeMeshes.py)'
ROW = re.compile(r'"(data/hd/[^"\\]+?\.model)\\t(data/hd/[^"\\]+?\.model)\\t')
# A statement writing a models fragment: assetMergeWrite(assetMergeModels()) / (assetMergeBodyModels()) / (models)
WRITE = re.compile(r'^(?P<indent>[ \t]*)(?P<cond>if \([^\n;]*?\) )?assetMergeWrite\((?P<expr>assetMerge\w*Models\(\)|models)\);[^\n]*$', re.M)


def model_paths(text):
    seen = []
    for m in ROW.finditer(text):
        if m.group(1) not in seen:
            seen.append(m.group(1))
    return seen


def install_block(indent, cond, expr):
    body = (f"{{ const ids = new Set({expr}.rows.map((r) => r.split('\\t')[0])); const mm = assetMergeMeshes(); "
            f"mm.rows = mm.rows.filter((r) => ids.has(r.split('\\t')[0])); if (mm.rows.length) assetMergeWrite(mm); }} {MARK}")
    return f'{indent}{cond or ""}{body}'


def patch(mod_dir, check=False):
    mod_js = os.path.join(mod_dir, 'mod.js')
    with open(mod_js, encoding='utf-8') as f:
        text = f.read()
    # Model files sit under the mod folder's hd\, or under a sub folder the mod copies as hd\
    # (Baromancy's bodies\hd).
    roots = [mod_dir] + [os.path.join(mod_dir, d) for d in sorted(os.listdir(mod_dir))
                         if os.path.isdir(os.path.join(mod_dir, d, 'hd')) and d not in ('hd', 'dev')]
    paths, rows = [], []
    for p in model_paths(text):
        root = next((r for r in roots if AssetMerge.model_files(r, p)), None)
        if root:
            paths.append(p)
            rows += AssetMerge.mesh_rows(root, [{'model': p}])
    if not paths:
        return f'{os.path.basename(mod_dir)}: no own model files for its models.txt rows; unchanged'
    writes = [m for m in WRITE.finditer(text)]
    if not writes:
        return f'{os.path.basename(mod_dir)}: {len(rows)} mesh rows, but no assetMergeWrite of a models fragment found; NOT patched'
    if check:
        return f'{os.path.basename(mod_dir)}: {len(paths)} models, {len(rows)} mesh rows, {len(writes)} install point(s)'
    out, last = [], 0
    for m in writes:
        out.append(text[last:m.end()])
        after = text[m.end():].split('\n', 2)
        next_line = after[1] if len(after) > 1 else ''
        if MARK not in next_line:
            out.append('\n' + install_block(m.group('indent'), m.group('cond'), m.group('expr')))
        last = m.end()
    out.append(text[last:])
    with open(mod_js, 'w', encoding='utf-8', newline='\n') as f:
        f.write(''.join(out))
    AssetMerge.write_block(mod_js, 'meshes', rows, ' from the model files (AssetMergeMeshes.py)')
    return f'{os.path.basename(mod_dir)}: {len(paths)} models, {len(rows)} mesh rows, {len(writes)} install point(s)'


def main(argv):
    check = '--check' in argv
    for mod in [a for a in argv if a != '--check']:
        print(patch(os.path.abspath(mod), check))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

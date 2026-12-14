---
name: unity2sf
description: Convert Unity assets (a Unity project folder, a single FBX/OBJ/GLB/glTF/DAE model, or built AssetBundles/.assets files) into Starfield assets (NIF + .mesh, .mat, DDS, the plugin's Main/Textures BA2) with the unity2sf tool in the Starfield folder. Use when asked to port, convert, bring over or reuse models, props, materials or textures from Unity, from a Unity game mod (for example the user's Elin mods), or from an AssetBundle, into Starfield; when asked what a Unity source contains; or when a unity2sf conversion failed or looks wrong in game.
---

# unity2sf: Unity assets into Starfield

The tool lives in the Starfield game folder: `D:\games\Steam\steamapps\common\Starfield\tools\unity2sf\`
(read its `README.md` for the full reference). Run every command from the Starfield folder with the
system Python. It needs Blender 5.2 with Void SFG Bridge (already set up), texconv and Archive2
(already found through `sfpaths.py`).

## Before you start

1. Sign in to the agent hub (see the `agent-hub` skill). The tool only writes to `Build/Data` (the
   staging mirror) and `Build/unity2sf/<Mod>/`; it never touches `Data`, so converting needs no claim.
   If you change the tool's own files, claim `Tools/unity2sf/**` in project `starfield-root` first.
2. Installing into the game and starting it are separate steps: claim the resource `game` first, only
   install with the game closed, and release `game` as soon as the install is done.
3. Convert only content the user owns or may convert (their own mods and projects, licensed packs).
   Do not extract other games' assets for redistribution.

## Steps

```powershell
# 1. look: model count, shaders, how materials resolve
python tools/unity2sf/unity2sf.py scan "<source>"

# 2. list what would be converted (writes nothing), then convert
python tools/unity2sf/unity2sf.py convert "<source>" --mod <ModFolder> --only "<glob>" --plan
python tools/unity2sf/unity2sf.py convert "<source>" --mod <ModFolder> --only "<glob>"

# 3. pack the last convert into the plugin's archives (staged in Build/Data)
python tools/unity2sf/unity2sf.py pack --mod <ModFolder> --plugin <Plugin>.esm

# 4. install (game closed, `game` claimed)
python tools/install_build.py --only "<Plugin> - Main.ba2" --only "<Plugin> - Textures.ba2" --apply
```

- `<source>`: a Unity project folder (has `Assets/`), any folder with Unity `.meta` files, one model
  file, or an AssetBundle / `.assets` file or folder of them.
- `--mod` is the folder name under `Meshes\`, `Materials\` and `Textures\`. `--only` globs match the
  model name or path and can be repeated; start with one model before converting a whole project.
- To test without touching `Build/Data`, add `--out <scratch folder>`; `pack` then writes there too.
- Loose NIFs and DDS do not load for plugin content: step 3 is required. The plugin's records that use
  the NIFs (STAT, MSTT, MISC, ...) are made separately with the plugin tools; unity2sf makes none.

## Useful options (convert)

| Option | Use |
|---|---|
| `--scale F` | size factor (Unity metre = game metre, default 1) |
| `--yaw DEG` | turn about Z (default 180: Unity forward +Z becomes game forward +Y) |
| `--max-tris N` | decimate above N triangles (default 100000, 0 = never) |
| `--metal-scale F` | multiply metalness; TRELLIS-made GLBs often claim metal ~1 and render as polished metal |
| `--metal-maps` | per-texel metal map in slot 4 instead of one constant (unverified in game) |
| `--keep-green` | do not flip the normal map's green channel (source already DirectX style) |
| `--max-tex N` | largest texture side (default 2048) |
| `--no-collision`, `--collision-tolerance M`, `--collision-pieces N` | Havok collision from `ArcaneConduit/tools/nif_collision.py` (solid mode) |

## Reading the result

- The console prints, per model: collision bodies and worst error, then one line per material:
  `<slot> -> <.mat> (<unity|embedded>, <opaque|cutout|blend>, metal <value|map>) [notes]`.
  `unity` means a Unity `.mat` was found and used; `embedded` means the model's own textures were used.
- `Build/unity2sf/<Mod>/manifest.json` has the same per model and material, plus every staged file;
  `files.txt` lists them for `install_build.py --only`. When a model fails, read
  `Build/unity2sf/<Mod>/jobs/<model>.log` (Blender's output).
- Notes to pass on to the user: `has emission (not converted)`, `blended transparency made
  alpha-tested`, `UV tiling ... not converted`, `source says fully metallic`, `no UVs in the model`,
  `extra shape(s)` (a big mesh was cut in slabs to fit the 16-bit `.mesh` limit; nothing lost).

## Not converted

Emission, real blended transparency, detail maps, UV tiling, skinning and animation (meshes are
static in bind pose), blend shapes, particle systems, custom shader effects, prefab layouts (each model
file is its own NIF), LODs.

## Known state (2026-12-13)

Checked offline on the user's Elin mod `CustomRaceClassCreator` (all 64 models convert) and on a
synthetic project. **Nothing from unity2sf has been seen in game yet**: the 180 degree yaw, the
normal-map green flip, slot-4 metal maps and the alpha-tested look are unverified, and mesh
extraction from AssetBundles has never run on a bundle that holds meshes. Say so when you report a
conversion, and do not claim it works in game until someone has looked.

If Blender's export fails with "Tangent space computation needs a UV Map": that is the Blender 5.2
`mesh.separate` bug the tool avoids by splitting with bmesh; check that nobody changed
`blender_export.py` back to `bpy.ops.mesh.separate`.

# Blender render guard

On 2026-12-13 a full-load Blender preview render hard-hung the PC: no bluescreen, no dump, nothing logged. On 2026-11-19 a Blender run ended in an NVIDIA GPU hang (0x116). This guard keeps every Blender render from loading the whole machine at once.

`zz_render_guard.py` is installed into `<blender>/<version>/scripts/startup`. Blender loads that folder on every start, including `blender -b --factory-startup`, so scripts written by any agent are covered without changes.

For every render (F12, animation, `bpy.ops.render.render`):

| What | Background runs (`-b`) | Interactive Blender |
|---|---|---|
| Render threads | capped at 1/4 of the logical CPUs (16 on the 3970X) | capped at 1/2 (32) |
| Cycles on the GPU | moved to the CPU | left alone |
| Process priority | below normal | left alone |

Each change is printed once, as `[render-guard] ...`, in Blender's output.

## Switches (environment variables)

- `BLENDER_RENDER_GUARD=0`: off for this run.
- `BLENDER_RENDER_GUARD_THREADS=N`: a different thread cap.
- `BLENDER_RENDER_GUARD_GPU=1`: allow Cycles on the GPU in background runs. Take the GPU lease first.

EEVEE and Workbench always draw on the GPU, so the guard does not limit their GPU load. Use Cycles on the CPU for batch previews.

## Install

```powershell
python install.py            # every Blender under D:\tools\Blender Foundation and Program Files
python install.py --status   # current / outdated / missing per install
python install.py --uninstall
```

Re-run `install.py` after a Blender update, because the update replaces the scripts folder.

Verified 2026-12-13 on Blender 5.2.3, with a Cycles render after `--factory-startup` and after `wm.open_mainfile`. Peak CPU matched the cap (4 → 400 %, 8 → 800 %, default 16 → about 1600 %), and the priority class was below normal.

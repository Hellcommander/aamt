"""Blender render guard: keeps renders from loading the whole PC at once.

Installed into <blender>/<version>/scripts/startup by install.py, so it loads for every
Blender run, including `blender -b --factory-startup` from scripts other agents write.

For every render (F12, animation, bpy.ops.render.render) it
  - caps render threads (Cycles CPU, Workbench/compositor threads),
  - in background (-b) runs, moves Cycles from the GPU to the CPU,
  - in background runs, lowers Blender's process priority so the desktop stays usable.

A full-load preview render hard-hung the PC on 2026-12-13 (and a GPU hang on 2026-11-19).

Environment switches:
  BLENDER_RENDER_GUARD=0            turn the guard off for this run
  BLENDER_RENDER_GUARD_THREADS=N    thread cap (default: a quarter of the logical CPUs in
                                    background runs, half in interactive ones; at least 2)
  BLENDER_RENDER_GUARD_GPU=1        allow Cycles on the GPU in background runs
"""

import os

import bpy
from bpy.app.handlers import persistent

_TAG = "[render-guard]"
_reported = set()


def _enabled():
    return os.environ.get("BLENDER_RENDER_GUARD", "1").strip() not in ("0", "off", "false", "no")


def _cap():
    value = os.environ.get("BLENDER_RENDER_GUARD_THREADS", "").strip()
    if value.isdigit() and int(value) > 0:
        return int(value)
    cpus = os.cpu_count() or 4
    share = 4 if bpy.app.background else 2
    return max(2, cpus // share)


def _say(message):
    if message not in _reported:
        _reported.add(message)
        print(f"{_TAG} {message}", flush=True)


def _lower_priority():
    if os.name != "nt":
        try:
            os.nice(5)
        except OSError:
            pass
        return
    try:
        import ctypes
        from ctypes import wintypes

        below_normal = 0x00004000
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # 64-bit handles: without these types the -1 pseudo-handle is cut to 32 bits
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.SetPriorityClass.restype = wintypes.BOOL
        if kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), below_normal):
            _say("process priority set to below normal")
        else:
            _say(f"could not lower priority: error {ctypes.get_last_error()}")
    except Exception as error:  # never stop a render over this
        _say(f"could not lower priority: {error}")


def _guard_scene(scene):
    if scene is None or not _enabled():
        return
    render = scene.render
    cap = _cap()
    if render.threads_mode != "FIXED" or render.threads > cap:
        before = "auto" if render.threads_mode != "FIXED" else str(render.threads)
        render.threads_mode = "FIXED"
        render.threads = cap
        _say(f"render threads {before} -> {cap}")
    cycles = getattr(scene, "cycles", None)
    if (
        bpy.app.background
        and cycles is not None
        and render.engine == "CYCLES"
        and getattr(cycles, "device", "CPU") == "GPU"
        and os.environ.get("BLENDER_RENDER_GUARD_GPU", "") != "1"
    ):
        cycles.device = "CPU"
        _say("Cycles device GPU -> CPU (set BLENDER_RENDER_GUARD_GPU=1 to allow GPU)")


@persistent
def _on_render(scene, *_args):
    try:
        _guard_scene(scene)
    except Exception as error:
        _say(f"guard skipped: {error}")


_HANDLERS = (
    (bpy.app.handlers.render_init, _on_render),
    (bpy.app.handlers.render_pre, _on_render),
)


def register():
    for handlers, function in _HANDLERS:
        if function not in handlers:
            handlers.append(function)
    if _enabled():
        if bpy.app.background:
            _lower_priority()
        _say(f"active, thread cap {_cap()}")


def unregister():
    for handlers, function in _HANDLERS:
        if function in handlers:
            handlers.remove(function)

#!/usr/bin/env python3
"""
GPU hub: a cross-process mutex so local AI tools take turns on the GPU.

SD3.5 image generation and Ollama model loads together exhaust the RTX
2080 Ti's 11 GB VRAM, and generations run 300+ seconds — so independent tool
processes (Transcendence AAMT and ElementalReforged AAMT) must serialize
GPU-heavy work. Wrap each SD generation request and each GPU-bound Ollama
generation in:

    from gpu_hub import acquire_gpu

    with acquire_gpu("SD banner 768x640"):
        ...one generation request...

Properties:
  - File-lock based (atomic O_CREAT|O_EXCL create) — works across independent
    Python processes with no third-party deps.
  - Lock file lives in %LOCALAPPDATA%\\AamtGpuHub\\gpu.lock (override with
    AAMT_GPU_HUB_DIR), never inside a git-managed tools folder.
  - Holder metadata (pid, label, timestamp) is written into the lock file for
    diagnostics; waiters log "waiting for GPU: <holder label>" every ~30 s.
  - Stale-lock recovery: if the holder pid is dead, the lock is broken.
  - Re-entrant per thread: nested acquire_gpu() calls in the same thread are
    no-ops, so wrapped helpers can call each other safely.
  - Long-running server startup should NOT hold the lock — only individual
    generation requests.

GPU job lease (one CUDA job at a time):
  The request lock alone lets two batches interleave: between batch A's
  requests, batch B starts UniRig/Wan or (re)loads a server while A's resident
  models still hold CUDA contexts. Several CUDA jobs at once on the 2080 Ti
  crashed the display driver (2026-10-27). So the first acquire_gpu() in a
  process also takes a process-wide lease (job.lock next to gpu.lock) and keeps
  it until the process exits: a second batch waits at its first GPU call until
  the first batch is finished.
  - Child processes inherit the lease (AAMT_GPU_JOB_OWNER env var), so a batch
    whose subprocesses call acquire_gpu() does not wait on itself.
  - Dead holders are broken like the request lock.
  - AAMT_GPU_JOB_IDLE_SEC (default 1800) frees the lease after that long with
    no GPU request, so a long-lived GUI tool doesn't block batches forever;
    0 holds it until exit. release_gpu_job() frees it explicitly.
  - `python gpu_hub.py --status` shows both holders.
  - A process whose parent chain reaches the lease holder counts as holding it
    too, even when its environment did not carry AAMT_GPU_JOB_OWNER (venv
    workers started with their own env).

The game is a GPU job too (2026-11-26: D2R started by a bot test while an SD job held the lease,
hard reset 45 s later). So:
  - Game launches take the lease: `python gpu_hub.py --hold-for-game --ready-file F` takes it
    (gate as below), writes F, keeps it while D2R.exe / D2RLoader.exe / Starfield.exe run and gives
    it back once they are closed. Tools\\DiabloII\\Invoke-D2RBotTest.ps1 and the Starfield ModBot
    driver (SFCoreFixes\\tools\\modbot\\modbot.py, every launch) do this before starting a game and do
    not start the game when the lease or a clear card is not had in time. It also refuses while
    Ollama has a model loaded (unloading it would only make the translation reload it mid-game).
  - A job that holds the lease when a game starts anyway (the user launched it) stops its model
    servers at once, unloads its in-process models between requests, and every new request or
    server start waits until the game is closed and the card is clear again
    (AAMT_GPU_GAME_WATCH=0 turns this off).

Set AAMT_GPU_HUB_DISABLE=1 to bypass locking entirely (debugging).
"""

from __future__ import annotations

import atexit
import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Optional

_DEFAULT_DIR = Path(
    os.environ.get("AAMT_GPU_HUB_DIR")
    or Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    / "AamtGpuHub"
)
LOCK_FILE = _DEFAULT_DIR / "gpu.lock"
JOB_LOCK_FILE = _DEFAULT_DIR / "job.lock"
JOB_OWNER_ENV = "AAMT_GPU_JOB_OWNER"

DEFAULT_POLL = 2.0
WAIT_LOG_INTERVAL = 30.0
# A lock file that cannot be parsed and hasn't changed for this long is
# treated as garbage (e.g. holder died mid-write) and broken.
UNREADABLE_STALE_SEC = 120.0
JOB_IDLE_SEC = float(os.environ.get("AAMT_GPU_JOB_IDLE_SEC") or 1800)

_tls = threading.local()

# Process-wide lease state.
_job_mutex = threading.RLock()
_job_held = False
_job_active = 0          # requests in flight in this process
_job_last_use = 0.0
_job_timer: Optional[threading.Timer] = None


def _log(msg: str) -> None:
    print(f"[GPU-HUB] {msg}", file=sys.stderr, flush=True)


def _pid_alive(pid: int) -> bool:
    """True if `pid` refers to a live process. Never signals/kills anything."""
    if pid <= 0:
        return False
    if os.name == "nt":
        # NOTE: os.kill(pid, 0) on Windows TERMINATES the process — use Win32.
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        ERROR_ACCESS_DENIED = 5
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            # Access denied means the process exists but we can't open it.
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            exit_code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _process_table() -> Dict[int, tuple]:
    """{pid: (parent pid, lower-case exe name)} for every process (Windows Toolhelp snapshot; no
    subprocess). Empty off Windows or when the snapshot fails."""
    if os.name != "nt":
        return {}
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return {}
    table: Dict[int, tuple] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            table[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), entry.szExeFile.lower())
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return table


def _ancestors(pid: int, table: Optional[Dict[int, tuple]] = None) -> list:
    """Parent chain of `pid` (nearest first), from the process table."""
    table = _process_table() if table is None else table
    chain, seen = [], {pid}
    while True:
        parent = table.get(pid, (0, ""))[0]
        if not parent or parent in seen or parent not in table:
            return chain
        chain.append(parent)
        seen.add(parent)
        pid = parent


def _read_lock_raw(path: Path = LOCK_FILE) -> Optional[bytes]:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _parse_holder(raw: Optional[bytes]) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _break_lock_if_unchanged(path: Path, seen_raw: bytes, reason: str) -> bool:
    """
    Delete the lock only if its content still matches what we inspected —
    guards against deleting a lock that another process just (re)acquired.
    """
    current = _read_lock_raw(path)
    if current is None or current != seen_raw:
        return False
    # Compare-then-unlink is racy: move the lock aside atomically first, then re-check
    # what we actually took. Only one breaker can win the rename.
    aside = path.with_name(f"{path.name}.stale-{os.getpid()}-{time.time_ns()}")
    try:
        os.rename(str(path), str(aside))
    except OSError:
        return False
    try:
        if _read_lock_raw(aside) == seen_raw:
            _log(f"broke stale {path.name} ({reason})")
            return True
        # re-acquired in between: put the new holder's lock back (link never overwrites)
        try:
            os.link(str(aside), str(path))
        except OSError as exc:
            _log(f"could not restore {path.name} after a racing re-acquire: {exc}")
        return False
    finally:
        try:
            aside.unlink()
        except OSError:
            pass


def _try_acquire(path: Path, label: str) -> bool:
    """One atomic attempt to create the lock file with our metadata."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    payload = json.dumps(
        {
            "pid": os.getpid(),
            "label": label,
            "acquired": time.strftime("%Y-%m-%d %H:%M:%S"),
            "acquired_epoch": time.time(),
            "argv0": sys.argv[0] if sys.argv else "",
        },
        indent=2,
    ).encode("utf-8")
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    except OSError:
        return False
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    return True


def _release(path: Path, label: str) -> None:
    """Remove the lock, but only if this process still owns it."""
    holder = _parse_holder(_read_lock_raw(path))
    if holder is not None and holder.get("pid") != os.getpid():
        _log(f"release skipped: {path.name} now held by pid {holder.get('pid')} (not ours)")
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        _log(f"release of {path.name} failed for '{label}': {exc}")


def _wait_acquire(path: Path, label: str, what: str, timeout: Optional[float],
                  poll: float, start: float) -> None:
    """Block until `path` is ours; `timeout` counts from `start` (monotonic)."""
    last_wait_log = 0.0
    while True:
        if _try_acquire(path, label):
            return

        raw = _read_lock_raw(path)
        if raw is None:
            continue  # holder released between attempts; retry immediately
        holder = _parse_holder(raw)
        if holder is None:
            # Unparsable lock: break it only once it is demonstrably abandoned.
            try:
                age = time.time() - path.stat().st_mtime
            except OSError:
                age = 0.0
            if age > UNREADABLE_STALE_SEC:
                _break_lock_if_unchanged(path, raw, "unreadable metadata")
            else:
                time.sleep(poll)
            continue

        holder_pid = int(holder.get("pid") or 0)
        if not _pid_alive(holder_pid):
            if _break_lock_if_unchanged(path, raw, f"holder pid {holder_pid} is dead"):
                if path == JOB_LOCK_FILE:
                    global _broke_dead_job
                    _broke_dead_job = holder  # the hand-over gate cools down before CUDA work
                continue

        waited = time.monotonic() - start
        if timeout is not None and waited >= timeout:
            raise TimeoutError(
                f"{what} not acquired after {waited:.0f}s "
                f"(held by pid {holder_pid}: {holder.get('label')!r})"
            )
        if waited - last_wait_log >= WAIT_LOG_INTERVAL:
            last_wait_log = waited
            _log(
                f"waiting for {what}: {holder.get('label')!r} "
                f"(pid {holder_pid}, {holder.get('argv0')}, since {holder.get('acquired')}) — "
                f"'{label}' has waited {waited:.0f}s"
            )
        time.sleep(poll)


# --------------------------------------------------------------------------- GPU presence
# 2026-11-20 the RTX 2080 Ti fell off the bus during a UniRig job ("GPU is lost. Reboot the system
# to recover this GPU"); queued jobs then each started on the dead device and failed, and the
# display could not wake until a hard reset. Every GPU call now checks the card is still there
# (nvidia-smi -L, cached briefly) and stops with GpuLostError instead of queueing on a dead card.
# GpuWatchdog.ps1 (same folder) writes gpu_lost.json here while the card is gone; it counts too.
# AAMT_GPU_CHECK=0 skips the check.
GPU_LOST_FILE = _DEFAULT_DIR / "gpu_lost.json"
_GPU_CHECK_TTL = 10.0
_gpu_check_cache: Dict[str, Any] = {"at": 0.0, "ok": True, "detail": ""}


class GpuLostError(RuntimeError):
    """The GPU is gone (driver lost the card); every GPU job fails until it is back (usually a reboot)."""


def gpu_present(fresh: bool = False) -> tuple:
    """(ok, detail). ok is False when nvidia-smi reports the card lost / no device, or the watchdog's
    gpu_lost.json marker exists. A machine without nvidia-smi counts as ok (nothing to check)."""
    now = time.monotonic()
    marker = GPU_LOST_FILE.exists()  # cheap: always looked at, never cached
    if not marker and not fresh and now - _gpu_check_cache["at"] < _GPU_CHECK_TTL:
        return _gpu_check_cache["ok"], _gpu_check_cache["detail"]
    ok, detail = True, ""
    if marker:
        try:
            info = json.loads(GPU_LOST_FILE.read_text(encoding="utf-8-sig"))  # PowerShell 5 writes a BOM
            detail = f"watchdog: GPU lost since {info.get('since', '?')} ({info.get('detail', '')})"
        except Exception:  # noqa: BLE001
            detail = f"watchdog marker {GPU_LOST_FILE}"
        ok = False
    else:
        import shutil
        import subprocess

        exe = shutil.which("nvidia-smi")
        if exe:
            try:
                r = subprocess.run([exe, "-L"], capture_output=True, text=True, timeout=20,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                out = ((r.stdout or "") + (r.stderr or "")).strip()
                if r.returncode != 0 or "GPU " not in out or "lost" in out.lower():
                    ok, detail = False, out.splitlines()[0] if out else f"nvidia-smi exit {r.returncode}"
            except subprocess.TimeoutExpired:
                ok, detail = False, "nvidia-smi hung for 20 s (driver not answering)"
            except OSError as exc:
                detail = f"nvidia-smi not runnable: {exc}"  # can't tell; don't block
    _gpu_check_cache.update(at=now, ok=ok, detail=detail)
    return ok, detail


def check_gpu(label: str = "", fresh: bool = False) -> None:
    """Raise GpuLostError if the card is gone (see gpu_present)."""
    if os.environ.get("AAMT_GPU_CHECK") == "0":
        return
    ok, detail = gpu_present(fresh=fresh)
    if not ok:
        _log(f"GPU LOST - not starting '{label}': {detail}")
        raise GpuLostError(f"GPU lost, not starting '{label}': {detail}. Reboot the PC (or wait for "
                           f"GpuWatchdog to restart the driver) before any GPU job.")


# --------------------------------------------------------------------------- hand-over safety
# 2026-11-20 the lease alone did not keep the card to one CUDA job: model servers (SD :1338,
# TRELLIS, Ollama) keep weights on the GPU after the job that started them lets go of the lease,
# in-process models (Stable Audio, refart) stayed loaded when the idle timer gave the lease away,
# and a dead holder's lease went to the next job at once while the driver (and the dead job's
# children) were still busy. The card was lost twice that night, both times at a hand-over.
# So taking the lease now:
#   1. evicts every model server another job left running (shutdown, then kill the listener;
#      Ollama only unloads its models),
#   2. waits out a cool-down when the previous holder died,
#   3. waits until the card is clear: no game (AAMT_GPU_BLOCK_PROCESSES), no foreign python /
#      ollama process with a CUDA context, used VRAM under AAMT_GPU_IDLE_MIB, two polls in a row;
# and giving it up runs this process's unload hooks and stops the servers it started.
# AAMT_GPU_EVICT=0 keeps foreign servers (the gate then waits for them to go away by themselves).
SERVERS_DIR = _DEFAULT_DIR / "servers"
DEAD_COOLDOWN_SEC = float(os.environ.get("AAMT_GPU_DEAD_COOLDOWN_SEC") or 30)
IDLE_MIB = float(os.environ.get("AAMT_GPU_IDLE_MIB") or 3500)
GATE_POLL_SEC = 3.0
BLOCK_PROCESSES = [p.strip().lower() for p in
                   (os.environ.get("AAMT_GPU_BLOCK_PROCESSES") or "D2R.exe,D2RLoader.exe,Starfield.exe,StarCrawlers Chimera.exe,TwoWorlds2_DX10.exe,TwoWorlds2.exe").split(",") if p.strip()]
FOREIGN_CUDA_NAMES = [p.strip().lower() for p in
                      (os.environ.get("AAMT_GPU_FOREIGN_NAMES")
                       or "python.exe,pythonw.exe,ollama.exe,ollama_llama_server.exe,llama-server.exe").split(",")
                      if p.strip()]

_unload_hooks: Dict[str, Any] = {}
_broke_dead_job: Optional[Dict[str, Any]] = None


def _run(cmd: list, timeout: float = 20) -> str:
    import subprocess

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout or ""
    except Exception:  # noqa: BLE001
        return ""


def _shared_setting(fn_name: str, default: Any) -> Any:
    """Port settings live in Tools\\Shared\\tool_paths.py; fall back to the stock ports."""
    try:
        shared = str(Path(__file__).resolve().parent.parent / "Shared")
        if shared not in sys.path:
            sys.path.append(shared)
        import tool_paths  # type: ignore

        return getattr(tool_paths, fn_name)()
    except Exception:  # noqa: BLE001
        return default


def _known_servers() -> list:
    """Model servers that keep weights on the GPU between requests, plus registered ones."""
    servers = [
        {"name": "SD 3.5", "port": int(_shared_setting("sd_port", 1338)), "kind": "http", "shutdown": "/shutdown"},
        {"name": "TRELLIS", "port": int(_shared_setting("trellis_port", 7960)), "kind": "http",
         "shutdown": "/shutdown"},
    ]
    ollama = (os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").rstrip("/")
    try:
        servers.append({"name": "Ollama", "port": int(ollama.rsplit(":", 1)[1]), "kind": "ollama"})
    except (IndexError, ValueError):
        servers.append({"name": "Ollama", "port": 11434, "kind": "ollama"})
    owners: Dict[int, Dict[str, Any]] = {}
    if SERVERS_DIR.is_dir():
        for f in SERVERS_DIR.glob("*.json"):
            try:
                entry = json.loads(f.read_text(encoding="utf-8"))
                owners[int(entry["port"])] = {**entry, "file": str(f)}
            except Exception:  # noqa: BLE001
                continue
    for s in servers:
        if s["port"] in owners:
            s.update({k: v for k, v in owners.pop(s["port"]).items() if k not in ("kind", "shutdown")})
    servers.extend({"kind": "http", "shutdown": "/shutdown", **e} for e in owners.values())
    return servers


def _port_listening(port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _listener_pids(port: int) -> list:
    pids = set()
    for line in _run(["netstat", "-ano", "-p", "TCP"]).splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(f":{port}") and parts[3].upper() == "LISTENING":
            try:
                pids.add(int(parts[4]))
            except ValueError:
                pass
    pids.discard(0)
    return sorted(pids)


def register_server(name: str, port: int, shutdown: str = "/shutdown") -> None:
    """Record that this job started a model server on `port` (it is stopped when the lease ends,
    and evicted by the next job if this process died first)."""
    if os.environ.get("AAMT_GPU_HUB_DISABLE") == "1":
        return
    owner = os.environ.get(JOB_OWNER_ENV) or str(_lease_owner_pid())
    try:
        SERVERS_DIR.mkdir(parents=True, exist_ok=True)
        (SERVERS_DIR / f"{int(port)}.json").write_text(json.dumps(
            {"name": name, "port": int(port), "shutdown": shutdown, "owner": int(owner),
             "started": time.strftime("%Y-%m-%d %H:%M:%S")}, indent=2), encoding="utf-8")
    except OSError as exc:
        _log(f"could not register server {name}:{port}: {exc}")


def _forget_server(port: int) -> None:
    try:
        (SERVERS_DIR / f"{int(port)}.json").unlink()
    except OSError:
        pass


def _stop_server(s: Dict[str, Any], why: str) -> None:
    import urllib.request

    port = int(s["port"])
    if not _port_listening(port):
        _forget_server(port)
        return
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base = f"http://127.0.0.1:{port}"
    if s.get("kind") == "ollama":
        try:
            with opener.open(base + "/api/ps", timeout=5) as r:
                models = [m.get("name") or m.get("model") for m in json.loads(r.read()).get("models", [])]
        except Exception:  # noqa: BLE001
            models = []
        for m in filter(None, models):
            _log(f"unloading Ollama model {m} ({why})")
            try:
                req = urllib.request.Request(base + "/api/generate", method="POST",
                                             data=json.dumps({"model": m, "keep_alive": 0}).encode(),
                                             headers={"Content-Type": "application/json"})
                opener.open(req, timeout=30).read()
            except Exception as exc:  # noqa: BLE001
                _log(f"Ollama unload of {m} failed: {exc}")
        return
    _log(f"stopping {s['name']} on :{port} ({why})")
    try:
        opener.open(base + s.get("shutdown", "/shutdown"), timeout=5).read()
    except Exception:  # noqa: BLE001
        pass
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and _port_listening(port):
        time.sleep(1)
    if _port_listening(port):
        for pid in _listener_pids(port):
            _log(f"{s['name']} still up after /shutdown: taskkill pid {pid}")
            _run(["taskkill", "/F", "/T", "/PID", str(pid)], timeout=30)
        time.sleep(2)
    _forget_server(port)


def register_unload(name: str, fn: Any) -> None:
    """In-process models: `fn()` drops them from the GPU; it runs before this process gives up the lease."""
    _unload_hooks[name] = fn


def _run_unload_hooks() -> None:
    for name, fn in list(_unload_hooks.items()):
        try:
            fn()
            _log(f"unloaded {name} before giving up the GPU")
        except Exception as exc:  # noqa: BLE001
            _log(f"unload hook {name} failed: {exc}")


def _evict_foreign_servers(me: int) -> None:
    if os.environ.get("AAMT_GPU_EVICT") == "0":
        return
    for s in _known_servers():
        if int(s.get("owner") or 0) == me:
            continue
        if _port_listening(int(s["port"])):
            _stop_server(s, "left on the GPU by an earlier job")
        else:
            _forget_server(int(s["port"]))


def _stop_own_servers(me: int, why: str = "job finished", force: bool = False) -> None:
    """force: the game started - stop them even with AAMT_GPU_KEEP_SERVERS=1."""
    if os.environ.get("AAMT_GPU_KEEP_SERVERS") == "1" and not force:
        return
    for s in _known_servers():
        if int(s.get("owner") or 0) == me:
            _stop_server(s, why)


def _running_blockers() -> list:
    if not BLOCK_PROCESSES:
        return []
    table = _process_table()
    if table:
        return sorted({name for _, name in table.values() if name in BLOCK_PROCESSES})
    found = []
    for line in _run(["tasklist", "/FO", "CSV", "/NH"]).splitlines():
        name = line.split(",", 1)[0].strip('"').lower()
        if name in BLOCK_PROCESSES:
            found.append(name)
    return sorted(set(found))


def _foreign_cuda_processes() -> list:
    """Other python / ollama processes holding a CUDA context (WDDM reports no per-process VRAM,
    but it does list the processes). This job's own family does not count: our parent chain (the
    lease holder when we are its worker) and our own children (workers and servers we started)."""
    import shutil

    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    table = _process_table()
    me = os.getpid()
    mine = {me, os.getppid(), *_ancestors(me, table)}
    out = []
    for line in _run([exe, "--query-compute-apps=pid,process_name", "--format=csv,noheader"]).splitlines():
        pid_s, _, path = line.partition(",")
        try:
            pid = int(pid_s.strip())
        except ValueError:
            continue
        name = Path(path.strip()).name.lower()
        if pid in mine or (table and me in _ancestors(pid, table)):
            continue
        if name in FOREIGN_CUDA_NAMES:
            out.append(f"{pid} {path.strip()}")
    return out


def vram_used_mib() -> Optional[float]:
    import shutil

    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        return float(_run([exe, "--query-gpu=memory.used", "--format=csv,noheader,nounits"]).splitlines()[0])
    except (IndexError, ValueError):
        return None


def gpu_clear() -> tuple:
    """(clear, reasons). The card is clear when no game, no foreign CUDA python and little VRAM in use."""
    reasons = []
    games = _running_blockers()
    if games:
        reasons.append("game running: " + ", ".join(games))
    foreign = _foreign_cuda_processes()
    if foreign:
        reasons.append("other CUDA processes: " + "; ".join(foreign))
    used = vram_used_mib()
    if used is not None and used > IDLE_MIB:
        reasons.append(f"{used:.0f} MiB VRAM in use (idle limit {IDLE_MIB:.0f}, AAMT_GPU_IDLE_MIB)")
    return not reasons, reasons


def _handover_gate(label: str, timeout: Optional[float], start: float) -> None:
    """Run right after this process took the job lease, before any CUDA work."""
    global _broke_dead_job
    if os.environ.get("AAMT_GPU_GATE") == "0":
        return
    dead, _broke_dead_job = _broke_dead_job, None
    if dead:
        _log(f"previous GPU job died (pid {dead.get('pid')}: {dead.get('label')!r}); "
             f"cooling down {DEAD_COOLDOWN_SEC:.0f}s before '{label}'")
        time.sleep(DEAD_COOLDOWN_SEC)
    check_gpu(label, fresh=True)
    _evict_foreign_servers(os.getpid())
    clear_polls, last_log = 0, -WAIT_LOG_INTERVAL
    while True:
        clear, reasons = gpu_clear()
        clear_polls = clear_polls + 1 if clear else 0
        if clear_polls >= 2:
            break
        waited = time.monotonic() - start
        if not clear:
            if timeout is not None and waited >= timeout:
                raise TimeoutError(f"GPU not clear after {waited:.0f}s for '{label}': " + " | ".join(reasons))
            if waited - last_log >= WAIT_LOG_INTERVAL:
                last_log = waited
                _log(f"'{label}' has the lease but waits for a clear card: " + " | ".join(reasons))
        time.sleep(GATE_POLL_SEC)
    check_gpu(label, fresh=True)


def vram_fraction(free_bytes: int, total_bytes: int, reserved_bytes: int = 0) -> Optional[float]:
    """The PyTorch cap as a share of the card: what is free right now plus what this process already
    holds, minus headroom (AAMT_GPU_VRAM_HEADROOM_MIB, 768) for the CUDA context, cuDNN workspaces
    and extension kernels that bypass PyTorch's allocator. A share of TOTAL memory is wrong: the
    desktop takes 1.4-1.7 GB of the 11 GB card, so a fixed 90% already reached past physical VRAM.
    AAMT_GPU_VRAM_FRACTION=<0..1> sets a fixed share instead; 0 turns the cap off (returns None)."""
    raw = os.environ.get("AAMT_GPU_VRAM_FRACTION")
    if raw is not None and raw.strip() != "":
        fixed = float(raw)
        return None if fixed <= 0 else min(fixed, 1.0)
    if total_bytes <= 0:
        return None
    headroom = float(os.environ.get("AAMT_GPU_VRAM_HEADROOM_MIB") or 768) * 1024 * 1024
    usable = free_bytes + reserved_bytes - headroom
    return max(0.05, min(0.98, usable / total_bytes))


def cap_torch_vram() -> None:
    """Make PyTorch raise out-of-memory before the card is physically full instead of spilling into
    shared memory (driver resets, bugcheck 0x116 on 2026-11-19). Worked out again before every
    request from the memory free at that moment. Only touches processes that already use CUDA, and
    leaves alone a process that set its own cap (torch.cuda._aamt_capped, Stable Audio's 60%)."""
    torch = sys.modules.get("torch")
    if torch is None:
        return
    try:
        if not torch.cuda.is_initialized() or getattr(torch.cuda, "_aamt_capped", False):
            return
        free, total = torch.cuda.mem_get_info(0)
        frac = vram_fraction(free, total, torch.cuda.memory_reserved(0))
        if frac is None:
            return
        if abs(frac - getattr(torch.cuda, "_aamt_hub_cap", -1.0)) >= 0.01:
            torch.cuda.set_per_process_memory_fraction(frac, 0)
            torch.cuda._aamt_hub_cap = frac
            _log(f"PyTorch VRAM cap {frac:.0%} = {frac * total / 2**20:.0f} MiB "
                 f"({free / 2**20:.0f} MiB free) for pid {os.getpid()}")
    except Exception as exc:  # noqa: BLE001
        _log(f"VRAM cap skipped: {exc}")


def _inherited_job() -> bool:
    """True if a parent process holds the lease and passed it down to us."""
    holder = _parse_holder(_read_lock_raw(JOB_LOCK_FILE))
    if holder is None:
        return False
    if holder.get("pid") == os.getpid():
        return True  # held by another copy of this module in our own process (Shared shim)
    owner = os.environ.get(JOB_OWNER_ENV)
    holder_pid = int(holder.get("pid") or 0)
    if owner and str(holder_pid) == owner and _pid_alive(holder_pid):
        return True
    # A worker started without our environment (own venv env) still runs under the holder.
    return holder_pid in _ancestors(os.getpid()) and _pid_alive(holder_pid)


def _lease_owner_pid() -> int:
    """The pid that holds the lease this process works under (its own when it holds none)."""
    if not _job_held:
        holder = _parse_holder(_read_lock_raw(JOB_LOCK_FILE))
        if holder is not None and _inherited_job():
            return int(holder.get("pid") or 0) or os.getpid()
    return os.getpid()


# --------------------------------------------------------------------------- the game
# The game is a CUDA job like any other (see the module docstring). A job holding the lease when
# a game starts drops what it has on the card and waits; game launches hold the lease themselves.
GAME_WATCH_SEC = 5.0
_game_lease = False                     # this process holds the lease FOR a game (hold_for_game)
_watch_thread: Optional[threading.Thread] = None


def running_games() -> list:
    """Names of running game processes (AAMT_GPU_BLOCK_PROCESSES, default D2R.exe,D2RLoader.exe,Starfield.exe,StarCrawlers Chimera.exe)."""
    return _running_blockers()


def _game_watch_off() -> bool:
    return _game_lease or os.environ.get("AAMT_GPU_GAME_WATCH") == "0"


def _drop_for_game(games: list, in_flight: int) -> None:
    """The game is up: get this job off the card. Servers go at once (a request in flight against
    them fails, which beats a driver reset); in-process models only between requests."""
    _log(f"GAME RUNNING ({', '.join(games)}) while this job holds the GPU lease: stopping its servers"
         + ("" if in_flight else " and unloading its models")
         + ("; the request in flight may fail" if in_flight else "")
         + "; new GPU work waits until the game is closed")
    if not in_flight:
        _run_unload_hooks()
    try:
        _stop_own_servers(_lease_owner_pid(), "the game started", force=True)
    except Exception as exc:  # noqa: BLE001
        _log(f"stopping own servers for the game failed: {exc}")


def _game_watch_loop() -> None:
    global _watch_thread
    dropped = False
    while True:
        time.sleep(GAME_WATCH_SEC)
        with _job_mutex:
            if not _job_held or _game_watch_off():
                _watch_thread = None
                return
        games = running_games()
        if not games:
            dropped = False
            continue
        if dropped:
            continue
        with _job_mutex:  # requests wait while we drop (acquire_gpu needs the mutex to start one)
            _drop_for_game(games, _job_active)
        dropped = True


def _start_game_watch() -> None:
    global _watch_thread
    with _job_mutex:
        if _game_watch_off() or (_watch_thread is not None and _watch_thread.is_alive()):
            return
        _watch_thread = threading.Thread(target=_game_watch_loop, name="gpu_hub-game-watch", daemon=True)
        _watch_thread.start()


def _wait_for_game(label: str, timeout: Optional[float], start: float) -> None:
    """Before a request or a server start under a lease we already hold: no GPU work while a game
    runs. Waits until the game is closed and the card is clear again (two polls)."""
    if _game_watch_off():
        return
    games = running_games()
    if not games:
        return
    with _job_mutex:
        _drop_for_game(games, max(0, _job_active - 1))  # the caller's own request is counted already
    clear_polls, last_log = 0, time.monotonic() - start
    while True:
        clear, reasons = gpu_clear()
        clear_polls = clear_polls + 1 if clear else 0
        if clear_polls >= 2:
            break
        waited = time.monotonic() - start
        if not clear:
            if timeout is not None and waited >= timeout:
                raise TimeoutError(f"'{label}' waited {waited:.0f}s for the game to close: " + " | ".join(reasons))
            if waited - last_log >= WAIT_LOG_INTERVAL:
                last_log = waited
                _log(f"'{label}' waits for the game to close / the card to clear: " + " | ".join(reasons))
        time.sleep(GATE_POLL_SEC)
    _log(f"game closed and card clear again; '{label}' goes on")
    check_gpu(label, fresh=True)


def _ollama_models() -> list:
    """Models Ollama has loaded right now ([] when it is not running)."""
    import urllib.request

    ollama = (os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").rstrip("/")
    try:
        port = int(ollama.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        port = 11434
    if not _port_listening(port):
        return []
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/ps", timeout=5) as r:
            return [m.get("name") or m.get("model") or "?" for m in json.loads(r.read()).get("models", [])]
    except Exception:  # noqa: BLE001
        return []


def hold_for_game(label: str, timeout: Optional[float] = 120, start_timeout: float = 300,
                  max_sec: float = 6 * 3600, ready_file: Optional[str] = None,
                  stop_file: Optional[str] = None) -> int:
    """Take the lease for a game launch and keep it while the game runs.

    Exit codes: 0 done (game closed / stop file / never started), 2 lease or clear card not had in
    `timeout` s, 3 GPU lost, 4 Ollama has a model loaded, 5 a game is running already.
    `ready_file` is written once the lease is held and the card is clear: start the game then."""
    global _game_lease
    if os.environ.get("AAMT_GPU_HUB_DISABLE") == "1":
        _log("AAMT_GPU_HUB_DISABLE=1: no lease for the game")
    else:
        games = running_games()
        if games:
            _log(f"a game is running already ({', '.join(games)}): close it first")
            return 5
        models = _ollama_models()
        if models:
            _log(f"Ollama has {', '.join(models)} loaded (a translation running?). Stop or unload it before "
                 f"the game: unloading it here would only make it load again while the game runs")
            return 4
        _game_lease = True
        try:
            hold_gpu_job(label, timeout=timeout)
        except GpuLostError as exc:
            _log(str(exc))
            return 3
        except TimeoutError as exc:
            _log(f"not starting the game: {exc}")
            return 2
    if ready_file:
        Path(ready_file).write_text(json.dumps({"pid": os.getpid(), "label": label}), encoding="utf-8")
    print("HELD", flush=True)
    begin = time.monotonic()
    seen, gone_polls, warned = False, 0, set()
    while time.monotonic() - begin < max_sec:
        if stop_file and Path(stop_file).exists():
            _log("stop file found")
            break
        if running_games():
            seen, gone_polls = True, 0
            for proc in _foreign_cuda_processes():  # nothing to stop it with; say so loudly
                if proc not in warned:
                    warned.add(proc)
                    _log(f"WARNING: a CUDA process started while the game runs: {proc}")
        elif seen:
            gone_polls += 1
            if gone_polls >= 2:
                _log("game closed")
                break
        elif time.monotonic() - begin > start_timeout:
            _log(f"no game started within {start_timeout:.0f}s")
            break
        time.sleep(2)
    release_gpu_job()
    print("RELEASED", flush=True)
    return 0


def _ensure_job(label: str, timeout: Optional[float], poll: float, start: float) -> None:
    """Take the process-wide GPU job lease if this process doesn't hold it yet."""
    global _job_held
    with _job_mutex:
        if _job_held:
            return
        if _inherited_job():
            return
        _wait_acquire(JOB_LOCK_FILE, f"{Path(sys.argv[0]).name if sys.argv else 'python'}: {label}",
                      "GPU job", timeout, poll, start)
        try:
            _handover_gate(label, timeout, start)
        except BaseException:
            _release(JOB_LOCK_FILE, "job")
            raise
        _job_held = True
        os.environ[JOB_OWNER_ENV] = str(os.getpid())
        _log(f"GPU job lease taken by pid {os.getpid()} ({label})")
    _start_game_watch()


def hold_gpu_job(label: str, timeout: Optional[float] = None, poll: float = DEFAULT_POLL) -> None:
    """Take the GPU job lease without the request lock — call before launching a
    model server (its startup loads weights onto the GPU outside any request)."""
    global _job_active
    if os.environ.get("AAMT_GPU_HUB_DISABLE") == "1":
        return
    check_gpu(label)
    with _job_mutex:
        _job_active += 1
    start = time.monotonic()
    try:
        _ensure_job(label, timeout, poll, start)
        _wait_for_game(label, timeout, start)
    finally:
        _job_request_done()


@contextmanager
def gpu_job(label: str, timeout: Optional[float] = None, poll: float = DEFAULT_POLL):
    """Hold the job lease for a whole worker run that puts a model on the card by itself (TripoSR,
    Wan, track fits, SDXL scripts). No request lock: the job that started the worker may hold that
    around it, and the lease passes down to workers anyway. Counts as a request in flight while
    inside, so the idle timer cannot give the lease away mid-run."""
    if os.environ.get("AAMT_GPU_HUB_DISABLE") == "1":
        yield
        return
    global _job_active
    check_gpu(label)
    with _job_mutex:
        _job_active += 1
    start = time.monotonic()
    try:
        _ensure_job(label, timeout, poll, start)
        _wait_for_game(label, timeout, start)
    except BaseException:
        _job_request_done()
        raise
    try:
        yield
    finally:
        _job_request_done()


def release_gpu_job() -> None:
    """Give up the process-wide lease now (no-op if not held or a request is in flight)."""
    global _job_held, _job_timer
    with _job_mutex:
        if not _job_held or _job_active:
            return
        if _job_timer is not None:
            _job_timer.cancel()
            _job_timer = None
        # Nothing of ours may stay on the card once the next job (or the game) can start.
        _run_unload_hooks()
        try:
            _stop_own_servers(os.getpid())
        except Exception as exc:  # noqa: BLE001
            _log(f"stopping own servers failed: {exc}")
        _release(JOB_LOCK_FILE, "job")
        _job_held = False
        if os.environ.get(JOB_OWNER_ENV) == str(os.getpid()):
            del os.environ[JOB_OWNER_ENV]
        _log(f"GPU job lease released by pid {os.getpid()}")


def _idle_check() -> None:
    with _job_mutex:
        if _job_held and not _job_active and time.monotonic() - _job_last_use >= JOB_IDLE_SEC - 1:
            _log(f"GPU job idle for {JOB_IDLE_SEC:.0f}s")
            release_gpu_job()


def _job_request_done() -> None:
    global _job_active, _job_last_use, _job_timer
    with _job_mutex:
        _job_active -= 1
        _job_last_use = time.monotonic()
        if _job_held and not _job_active and JOB_IDLE_SEC > 0:
            if _job_timer is not None:
                _job_timer.cancel()
            _job_timer = threading.Timer(JOB_IDLE_SEC, _idle_check)
            _job_timer.daemon = True
            _job_timer.start()


atexit.register(release_gpu_job)


@contextmanager
def acquire_gpu(
    label: str,
    timeout: Optional[float] = None,
    poll: float = DEFAULT_POLL,
    enabled: bool = True,
):
    """
    Context manager: block until this process holds the GPU job lease and the
    exclusive per-request GPU lock.

    label   -- short description shown to other waiting processes.
    timeout -- max seconds to wait (None = wait forever). Raises TimeoutError.
    poll    -- seconds between lock attempts while waiting.
    enabled -- pass False for calls that don't touch the GPU (e.g. Ollama with
               num_gpu=0 running purely on CPU) to skip locking.
    """
    global _job_active
    if not enabled or os.environ.get("AAMT_GPU_HUB_DISABLE") == "1":
        yield
        return

    # Re-entrant within a thread: nested wrapped helpers don't deadlock.
    depth = getattr(_tls, "depth", 0)
    if depth > 0:
        _tls.depth = depth + 1
        try:
            yield
        finally:
            _tls.depth -= 1
        return

    check_gpu(label)
    start = time.monotonic()
    with _job_mutex:
        _job_active += 1
    try:
        _ensure_job(label, timeout, poll, start)
        _wait_for_game(label, timeout, start)
        _wait_acquire(LOCK_FILE, label, "GPU", timeout, poll, start)
    except BaseException:
        _job_request_done()
        raise
    # The card can drop out while we waited in the queue: look again before running.
    try:
        check_gpu(label, fresh=True)
    except GpuLostError:
        _release(LOCK_FILE, label)
        _job_request_done()
        release_gpu_job()
        raise

    cap_torch_vram()
    _tls.depth = 1
    _log(f"acquired for '{label}' (pid {os.getpid()})")
    try:
        yield
    finally:
        _tls.depth = 0
        _release(LOCK_FILE, label)
        _job_request_done()
        _log(f"released by '{label}'")


def current_holder() -> Optional[Dict[str, Any]]:
    """Diagnostics: metadata of the current request-lock holder, or None if free."""
    return _parse_holder(_read_lock_raw())


def current_job() -> Optional[Dict[str, Any]]:
    """Diagnostics: metadata of the current GPU job lease holder, or None if free."""
    return _parse_holder(_read_lock_raw(JOB_LOCK_FILE))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="GPU hub lock diagnostics/testing")
    parser.add_argument("--status", action="store_true", help="show current holders")
    parser.add_argument("--check", action="store_true", help="is the GPU still there? exit 0 yes, 3 lost")
    parser.add_argument("--hold", type=float, default=0.0, metavar="SEC",
                        help="acquire the lock and hold it for SEC seconds")
    parser.add_argument("--then", type=float, default=0.0, metavar="SEC",
                        help="after --hold, stay alive SEC more seconds (lease kept, request lock free)")
    parser.add_argument("--label", default="gpu_hub-cli")
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--hold-for-game", action="store_true",
                        help="take the lease for a game launch, keep it while the game (D2R, Starfield, StarCrawlers Chimera) runs (exit codes: hold_for_game)")
    parser.add_argument("--ready-file", help="--hold-for-game: written once the lease is held and the card is clear")
    parser.add_argument("--stop-file", help="--hold-for-game: give the lease back when this file appears")
    parser.add_argument("--start-timeout", type=float, default=300,
                        help="--hold-for-game: give the lease back if no game starts within SEC")
    parser.add_argument("--max", type=float, default=6 * 3600, metavar="SEC",
                        help="--hold-for-game: give the lease back after SEC at most")
    args = parser.parse_args()

    if args.hold_for_game:
        sys.exit(hold_for_game(args.label, timeout=120 if args.timeout is None else args.timeout,
                               start_timeout=args.start_timeout, max_sec=args.max,
                               ready_file=args.ready_file, stop_file=args.stop_file))

    if args.check:
        ok, detail = gpu_present(fresh=True)
        print(("GPU present" if ok else "GPU LOST") + (f": {detail}" if detail else ""))
        sys.exit(0 if ok else 3)

    if args.status or not args.hold:
        ok, detail = gpu_present(fresh=True)
        print("gpu: " + ("present" if ok else f"LOST ({detail})"))
        for name, holder in (("job", current_job()), ("request", current_holder())):
            if holder:
                alive = _pid_alive(int(holder.get("pid") or 0))
                print(f"{name}: " + json.dumps({**holder, "pid_alive": alive}, indent=2))
            else:
                print(f"{name}: free")
        clear, reasons = gpu_clear()
        print("card: " + ("clear" if clear else "BUSY - " + " | ".join(reasons)))
        for s in _known_servers():
            if _port_listening(int(s["port"])):
                print(f"server up: {s['name']} :{s['port']}" + (f" (owner pid {s['owner']})" if s.get("owner") else
                                                                 " (not registered)"))
        sys.exit(0)

    with acquire_gpu(args.label, timeout=args.timeout):
        print(f"holding GPU lock for {args.hold}s...", flush=True)
        time.sleep(args.hold)
    if args.then:
        print(f"between requests for {args.then}s (lease held)...", flush=True)
        time.sleep(args.then)
    print("done", flush=True)

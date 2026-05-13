"""Durable runtime binding for an active engine process.

The user-facing run state lives in state.json. This module only records the
process binding needed to reattach, cancel, and distinguish live runs from
stale "running" states after an app or engine crash.
"""

from __future__ import annotations

import errno
import json
import os
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from auto_research.state import RunState, ThreadStatus, utcnow_iso

RUNTIME_PATH = Path("control/runtime.json")
ACTIVE_STATUSES = {
    ThreadStatus.STARTING.value,
    ThreadStatus.RUNNING.value,
    ThreadStatus.PAUSING.value,
    ThreadStatus.CANCELLING.value,
}

_LOCK = threading.RLock()


class RunCancelled(RuntimeError):
    """Raised inside the engine when a durable cancel request is observed."""


def runtime_path(workspace: Path) -> Path:
    return Path(workspace) / RUNTIME_PATH


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, sort_keys=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
        text=True,
    )
    try:
        with os.fdopen(fd, "w") as f:
            f.write(payload)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


def write_runtime(workspace: Path, data: dict[str, Any]) -> None:
    with _LOCK:
        atomic_write_json(runtime_path(workspace), data)


def load_runtime(workspace: Path) -> dict[str, Any] | None:
    return read_json(runtime_path(workspace))


def init_runtime(workspace: Path, run_id: str, status: str = "starting") -> dict[str, Any]:
    now = utcnow_iso()
    pid = os.getpid()
    runtime = {
        "schema_version": 1,
        "run_id": run_id,
        "engine_pid": pid,
        "engine_pgid": _safe_getpgid(pid),
        "active_child_pid": None,
        "active_child_pgid": None,
        "active_stage": None,
        "status": status,
        "started_at": now,
        "last_heartbeat_at": now,
        "exit_code": None,
        "last_error": None,
    }
    write_runtime(workspace, runtime)
    return runtime


def update_runtime(workspace: Path, **changes: Any) -> dict[str, Any] | None:
    with _LOCK:
        runtime = load_runtime(workspace)
        if runtime is None:
            return None
        runtime.update(changes)
        runtime["last_heartbeat_at"] = utcnow_iso()
        atomic_write_json(runtime_path(workspace), runtime)
        return runtime


def clear_runtime(workspace: Path) -> None:
    with _LOCK:
        try:
            runtime_path(workspace).unlink()
        except FileNotFoundError:
            pass


def start_heartbeat(
    workspace: Path,
    stop_event: threading.Event,
    interval_s: float = 1.0,
) -> threading.Thread:
    def beat() -> None:
        while not stop_event.wait(interval_s):
            update_runtime(workspace)

    thread = threading.Thread(target=beat, name="auto-research-heartbeat", daemon=True)
    thread.start()
    return thread


def pid_is_live(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as e:
        return e.errno == errno.EPERM
    return True


def pgid_is_live(pgid: int | None) -> bool:
    if not pgid or pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as e:
        return e.errno == errno.EPERM
    return True


def heartbeat_age_s(runtime: dict[str, Any], now: datetime | None = None) -> float | None:
    raw = runtime.get("last_heartbeat_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    now = now or datetime.now(UTC)
    return max(0.0, (now - ts).total_seconds())


def runtime_is_live(
    runtime: dict[str, Any] | None,
    *,
    heartbeat_stale_after_s: float | None = 30.0,
) -> bool:
    if runtime is None:
        return False
    engine_pid = _as_int(runtime.get("engine_pid"))
    if not pid_is_live(engine_pid):
        return False
    if heartbeat_stale_after_s is not None:
        age = heartbeat_age_s(runtime)
        if age is None or age > heartbeat_stale_after_s:
            return False
    return True


def reconcile_stale_state(
    workspace: Path,
    state: RunState,
    *,
    heartbeat_stale_after_s: float | None = 30.0,
) -> tuple[RunState, bool]:
    if state.status not in ACTIVE_STATUSES:
        return state, False
    runtime = load_runtime(workspace)
    if runtime_is_live(runtime, heartbeat_stale_after_s=heartbeat_stale_after_s):
        return state, False
    state.status = ThreadStatus.INTERRUPTED.value
    state.current_stage = None
    state.finished_at = utcnow_iso()
    if not state.error:
        state.error = "Engine runtime is no longer live."
    state.save(Path(workspace) / "state.json")
    clear_runtime(workspace)
    return state, True


def effective_status(
    workspace: Path,
    state: RunState,
    *,
    heartbeat_stale_after_s: float | None = 30.0,
) -> tuple[str, bool, dict[str, Any] | None]:
    runtime = load_runtime(workspace)
    is_live = runtime_is_live(runtime, heartbeat_stale_after_s=heartbeat_stale_after_s)
    if state.status in ACTIVE_STATUSES and not is_live:
        return ThreadStatus.INTERRUPTED.value, False, runtime
    return state.status, is_live, runtime


def mark_child_active(workspace: Path, pid: int, stage: str | None = None) -> None:
    update_runtime(
        workspace,
        active_child_pid=pid,
        active_child_pgid=_safe_getpgid(pid),
        active_stage=stage,
    )


def clear_child(workspace: Path) -> None:
    update_runtime(workspace, active_child_pid=None, active_child_pgid=None)


def wait_until_dead(pid: int | None, timeout_s: float) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if not pid_is_live(pid):
            return True
        time.sleep(0.05)
    return not pid_is_live(pid)


def _safe_getpgid(pid: int) -> int | None:
    try:
        return os.getpgid(pid)
    except ProcessLookupError:
        return None
    except OSError:
        return None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None

"""Durable user controls for pause requests, steering notes, and attachments."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from auto_research import runtime
from auto_research.events import EventEmitter
from auto_research.ingest.papers import PaperSummary, summarize_papers
from auto_research.state import RunState, ThreadStatus, utcnow_iso

if TYPE_CHECKING:
    from auto_research.budget import BudgetConfig
    from auto_research.claude_runner import ClaudeRunner


PAUSE_REQUEST = Path("control/pause_requested.json")
CANCEL_REQUEST = Path("control/cancel_requested.json")
PENDING_DIR = Path("control/inbox/pending")
PROCESSED_DIR = Path("control/inbox/processed")
ATTACHMENT_ROOT = Path("references/inbox")
USER_CONTEXT = Path("quality_reports/user_context.md")
ATTACHMENT_SUMMARIES = Path("quality_reports/attachment_summaries.md")
STEERING_HEADER = "## User Steering Notes"


def request_pause(workspace: Path) -> dict[str, Any]:
    workspace = Path(workspace)
    state = RunState.load_or_create(workspace, mode=_state_mode(workspace))
    requested_at = utcnow_iso()
    request = {
        "requested_at": requested_at,
        "run_id": state.run_id,
        "status_at_request": state.status,
        "current_stage": state.current_stage,
    }
    _write_json(workspace / PAUSE_REQUEST, request)

    state.status = ThreadStatus.PAUSING.value
    state.pause_requested_at = requested_at
    state.save(workspace / "state.json")
    runtime.update_runtime(workspace, status=ThreadStatus.PAUSING.value)

    emit = EventEmitter(workspace / "events.jsonl", run_id=state.run_id)
    emit.emit("pause_requested", current_stage=state.current_stage)
    return request


def request_cancel(workspace: Path) -> dict[str, Any]:
    workspace = Path(workspace)
    state = RunState.load_or_create(workspace, mode=_state_mode(workspace))
    requested_at = utcnow_iso()
    request = {
        "requested_at": requested_at,
        "run_id": state.run_id,
        "status_at_request": state.status,
        "current_stage": state.current_stage,
    }
    _write_json(workspace / CANCEL_REQUEST, request)

    if state.status not in {
        ThreadStatus.CANCELLED.value,
        ThreadStatus.DONE.value,
        ThreadStatus.FAILED.value,
    }:
        state.status = ThreadStatus.CANCELLING.value
        state.save(workspace / "state.json")

    emit = EventEmitter(workspace / "events.jsonl", run_id=state.run_id)
    emit.emit("cancel_requested", current_stage=state.current_stage)
    runtime.update_runtime(workspace, status=ThreadStatus.CANCELLING.value)
    _signal_runtime_processes(workspace)
    return request


def pause_requested(workspace: Path) -> bool:
    return (Path(workspace) / PAUSE_REQUEST).exists()


def cancel_requested(workspace: Path) -> bool:
    return (Path(workspace) / CANCEL_REQUEST).exists()


def clear_pause_request(workspace: Path) -> None:
    try:
        (Path(workspace) / PAUSE_REQUEST).unlink()
    except FileNotFoundError:
        pass


def clear_cancel_request(workspace: Path) -> None:
    try:
        (Path(workspace) / CANCEL_REQUEST).unlink()
    except FileNotFoundError:
        pass


def queue_input(
    workspace: Path,
    message: str = "",
    attachments: list[Path] | None = None,
) -> dict[str, Any]:
    workspace = Path(workspace)
    attachments = attachments or []
    record_id = uuid4().hex
    queued_at = utcnow_iso()
    copied: list[dict[str, str]] = []

    for attachment in attachments:
        src = Path(attachment).expanduser().resolve()
        if not src.exists() or not src.is_file():
            raise FileNotFoundError(f"attachment not found: {src}")
        if src.suffix.lower() != ".pdf":
            raise ValueError(f"only PDF attachments are supported: {src}")
        dest_dir = workspace / ATTACHMENT_ROOT / record_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = _unique_path(dest_dir / _sanitize_filename(src.name))
        shutil.copy2(src, dest)
        rel = dest.relative_to(workspace).as_posix()
        copied.append(
            {
                "original_path": str(src),
                "stored_path": rel,
                "filename": src.name,
            }
        )

    record = {
        "id": record_id,
        "queued_at": queued_at,
        "message": message.strip(),
        "attachments": copied,
    }
    _write_json(workspace / PENDING_DIR / f"{record_id}.json", record)

    state = RunState.load_or_create(workspace, mode=_state_mode(workspace))
    emit = EventEmitter(workspace / "events.jsonl", run_id=state.run_id)
    emit.emit(
        "input_queued",
        message_preview=record["message"][:160],
        attachment_count=len(copied),
    )
    for item in copied:
        emit.emit(
            "attachment_queued",
            path=item["stored_path"],
            absolute_path=str(workspace / item["stored_path"]),
            original_path=item["original_path"],
            filename=item["filename"],
        )
    return record


def pending_records(workspace: Path) -> list[dict[str, Any]]:
    pending = Path(workspace) / PENDING_DIR
    if not pending.exists():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(pending.glob("*.json")):
        try:
            records.append(json.loads(path.read_text()))
        except json.JSONDecodeError:
            continue
    return records


def pending_count(workspace: Path) -> int:
    return len(pending_records(workspace))


def process_pending_inputs(
    workspace: Path,
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    state: RunState,
) -> RunState:
    records = pending_records(workspace)
    if not records:
        return state

    workspace = Path(workspace)
    for record in records:
        record_id = str(record.get("id") or "")
        message = str(record.get("message") or "").strip()
        attachments = [
            item for item in (record.get("attachments") or []) if isinstance(item, dict)
        ]
        if message:
            _append_steering_note(workspace, message, str(record.get("queued_at") or ""))
            _append_user_context(
                workspace,
                [
                    f"## Steering Note ({record.get('queued_at')})",
                    "",
                    message,
                    "",
                ],
            )
            emit.emit("user_input_applied", message_preview=message[:160])

        if attachments:
            state = _summarize_attachments(workspace, attachments, runner, budget, emit, state)

        _mark_processed(workspace, record_id)
        state.user_context_revision += 1
        state.save(workspace / "state.json")
    return state


def write_resume_markdown(workspace: Path, state: RunState, next_stage: str | None) -> str:
    workspace = Path(workspace)
    last_ts = _last_event_ts(workspace / "events.jsonl")
    rel = "RESUME.md"
    lines = [
        "# Resume Auto Research Run",
        "",
        f"- **Run id:** `{state.run_id}`",
        f"- **Budget mode:** `{state.budget_mode}`",
        f"- **Status:** `{state.status}`",
        f"- **Completed stages:** {', '.join(state.stages_completed) or 'none'}",
        f"- **Next stage:** `{next_stage or 'none'}`",
        f"- **Last event:** {last_ts or 'unknown'}",
        f"- **Pending input records:** {pending_count(workspace)}",
        "",
        "## Manual Resume",
        "",
        "```bash",
        (
            "python -m auto_research.engine run "
            f"--workspace {json.dumps(str(workspace))} "
            f"--mode {json.dumps(state.budget_mode)} --resume"
        ),
        "```",
    ]
    (workspace / rel).write_text("\n".join(lines))
    return rel


def _summarize_attachments(
    workspace: Path,
    attachments: list[dict[str, Any]],
    runner: ClaudeRunner,
    budget: BudgetConfig,
    emit: EventEmitter,
    state: RunState,
) -> RunState:
    pdfs = [workspace / str(item.get("stored_path")) for item in attachments]
    pdfs = [path for path in pdfs if path.exists() and path.suffix.lower() == ".pdf"]
    if not pdfs:
        return state

    emit.emit(
        "attachment_summary_start",
        attachment_count=len(pdfs),
        output_files=[ATTACHMENT_SUMMARIES.as_posix()],
    )
    try:
        summaries = summarize_papers(pdfs, workspace, runner, budget.rigor_hint, emit=emit)
    except Exception as e:
        emit.emit("attachment_summary_failed", message=str(e), fatal=False)
        return state

    _append_attachment_summaries(workspace, summaries)
    _append_user_context(
        workspace,
        [
            "## Uploaded Attachment Summaries",
            "",
            f"See `{ATTACHMENT_SUMMARIES.as_posix()}` for full attachment summaries.",
            "",
            *_summary_context_lines(summaries),
            "",
        ],
    )
    failures = [s for s in summaries if s.error]
    if failures:
        emit.emit(
            "attachment_summary_failed",
            message=f"{len(failures)}/{len(summaries)} attachment summaries failed",
            fatal=False,
            output_files=[ATTACHMENT_SUMMARIES.as_posix(), USER_CONTEXT.as_posix()],
        )
    emit.emit(
        "attachment_summary_done",
        attachment_count=len(summaries),
        output_files=[ATTACHMENT_SUMMARIES.as_posix(), USER_CONTEXT.as_posix()],
    )
    return state


def _append_attachment_summaries(workspace: Path, summaries: list[PaperSummary]) -> None:
    target = workspace / ATTACHMENT_SUMMARIES
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = target.read_text() if target.exists() else "# Uploaded Attachment Summaries\n\n"
    lines = [existing.rstrip(), ""]
    for summary in summaries:
        lines.append(f"## {summary.title or summary.filename}")
        lines.append(f"- **File:** `{summary.filename}`")
        if summary.error:
            lines.append(f"- **Error:** {summary.error}")
            lines.append("")
            continue
        if summary.authors:
            lines.append(f"- **Authors:** {', '.join(summary.authors)}")
        if summary.year:
            lines.append(f"- **Year:** {summary.year}")
        if summary.abstract:
            lines.append(f"\n**Abstract.** {summary.abstract}")
        if summary.methods:
            lines.append(f"\n**Methods.** {summary.methods}")
        if summary.key_findings:
            lines.append(f"\n**Key findings.** {summary.key_findings}")
        if summary.identified_gaps:
            lines.append(f"\n**Identified gaps.** {summary.identified_gaps}")
        lines.append("")
    target.write_text("\n".join(lines).rstrip() + "\n")


def _summary_context_lines(summaries: list[PaperSummary]) -> list[str]:
    lines: list[str] = []
    for summary in summaries:
        if summary.error:
            lines.append(f"- `{summary.filename}` could not be summarized: {summary.error}")
            continue
        bits = [
            f"- `{summary.filename}`",
            f"title: {summary.title or 'unknown'}",
        ]
        if summary.key_findings:
            bits.append(f"key findings: {summary.key_findings}")
        if summary.identified_gaps:
            bits.append(f"gaps: {summary.identified_gaps}")
        lines.append("; ".join(bits))
    return lines


def _append_steering_note(workspace: Path, message: str, queued_at: str) -> None:
    target = workspace / "CLAUDE.md"
    body = target.read_text() if target.exists() else ""
    note = f"\n- {queued_at}: {message}\n"
    if STEERING_HEADER not in body:
        body = body.rstrip() + f"\n\n{STEERING_HEADER}\n" + note
    else:
        body = body.rstrip() + note
    target.write_text(body)


def _append_user_context(workspace: Path, lines: list[str]) -> None:
    target = workspace / USER_CONTEXT
    target.parent.mkdir(parents=True, exist_ok=True)
    prefix = "# User Context\n\n" if not target.exists() else target.read_text().rstrip() + "\n\n"
    target.write_text(prefix + "\n".join(lines).rstrip() + "\n")


def _mark_processed(workspace: Path, record_id: str) -> None:
    if not record_id:
        return
    src = workspace / PENDING_DIR / f"{record_id}.json"
    dest = workspace / PROCESSED_DIR / f"{record_id}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.exists():
        shutil.move(str(src), str(dest))


def _write_json(path: Path, data: dict[str, Any]) -> None:
    runtime.atomic_write_json(path, data)


def _signal_runtime_processes(workspace: Path) -> None:
    record = runtime.load_runtime(workspace)
    if record is None:
        return
    child_pgid = _as_int(record.get("active_child_pgid"))
    child_pid = _as_int(record.get("active_child_pid"))
    engine_pid = _as_int(record.get("engine_pid"))

    if child_pgid:
        _killpg(child_pgid, signal.SIGTERM)
    elif child_pid:
        _kill(child_pid, signal.SIGTERM)

    if engine_pid and engine_pid != os.getpid():
        _kill(engine_pid, signal.SIGTERM)


def _kill(pid: int, sig: int) -> None:
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        return
    except PermissionError:
        return


def _killpg(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        return
    except PermissionError:
        return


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


def _sanitize_filename(name: str) -> str:
    stem = Path(name).stem
    suffix = Path(name).suffix.lower() or ".pdf"
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-._")
    if not stem:
        stem = "attachment"
    return f"{stem[:80]}{suffix}"


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for idx in range(2, 10_000):
        candidate = path.with_name(f"{path.stem}-{idx}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"could not find unique path for {path}")


def _state_mode(workspace: Path) -> str:
    state_path = Path(workspace) / "state.json"
    if state_path.exists():
        try:
            return str(json.loads(state_path.read_text()).get("budget_mode") or "caffeinated-post-doc")
        except json.JSONDecodeError:
            pass
    return "caffeinated-post-doc"


def _last_event_ts(path: Path) -> str:
    if not path.exists():
        return ""
    for line in reversed(path.read_text().splitlines()):
        try:
            return str(json.loads(line).get("ts") or "")
        except json.JSONDecodeError:
            continue
    return ""

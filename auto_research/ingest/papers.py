"""PDF ingestion: extract text and per-paper summaries; merge any user-supplied .bib."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from auto_research.schemas import PAPER_ITEM_SCHEMA, paper_summary_schema

if TYPE_CHECKING:
    from auto_research.claude_runner import ClaudeRunner
    from auto_research.events import EventEmitter

MAX_TEXT_CHARS = 18_000
MAX_BATCH_TEXT_CHARS = 50_000
SUMMARY_CACHE_VERSION = "paper-summary-v1"


@dataclass
class PaperSummary:
    filename: str
    title: str = ""
    authors: list[str] = field(default_factory=list)
    year: str = ""
    abstract: str = ""
    methods: str = ""
    key_findings: str = ""
    identified_gaps: str = ""
    error: str = ""


def clean_extracted_text(text: str) -> str:
    """Remove extraction artifacts that should not be sent to the CLI."""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_text(pdf_path: Path) -> str:
    import fitz  # pymupdf

    try:
        doc = fitz.open(pdf_path)
    except Exception as e:
        raise RuntimeError(f"Could not open {pdf_path}: {e}") from e
    page_texts = [clean_extracted_text(page.get_text()) for page in doc]
    full_text = "\n\n".join(page_texts)
    chunks: list[str] = []

    metadata = doc.metadata or {}
    meta_lines = [
        f"Filename: {pdf_path.name}",
        f"PDF title metadata: {metadata.get('title') or ''}",
        f"PDF author metadata: {metadata.get('author') or ''}",
        f"Pages: {len(page_texts)}",
    ]
    chunks.append("PDF METADATA\n" + "\n".join(meta_lines))

    if page_texts:
        chunks.append("FIRST PAGES\n" + "\n\n".join(page_texts[:2])[:7_000])
    for label, headings, limit in (
        ("ABSTRACT", ("abstract",), 3_000),
        ("INTRODUCTION", ("introduction",), 4_000),
        ("CONCLUSION / DISCUSSION", ("conclusion", "discussion"), 5_000),
        ("LIMITATIONS / FUTURE WORK", ("limitations", "future research", "future work"), 5_000),
    ):
        section = _find_section(full_text, headings, limit)
        if section:
            chunks.append(f"{label}\n{section}")
    if len(page_texts) > 2:
        chunks.append("LAST PAGES\n" + "\n\n".join(page_texts[-3:])[:6_000])

    return _dedupe_chunks(chunks)[:MAX_TEXT_CHARS]


def _find_section(text: str, headings: tuple[str, ...], limit: int) -> str:
    lower = text.lower()
    for heading in headings:
        m = re.search(rf"(?im)^\s*(?:\d+\.?\s*)?{re.escape(heading)}\s*$", lower)
        if not m:
            m = re.search(rf"(?im)^\s*(?:\d+\.?\s*)?{re.escape(heading)}[:\s]", lower)
        if not m:
            continue
        start = m.start()
        tail = text[start : start + limit]
        next_heading = re.search(r"(?m)^\s*(?:\d+\.?\s+)?[A-Z][A-Za-z /-]{3,80}\s*$", tail[400:])
        if next_heading:
            tail = tail[: 400 + next_heading.start()]
        return clean_extracted_text(tail)[:limit]
    return ""


def _dedupe_chunks(chunks: list[str]) -> str:
    seen: set[str] = set()
    out: list[str] = []
    for chunk in chunks:
        key = clean_extracted_text(chunk[:500]).lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(chunk)
    return "\n\n---\n\n".join(out)


SUMMARY_PROMPT = """You are reading compact extracted text from an academic paper.
Use the structured output schema. Preserve factual uncertainty: if a field is unclear,
use an empty string. For identified_gaps, report only gaps, limitations, or future
research directions stated or strongly implied by the paper itself.

PAPER TEXT BEGINS
---
{text}
---
PAPER TEXT ENDS
"""

BATCH_SUMMARY_PROMPT = """You are reading compact extracted text from several academic papers.
Use the structured output schema. Include one object for every input paper and preserve
each filename exactly. If a field is unclear, use an empty string. For identified_gaps,
report only gaps, limitations, or future research directions stated or strongly implied
by the paper itself.

PAPERS JSON BEGINS
"""


def _extract_json(text: str) -> dict:
    from auto_research.json_utils import extract_first_json_object

    return extract_first_json_object(text)


def _coerce_authors(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item)]
    if isinstance(value, str) and value:
        return [value]
    return []


def _summary_from_data(filename: str, data: dict) -> PaperSummary:
    return PaperSummary(
        filename=filename,
        title=str(data.get("title", "")),
        authors=_coerce_authors(data.get("authors", [])),
        year=str(data.get("year", "")),
        abstract=str(data.get("abstract", "")),
        methods=str(data.get("methods", "")),
        key_findings=str(data.get("key_findings", "")),
        identified_gaps=str(data.get("identified_gaps", "")),
    )


def summarize_paper(
    pdf_path: Path,
    workspace: Path,
    runner: ClaudeRunner,
    rigor_hint: str,
    emit: EventEmitter | None = None,
) -> PaperSummary:
    model = _runner_ingest_model(runner)
    cached = _read_cached_summary(workspace, pdf_path, model)
    if cached is not None:
        if emit is not None:
            emit.emit("info", stage=f"ingest:{pdf_path.name}", message=f"reused cached summary for {pdf_path.name}")
        return cached
    try:
        text = extract_text(pdf_path)
    except Exception as e:
        return PaperSummary(filename=pdf_path.name, error=str(e))

    prompt = SUMMARY_PROMPT.format(text=text)
    if rigor_hint:
        prompt += f"\n\n(Style hint: {rigor_hint}.)"
    try:
        data = runner.run_json(
            prompt,
            workspace,
            schema=PAPER_ITEM_SCHEMA,
            emit=emit,
            stage=f"ingest:{pdf_path.name}",
            profile="structured_ingest",
        )
    except Exception as e:
        return PaperSummary(filename=pdf_path.name, error=f"could not parse JSON: {e}")

    summary = _summary_from_data(pdf_path.name, data)
    _write_cached_summary(workspace, pdf_path, model, summary)
    return summary


def _text_batches(extracted: list[tuple[Path, str]]) -> list[list[tuple[Path, str]]]:
    batches: list[list[tuple[Path, str]]] = []
    current: list[tuple[Path, str]] = []
    current_chars = 0
    for pdf_path, text in extracted:
        if current and current_chars + len(text) > MAX_BATCH_TEXT_CHARS:
            batches.append(current)
            current = []
            current_chars = 0
        current.append((pdf_path, text))
        current_chars += len(text)
    if current:
        batches.append(current)
    return batches


def _batch_prompt(batch: list[tuple[Path, str]], rigor_hint: str) -> str:
    import json

    papers_payload = [{"filename": pdf.name, "text": text} for pdf, text in batch]
    prompt = BATCH_SUMMARY_PROMPT + json.dumps(papers_payload, ensure_ascii=False) + "\nPAPERS JSON ENDS"
    if rigor_hint:
        prompt += f"\n\n(Style hint: {rigor_hint}.)"
    return prompt


def summarize_papers(
    pdf_paths: list[Path],
    workspace: Path,
    runner: ClaudeRunner,
    rigor_hint: str,
    emit: EventEmitter | None = None,
) -> list[PaperSummary]:
    summaries_by_path: dict[Path, PaperSummary] = {}
    extracted: list[tuple[Path, str]] = []
    model = _runner_ingest_model(runner)

    for pdf_path in pdf_paths:
        cached = _read_cached_summary(workspace, pdf_path, model)
        if cached is not None:
            summaries_by_path[pdf_path] = cached
            if emit is not None:
                emit.emit("info", stage="ingest", message=f"reused cached summary for {pdf_path.name}")
            continue
        try:
            extracted.append((pdf_path, extract_text(pdf_path)))
        except Exception as e:
            summaries_by_path[pdf_path] = PaperSummary(filename=pdf_path.name, error=str(e))

    batches = _text_batches(extracted)
    total_batches = len(batches)
    for idx, batch in enumerate(batches, start=1):
        summaries_by_path.update(
            _summarize_batch(batch, idx, total_batches, workspace, runner, rigor_hint, emit)
        )
        for pdf_path, summary in summaries_by_path.items():
            if not summary.error:
                _write_cached_summary(workspace, pdf_path, model, summary)

    return [
        summaries_by_path.get(pdf_path)
        or PaperSummary(filename=pdf_path.name, error="paper was not summarized")
        for pdf_path in pdf_paths
    ]


def _summarize_batch(
    batch: list[tuple[Path, str]],
    idx: int,
    total_batches: int,
    workspace: Path,
    runner: ClaudeRunner,
    rigor_hint: str,
    emit: EventEmitter | None,
) -> dict[Path, PaperSummary]:
    if not batch:
        return {}

    def fail_all(message: str) -> dict[Path, PaperSummary]:
        return {
            pdf_path: PaperSummary(filename=pdf_path.name, error=message)
            for pdf_path, _ in batch
        }

    def split_and_retry(message: str) -> dict[Path, PaperSummary]:
        if len(batch) == 1:
            return fail_all(message)
        mid = len(batch) // 2
        if emit is not None:
            emit.emit(
                "info",
                stage=f"ingest:batch_{idx}",
                message=f"retrying batch {idx} as smaller batches after: {message}",
            )
        left = _summarize_batch(batch[:mid], idx, total_batches, workspace, runner, rigor_hint, emit)
        right = _summarize_batch(batch[mid:], idx, total_batches, workspace, runner, rigor_hint, emit)
        return {**left, **right}

    try:
        prompt = _batch_prompt(batch, rigor_hint)
        stage = f"ingest:batch_{idx}"
        if emit is not None:
            names = ", ".join(pdf.name for pdf, _ in batch)
            emit.emit("info", stage=stage, message=f"summarizing batch {idx}/{total_batches}: {names}")
        data = runner.run_json(
            prompt,
            workspace,
            schema=paper_summary_schema(min_items=len(batch)),
            emit=emit,
            stage=stage,
            profile="structured_ingest",
        )
        papers = data.get("papers")
        if not isinstance(papers, list):
            raise ValueError("response JSON missing papers array")
    except Exception as e:
        return split_and_retry(f"could not parse JSON: {e}")

    by_filename = {
        str(item.get("filename", "")): item
        for item in papers
        if isinstance(item, dict) and item.get("filename")
    }
    out: dict[Path, PaperSummary] = {}
    for pdf_path, _ in batch:
        paper_data = by_filename.get(pdf_path.name)
        if paper_data is None:
            out[pdf_path] = PaperSummary(
                filename=pdf_path.name,
                error="response JSON missing this paper",
            )
        else:
            out[pdf_path] = _summary_from_data(pdf_path.name, paper_data)
    return out


def _runner_ingest_model(runner: ClaudeRunner) -> str:
    return str(getattr(runner, "ingest_model", None) or getattr(runner, "plugin_model", None) or "default")


def _cache_key(pdf_path: Path, model: str) -> str:
    h = hashlib.sha256()
    h.update(pdf_path.read_bytes())
    h.update(b"\0")
    h.update(SUMMARY_CACHE_VERSION.encode("utf-8"))
    h.update(b"\0")
    h.update(model.encode("utf-8"))
    return h.hexdigest()


def _cache_path(workspace: Path, pdf_path: Path, model: str) -> Path:
    return workspace / ".auto_research_cache" / "paper_summaries" / f"{_cache_key(pdf_path, model)}.json"


def _read_cached_summary(workspace: Path, pdf_path: Path, model: str) -> PaperSummary | None:
    if not pdf_path.exists():
        return None
    path = _cache_path(workspace, pdf_path, model)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except Exception:
        return None
    if data.get("schema_version") != 1 or data.get("filename") != pdf_path.name:
        return None
    return PaperSummary(
        filename=str(data.get("filename", pdf_path.name)),
        title=str(data.get("title", "")),
        authors=_coerce_authors(data.get("authors", [])),
        year=str(data.get("year", "")),
        abstract=str(data.get("abstract", "")),
        methods=str(data.get("methods", "")),
        key_findings=str(data.get("key_findings", "")),
        identified_gaps=str(data.get("identified_gaps", "")),
        error=str(data.get("error", "")),
    )


def _write_cached_summary(workspace: Path, pdf_path: Path, model: str, summary: PaperSummary) -> None:
    if summary.error or not pdf_path.exists():
        return
    path = _cache_path(workspace, pdf_path, model)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": 1, "model": model, **asdict(summary)}
    path.write_text(json.dumps(payload, indent=2, sort_keys=True))


def write_summaries(workspace: Path, summaries: list[PaperSummary]) -> Path:
    target = workspace / "quality_reports" / "paper_summaries.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Paper Summaries\n"]
    for s in summaries:
        lines.append(f"## {s.title or s.filename}")
        if s.error:
            lines.append(f"_Ingest error:_ {s.error}\n")
            continue
        lines.append(f"- **File:** `{s.filename}`")
        if s.authors:
            lines.append(f"- **Authors:** {', '.join(s.authors)}")
        if s.year:
            lines.append(f"- **Year:** {s.year}")
        if s.abstract:
            lines.append(f"\n**Abstract.** {s.abstract}")
        if s.methods:
            lines.append(f"\n**Methods.** {s.methods}")
        if s.key_findings:
            lines.append(f"\n**Key findings.** {s.key_findings}")
        if s.identified_gaps:
            lines.append(f"\n**Identified gaps.** {s.identified_gaps}")
        lines.append("")
    target.write_text("\n".join(lines))
    return target


def merge_user_bib_files(workspace: Path) -> int:
    """Merge any *.bib at the workspace root into Bibliography_base.bib. Returns entry count."""
    target = workspace / "Bibliography_base.bib"
    target.touch(exist_ok=True)
    others = [p for p in workspace.glob("*.bib") if p != target]
    if not others:
        return 0
    existing = target.read_text() if target.stat().st_size else ""
    merged = existing
    count = 0
    for p in others:
        text = p.read_text()
        merged += "\n" + text
        count += text.count("@")
    target.write_text(merged)
    return count


def summaries_to_text(summaries: list[PaperSummary]) -> str:
    """Compact text representation for downstream stage prompts."""
    blocks: list[str] = []
    for s in summaries:
        if s.error:
            continue
        block = (
            f"### {s.title or s.filename} ({s.year or 'n.d.'})\n"
            f"Authors: {', '.join(s.authors) if s.authors else 'unknown'}\n"
            f"Methods: {s.methods}\n"
            f"Findings: {s.key_findings}\n"
            f"Gaps the paper itself flags: {s.identified_gaps}\n"
        )
        blocks.append(block)
    return "\n\n".join(blocks)


def summaries_to_dicts(summaries: list[PaperSummary]) -> list[dict]:
    return [asdict(s) for s in summaries]

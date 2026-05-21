"""Archive open-access PDFs named in lit review outputs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import bibtexparser

from auto_research.json_utils import extract_first_json_object
from auto_research.sidecars import ArtifactRef, SidecarEnvelope
from auto_research.validators import write_validated_sidecar

MAX_PDF_BYTES = 50_000_000
USER_AGENT = "AutoResearch/0.1 (+https://github.com/openai/codex)"
SEMANTIC_SCHOLAR_URL = "https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}"
OPENALEX_WORK_URL = "https://api.openalex.org/works/{identifier}"

urlopen = urllib.request.urlopen


@dataclass
class PaperDownloadCandidate:
    citation_key: str = ""
    title: str = ""
    doi: str = ""
    pdf_url: str = ""
    landing_url: str = ""
    source: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class PaperDownloadResult:
    citation_key: str = ""
    title: str = ""
    doi: str = ""
    url: str = ""
    path: str = ""
    status: str = ""
    reason: str = ""
    bytes: int = 0
    resolver: str = ""


def download_lit_review_papers(workspace: Path, report: Path, emit=None) -> Path:
    workspace = Path(workspace)
    report = Path(report)
    candidates = extract_paper_download_candidates(workspace, report)
    results = _download_candidates(workspace, candidates)
    path = write_paper_download_manifest(workspace, report, candidates, results, emit=emit)
    if emit is not None:
        counts = _result_counts(results)
        emit.emit(
            "info",
            stage="lit_review",
            message=(
                "paper archive: "
                f"{counts['downloaded']} downloaded, "
                f"{counts['skipped']} skipped, "
                f"{counts['failed']} failed"
            ),
            output_files=[str(path.relative_to(workspace))],
        )
    return path


def extract_paper_download_candidates(workspace: Path, report: Path) -> list[PaperDownloadCandidate]:
    report = Path(report)
    text = report.read_text(errors="replace") if report.exists() else ""
    structured = _structured_candidates(text)
    if structured:
        return _dedupe_candidates(structured + _bibtex_candidates(workspace, text))
    return _dedupe_candidates(_bibtex_candidates(workspace, text))


def write_paper_download_manifest(
    workspace: Path,
    report: Path,
    candidates: list[PaperDownloadCandidate],
    results: list[PaperDownloadResult],
    *,
    emit=None,
) -> Path:
    workspace = Path(workspace)
    report_rel = Path(report).relative_to(workspace).as_posix()
    counts = _result_counts(results)
    downloaded_paths = [
        result.path
        for result in results
        if result.path and result.status in {"downloaded", "already_present"}
    ]
    sidecar = SidecarEnvelope(
        sidecar_type="paper_download_manifest",
        stage="lit_review",
        status="ok" if counts["failed"] == 0 else "incomplete",
        source_markdown=report_rel,
        summary=(
            f"Archived {counts['downloaded']} open-access PDFs; "
            f"{counts['skipped']} skipped and {counts['failed']} failed."
        ),
        artifacts=[
            ArtifactRef(path=path, kind="reference_pdf", required=False)
            for path in sorted(set(downloaded_paths))
        ],
        metrics={
            "candidates": len(candidates),
            "downloaded": counts["downloaded"],
            "already_present": counts["already_present"],
            "skipped": counts["skipped"],
            "failed": counts["failed"],
        },
        payload={
            "source_report_path": report_rel,
            "bibliography_path": "Bibliography_base.bib",
            "results": [asdict(result) for result in results],
        },
    )
    return write_validated_sidecar(workspace, sidecar, emit=emit)


def _download_candidates(
    workspace: Path,
    candidates: list[PaperDownloadCandidate],
) -> list[PaperDownloadResult]:
    papers_dir = workspace / "references" / "papers"
    papers_dir.mkdir(parents=True, exist_ok=True)
    results: list[PaperDownloadResult] = []
    seen: set[str] = set()
    for candidate in candidates:
        resolved = candidate
        resolver = ""
        dedupe_key = _candidate_key(candidate)
        if dedupe_key and dedupe_key in seen:
            results.append(_result(candidate, status="duplicate", reason="duplicate DOI or PDF URL"))
            continue
        if dedupe_key:
            seen.add(dedupe_key)

        if not resolved.pdf_url and resolved.doi:
            resolved, resolver = _resolve_open_pdf(candidate)

        if not resolved.pdf_url:
            reason = "no public PDF URL found"
            if resolver:
                reason = f"{resolver} did not return a public PDF URL"
            results.append(_result(resolved, status="missing_pdf_url", reason=reason, resolver=resolver))
            continue

        target = papers_dir / _download_filename(resolved)
        rel_target = target.relative_to(workspace).as_posix()
        if target.exists() and target.stat().st_size > 0:
            results.append(
                _result(
                    resolved,
                    status="already_present",
                    reason="target PDF already exists",
                    path=rel_target,
                    bytes=target.stat().st_size,
                    resolver=resolver,
                )
            )
            continue

        download = _download_pdf(resolved.pdf_url, target)
        results.append(
            _result(
                resolved,
                status=download["status"],
                reason=download["reason"],
                path=rel_target if download["status"] == "downloaded" else "",
                bytes=int(download.get("bytes") or 0),
                resolver=resolver,
            )
        )
    return results


def _structured_candidates(text: str) -> list[PaperDownloadCandidate]:
    out: list[PaperDownloadCandidate] = []
    for block in _paper_source_blocks(text):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            try:
                data = extract_first_json_object(block)
            except Exception:
                continue
        papers = data.get("papers") if isinstance(data, dict) else None
        if not isinstance(papers, list):
            continue
        for item in papers:
            if not isinstance(item, dict):
                continue
            out.append(
                PaperDownloadCandidate(
                    citation_key=_clean_key(item.get("citation_key") or item.get("key")),
                    title=_clean_text(item.get("title")),
                    doi=_clean_doi(item.get("doi") or item.get("DOI")),
                    pdf_url=_clean_url(item.get("open_pdf_url") or item.get("pdf_url")),
                    landing_url=_clean_url(item.get("landing_url") or item.get("url")),
                    source="structured_report",
                    raw=dict(item),
                )
            )
    return out


def _paper_source_blocks(text: str) -> list[str]:
    patterns = [
        r"```(?:json)?\s+autoresearch-paper-sources\s*\n(?P<body>.*?)```",
        r"```autoresearch-paper-sources\s*\n(?P<body>.*?)```",
    ]
    blocks: list[str] = []
    for pattern in patterns:
        blocks.extend(
            match.group("body").strip()
            for match in re.finditer(pattern, text, flags=re.IGNORECASE | re.DOTALL)
        )
    if blocks:
        return blocks
    for match in re.finditer(r"```json\s*\n(?P<body>.*?)```", text, flags=re.IGNORECASE | re.DOTALL):
        body = match.group("body").strip()
        if "citation_key" in body and "papers" in body:
            blocks.append(body)
    return blocks


def _bibtex_candidates(workspace: Path, report_text: str) -> list[PaperDownloadCandidate]:
    texts = [report_text]
    bib_path = Path(workspace) / "Bibliography_base.bib"
    if bib_path.exists():
        texts.append(bib_path.read_text(errors="replace"))

    out: list[PaperDownloadCandidate] = []
    for text in texts:
        try:
            parsed = bibtexparser.loads(text)
        except Exception:
            continue
        for entry in parsed.entries:
            fields = {str(k).lower(): v for k, v in entry.items()}
            url = _clean_url(fields.get("open_pdf_url") or fields.get("pdf_url") or fields.get("url"))
            pdf_url = url if _looks_like_pdf_url(url) else ""
            arxiv_url = _arxiv_pdf_url(fields)
            out.append(
                PaperDownloadCandidate(
                    citation_key=_clean_key(entry.get("ID") or fields.get("id")),
                    title=_clean_text(fields.get("title")),
                    doi=_clean_doi(fields.get("doi") or fields.get("url")),
                    pdf_url=pdf_url or arxiv_url,
                    landing_url="" if pdf_url else url,
                    source="bibtex",
                    raw=dict(entry),
                )
            )
    return out


def _resolve_open_pdf(candidate: PaperDownloadCandidate) -> tuple[PaperDownloadCandidate, str]:
    resolved = _semantic_scholar_pdf(candidate.doi)
    if resolved:
        return _candidate_with_pdf(candidate, resolved, "semantic_scholar"), "semantic_scholar"
    if os.environ.get("OPENALEX_API_KEY"):
        resolved = _openalex_pdf(candidate.doi)
        if resolved:
            return _candidate_with_pdf(candidate, resolved, "openalex"), "openalex"
        return candidate, "semantic_scholar+openalex"
    return candidate, "semantic_scholar"


def _semantic_scholar_pdf(doi: str) -> str:
    if not doi:
        return ""
    quoted = urllib.parse.quote(doi, safe="")
    url = SEMANTIC_SCHOLAR_URL.format(doi=quoted) + "?fields=title,year,externalIds,openAccessPdf,url"
    headers = _headers()
    api_key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
    if api_key:
        headers["x-api-key"] = api_key
    data = _request_json(url, headers=headers)
    pdf = data.get("openAccessPdf") if isinstance(data, dict) else None
    if isinstance(pdf, dict):
        return _clean_url(pdf.get("url"))
    return ""


def _openalex_pdf(doi: str) -> str:
    if not doi:
        return ""
    identifier = urllib.parse.quote(f"https://doi.org/{doi}", safe="")
    query = urllib.parse.urlencode({"api_key": os.environ.get("OPENALEX_API_KEY", "")})
    data = _request_json(OPENALEX_WORK_URL.format(identifier=identifier) + f"?{query}")
    if not isinstance(data, dict):
        return ""
    for location in (
        data.get("best_oa_location"),
        data.get("primary_location"),
        *(data.get("locations") if isinstance(data.get("locations"), list) else []),
    ):
        if isinstance(location, dict):
            pdf = _clean_url(location.get("pdf_url"))
            if pdf:
                return pdf
    return ""


def _request_json(url: str, *, headers: dict[str, str] | None = None) -> dict[str, Any]:
    request = urllib.request.Request(url, headers=headers or _headers())
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read(2_000_000)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _download_pdf(url: str, target: Path) -> dict[str, Any]:
    request = urllib.request.Request(url, headers=_headers())
    try:
        with urlopen(request, timeout=60) as response:
            status = int(getattr(response, "status", 200) or 200)
            content_type = str(response.headers.get("Content-Type", "") or "")
            raw = response.read(MAX_PDF_BYTES + 1)
    except urllib.error.HTTPError as e:
        if e.code in {401, 403, 404, 410, 429}:
            return {"status": "restricted_or_unavailable", "reason": f"HTTP {e.code}", "bytes": 0}
        return {"status": "download_failed", "reason": f"HTTP {e.code}", "bytes": 0}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        return {"status": "download_failed", "reason": str(e), "bytes": 0}

    if status != 200:
        reason = f"HTTP {status}"
        if status in {401, 403, 404, 410, 429}:
            return {"status": "restricted_or_unavailable", "reason": reason, "bytes": 0}
        return {"status": "download_failed", "reason": reason, "bytes": 0}
    if len(raw) > MAX_PDF_BYTES:
        return {"status": "download_failed", "reason": "download exceeded 50 MB", "bytes": 0}
    if not raw:
        return {"status": "download_failed", "reason": "download was empty", "bytes": 0}
    if "pdf" not in content_type.lower() and not raw.startswith(b"%PDF"):
        return {"status": "not_pdf", "reason": f"content-type was {content_type or 'unknown'}", "bytes": 0}

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)
    return {"status": "downloaded", "reason": "downloaded public PDF", "bytes": len(raw)}


def _candidate_with_pdf(
    candidate: PaperDownloadCandidate,
    pdf_url: str,
    source: str,
) -> PaperDownloadCandidate:
    return PaperDownloadCandidate(
        citation_key=candidate.citation_key,
        title=candidate.title,
        doi=candidate.doi,
        pdf_url=pdf_url,
        landing_url=candidate.landing_url,
        source=source,
        raw=candidate.raw,
    )


def _result(
    candidate: PaperDownloadCandidate,
    *,
    status: str,
    reason: str,
    path: str = "",
    bytes: int = 0,
    resolver: str = "",
) -> PaperDownloadResult:
    return PaperDownloadResult(
        citation_key=candidate.citation_key,
        title=candidate.title,
        doi=candidate.doi,
        url=candidate.pdf_url or candidate.landing_url,
        path=path,
        status=status,
        reason=reason,
        bytes=bytes,
        resolver=resolver,
    )


def _result_counts(results: list[PaperDownloadResult]) -> dict[str, int]:
    downloaded = sum(1 for result in results if result.status == "downloaded")
    already_present = sum(1 for result in results if result.status == "already_present")
    failed = sum(1 for result in results if result.status in {"download_failed", "not_pdf"})
    skipped = len(results) - downloaded - already_present - failed
    return {
        "downloaded": downloaded,
        "already_present": already_present,
        "skipped": skipped,
        "failed": failed,
    }


def _dedupe_candidates(candidates: list[PaperDownloadCandidate]) -> list[PaperDownloadCandidate]:
    out: list[PaperDownloadCandidate] = []
    index_by_key: dict[str, int] = {}
    for candidate in candidates:
        if not (candidate.citation_key or candidate.title or candidate.doi or candidate.pdf_url):
            continue
        key = _candidate_key(candidate) or f"title:{candidate.title.lower()}"
        if key in index_by_key:
            idx = index_by_key[key]
            out[idx] = _merge_candidate(out[idx], candidate)
            continue
        index_by_key[key] = len(out)
        out.append(candidate)
    return out


def _merge_candidate(
    preferred: PaperDownloadCandidate,
    fallback: PaperDownloadCandidate,
) -> PaperDownloadCandidate:
    return PaperDownloadCandidate(
        citation_key=preferred.citation_key or fallback.citation_key,
        title=preferred.title or fallback.title,
        doi=preferred.doi or fallback.doi,
        pdf_url=preferred.pdf_url or fallback.pdf_url,
        landing_url=preferred.landing_url or fallback.landing_url,
        source=preferred.source,
        raw={**fallback.raw, **preferred.raw},
    )


def _candidate_key(candidate: PaperDownloadCandidate) -> str:
    if candidate.doi:
        return "doi:" + candidate.doi.lower()
    if candidate.pdf_url:
        return "pdf:" + _normalize_url(candidate.pdf_url)
    return ""


def _download_filename(candidate: PaperDownloadCandidate) -> str:
    if candidate.citation_key:
        stem = _slug(candidate.citation_key, allow_underscore=True)
    else:
        year = str(candidate.raw.get("year") or candidate.raw.get("date") or "").strip()[:4]
        title = _slug(candidate.title or "paper")
        digest_source = candidate.doi or candidate.pdf_url or candidate.title
        digest = hashlib.sha1(digest_source.encode("utf-8")).hexdigest()[:8]
        parts = [part for part in (year, title, digest) if part]
        stem = "-".join(parts) or f"paper-{digest}"
    return (stem[:160].strip("-_") or "paper") + ".pdf"


def _arxiv_pdf_url(fields: dict[str, Any]) -> str:
    archive = _clean_text(fields.get("archiveprefix") or fields.get("archive_prefix")).lower()
    eprint = _clean_text(fields.get("eprint"))
    if eprint and archive == "arxiv":
        return f"https://arxiv.org/pdf/{eprint}.pdf"
    doi = _clean_doi(fields.get("doi"))
    if doi.lower().startswith("10.48550/arxiv."):
        return f"https://arxiv.org/pdf/{doi.split('.', 1)[1]}.pdf"
    return ""


def _looks_like_pdf_url(url: str) -> bool:
    if not url:
        return False
    parsed = urllib.parse.urlparse(url)
    path = parsed.path.lower()
    return path.endswith(".pdf") or "/pdf/" in path or "arxiv.org/pdf" in url.lower()


def _clean_key(value: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_.:-]+", "-", str(value or "").strip()).strip("-")


def _clean_text(value: Any) -> str:
    text = str(value or "").strip()
    text = text.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", text)


def _clean_url(value: Any) -> str:
    url = _clean_text(value)
    if not url:
        return ""
    url = urllib.parse.unquote(url).strip("<>")
    url = url.rstrip(").,;")
    if not url.startswith(("http://", "https://")):
        return ""
    return url


def _clean_doi(value: Any) -> str:
    text = urllib.parse.unquote(_clean_text(value))
    if not text:
        return ""
    text = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text, flags=re.IGNORECASE)
    match = re.search(r"10\.\d{4,9}/[-._;()/:A-Z0-9]+", text, flags=re.IGNORECASE)
    if not match:
        return ""
    return match.group(0).rstrip(").,;").lower()


def _normalize_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = urllib.parse.quote(urllib.parse.unquote(parsed.path), safe="/:")
    return urllib.parse.urlunparse((scheme, netloc, path, "", parsed.query, ""))


def _slug(value: str, *, allow_underscore: bool = False) -> str:
    allowed = r"[^A-Za-z0-9_-]+" if allow_underscore else r"[^A-Za-z0-9-]+"
    text = re.sub(allowed, "-", value.strip())
    text = re.sub(r"-{2,}", "-", text)
    return text.strip("-").lower()


def _headers() -> dict[str, str]:
    return {"User-Agent": USER_AGENT, "Accept": "application/pdf,application/json;q=0.9,*/*;q=0.1"}

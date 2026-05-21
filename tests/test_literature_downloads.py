import json
import urllib.error
from pathlib import Path

import pytest

from auto_research import literature_downloads as downloads


class FakeResponse:
    def __init__(self, body: bytes, *, status: int = 200, content_type: str = "application/pdf"):
        self.body = body
        self.status = status
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self, _limit: int = -1) -> bytes:
        return self.body


def _report(tmp_path: Path, text: str) -> Path:
    quality = tmp_path / "quality_reports"
    quality.mkdir(parents=True)
    path = quality / "lit_review_topic.md"
    path.write_text(text)
    (tmp_path / "Bibliography_base.bib").touch()
    return path


def test_extracts_structured_paper_sources(tmp_path: Path):
    report = _report(
        tmp_path,
        """
```json autoresearch-paper-sources
{"papers":[{"citation_key":"smith2024","title":"A Study","doi":"10.1234/ABC","open_pdf_url":"https://example.com/a.pdf","landing_url":"https://example.com/a","access_status":"open"}]}
```
""",
    )

    candidates = downloads.extract_paper_download_candidates(tmp_path, report)

    assert len(candidates) == 1
    assert candidates[0].citation_key == "smith2024"
    assert candidates[0].doi == "10.1234/abc"
    assert candidates[0].pdf_url == "https://example.com/a.pdf"


def test_falls_back_to_bibtex_doi_and_pdf_url(tmp_path: Path):
    report = _report(
        tmp_path,
        """
```bibtex
@article{doe2025,
  title={Useful Paper},
  author={Doe, Jane},
  year={2025},
  doi={10.5555/Useful.2025},
  url={https://papers.example/useful.pdf}
}
```
""",
    )

    candidates = downloads.extract_paper_download_candidates(tmp_path, report)

    assert len(candidates) == 1
    assert candidates[0].citation_key == "doe2025"
    assert candidates[0].doi == "10.5555/useful.2025"
    assert candidates[0].pdf_url == "https://papers.example/useful.pdf"


def test_resolves_doi_with_semantic_scholar_and_downloads_pdf(tmp_path: Path, monkeypatch):
    report = _report(
        tmp_path,
        """
```json autoresearch-paper-sources
{"papers":[{"citation_key":"key2024","title":"Key Paper","doi":"10.1000/key","open_pdf_url":"","landing_url":"","access_status":"open"}]}
```
""",
    )

    def fake_urlopen(request, timeout):
        url = request.full_url
        if "api.semanticscholar.org" in url:
            body = json.dumps({"openAccessPdf": {"url": "https://cdn.example/key.pdf"}}).encode()
            return FakeResponse(body, content_type="application/json")
        if url == "https://cdn.example/key.pdf":
            return FakeResponse(b"%PDF-1.4\nbody\n")
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(downloads, "urlopen", fake_urlopen)

    manifest = downloads.download_lit_review_papers(tmp_path, report)
    payload = json.loads(manifest.read_text())
    result = payload["payload"]["results"][0]

    assert result["status"] == "downloaded"
    assert result["resolver"] == "semantic_scholar"
    assert result["path"] == "references/papers/key2024.pdf"
    assert (tmp_path / result["path"]).read_bytes().startswith(b"%PDF")


def test_rejects_non_pdf_downloads(tmp_path: Path, monkeypatch):
    report = _report(
        tmp_path,
        """
```json autoresearch-paper-sources
{"papers":[{"citation_key":"html2024","title":"HTML","doi":"","open_pdf_url":"https://example.com/not-pdf","landing_url":"","access_status":"open"}]}
```
""",
    )

    monkeypatch.setattr(
        downloads,
        "urlopen",
        lambda request, timeout: FakeResponse(b"<html></html>", content_type="text/html"),
    )

    manifest = downloads.download_lit_review_papers(tmp_path, report)
    result = json.loads(manifest.read_text())["payload"]["results"][0]

    assert result["status"] == "not_pdf"
    assert not (tmp_path / "references/papers/html2024.pdf").exists()


@pytest.mark.parametrize("code", [403, 404, 429])
def test_http_access_errors_are_nonfatal_rows(tmp_path: Path, monkeypatch, code: int):
    report = _report(
        tmp_path,
        """
```json autoresearch-paper-sources
{"papers":[{"citation_key":"blocked2024","title":"Blocked","doi":"","open_pdf_url":"https://example.com/blocked.pdf","landing_url":"","access_status":"open"}]}
```
""",
    )

    def fake_urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, code, "blocked", hdrs=None, fp=None)

    monkeypatch.setattr(downloads, "urlopen", fake_urlopen)

    manifest = downloads.download_lit_review_papers(tmp_path, report)
    result = json.loads(manifest.read_text())["payload"]["results"][0]

    assert result["status"] == "restricted_or_unavailable"
    assert str(code) in result["reason"]


def test_dedupes_repeated_doi_and_pdf_url(tmp_path: Path):
    report = _report(
        tmp_path,
        """
```json autoresearch-paper-sources
{"papers":[
  {"citation_key":"a2024","title":"A","doi":"10.1000/dup","open_pdf_url":"https://example.com/a.pdf","landing_url":"","access_status":"open"},
  {"citation_key":"a2024b","title":"A again","doi":"10.1000/DUP","open_pdf_url":"https://example.com/a.pdf","landing_url":"","access_status":"open"}
]}
```
""",
    )

    candidates = downloads.extract_paper_download_candidates(tmp_path, report)

    assert len(candidates) == 1
    assert candidates[0].citation_key == "a2024"

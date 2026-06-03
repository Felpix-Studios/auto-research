"""Analysis-language helpers for AutoResearch empirical stages."""

from __future__ import annotations

import os
import shlex
import shutil
import sys
from enum import StrEnum
from pathlib import Path


class AnalysisLanguage(StrEnum):
    r = "r"
    python = "python"
    R = "r"
    PYTHON = "python"


def normalize_analysis_language(value: str | AnalysisLanguage | None) -> AnalysisLanguage:
    if isinstance(value, AnalysisLanguage):
        return value
    raw = str(value or "").strip().lower()
    if not raw:
        return AnalysisLanguage.R
    if raw in {"r"}:
        return AnalysisLanguage.R
    if raw in {"python", "py"}:
        return AnalysisLanguage.PYTHON
    valid = ", ".join(lang.value for lang in AnalysisLanguage)
    raise ValueError(f"unknown analysis_language {value!r}; valid: {valid}")


def language_label(language: str | AnalysisLanguage | None) -> str:
    lang = normalize_analysis_language(language)
    return "Python" if lang == AnalysisLanguage.PYTHON else "R"


def script_dir(language: str | AnalysisLanguage | None) -> Path:
    lang = normalize_analysis_language(language)
    return Path("scripts") / ("python" if lang == AnalysisLanguage.PYTHON else "R")


def script_extension(language: str | AnalysisLanguage | None) -> str:
    return ".py" if normalize_analysis_language(language) == AnalysisLanguage.PYTHON else ".R"


def script_glob(language: str | AnalysisLanguage | None) -> str:
    return f"{script_dir(language).as_posix()}/*{script_extension(language)}"


def engine_contract_path(language: str | AnalysisLanguage | None) -> Path:
    lang = normalize_analysis_language(language)
    filename = "00_engine_contract.py" if lang == AnalysisLanguage.PYTHON else "00_engine_contract.R"
    return script_dir(lang) / filename


def run_all_names(language: str | AnalysisLanguage | None) -> tuple[str, str]:
    ext = script_extension(language)
    return (f"99_run_all{ext}", f"run_all{ext}")


def run_all_paths(language: str | AnalysisLanguage | None) -> tuple[Path, Path]:
    root = script_dir(language)
    return tuple(root / name for name in run_all_names(language))  # type: ignore[return-value]


def review_stage_key(language: str | AnalysisLanguage | None, round_idx: int) -> str:
    lang = normalize_analysis_language(language)
    prefix = "review_py" if lang == AnalysisLanguage.PYTHON else "review_r"
    return f"{prefix}_r{round_idx}"


def analysis_stage_key(
    language: str | AnalysisLanguage | None,
    round_idx: int,
    *,
    backtrack: bool = False,
) -> str:
    lang = normalize_analysis_language(language)
    suffix = "py" if lang == AnalysisLanguage.PYTHON else "r"
    prefix = f"analysis_backtrack_{suffix}" if backtrack else f"analysis_{suffix}"
    return f"{prefix}{round_idx}"


def review_report_glob(language: str | AnalysisLanguage | None) -> str:
    lang = normalize_analysis_language(language)
    suffix = "python_review" if lang == AnalysisLanguage.PYTHON else "r_review"
    return f"quality_reports/*_{suffix}.md"


def review_summary_filename(language: str | AnalysisLanguage | None, round_idx: int) -> str:
    lang = normalize_analysis_language(language)
    prefix = "python_review_summary" if lang == AnalysisLanguage.PYTHON else "r_review_summary"
    return f"{prefix}_round_{round_idx}.json"


def review_sidecar_type(language: str | AnalysisLanguage | None) -> str:
    lang = normalize_analysis_language(language)
    return "python_review_manifest" if lang == AnalysisLanguage.PYTHON else "r_review_manifest"


def resolve_host_command(language: str | AnalysisLanguage | None) -> list[str]:
    lang = normalize_analysis_language(language)
    if lang == AnalysisLanguage.PYTHON:
        configured = os.environ.get("AUTO_RESEARCH_PYTHON", sys.executable).strip() or sys.executable
        missing = "Python executable not found; configure AUTO_RESEARCH_PYTHON"
    else:
        configured = os.environ.get("AUTO_RESEARCH_RSCRIPT", "Rscript").strip() or "Rscript"
        missing = "Rscript not found; install R or configure AUTO_RESEARCH_RSCRIPT"
    parts = shlex.split(configured)
    if not parts:
        parts = [sys.executable if lang == AnalysisLanguage.PYTHON else "Rscript"]
    executable = parts[0]
    if Path(executable).is_absolute():
        if not Path(executable).exists():
            raise RuntimeError(missing)
        return parts
    resolved = shutil.which(executable)
    if resolved is None:
        raise RuntimeError(missing)
    return [resolved, *parts[1:]]


def host_timeout_s(language: str | AnalysisLanguage | None) -> int:
    lang = normalize_analysis_language(language)
    env_name = "AUTO_RESEARCH_PYTHON_TIMEOUT_S" if lang == AnalysisLanguage.PYTHON else "AUTO_RESEARCH_RSCRIPT_TIMEOUT_S"
    raw = os.environ.get(env_name, "3600")
    try:
        value = int(raw)
    except ValueError:
        value = 3600
    return max(1, value)

#!/usr/bin/env python3
"""Fake `claude` binary for integration tests.

Reads its own arguments (in particular --add-dir and the trailing prompt), emits a
plausible stream-json sequence, possibly writes some fake output files into the
workspace based on whether the prompt is a slash command, and exits 0.

The shape of the emitted stream-json mirrors what the real `claude --print --output-format
stream-json --verbose` produces:

  {"type": "system", "subtype": "init", ...}
  {"type": "assistant", "message": {"content": [{"type": "text", "text": "..."}], ...}}
  {"type": "result", "subtype": "success", "result": "<final text>", "total_cost_usd": 0.001,
   "usage": {"input_tokens": 100, "output_tokens": 200}}

The exact response text is controlled by env var `FAKE_CLAUDE_RESPONSE` if set,
otherwise a sensible default based on the prompt is produced.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path


def parse_args(argv: list[str]) -> tuple[Path | None, str]:
    """Return (add_dir, prompt). Very minimal parser."""
    add_dir: Path | None = None
    prompt = ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--add-dir":
            add_dir = Path(argv[i + 1])
            i += 2
        elif a in ("--print", "--verbose"):
            i += 1
        elif a in ("--output-format", "--permission-mode", "--model"):
            i += 2
        elif a.startswith("--"):
            # generic flag with value
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                i += 2
            else:
                i += 1
        else:
            prompt = a
            i += 1
    return add_dir, prompt


def write_file(workspace: Path, rel: str, content: str) -> None:
    p = workspace / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)


def emit(ev: dict) -> None:
    print(json.dumps(ev), flush=True)


def main() -> int:
    add_dir, prompt = parse_args(sys.argv[1:])
    if not prompt:
        prompt = sys.stdin.read()
    response = os.environ.get("FAKE_CLAUDE_RESPONSE")
    structured = os.environ.get("FAKE_CLAUDE_STRUCTURED_OUTPUT")
    if os.environ.get("FAKE_CLAUDE_ECHO_PROMPT"):
        response = prompt
    workspace = add_dir or Path.cwd()

    # Synthesize files based on the slash command
    if response is None:
        response = _synth_response(workspace, prompt)

    slash_commands = [
        "social-science-research:lit-review",
        "social-science-research:data-finder",
        "social-science-research:data-analysis",
        "social-science-research:review-r",
        "social-science-research:write-paper",
        "social-science-research:quality-gate",
        "social-science-research:review-paper",
        "social-science-research:revise-paper",
        "social-science-research:proofread",
        "social-science-research:validate-bib",
    ]
    missing = {
        item.strip()
        for item in os.environ.get("FAKE_CLAUDE_MISSING_COMMANDS", "").split(",")
        if item.strip()
    }
    slash_commands = [cmd for cmd in slash_commands if cmd not in missing]

    emit({
        "type": "system",
        "subtype": "init",
        "session_id": "fake",
        "claude_code_version": "fake",
        "slash_commands": slash_commands,
        "plugins": [{"name": "social-science-research", "source": "fake"}],
    })
    emit({
        "type": "assistant",
        "message": {
            "content": [{"type": "text", "text": response}],
        },
    })
    result_event = {
        "type": "result",
        "subtype": "success",
        "result": response,
        "total_cost_usd": 0.001,
        "usage": {"input_tokens": 100, "output_tokens": 200},
    }
    if structured:
        result_event["structured_output"] = json.loads(structured)
    emit(result_event)
    return 0


def _synth_response(workspace: Path, prompt: str) -> str:
    p = prompt.strip()
    lower = p.lower()
    bundled_skill = re.search(r"run the bundled social science research skill `([^`]+)`", lower)
    if bundled_skill:
        p = f"/{bundled_skill.group(1)}"
        lower = p.lower()

    # Batched paper summary prompt — return JSON object with papers array
    if "papers json begins" in lower and '"filename"' in lower:
        filenames = re.findall(r'"filename":\s*"([^"]+)"', p)
        data = {
            "papers": [
                {
                    "filename": filename,
                    "title": f"Fake Title {idx}",
                    "authors": ["Doe, J.", "Smith, A."],
                    "year": "2024",
                    "abstract": "A fake abstract for testing.",
                    "methods": "Fake methods.",
                    "key_findings": "Fake findings.",
                    "identified_gaps": "Fake gap.",
                }
                for idx, filename in enumerate(filenames, start=1)
            ],
        }
        return json.dumps(data)

    # Paper summary prompt — return JSON
    if "json object with these keys" in lower and "title" in lower:
        data = {
            "title": "Fake Title",
            "authors": ["Doe, J.", "Smith, A."],
            "year": "2024",
            "abstract": "A fake abstract for testing.",
            "methods": "Fake methods.",
            "key_findings": "Fake findings.",
            "identified_gaps": "Fake gap.",
        }
        return json.dumps(data)

    # gap_finder prompt
    if "unaddressed" in lower and "gaps" in lower:
        return json.dumps({
            "gaps": [
                {
                    "gap_description": "Test gap one.",
                    "why_unaddressed": "Because.",
                    "why_important": "Important.",
                    "suggested_method": "Theoretical synthesis.",
                },
                {
                    "gap_description": "Test gap two.",
                    "why_unaddressed": "Because.",
                    "why_important": "Important.",
                    "suggested_method": "Empirical.",
                },
            ],
            "chosen_index": 0,
        })

    # data_acquirer prompt
    if "deciding how to address this research gap" in lower:
        return json.dumps({
            "decision": "theoretical_fallback",
            "reasoning": "Test reasoning.",
            "dataset_candidates": [],
            "fetch_plan": "Synthesis.",
        })

    # research_design prompt
    if "refining an automatic social-science research project" in lower:
        track = os.environ.get("FAKE_CLAUDE_RESEARCH_TRACK", "empirical")
        if track == "theoretical":
            return json.dumps({
                "final_research_question": "Test theoretical question.",
                "research_track": "theoretical",
                "proposed_empirical_strategy": "",
                "treatment": "Not applicable.",
                "outcome": "Not applicable.",
                "controls": "Not applicable.",
                "geography": "Not specified.",
                "time_period": "Not specified.",
                "unit_of_analysis": "Conceptual.",
                "data_requirements": "No original data.",
                "theoretical_contribution": "A fake theoretical contribution.",
                "reasoning": "Fake theoretical design.",
            })
        return json.dumps({
            "final_research_question": "Test empirical question.",
            "research_track": "empirical",
            "proposed_empirical_strategy": "Estimate a descriptive relationship using public test data.",
            "treatment": "Test exposure.",
            "outcome": "Test outcome.",
            "controls": "Test controls.",
            "geography": "United States.",
            "time_period": "2020-2024.",
            "unit_of_analysis": "County-year.",
            "data_requirements": "Public county-year data with exposure and outcome.",
            "theoretical_contribution": "Clarifies mechanisms in the test literature.",
            "reasoning": "Fake empirical design.",
        })

    # data_selection prompt
    if "extract the data-selection decision" in lower:
        selection = os.environ.get("FAKE_CLAUDE_DATA_SELECTION", "public")
        use_python = 'analysis_language: exactly "python"' in lower or "python ingest recipe" in lower
        language = "python" if use_python else "r"
        ingest_recipe = (
            "pandas.read_csv('data/raw/public.csv')"
            if use_python
            else "readr::read_csv('data/raw/public.csv')"
        )
        if selection == "restricted":
            return json.dumps({
                "data_available": True,
                "automatable": False,
                "best_dataset": "Restricted Test Dataset",
                "access_type": "restricted",
                "source_url_or_path": "https://example.com/restricted",
                "analysis_goal": "Would analyze restricted test data if accessible.",
                "analysis_language": language,
                "ingest_recipe": "unavailable until approval",
                "reasoning": "The data require manual approval.",
            })
        return json.dumps({
            "data_available": True,
            "automatable": True,
            "best_dataset": "Public Test Dataset",
            "access_type": "local_file",
            "source_url_or_path": "data/raw/public.csv",
            "analysis_goal": "Estimate a descriptive relationship in public test data.",
            "analysis_language": language,
            "ingest_recipe": ingest_recipe,
            "reasoning": "The data are public and scriptable.",
            "source_kind": "local_file",
        })

    # R review summary prompt
    if "summarize this r review report" in lower:
        report_text = p.split("R REVIEW REPORT", 1)[-1]
        critical = len(re.findall(r"\bCritical\b", report_text, flags=re.IGNORECASE))
        high = len(re.findall(r"\bHigh\b", report_text, flags=re.IGNORECASE))
        return json.dumps({
            "critical_count": critical,
            "high_count": high,
            "medium_count": len(re.findall(r"\bMedium\b", report_text, flags=re.IGNORECASE)),
            "low_count": len(re.findall(r"\bLow\b", report_text, flags=re.IGNORECASE)),
            "requires_rerun": critical > 0 or high > 0,
            "issues": [],
            "reasoning": "Fake R review summary.",
        })

    # Manuscript review triage prompt
    if "triage this manuscript review round" in lower:
        needs_data = "new data" in lower or os.environ.get("FAKE_CLAUDE_REVIEW_NEEDS_DATA") == "1"
        needs_analysis = "new analysis" in lower or os.environ.get("FAKE_CLAUDE_REVIEW_NEEDS_ANALYSIS") == "1"
        return json.dumps({
            "quality_score": 80 if (needs_data or needs_analysis) else 95,
            "fatal_flaws_count": 0,
            "requires_new_data": needs_data,
            "requires_new_analysis": needs_analysis,
            "revision_needed": False,
            "caveats": [],
            "reasoning": "Fake review triage.",
        })

    # Slash commands — write expected outputs into workspace
    if p.startswith("/lit-review"):
        write_file(
            workspace,
            "quality_reports/lit_review_test.md",
            "# Lit Review (fake)\n\nFake report.\n\n```bibtex\n@article{fake2024,\n  title={Fake Article},\n  author={Doe, Jane},\n  year={2024},\n  journal={Fake Journal}\n}\n```\n",
        )
        return "Lit review written."

    if p.startswith("/data-finder"):
        restricted = os.environ.get("FAKE_CLAUDE_DATA_SELECTION") == "restricted"
        use_python = 'analysis_language="python"' in p or "Python ingest recipe" in p
        language = "python" if use_python else "r"
        ingest_recipe = (
            "Python ingest recipe: pandas.read_csv('data/raw/public.csv')"
            if use_python
            else "R ingest recipe: readr::read_csv('data/raw/public.csv')"
        )
        if not restricted:
            write_file(workspace, "data/raw/public.csv", "x,y\n1,2\n")
        write_file(
            workspace,
            "quality_reports/data_exploration_test.md",
            (
                "# Data Exploration\n\n"
                "## Recommended Dataset\n\n"
                "Restricted Test Dataset. Access requires manual approval.\n"
                f"{'Python ingest recipe' if use_python else 'R ingest recipe'}: unavailable until approval.\n"
            )
            if restricted
            else (
                "# Data Exploration\n\n"
                "## Recommended Dataset\n\n"
                "Public Test Dataset. Local file: data/raw/public.csv\n\n"
                f"{ingest_recipe}\n"
            ),
        )
        if os.environ.get("FAKE_CLAUDE_SKIP_SIDECARS") != "1":
            write_file(
                workspace,
                "quality_reports/data_selection_test.json",
                json.dumps(
                    {
                        "data_available": True,
                        "automatable": not restricted,
                        "best_dataset": "Restricted Test Dataset" if restricted else "Public Test Dataset",
                        "access_type": "restricted" if restricted else "local_file",
                        "source_url_or_path": (
                            "https://example.com/restricted"
                            if restricted
                            else "data/raw/public.csv"
                        ),
                        "analysis_goal": (
                            "Would analyze restricted test data if accessible."
                            if restricted
                            else "Estimate a descriptive relationship in public test data."
                        ),
                        "analysis_language": language,
                        "ingest_recipe": (
                            "unavailable until approval"
                            if restricted
                            else (
                                "pandas.read_csv('data/raw/public.csv')"
                                if use_python
                                else "readr::read_csv('data/raw/public.csv')"
                            )
                        ),
                        "reasoning": (
                            "The data require manual approval."
                            if restricted
                            else "The data are public and scriptable."
                        ),
                        "source_kind": "other" if restricted else "local_file",
                    }
                ),
            )
        return "Data exploration written."

    if p.startswith("/data-analysis"):
        if os.environ.get("FAKE_CLAUDE_MISSING_ANALYSIS_OUTPUTS") == "1":
            return "Analysis failed to write artifacts."
        use_python = "Use Python" in p or "scripts/python" in p
        if use_python:
            existing = list((workspace / "scripts" / "python").glob("analysis_*.py"))
            idx = len(existing) + 1
            script_body = "from pathlib import Path\n# fake python analysis\n"
            if os.environ.get("FAKE_CLAUDE_ANALYSIS_SYNTHETIC") == "1":
                script_body += "# synthetic placeholder panel for test\n"
            write_file(workspace, f"scripts/python/analysis_{idx}.py", script_body)
            write_file(
                workspace,
                "scripts/python/run_all.py",
                "\n".join([
                    "from pathlib import Path",
                    "import json",
                    "for p in ['output/tables', 'output/figures', 'output/diagnostics', 'output/analysis']:",
                    "    Path(p).mkdir(parents=True, exist_ok=True)",
                    "Path('output/tables/table_from_run_all.tex').write_text('table\\n')",
                    "Path('output/figures/figure_from_run_all.png').write_text('figure\\n')",
                    "Path('output/diagnostics/diagnostics_from_run_all.txt').write_text('diagnostics ok\\n')",
                    "Path('output/analysis/model_from_run_all.pkl').write_text('model\\n')",
                    "Path('output/analysis/data_provenance.json').write_text(json.dumps({'inputs': [{'path': 'data/raw/public.csv'}]}) + '\\n')",
                    "",
                ]),
            )
            if os.environ.get("FAKE_CLAUDE_ANALYSIS_SCRIPTS_ONLY") == "1":
                return "Python analysis scripts written but not executed."
            if os.environ.get("FAKE_CLAUDE_ANALYSIS_RUN_STATUS_ONLY") == "1":
                write_file(
                    workspace,
                    "output/diagnostics/run_status.txt",
                    "Run status: scripts/python/run_all.py -- BLOCKED at execution\n",
                )
                return "Python analysis scripts written; execution blocked."
            write_file(workspace, f"output/tables/table_{idx}.tex", "\\begin{tabular}{lr}A & 1\\\\\\end{tabular}\n")
            write_file(workspace, f"output/figures/figure_{idx}.png", "fakepng")
            write_file(workspace, f"output/diagnostics/diagnostics_{idx}.txt", "diagnostics ok\n")
            write_file(
                workspace,
                "output/diagnostics/causal_credibility.json",
                json.dumps(
                    {
                        "claim_strength": "descriptive",
                        "diagnostic_failures": [],
                        "recommended_framing": "Descriptive fake Python analysis.",
                        "needs_new_data": False,
                        "needs_new_analysis": False,
                    }
                ),
            )
            write_file(workspace, f"output/analysis/model_{idx}.pkl", "fakepkl")
            write_file(
                workspace,
                "output/analysis/data_provenance.json",
                json.dumps({"inputs": [{"path": "data/raw/public.csv"}]}),
            )
            return "Python analysis written."
        existing = list((workspace / "scripts" / "R").glob("analysis_*.R"))
        idx = len(existing) + 1
        script_body = "library(readr)\n# fake analysis\n"
        if os.environ.get("FAKE_CLAUDE_ANALYSIS_SYNTHETIC") == "1":
            script_body += "# synthetic placeholder panel for test\n"
        write_file(
            workspace,
            f"scripts/R/analysis_{idx}.R",
            script_body,
        )
        write_file(
            workspace,
            "scripts/R/run_all.R",
            "\n".join([
                "dir.create('output/tables', recursive = TRUE, showWarnings = FALSE)",
                "dir.create('output/figures', recursive = TRUE, showWarnings = FALSE)",
                "dir.create('output/diagnostics', recursive = TRUE, showWarnings = FALSE)",
                "dir.create('output/analysis', recursive = TRUE, showWarnings = FALSE)",
                "writeLines('table', 'output/tables/table_from_run_all.tex')",
                "writeLines('figure', 'output/figures/figure_from_run_all.png')",
                "writeLines('diagnostics ok', 'output/diagnostics/diagnostics_from_run_all.txt')",
                "writeLines('model', 'output/analysis/model_from_run_all.rds')",
                "writeLines('{\"inputs\":[{\"path\":\"data/raw/public.csv\"}]}', 'output/analysis/data_provenance.json')",
                "",
            ]),
        )
        if os.environ.get("FAKE_CLAUDE_ANALYSIS_SCRIPTS_ONLY") == "1":
            return "Analysis scripts written but not executed."
        if os.environ.get("FAKE_CLAUDE_ANALYSIS_RUN_STATUS_ONLY") == "1":
            write_file(
                workspace,
                "output/diagnostics/run_status.txt",
                "Run status: scripts/R/run_all.R -- BLOCKED at execution\n",
            )
            return "Analysis scripts written; execution blocked."
        write_file(
            workspace,
            f"output/tables/table_{idx}.tex",
            "\\begin{tabular}{lr}A & 1\\\\\\end{tabular}\n",
        )
        write_file(
            workspace,
            f"output/figures/figure_{idx}.png",
            "fakepng",
        )
        write_file(
            workspace,
            f"output/diagnostics/diagnostics_{idx}.txt",
            "diagnostics ok\n",
        )
        write_file(
            workspace,
            "output/diagnostics/causal_credibility.json",
            json.dumps(
                {
                    "claim_strength": "descriptive",
                    "diagnostic_failures": [],
                    "recommended_framing": "Descriptive fake analysis.",
                    "needs_new_data": False,
                    "needs_new_analysis": False,
                }
            ),
        )
        write_file(
            workspace,
            f"output/analysis/model_{idx}.rds",
            "fakerds",
        )
        write_file(
            workspace,
            "output/analysis/data_provenance.json",
            json.dumps({"inputs": [{"path": "data/raw/public.csv"}]}),
        )
        return "Analysis written."

    if "Review the Python empirical analysis pipeline" in p:
        existing = list((workspace / "quality_reports").glob("*_python_review.md"))
        idx = len(existing) + 1
        mode = os.environ.get("FAKE_CLAUDE_PY_REVIEW", "clean")
        if mode == "critical" or (mode == "critical_once" and idx == 1):
            body = "# Python Analysis Review\n\n## Critical\n\n- Critical: causal credibility fake issue with failed pretrend diagnostics.\n"
            critical = 1
        else:
            body = "# Python Analysis Review\n\nNo severe issues.\n"
            critical = 0
        write_file(workspace, f"quality_reports/test_{idx}_python_review.md", body)
        if os.environ.get("FAKE_CLAUDE_SKIP_SIDECARS") != "1":
            write_file(
                workspace,
                f"quality_reports/python_review_summary_round_{idx}.json",
                json.dumps(
                    {
                        "critical_count": critical,
                        "high_count": 0,
                        "medium_count": 0,
                        "low_count": 0,
                        "requires_rerun": critical > 0,
                        "issues": [
                            {
                                "severity": "Critical",
                                "summary": "Causal credibility fake issue with failed pretrend diagnostics.",
                                "category": "identification",
                                "transient": False,
                                "allows_draft": True,
                                "requires_new_data": False,
                                "requires_new_analysis": True,
                                "recommended_disposition": "proceed_with_caveats",
                            }
                        ] if critical else [],
                        "reasoning": "Fake Python review summary.",
                    }
                ),
            )
        return "Python review written."

    if p.startswith("/review-r"):
        existing = list((workspace / "quality_reports").glob("*_r_review.md"))
        idx = len(existing) + 1
        mode = os.environ.get("FAKE_CLAUDE_R_REVIEW", "clean")
        if mode == "critical" or (mode == "critical_once" and idx == 1):
            body = "# R Review\n\n## Critical\n\n- Critical: causal credibility fake issue with failed pretrend diagnostics.\n"
            critical = 1
        else:
            body = "# R Review\n\nNo severe issues.\n"
            critical = 0
        write_file(workspace, f"quality_reports/test_{idx}_r_review.md", body)
        if os.environ.get("FAKE_CLAUDE_SKIP_SIDECARS") != "1":
            write_file(
                workspace,
                f"quality_reports/r_review_summary_round_{idx}.json",
                json.dumps(
                    {
                        "critical_count": critical,
                        "high_count": 0,
                        "medium_count": 0,
                        "low_count": 0,
                        "requires_rerun": critical > 0,
                        "issues": [
                            {
                                "severity": "Critical",
                                "summary": "Causal credibility fake issue with failed pretrend diagnostics.",
                                "category": "identification",
                                "transient": False,
                                "allows_draft": True,
                                "requires_new_data": False,
                                "requires_new_analysis": True,
                                "recommended_disposition": "proceed_with_caveats",
                            }
                        ] if critical else [],
                        "reasoning": "Fake R review summary.",
                    }
                ),
            )
        return "R review written."

    if p.startswith("/write-paper"):
        write_file(
            workspace,
            "manuscripts/test-draft.tex",
            "\\documentclass{article}\n\\begin{document}\nFake paper.\n\\end{document}\n",
        )
        return "Draft written."

    if p.startswith("/quality-gate"):
        write_file(
            workspace,
            "quality_reports/quality_gate_2026-05-12_test.md",
            "# Quality Gate\n\n**Score: 95/100**\n\nVerdict: PASS\n",
        )
        return "Quality gate report written."

    if p.startswith("/review-paper"):
        needs_data = os.environ.get("FAKE_CLAUDE_REVIEW_NEEDS_DATA") == "1"
        needs_analysis = os.environ.get("FAKE_CLAUDE_REVIEW_NEEDS_ANALYSIS") == "1"
        write_file(
            workspace,
            "quality_reports/paper_review_test.md",
            (
                "# Paper Review\n\n## Fatal Flaws\n\nNone identified.\n\n"
                "## Major Requests\n\n- Needs new data to address reviewer concerns.\n\n"
                "## Over-Claims\n\nN/A\n"
            )
            if needs_data
            else "# Paper Review\n\n## Fatal Flaws\n\nNone identified.\n\n## Over-Claims\n\nN/A\n",
        )
        if os.environ.get("FAKE_CLAUDE_SKIP_SIDECARS") != "1":
            existing = list((workspace / "quality_reports").glob("review_triage_round_*.json"))
            idx = len(existing) + 1
            write_file(
                workspace,
                f"quality_reports/review_triage_round_{idx}.json",
                json.dumps(
                    {
                        "quality_score": 80 if (needs_data or needs_analysis) else 95,
                        "fatal_flaws_count": 0,
                        "requires_new_data": needs_data,
                        "requires_new_analysis": needs_analysis,
                        "revision_needed": False,
                        "caveats": [],
                        "reasoning": "Fake review triage.",
                    }
                ),
            )
        return "Review written."

    if p.startswith("/revise-paper"):
        write_file(
            workspace,
            "quality_reports/revision_summary_test.md",
            "# Revision Summary\n\nNo changes.",
        )
        return "Revision applied."

    if p.startswith("/proofread"):
        write_file(
            workspace,
            "quality_reports/test-draft_proofread.md",
            "# Proofread\n\nNo issues.",
        )
        return "Proofread done."

    if p.startswith("/validate-bib"):
        return "Bibliography OK."

    return "OK."


if __name__ == "__main__":
    sys.exit(main())

"""Orchestrates validation -> temp file -> tools -> normalized result.

The submitted code is written to a temporary file that static-analysis tools
read. It is never imported, compiled, or executed by PRism. The temp directory
is removed when analysis finishes. Source text is not logged or persisted.
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable

from prism.adapters.base import AdapterResult
from prism.adapters.bandit import run_bandit
from prism.adapters.ruff import run_ruff
from prism.inputs import sanitize_file_name, validate_source
from prism.models import SEVERITY_ORDER, AnalysisResult, Finding, ToolRun
from prism.runner import (
    ToolError,
    ToolMissingError,
    ToolTimeoutError,
    tool_version,
)

Adapter = Callable[[Path, list[str], str, float], AdapterResult]

DEFAULT_TIMEOUTS = {"ruff": 30.0, "bandit": 60.0}
ADAPTERS: dict[str, Adapter] = {"ruff": run_ruff, "bandit": run_bandit}


def analyze_source(
    source: str,
    file_name: str | None = None,
    *,
    adapters: dict[str, Adapter] | None = None,
    timeouts: dict[str, float] | None = None,
) -> AnalysisResult:
    """Analyze Python source text. Raises InputError for rejected input."""
    display_name = sanitize_file_name(file_name)
    validate_source(source)
    source_lines = source.splitlines()
    adapters = adapters or ADAPTERS
    timeouts = {**DEFAULT_TIMEOUTS, **(timeouts or {})}

    findings = []
    runs: list[ToolRun] = []
    with tempfile.TemporaryDirectory(prefix="prism_") as tmp:
        target = Path(tmp) / "target.py"
        target.write_text(source, encoding="utf-8")
        for tool, run in adapters.items():
            started = time.monotonic()
            version = tool_version(tool)
            try:
                res = run(target, source_lines, display_name, timeouts.get(tool, 30.0))
            except ToolMissingError as exc:
                runs.append(_failed(tool, "missing", exc, started, version))
            except ToolTimeoutError as exc:
                runs.append(_failed(tool, "timeout", exc, started, version))
            except ToolError as exc:
                runs.append(_failed(tool, "error", exc, started, version))
            else:
                findings.extend(res.findings)
                runs.append(
                    ToolRun(
                        tool=tool,  # type: ignore[arg-type]
                        status="partial" if res.warnings else "ok",
                        detail="; ".join(res.warnings) or None,
                        tool_version=version,
                        duration_s=round(time.monotonic() - started, 3),
                        finding_count=len(res.findings),
                    )
                )

    findings.sort(key=lambda f: (f.line_start, SEVERITY_ORDER[f.severity], f.rule_id))
    # Identical (tool, rule, line, message) findings would share an id; keep ids unique
    # so UI widgets and feedback can address each finding individually.
    findings = make_ids_unique(findings)
    return AnalysisResult(
        file_name=display_name,
        line_count=len(source_lines),
        tool_runs=runs,
        findings=findings,
    )


def make_ids_unique(findings: list[Finding]) -> list[Finding]:
    """Return findings whose ids are all unique, assigned deterministically in list order.

    The first finding with a given id keeps it; later ones become `<id>-2`, `<id>-3`, ...
    A generated id is also checked against every id already assigned, so it can never
    collide with a real id that happens to end in a suffix. Findings that already have a
    unique id are returned as the same objects. Renamed ones are new objects built with
    `dataclasses.replace`, so the input findings are never mutated and nothing but `id`
    changes.
    """
    used: set[str] = set()
    next_suffix: dict[str, int] = {}
    unique: list[Finding] = []
    for f in findings:
        candidate = f.id
        n = next_suffix.get(f.id, 2)
        while candidate in used:
            candidate = f"{f.id}-{n}"
            n += 1
        next_suffix[f.id] = n
        used.add(candidate)
        unique.append(f if candidate == f.id else replace(f, id=candidate))
    return unique


def _failed(tool: str, status: str, exc: Exception, started: float, version: str | None) -> ToolRun:
    return ToolRun(
        tool=tool,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        detail=str(exc),
        tool_version=version,
        duration_s=round(time.monotonic() - started, 3),
    )

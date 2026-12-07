"""Common data schema. Every tool's output is converted into these dataclasses.

Plain standard-library dataclasses with explicit validation in __post_init__
(no third-party dependency). Invalid values raise ValueError.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Optional, get_args

from prism._data import (
    Serializable,
    loads_json,
    need,
    parse_datetime,
    require_choice,
    require_dict,
    require_int,
    require_list_of,
    require_number,
    require_optional_choice,
    require_optional_int,
    require_optional_str,
    require_str,
)

SCHEMA_VERSION = "0.1"

Severity = Literal["high", "medium", "low", "info"]
SourceTool = Literal["ruff", "bandit"]
Category = Literal["security", "correctness", "bug-risk", "style", "other"]
Confidence = Literal["high", "medium", "low"]
ToolStatus = Literal["ok", "partial", "error", "missing", "timeout"]

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}


@dataclass(kw_only=True)
class Evidence(Serializable):
    """Why a finding exists: what the tool said and the code it points at."""

    tool_message: str
    snippet: Optional[str] = None
    snippet_start_line: Optional[int] = None
    reference_url: Optional[str] = None
    cwe_id: Optional[int] = None

    def __post_init__(self) -> None:
        require_str("tool_message", self.tool_message)
        require_optional_str("snippet", self.snippet)
        require_optional_int("snippet_start_line", self.snippet_start_line)
        require_optional_str("reference_url", self.reference_url)
        require_optional_int("cwe_id", self.cwe_id)

    @classmethod
    def from_dict(cls, data: Any) -> "Evidence":
        d = require_dict("evidence", data)
        return cls(
            tool_message=need(d, "tool_message"),
            snippet=d.get("snippet"),
            snippet_start_line=d.get("snippet_start_line"),
            reference_url=d.get("reference_url"),
            cwe_id=d.get("cwe_id"),
        )


@dataclass(kw_only=True)
class Finding(Serializable):
    id: str
    source_tool: SourceTool
    category: Category
    severity: Severity
    rule_id: str
    message: str
    file_path: str
    line_start: int
    line_end: int
    evidence: Evidence
    # Milestone 5 will add "ai" findings. Today everything is deterministic.
    origin: Literal["deterministic"] = "deterministic"
    # Only set when the tool itself reports one (Bandit does, Ruff does not).
    confidence: Optional[Confidence] = None
    suggested_fix: Optional[str] = None

    def __post_init__(self) -> None:
        require_str("id", self.id)
        require_choice("origin", self.origin, ("deterministic",))
        require_choice("source_tool", self.source_tool, get_args(SourceTool))
        require_choice("category", self.category, get_args(Category))
        require_choice("severity", self.severity, get_args(Severity))
        require_str("rule_id", self.rule_id)
        require_str("message", self.message)
        require_str("file_path", self.file_path)
        require_int("line_start", self.line_start, minimum=1)
        require_int("line_end", self.line_end, minimum=1)
        if self.line_end < self.line_start:
            raise ValueError("line_end must be >= line_start")
        if not isinstance(self.evidence, Evidence):
            raise ValueError("evidence must be an Evidence")
        require_optional_choice("confidence", self.confidence, get_args(Confidence))
        require_optional_str("suggested_fix", self.suggested_fix)

    @classmethod
    def from_dict(cls, data: Any) -> "Finding":
        d = require_dict("finding", data)
        return cls(
            id=need(d, "id"),
            origin=d.get("origin", "deterministic"),
            source_tool=need(d, "source_tool"),
            category=need(d, "category"),
            severity=need(d, "severity"),
            rule_id=need(d, "rule_id"),
            message=need(d, "message"),
            file_path=need(d, "file_path"),
            line_start=need(d, "line_start"),
            line_end=need(d, "line_end"),
            evidence=Evidence.from_dict(need(d, "evidence")),
            confidence=d.get("confidence"),
            suggested_fix=d.get("suggested_fix"),
        )


@dataclass(kw_only=True)
class ToolRun(Serializable):
    """Outcome of one tool invocation. Failures are recorded, never hidden."""

    tool: SourceTool
    status: ToolStatus
    detail: Optional[str] = None
    tool_version: Optional[str] = None
    duration_s: float = 0.0
    finding_count: int = 0

    def __post_init__(self) -> None:
        require_choice("tool", self.tool, get_args(SourceTool))
        require_choice("status", self.status, get_args(ToolStatus))
        require_optional_str("detail", self.detail)
        require_optional_str("tool_version", self.tool_version)
        self.duration_s = require_number("duration_s", self.duration_s)
        require_int("finding_count", self.finding_count)

    @classmethod
    def from_dict(cls, data: Any) -> "ToolRun":
        d = require_dict("tool_run", data)
        return cls(
            tool=need(d, "tool"),
            status=need(d, "status"),
            detail=d.get("detail"),
            tool_version=d.get("tool_version"),
            duration_s=d.get("duration_s", 0.0),
            finding_count=d.get("finding_count", 0),
        )


@dataclass(kw_only=True)
class AnalysisResult(Serializable):
    schema_version: str = SCHEMA_VERSION
    generated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    file_name: str
    line_count: int
    tool_runs: list[ToolRun]
    findings: list[Finding]

    def __post_init__(self) -> None:
        require_str("schema_version", self.schema_version)
        self.generated_at = parse_datetime("generated_at", self.generated_at)
        require_str("file_name", self.file_name)
        require_int("line_count", self.line_count, minimum=0)
        require_list_of("tool_runs", self.tool_runs, ToolRun)
        require_list_of("findings", self.findings, Finding)

    @property
    def all_tools_ok(self) -> bool:
        return all(r.status == "ok" for r in self.tool_runs)

    @classmethod
    def from_dict(cls, data: Any) -> "AnalysisResult":
        d = require_dict("analysis result", data)
        kwargs: dict[str, Any] = {}
        if "schema_version" in d:
            kwargs["schema_version"] = d["schema_version"]
        if "generated_at" in d:
            kwargs["generated_at"] = d["generated_at"]
        return cls(
            file_name=need(d, "file_name"),
            line_count=need(d, "line_count"),
            tool_runs=[ToolRun.from_dict(x) for x in _as_list("tool_runs", need(d, "tool_runs"))],
            findings=[Finding.from_dict(x) for x in _as_list("findings", need(d, "findings"))],
            **kwargs,
        )

    @classmethod
    def from_json(cls, text: str) -> "AnalysisResult":
        return cls.from_dict(loads_json(text))


def _as_list(name: str, value: Any) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list, got {type(value).__name__}")
    return value

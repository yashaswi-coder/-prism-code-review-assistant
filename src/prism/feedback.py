"""Human feedback on findings.

The export deliberately contains NO source code and NO tool message text
(messages can echo code, e.g. a hard-coded password literal). It holds only
metadata needed to study which rules reviewers find useful.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Optional, get_args

from prism._data import (
    Serializable,
    parse_datetime,
    require_choice,
    require_dict,
    require_int,
    require_list_of,
    require_optional_str,
    require_str,
)
from prism.models import AnalysisResult

FeedbackLabel = Literal["useful", "not_useful", "incorrect"]
# UI label -> stored verdict (None = not reviewed)
VERDICT_LABELS: dict[str, Optional[FeedbackLabel]] = {
    "Not reviewed": None,
    "Useful": "useful",
    "Not useful": "not_useful",
    "Incorrect": "incorrect",
}


def label_index(verdict: Optional[str]) -> int:
    return list(VERDICT_LABELS.values()).index(verdict) if verdict in VERDICT_LABELS.values() else 0


@dataclass(kw_only=True)
class FeedbackEntry(Serializable):
    finding_id: str
    source_tool: str
    rule_id: str
    category: str
    severity: str
    line_start: int
    line_end: int
    verdict: FeedbackLabel

    def __post_init__(self) -> None:
        for name in ("finding_id", "source_tool", "rule_id", "category", "severity"):
            require_str(name, getattr(self, name))
        require_int("line_start", self.line_start, minimum=1)
        require_int("line_end", self.line_end, minimum=1)
        require_choice("verdict", self.verdict, get_args(FeedbackLabel))


@dataclass(kw_only=True)
class FeedbackExport(Serializable):
    schema_version: str = "0.1"
    generated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    file_name: str
    tool_versions: dict
    entries: list

    def __post_init__(self) -> None:
        require_str("schema_version", self.schema_version)
        self.generated_at = parse_datetime("generated_at", self.generated_at)
        require_str("file_name", self.file_name)
        for tool, version in require_dict("tool_versions", self.tool_versions).items():
            require_str("tool_versions key", tool)
            require_optional_str(f"tool_versions[{tool!r}]", version)
        require_list_of("entries", self.entries, FeedbackEntry)


def build_feedback_export(result: AnalysisResult, verdicts: dict[str, str]) -> FeedbackExport:
    """Only findings present in `result` are exported; unknown ids are ignored."""
    entries = [
        FeedbackEntry(
            finding_id=f.id, source_tool=f.source_tool, rule_id=f.rule_id, category=f.category,
            severity=f.severity, line_start=f.line_start, line_end=f.line_end, verdict=verdicts[f.id],
        )
        for f in result.findings if verdicts.get(f.id)
    ]
    return FeedbackExport(
        file_name=result.file_name,
        tool_versions={r.tool: r.tool_version for r in result.tool_runs},
        entries=entries,
    )

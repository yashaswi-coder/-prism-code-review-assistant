"""Benchmark evaluation for deterministic (and, later, AI) review modes.

Definitions (also in benchmark/README.md):
- A *labeled issue* has a line range and a category. Ambiguous issues are
  excluded from precision and recall.
- Categories are compared by *group*: correctness and bug-risk both count as
  "defect"; security and style are their own groups.
- A finding is a TRUE POSITIVE if its line range overlaps a non-ambiguous
  labeled issue of the same group. Otherwise, if it overlaps an ambiguous issue
  (any category) it is AMBIGUOUS and excluded. Otherwise it is a FALSE POSITIVE.
- Precision = TP / (TP + FP), counted over findings. Several findings on one
  issue each count as TP, so duplicates can inflate precision.
- Recall = non-ambiguous issues matched by >= 1 finding / non-ambiguous issues.
- "False-positive rate" has no true negatives to divide by, so two honest
  proxies are reported: false positives per 1000 analyzed lines, and the share
  of *clean* cases that received >= 1 finding.
- 95% intervals are Wilson score intervals. With ~30 cases they are wide.
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from dataclasses import dataclass, field
from typing import Callable, Literal, Optional, get_args

from prism import __version__
from prism._data import (
    Serializable,
    loads_json,
    need,
    require_bool,
    require_choice,
    require_dict,
    require_int,
    require_list_of,
    require_number,
    require_optional_choice,
    require_str,
)
from prism.analyzer import analyze_source
from prism.inputs import MAX_BYTES
from prism.models import AnalysisResult, Finding

Split = Literal["dev", "test"]
Kind = Literal["clean", "buggy", "security", "ambiguous"]
Category = Literal["security", "correctness", "bug-risk", "style", "other"]
GROUPS = ("security", "defect", "style")
_GROUP = {"security": "security", "correctness": "defect", "bug-risk": "defect", "style": "style"}
MEDIUM_PLUS = {"high", "medium"}


def group_of(category: str) -> str:
    return _GROUP.get(category, "other")


# ----------------------------------------------------------------- label schema
@dataclass(kw_only=True)
class LabeledIssue(Serializable):
    lines: tuple[int, int]
    category: Category
    ambiguous: bool = False
    note: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.lines, (list, tuple)) or len(self.lines) != 2:
            raise ValueError(f"lines must be a [start, end] pair, got {self.lines!r}")
        start = require_int("lines[0]", self.lines[0], minimum=1)
        end = require_int("lines[1]", self.lines[1], minimum=1)
        if end < start:
            raise ValueError(f"invalid line range {(start, end)}")
        self.lines = (start, end)
        require_choice("category", self.category, get_args(Category))
        require_bool("ambiguous", self.ambiguous)
        require_str("note", self.note)

    @classmethod
    def from_dict(cls, data) -> "LabeledIssue":
        d = require_dict("issue", data)
        return cls(lines=need(d, "lines"), category=need(d, "category"),
                   ambiguous=d.get("ambiguous", False), note=d.get("note", ""))


@dataclass(kw_only=True)
class BenchmarkCase(Serializable):
    id: str
    file: str
    split: Split
    kind: Optional[Kind] = None  # optional so a second reviewer need not set it
    issues: list[LabeledIssue] = field(default_factory=list)

    def __post_init__(self) -> None:
        require_str("id", self.id)
        require_str("file", self.file)
        require_choice("split", self.split, get_args(Split))
        require_optional_choice("kind", self.kind, get_args(Kind))
        require_list_of("issues", self.issues, LabeledIssue)

    @classmethod
    def from_dict(cls, data) -> "BenchmarkCase":
        d = require_dict("case", data)
        issues = d.get("issues", [])
        if not isinstance(issues, list):
            raise ValueError("issues must be a list")
        return cls(id=need(d, "id"), file=need(d, "file"), split=need(d, "split"),
                   kind=d.get("kind"), issues=[LabeledIssue.from_dict(i) for i in issues])


@dataclass(kw_only=True)
class LabelSet(Serializable):
    annotator: str
    benchmark_version: str = "0.1"
    cases: list[BenchmarkCase]

    def __post_init__(self) -> None:
        require_str("annotator", self.annotator)
        require_str("benchmark_version", self.benchmark_version)
        require_list_of("cases", self.cases, BenchmarkCase)

    @classmethod
    def from_dict(cls, data) -> "LabelSet":
        d = require_dict("label set", data)
        cases = need(d, "cases")
        if not isinstance(cases, list):
            raise ValueError("cases must be a list")
        return cls(annotator=need(d, "annotator"), benchmark_version=d.get("benchmark_version", "0.1"),
                   cases=[BenchmarkCase.from_dict(c) for c in cases])

    @classmethod
    def from_json(cls, text: str) -> "LabelSet":
        return cls.from_dict(loads_json(text))


def load_labels(path: Path) -> LabelSet:
    return LabelSet.from_json(Path(path).read_text(encoding="utf-8"))


def validate_labels(labels: LabelSet, base_dir: Path) -> list[str]:
    """Structural checks only. Cannot judge whether a label is *correct*."""
    problems: list[str] = []
    ids = [c.id for c in labels.cases]
    problems += [f"duplicate case id: {i}" for i, n in Counter(ids).items() if n > 1]
    for c in labels.cases:
        path = Path(base_dir) / c.file
        if path.suffix != ".py" or not path.is_file():
            problems.append(f"{c.id}: case file missing or not .py: {c.file}")
            continue
        raw = path.read_bytes()
        if len(raw) > MAX_BYTES:
            problems.append(f"{c.id}: case file exceeds input limit")
        n_lines = len(raw.decode("utf-8").splitlines())
        for iss in c.issues:
            if iss.lines[1] > n_lines:
                problems.append(f"{c.id}: issue lines {iss.lines} beyond file length {n_lines}")
        firm = [i for i in c.issues if not i.ambiguous]
        if c.kind == "clean" and c.issues:
            problems.append(f"{c.id}: kind=clean but has labeled issues")
        if c.kind in ("buggy", "security") and not firm:
            problems.append(f"{c.id}: kind={c.kind} needs >= 1 non-ambiguous issue")
        if c.kind == "ambiguous" and not any(i.ambiguous for i in c.issues):
            problems.append(f"{c.id}: kind=ambiguous needs >= 1 ambiguous issue")
    return problems


def make_template(labels: LabelSet, annotator: str = "YOUR_NAME") -> LabelSet:
    """Blank label set for an independent second reviewer (no answers copied)."""
    return LabelSet(
        annotator=annotator,
        benchmark_version=labels.benchmark_version,
        cases=[BenchmarkCase(id=c.id, file=c.file, split=c.split) for c in labels.cases],
    )


# --------------------------------------------------------------------- matching
@dataclass(kw_only=True)
class FindingOutcome(Serializable):
    finding_id: str
    source_tool: str
    rule_id: str
    category: str
    severity: str
    line_start: int
    line_end: int
    outcome: Literal["tp", "fp", "ambiguous"]
    matched_issues: list[int] = field(default_factory=list)

    def __post_init__(self) -> None:
        for name in ("finding_id", "source_tool", "rule_id", "category", "severity"):
            require_str(name, getattr(self, name))
        require_int("line_start", self.line_start, minimum=1)
        require_int("line_end", self.line_end, minimum=1)
        require_choice("outcome", self.outcome, ("tp", "fp", "ambiguous"))
        if not isinstance(self.matched_issues, list):
            raise ValueError("matched_issues must be a list")


def _overlap(a0: int, a1: int, b0: int, b1: int) -> bool:
    return a0 <= b1 and b0 <= a1


def classify_findings(case: BenchmarkCase, findings: list[Finding]) -> list[FindingOutcome]:
    outcomes = []
    for f in findings:
        matched = [
            i for i, iss in enumerate(case.issues)
            if not iss.ambiguous
            and _overlap(f.line_start, f.line_end, *iss.lines)
            and group_of(iss.category) == group_of(f.category)
        ]
        if matched:
            outcome = "tp"
        elif any(iss.ambiguous and _overlap(f.line_start, f.line_end, *iss.lines) for iss in case.issues):
            outcome = "ambiguous"
        else:
            outcome = "fp"
        outcomes.append(FindingOutcome(
            finding_id=f.id, source_tool=f.source_tool, rule_id=f.rule_id, category=f.category,
            severity=f.severity, line_start=f.line_start, line_end=f.line_end,
            outcome=outcome, matched_issues=matched,
        ))
    return outcomes


# ---------------------------------------------------------------------- metrics
def wilson_interval(successes: int, total: int, z: float = 1.96) -> Optional[tuple[float, float]]:
    if total == 0:
        return None
    p = successes / total
    denom = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denom
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def _rate(num: int, den: int) -> dict:
    ci = wilson_interval(num, den)
    return {"num": num, "den": den, "value": (num / den) if den else None,
            "ci95": list(ci) if ci else None}


@dataclass(kw_only=True)
class CaseResult(Serializable):
    case_id: str
    split: Split
    kind: Optional[Kind]
    line_count: int
    latency_s: float
    tool_statuses: dict[str, str]
    outcomes: list[FindingOutcome]
    issue_groups: dict[int, str]  # non-ambiguous issue index -> group

    def __post_init__(self) -> None:
        require_str("case_id", self.case_id)
        require_choice("split", self.split, get_args(Split))
        require_optional_choice("kind", self.kind, get_args(Kind))
        require_int("line_count", self.line_count, minimum=0)
        self.latency_s = require_number("latency_s", self.latency_s)
        require_dict("tool_statuses", self.tool_statuses)
        require_list_of("outcomes", self.outcomes, FindingOutcome)
        require_dict("issue_groups", self.issue_groups)


def compute_metrics(results: list[CaseResult], *, split: Optional[str] = None,
                    medium_plus: bool = False) -> dict:
    tp = fp = amb = issues_total = detected_total = lines_total = 0
    clean_cases = clean_with_findings = 0
    by_group = {g: Counter() for g in GROUPS}
    by_tool: dict[str, Counter] = defaultdict(Counter)
    selected = [r for r in results if split is None or r.split == split]
    for r in selected:
        outs = [o for o in r.outcomes if not medium_plus or o.severity in MEDIUM_PLUS]
        lines_total += r.line_count
        detected: set[int] = set()
        for o in outs:
            g = group_of(o.category)
            by_tool[o.source_tool][o.outcome] += 1
            if o.outcome == "tp":
                tp += 1
                by_group.setdefault(g, Counter())["tp"] += 1
                detected.update(o.matched_issues)
            elif o.outcome == "fp":
                fp += 1
                by_group.setdefault(g, Counter())["fp"] += 1
            else:
                amb += 1
        for idx, g in r.issue_groups.items():
            issues_total += 1
            by_group.setdefault(g, Counter())["issues"] += 1
            if idx in detected:
                detected_total += 1
                by_group[g]["detected"] += 1
        if r.kind == "clean":
            clean_cases += 1
            clean_with_findings += bool(outs)
    return {
        "cases": len(selected),
        "findings": {"tp": tp, "fp": fp, "ambiguous": amb},
        "precision": _rate(tp, tp + fp),
        "recall": _rate(detected_total, issues_total),
        "fp_per_kloc": (fp / (lines_total / 1000)) if lines_total else None,
        "clean_case_false_alarm_rate": _rate(clean_with_findings, clean_cases),
        "by_group": {
            g: {"precision": _rate(c["tp"], c["tp"] + c["fp"]),
                "recall": _rate(c["detected"], c["issues"])}
            for g, c in by_group.items()
        },
        "by_tool": {t: dict(c) for t, c in by_tool.items()},
    }


# -------------------------------------------------------------------- agreement
def agreement(a: LabelSet, b: LabelSet) -> dict:
    """Agreement between two reviewers on (case x group): 'has any labeled issue'."""
    bm = {c.id: c for c in b.cases}
    pairs = []
    for ca in a.cases:
        cb = bm.get(ca.id)
        if cb is None:
            continue
        for g in GROUPS:
            pairs.append((any(group_of(i.category) == g for i in ca.issues),
                          any(group_of(i.category) == g for i in cb.issues)))
    n = len(pairs)
    if n == 0:
        return {"items": 0, "percent_agreement": None, "cohens_kappa": None}
    po = sum(x == y for x, y in pairs) / n
    pa, pb = sum(x for x, _ in pairs) / n, sum(y for _, y in pairs) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    kappa = None if pe == 1 else (po - pe) / (1 - pe)
    return {"items": n, "percent_agreement": po, "cohens_kappa": kappa}


# ------------------------------------------------------------------- evaluation
Analyze = Callable[[str, Optional[str]], AnalysisResult]


def evaluate(labels: LabelSet, base_dir: Path, *, repeats: int = 3,
             analyze: Analyze = analyze_source) -> dict:
    results: list[CaseResult] = []
    tool_issues: list[dict] = []
    for case in labels.cases:
        source = (Path(base_dir) / case.file).read_text(encoding="utf-8")
        name = Path(case.file).name
        latencies, first = [], None
        for _ in range(max(1, repeats)):
            t0 = time.monotonic()
            res = analyze(source, name)
            latencies.append(time.monotonic() - t0)
            first = first or res
        statuses = {t.tool: t.status for t in first.tool_runs}
        tool_issues += [{"case": case.id, "tool": t, "status": s} for t, s in statuses.items() if s != "ok"]
        results.append(CaseResult(
            case_id=case.id, split=case.split, kind=case.kind, line_count=first.line_count,
            latency_s=statistics.median(latencies), tool_statuses=statuses,
            outcomes=classify_findings(case, first.findings),
            issue_groups={i: group_of(iss.category) for i, iss in enumerate(case.issues) if not iss.ambiguous},
        ))
    slices = {}
    for split in (None, "dev", "test"):
        for mp in (False, True):
            slices[f"{split or 'all'}|{'medium+' if mp else 'all-severities'}"] = compute_metrics(
                results, split=split, medium_plus=mp)
    lat = [r.latency_s for r in results]
    cases_by_id = {c.id: c for c in labels.cases}
    missed = []
    for r in results:
        det = {i for o in r.outcomes for i in o.matched_issues}
        for idx in r.issue_groups:
            if idx not in det:
                iss = cases_by_id[r.case_id].issues[idx]
                missed.append({"case": r.case_id, "split": r.split, "lines": list(iss.lines),
                               "category": iss.category, "note": iss.note})
    fp_by_rule = Counter((o.source_tool, o.rule_id) for r in results for o in r.outcomes if o.outcome == "fp")
    return {
        "metadata": {
            "prism_version": __version__,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "python": platform.python_version(),
            "tool_versions": {t.tool: t.tool_version for t in analyze("x = 1\n", "x.py").tool_runs},
            "annotator": labels.annotator,
            "benchmark_version": labels.benchmark_version,
            "repeats_for_latency": repeats,
            "mode": "static-only (Ruff + Bandit); no model used",
        },
        "tool_issues": tool_issues,
        "latency_s": {"mean": statistics.mean(lat), "median": statistics.median(lat), "max": max(lat)},
        "model_cost": "not applicable (no model used)",
        "slices": slices,
        "missed_issues": missed,
        "false_positives_by_rule": [{"tool": t, "rule": r, "count": n} for (t, r), n in fp_by_rule.most_common()],
        "cases": [r.to_dict() for r in results],
    }


# --------------------------------------------------------------------- rendering
def _fmt(rate: dict) -> str:
    if rate["value"] is None:
        return "n/a"
    lo, hi = rate["ci95"]
    return f"{rate['value']:.2f} ({rate['num']}/{rate['den']}; 95% CI {lo:.2f}-{hi:.2f})"


def render_markdown(report: dict, agree: Optional[dict] = None) -> str:
    m = report["metadata"]
    out = [
        "# Static-only baseline results (Ruff + Bandit)", "",
        f"- Generated: {m['generated_at']} | PRism {m['prism_version']} | Python {m['python']}",
        f"- Tools: {m['tool_versions']}",
        f"- Labels by: **{m['annotator']}** (benchmark v{m['benchmark_version']})",
        "- No tuning has been done on either split. `dev` is reserved for tuning in later milestones;",
        "  `test` should stay frozen.",
        "- These numbers describe a small synthetic benchmark. See benchmark/README.md for limits.", "",
    ]
    if report["tool_issues"]:
        out += ["**WARNING: some tool runs did not finish cleanly; metrics may be invalid:** "
                f"{report['tool_issues']}", ""]
    out += ["## Overall", "",
            "| Slice | Precision | Recall | FP / 1000 lines | Clean cases with >=1 finding "
            "| TP / FP / ambiguous findings |",
            "|---|---|---|---|---|---|"]
    for name, s in report["slices"].items():
        f = s["findings"]
        fpk = "n/a" if s["fp_per_kloc"] is None else f"{s['fp_per_kloc']:.1f}"
        out.append(f"| {name} | {_fmt(s['precision'])} | {_fmt(s['recall'])} | {fpk} | "
                   f"{_fmt(s['clean_case_false_alarm_rate'])} | {f['tp']} / {f['fp']} / {f['ambiguous']} |")
    for title, key in (("By category group (all cases, all severities)", "all|all-severities"),
                       ("By category group (test split only)", "test|all-severities")):
        out += ["", f"## {title}", "", "| Group | Precision | Recall |", "|---|---|---|"]
        for g, v in report["slices"][key]["by_group"].items():
            out.append(f"| {g} | {_fmt(v['precision'])} | {_fmt(v['recall'])} |")
    out += ["", "## By tool (all cases, all severities)", "", "| Tool | TP | FP | Ambiguous |", "|---|---|---|---|"]
    for t, c in report["slices"]["all|all-severities"]["by_tool"].items():
        out.append(f"| {t} | {c.get('tp', 0)} | {c.get('fp', 0)} | {c.get('ambiguous', 0)} |")
    out += ["", "## Missed labeled issues (false negatives)", ""]
    out += [f"- `{x['case']}` ({x['split']}) lines {x['lines']} [{x['category']}]: {x['note']}"
            for x in report["missed_issues"]] or ["_None._"]
    out += ["", "## False-positive findings by rule", ""]
    out += [f"- {x['tool']} {x['rule']}: {x['count']}" for x in report["false_positives_by_rule"]] or ["_None._"]
    lat = report["latency_s"]
    out += ["", "## Latency and cost", "",
            f"- Per-case wall time (median of {m['repeats_for_latency']} runs; includes tool process start-up): "
            f"mean {lat['mean']:.3f}s, median {lat['median']:.3f}s, max {lat['max']:.3f}s",
            f"- Model cost: {report['model_cost']}", ""]
    out += ["## Reviewer agreement", ""]
    if agree is None:
        out.append("Not computed: only one label set exists (no second reviewer yet).")
    else:
        k = agree["cohens_kappa"]
        out.append(f"- Items (case x group): {agree['items']}; percent agreement "
                   f"{agree['percent_agreement']:.2f}; Cohen's kappa {'undefined' if k is None else f'{k:.2f}'}")
    return "\n".join(out) + "\n"


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m prism.evaluation")
    p.add_argument("--labels", default="benchmark/labels.json")
    p.add_argument("--second-labels", help="independent second reviewer's label file")
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--out-dir", default="benchmark/results")
    p.add_argument("--make-template", metavar="PATH", help="write a blank label file for a second reviewer")
    args = p.parse_args(argv)

    labels_path = Path(args.labels)
    try:
        labels = load_labels(labels_path)
    except (OSError, ValueError) as exc:
        print(f"Could not load labels from {labels_path}: {exc}", file=sys.stderr)
        return 2
    base = labels_path.parent
    problems = validate_labels(labels, base)
    if problems:
        print("Benchmark validation failed:\n- " + "\n- ".join(problems), file=sys.stderr)
        return 2
    if args.make_template:
        template = make_template(labels).to_json(indent=2) + "\n"
        Path(args.make_template).write_text(template, encoding="utf-8")
        print(f"Wrote blank template to {args.make_template}")
        return 0

    agree = None
    if args.second_labels:
        try:
            second = load_labels(Path(args.second_labels))
        except (OSError, ValueError) as exc:
            print(f"Could not load second labels: {exc}", file=sys.stderr)
            return 2
        extra = validate_labels(second, base)
        if extra:
            print("Second label file failed validation:\n- " + "\n- ".join(extra), file=sys.stderr)
            return 2
        agree = agreement(labels, second)
    report = evaluate(labels, base, repeats=args.repeats)
    report["reviewer_agreement"] = agree
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "static_baseline.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md = render_markdown(report, agree)
    (out_dir / "static_baseline.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

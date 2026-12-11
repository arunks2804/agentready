"""Eval harness: measure gap agent recall and precision against ground truth.

Usage:
    from app.eval import run_gap_eval, EvalResult
    result = run_gap_eval("payments-service")
    print(result.summary())
"""
import json
from dataclasses import dataclass, field
from pathlib import Path

GROUND_TRUTH_PATH = Path(__file__).resolve().parent.parent / "samples" / "nova" / "eval" / "ground_truth.json"


def load_ground_truth(service_id: str | None = None) -> list[dict]:
    data = json.loads(GROUND_TRUTH_PATH.read_text(encoding="utf-8"))
    gaps = data["gaps"]
    if service_id:
        gaps = [g for g in gaps if g["service"] == service_id]
    return gaps


@dataclass
class EvalResult:
    service_id: str
    ground_truth: list[dict]          # all known gaps
    found: list[dict]                 # agent findings matched to ground truth
    missed: list[dict]                # ground truth gaps the agent missed
    hallucinated: list[dict]          # agent findings with no ground truth match
    agent_findings: list[dict]        # raw agent output

    @property
    def recall(self) -> float:
        if not self.ground_truth:
            return 1.0
        return round(len(self.found) / len(self.ground_truth), 3)

    @property
    def precision(self) -> float | None:
        total = len(self.found) + len(self.hallucinated)
        if total == 0:
            return None  # undefined: agent made no claims
        return round(len(self.found) / total, 3)

    @property
    def f1(self) -> float | None:
        p, r = self.precision, self.recall
        if p is None:
            return None  # undefined when precision is undefined
        if p + r == 0:
            return 0.0
        return round(2 * p * r / (p + r), 3)

    def summary(self) -> str:
        lines = [
            f"=== Eval: {self.service_id} ===",
            f"Ground truth gaps : {len(self.ground_truth)}",
            f"Agent found       : {len(self.agent_findings)}",
            f"Matched (TP)      : {len(self.found)}",
            f"Missed  (FN)      : {len(self.missed)}",
            f"Hallucinated (FP) : {len(self.hallucinated)}",
            f"Recall            : {self.recall:.1%}",
            f"Precision         : {self.precision:.1%}",
            f"F1                : {self.f1:.3f}",
        ]
        if self.missed:
            lines.append("\nMissed gaps:")
            for g in self.missed:
                lines.append(f"  [{g['id']}] {g['title']}")
        if self.hallucinated:
            lines.append("\nHallucinated (not in ground truth):")
            for f_ in self.hallucinated:
                lines.append(f"  - {f_['title']}")
        return "\n".join(lines)


def _matches(finding: dict, gap: dict) -> bool:
    """True if the agent finding covers the planted gap.

    Matching strategy (any one is enough):
    1. Finding title contains the gap title keywords
    2. Finding evidence cites the gap's evidence_file
    3. Finding dimension matches and evidence cites the code_file
    """
    title_words = set(gap["title"].lower().split())
    finding_text = (finding.get("title", "") + " " + finding.get("explanation", "")).lower()
    keyword_hits = sum(1 for w in title_words if len(w) > 4 and w in finding_text)
    if keyword_hits >= 2:
        return True

    evidence_files = {e.get("file", "") for e in finding.get("evidence", [])}
    if gap["evidence_file"] in evidence_files:
        return True
    if gap.get("code_file") in evidence_files and finding.get("dimension") == gap["dimension"]:
        return True

    return False


def score_findings(agent_findings: list[dict], ground_truth: list[dict]) -> tuple[list, list, list]:
    """Return (found, missed, hallucinated)."""
    matched_gaps = set()
    matched_findings = set()

    for gi, gap in enumerate(ground_truth):
        for fi, finding in enumerate(agent_findings):
            if fi in matched_findings:
                continue
            if _matches(finding, gap):
                matched_gaps.add(gi)
                matched_findings.add(fi)
                break

    found = [ground_truth[i] for i in matched_gaps]
    missed = [ground_truth[i] for i in range(len(ground_truth)) if i not in matched_gaps]
    hallucinated = [agent_findings[i] for i in range(len(agent_findings)) if i not in matched_findings]
    return found, missed, hallucinated


def eval_from_run(run: dict) -> EvalResult:
    """Score a completed agent_run against ground truth."""
    service_id = run["service_id"]
    ground_truth = load_ground_truth(service_id)
    outcomes = run.get("result", {}).get("outcomes", [])

    # outcomes from jobs.run_gap contain the finding dicts with title/dimension/evidence
    agent_findings = []
    for o in outcomes:
        if isinstance(o, dict) and o.get("action") in ("created", "updated"):
            agent_findings.append(o)

    found, missed, hallucinated = score_findings(agent_findings, ground_truth)
    return EvalResult(
        service_id=service_id,
        ground_truth=ground_truth,
        found=found,
        missed=missed,
        hallucinated=hallucinated,
        agent_findings=agent_findings,
    )


def eval_from_findings(service_id: str, findings: list[dict]) -> EvalResult:
    """Score a list of findings (from store.list_findings) against ground truth."""
    ground_truth = load_ground_truth(service_id)
    agent_findings = [f for f in findings if f.get("source") == "agent"]
    found, missed, hallucinated = score_findings(agent_findings, ground_truth)
    return EvalResult(
        service_id=service_id,
        ground_truth=ground_truth,
        found=found,
        missed=missed,
        hallucinated=hallucinated,
        agent_findings=agent_findings,
    )

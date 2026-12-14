"""Data models for regression-test bite-rate evaluation (``ruleproof testbite``)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

TestOutcome = Literal["bite", "dead", "error", "skipped"]
CommitOutcome = Literal["bite", "dead", "error", "excluded"]
SelectionMode = Literal["diff_tests", "touched_files"]


@dataclass(slots=True)
class FileChangeInfo:
    """One file entry from a commit's ``git diff-tree --name-status`` output."""

    status: str  # "A", "M", "D", "R", "C", "T"
    path: str
    old_path: str | None = None


@dataclass(slots=True)
class CandidateCommit:
    """A commit that passed static scan filters and is ready for worktree evaluation."""

    repo: str
    sha: str
    parent_sha: str
    subject: str
    date: str
    test_files: list[str]
    source_files: list[str]
    non_test_changes: list[FileChangeInfo]
    selected_tests: dict[str, list[str]] = field(default_factory=dict)


@dataclass(slots=True)
class TestCaseResult:
    """Outcome of one test case when run with non-test changes reverted."""

    nodeid: str
    outcome: TestOutcome
    detail: str = ""
    error_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"nodeid": self.nodeid, "outcome": self.outcome}
        if self.detail:
            out["detail"] = self.detail
        if self.error_kind is not None:
            out["error_kind"] = self.error_kind
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TestCaseResult:
        outcome = data["outcome"]
        if outcome not in ("bite", "dead", "error", "skipped"):
            raise ValueError(f"invalid test outcome: {outcome!r}")
        return cls(
            nodeid=str(data["nodeid"]),
            outcome=outcome,
            detail=str(data.get("detail", "")),
            error_kind=str(data["error_kind"]) if data.get("error_kind") is not None else None,
        )


@dataclass(slots=True)
class CommitResult:
    """Recorded bite-rate result for a single candidate commit."""

    repo: str
    sha: str
    parent_sha: str | None
    subject: str
    date: str
    outcome: CommitOutcome
    exclusion_reason: str | None = None
    error_reason: str | None = None
    test_files: list[str] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)
    selection_mode: SelectionMode = "touched_files"
    tests: list[TestCaseResult] = field(default_factory=list)
    baseline_runs: int = 0
    duration_s: float = 0.0
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "sha": self.sha,
            "parent_sha": self.parent_sha,
            "subject": self.subject,
            "date": self.date,
            "outcome": self.outcome,
            "exclusion_reason": self.exclusion_reason,
            "error_reason": self.error_reason,
            "test_files": list(self.test_files),
            "source_files": list(self.source_files),
            "selection_mode": self.selection_mode,
            "tests": [t.to_dict() for t in self.tests],
            "baseline_runs": self.baseline_runs,
            "duration_s": round(self.duration_s, 3),
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CommitResult:
        outcome = data["outcome"]
        if outcome not in ("bite", "dead", "error", "excluded"):
            raise ValueError(f"invalid commit outcome: {outcome!r}")
        selection_mode = data.get("selection_mode", "touched_files")
        if selection_mode not in ("diff_tests", "touched_files"):
            raise ValueError(f"invalid selection_mode: {selection_mode!r}")
        raw_tests = data.get("tests", [])
        tests = [TestCaseResult.from_dict(t) for t in raw_tests]
        return cls(
            repo=str(data["repo"]),
            sha=str(data["sha"]),
            parent_sha=str(data["parent_sha"]) if data.get("parent_sha") is not None else None,
            subject=str(data.get("subject", "")),
            date=str(data.get("date", "")),
            outcome=outcome,
            exclusion_reason=(
                str(data["exclusion_reason"]) if data.get("exclusion_reason") is not None else None
            ),
            error_reason=(
                str(data["error_reason"]) if data.get("error_reason") is not None else None
            ),
            test_files=[str(x) for x in data.get("test_files", [])],
            source_files=[str(x) for x in data.get("source_files", [])],
            selection_mode=selection_mode,
            tests=tests,
            baseline_runs=int(data.get("baseline_runs", 0)),
            duration_s=float(data.get("duration_s", 0.0)),
            detail=str(data.get("detail", "")),
        )


@dataclass(slots=True)
class ScanSummary:
    """Static scan summary for one repository."""

    repo: str
    commits_scanned: int
    candidates: list[CandidateCommit]
    exclusions: dict[str, int] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class Interval:
    """Closed confidence interval ``[lower, upper]`` on ``[0, 1]``."""

    lower: float
    upper: float

    def to_dict(self) -> dict[str, float]:
        return {"lower": round(self.lower, 6), "upper": round(self.upper, 6)}


@dataclass(slots=True)
class RateSummary:
    """Bite-rate counts and confidence intervals."""

    bites: int
    dead: int
    errors: int
    excluded: int
    rate: float | None
    wilson: Interval | None
    cluster_bootstrap: Interval | None = None

    @property
    def evaluable(self) -> int:
        return self.bites + self.dead

    def to_dict(self) -> dict[str, Any]:
        return {
            "bites": self.bites,
            "dead": self.dead,
            "evaluable": self.evaluable,
            "errors": self.errors,
            "excluded": self.excluded,
            "rate": round(self.rate, 6) if self.rate is not None else None,
            "wilson_95": self.wilson.to_dict() if self.wilson is not None else None,
            "cluster_bootstrap_95": (
                self.cluster_bootstrap.to_dict() if self.cluster_bootstrap is not None else None
            ),
        }


@dataclass(slots=True)
class RepoSummary:
    """Per-repository aggregate statistics."""

    repo: str
    commits_scanned: int
    candidates: int
    commit_rate: RateSummary
    test_rate: RateSummary
    exclusions: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "commits_scanned": self.commits_scanned,
            "candidates": self.candidates,
            "commit_rate": self.commit_rate.to_dict(),
            "test_rate": self.test_rate.to_dict(),
            "exclusions": dict(sorted(self.exclusions.items())),
        }


@dataclass(slots=True)
class DeadTestEntry:
    """One entry in the dead-test gallery."""

    repo: str
    sha: str
    date: str
    subject: str
    commit_outcome: CommitOutcome
    test_files: list[str]
    dead_tests: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "sha": self.sha,
            "date": self.date,
            "subject": self.subject,
            "commit_outcome": self.commit_outcome,
            "test_files": list(self.test_files),
            "dead_tests": list(self.dead_tests),
        }


@dataclass(slots=True)
class TestbiteReport:
    """Complete aggregated report across one or more repositories."""

    tool_version: str
    repos: list[RepoSummary]
    overall_commits: RateSummary
    overall_tests: RateSummary
    exclusions: dict[str, int]
    results: list[CommitResult]
    dead_gallery: list[DeadTestEntry]
    bootstrap_resamples: int = 2000
    bootstrap_seed: int = 0

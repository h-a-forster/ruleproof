"""Regression-test bite-rate evaluation (``ruleproof testbite``).

Measures how often regression tests added or modified in fix commits fail when only the
non-test changes of each commit are reverted inside an isolated throwaway git worktree.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from ruleproof.diff import repo_root
from ruleproof.errors import ConfigError, GitError
from ruleproof.testbite.git_ops import (
    DEFAULT_FIX_PATTERN,
    DEFAULT_IGNORE_PATTERNS,
    DEFAULT_TEST_PATTERNS,
    ThrowawayWorktree,
    scan_repo,
)
from ruleproof.testbite.models import (
    CandidateCommit,
    CommitOutcome,
    CommitResult,
    DeadTestEntry,
    FileChangeInfo,
    Interval,
    RateSummary,
    RepoSummary,
    ScanSummary,
    SelectionMode,
    TestbiteReport,
    TestCaseResult,
    TestOutcome,
)
from ruleproof.testbite.report import render_json, render_markdown, render_report, render_text
from ruleproof.testbite.runner import RunnerKind, ScopeKind, evaluate_commit
from ruleproof.testbite.stats import (
    cluster_bootstrap_interval,
    summarize_results,
    wilson_interval,
)
from ruleproof.testbite.store import append_result, completed_keys, load_results

__all__ = [
    "DEFAULT_FIX_PATTERN",
    "DEFAULT_IGNORE_PATTERNS",
    "DEFAULT_TEST_PATTERNS",
    "CandidateCommit",
    "CommitOutcome",
    "CommitResult",
    "DeadTestEntry",
    "FileChangeInfo",
    "Interval",
    "RateSummary",
    "RepoSummary",
    "RunnerKind",
    "ScanSummary",
    "ScopeKind",
    "SelectionMode",
    "TestCaseResult",
    "TestOutcome",
    "TestbiteReport",
    "ThrowawayWorktree",
    "append_result",
    "cluster_bootstrap_interval",
    "completed_keys",
    "evaluate_commit",
    "load_results",
    "render_json",
    "render_markdown",
    "render_report",
    "render_text",
    "run_testbite",
    "scan_repo",
    "summarize_results",
    "wilson_interval",
]


def _resolve_repo_labels(repos: Sequence[Path]) -> list[tuple[Path, str]]:
    """Resolve each repo path to its git root and assign a unique display label."""
    roots = [repo_root(p) for p in repos]
    counts: dict[str, int] = {}
    for root in roots:
        counts[root.name] = counts.get(root.name, 0) + 1
    labeled: list[tuple[Path, str]] = []
    seen_labels: set[str] = set()
    for root in roots:
        label = root.name
        if counts[label] > 1 or label in seen_labels:
            parent_name = root.parent.name
            candidate = f"{parent_name}/{label}" if parent_name else label
            idx = 2
            while candidate in seen_labels:
                candidate = f"{label}-{idx}"
                idx += 1
            label = candidate
        seen_labels.add(label)
        labeled.append((root, label))
    return labeled


def run_testbite(
    repos: Sequence[Path],
    *,
    rev_range: str | None = None,
    since: str | None = None,
    until: str | None = None,
    max_commits: int | None = None,
    max_candidates: int | None = None,
    test_patterns: Sequence[str] = DEFAULT_TEST_PATTERNS,
    ignore_patterns: Sequence[str] = DEFAULT_IGNORE_PATTERNS,
    fix_pattern: str | None = DEFAULT_FIX_PATTERN,
    runner: RunnerKind = "auto",
    test_cmd: str | None = None,
    flaky_runs: int = 1,
    timeout: float = 120.0,
    scope: ScopeKind = "touched-tests",
    results_file: Path | None = None,
    bootstrap_resamples: int = 2000,
    seed: int = 0,
    progress: Callable[[str], None] | None = None,
) -> TestbiteReport:
    """Scan ``repos``, evaluate candidate commits in throwaway worktrees, and aggregate stats.

    When ``results_file`` is provided, previously completed ``(repo, sha)`` records are loaded
    and skipped, and each newly evaluated commit is appended to the JSONL file immediately.
    """
    if not repos:
        raise ConfigError("at least one repository is required")
    if flaky_runs < 1:
        raise ConfigError(f"flaky_runs must be >= 1, got {flaky_runs}")
    if timeout <= 0:
        raise ConfigError(f"timeout must be > 0, got {timeout}")
    if bootstrap_resamples < 1:
        raise ConfigError(f"bootstrap_resamples must be >= 1, got {bootstrap_resamples}")

    labeled_repos = _resolve_repo_labels(repos)

    stored: dict[tuple[str, str], CommitResult] = {}
    if results_file is not None:
        for prev in load_results(results_file):
            stored[(prev.repo, prev.sha)] = prev

    scan_summaries: list[ScanSummary] = []
    ordered_results: list[CommitResult] = []

    for root, label in labeled_repos:
        if progress:
            progress(f"[{label}] scanning git history...")
        scan = scan_repo(
            root,
            repo_name=label,
            rev_range=rev_range,
            since=since,
            until=until,
            max_commits=max_commits,
            max_candidates=max_candidates,
            test_patterns=test_patterns,
            ignore_patterns=ignore_patterns,
            fix_pattern=fix_pattern,
        )
        scan_summaries.append(scan)

        pending = [c for c in scan.candidates if (c.repo, c.sha) not in stored]
        skipped = len(scan.candidates) - len(pending)
        if progress:
            progress(
                f"[{label}] scanned {scan.commits_scanned} commits -> "
                f"{len(scan.candidates)} candidates ({skipped} cached, {len(pending)} to run)"
            )

        if pending:
            try:
                with ThrowawayWorktree(root, pending[0].sha) as wt:
                    for idx, cand in enumerate(pending, 1):
                        if progress:
                            progress(
                                f"[{label}] ({idx}/{len(pending)}) {cand.sha[:10]} {cand.subject}"
                            )
                        res = evaluate_commit(
                            wt,
                            cand,
                            runner=runner,
                            test_cmd=test_cmd,
                            flaky_runs=flaky_runs,
                            timeout=timeout,
                            scope=scope,
                        )
                        stored[(res.repo, res.sha)] = res
                        if results_file is not None:
                            append_result(results_file, res)
            except GitError as exc:
                for cand in pending:
                    if (cand.repo, cand.sha) not in stored:
                        res = CommitResult(
                            repo=cand.repo,
                            sha=cand.sha,
                            parent_sha=cand.parent_sha,
                            subject=cand.subject,
                            date=cand.date,
                            outcome="excluded",
                            exclusion_reason="worktree_error",
                            test_files=list(cand.test_files),
                            source_files=list(cand.source_files),
                            detail=str(exc),
                        )
                        stored[(res.repo, res.sha)] = res
                        if results_file is not None:
                            append_result(results_file, res)

        for cand in scan.candidates:
            cached_res = stored.get((cand.repo, cand.sha))
            if cached_res is not None:
                ordered_results.append(cached_res)

    return summarize_results(
        ordered_results,
        scan_summaries,
        bootstrap_resamples=bootstrap_resamples,
        seed=seed,
    )

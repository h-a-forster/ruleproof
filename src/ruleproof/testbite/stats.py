"""Statistical summaries for testbite: Wilson intervals and repo-level cluster bootstrap."""

from __future__ import annotations

import math
import random
from collections import Counter
from collections.abc import Sequence

from ruleproof import __version__
from ruleproof.testbite.models import (
    CommitResult,
    DeadTestEntry,
    Interval,
    RateSummary,
    RepoSummary,
    ScanSummary,
    TestbiteReport,
)

Z_95 = 1.959963984540054


def wilson_interval(successes: int, total: int, *, z: float = Z_95) -> Interval | None:
    """Two-sided Wilson score confidence interval for ``successes / total``.

    Returns ``None`` when ``total == 0``. Raises ``ValueError`` for negative counts,
    ``successes > total``, or non-positive ``z``.
    """
    if total < 0 or successes < 0 or successes > total:
        raise ValueError(f"invalid counts: successes={successes}, total={total}")
    if z <= 0 or not math.isfinite(z):
        raise ValueError(f"z must be finite and positive, got {z!r}")
    if total == 0:
        return None
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)
    lo = 0.0 if successes == 0 else max(0.0, center - half)
    hi = 1.0 if successes == total else min(1.0, center + half)
    return Interval(lower=lo + 0.0, upper=hi + 0.0)


def cluster_bootstrap_interval(
    clusters: Sequence[tuple[int, int]],
    *,
    n_resamples: int = 2000,
    alpha: float = 0.05,
    seed: int = 0,
) -> Interval | None:
    """Percentile cluster bootstrap CI over ``(successes, total)`` clusters (repositories).

    Empty clusters (``total == 0``) are dropped before resampling. Returns ``None`` when
    fewer than 2 non-empty clusters exist, since resampling a single cluster cannot estimate
    between-cluster variance.
    """
    if n_resamples < 1:
        raise ValueError(f"n_resamples must be >= 1, got {n_resamples}")
    if not (0.0 < alpha < 1.0):
        raise ValueError(f"alpha must lie in (0, 1), got {alpha}")
    valid: list[tuple[int, int]] = []
    for successes, total in clusters:
        if total < 0 or successes < 0 or successes > total:
            raise ValueError(f"invalid cluster counts: successes={successes}, total={total}")
        if total > 0:
            valid.append((successes, total))
    k = len(valid)
    if k < 2:
        return None

    rng = random.Random(seed)
    estimates: list[float] = []
    for _ in range(n_resamples):
        num = 0
        den = 0
        for _ in range(k):
            s, t = valid[rng.randrange(k)]
            num += s
            den += t
        estimates.append(num / den)
    estimates.sort()
    lo = _percentile(estimates, alpha / 2.0)
    hi = _percentile(estimates, 1.0 - alpha / 2.0)
    return Interval(lower=max(0.0, lo) + 0.0, upper=min(1.0, hi) + 0.0)


def _percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile ``q`` in ``[0, 1]`` of a non-empty sorted sequence."""
    n = len(sorted_values)
    if n == 1:
        return sorted_values[0]
    pos = q * (n - 1)
    lo_idx = math.floor(pos)
    hi_idx = math.ceil(pos)
    if lo_idx == hi_idx:
        return sorted_values[lo_idx]
    weight = pos - lo_idx
    return sorted_values[lo_idx] * (1.0 - weight) + sorted_values[hi_idx] * weight


def _rate_summary(
    bites: int,
    dead: int,
    errors: int,
    excluded: int,
    *,
    cluster_bootstrap: Interval | None = None,
) -> RateSummary:
    evaluable = bites + dead
    rate = (bites / evaluable) if evaluable > 0 else None
    return RateSummary(
        bites=bites,
        dead=dead,
        errors=errors,
        excluded=excluded,
        rate=rate,
        wilson=wilson_interval(bites, evaluable),
        cluster_bootstrap=cluster_bootstrap,
    )


def summarize_results(
    results: Sequence[CommitResult],
    scan_summaries: Sequence[ScanSummary] = (),
    *,
    bootstrap_resamples: int = 2000,
    seed: int = 0,
    tool_version: str = __version__,
) -> TestbiteReport:
    """Aggregate per-commit results and scan summaries into a ``TestbiteReport``."""
    scan_by_repo: dict[str, ScanSummary] = {s.repo: s for s in scan_summaries}
    results_by_repo: dict[str, list[CommitResult]] = {}
    repo_order: list[str] = []

    for s in scan_summaries:
        if s.repo not in results_by_repo:
            results_by_repo[s.repo] = []
            repo_order.append(s.repo)
    for r in results:
        if r.repo not in results_by_repo:
            results_by_repo[r.repo] = []
            repo_order.append(r.repo)
        results_by_repo[r.repo].append(r)

    repo_summaries: list[RepoSummary] = []
    overall_exclusions: Counter[str] = Counter()
    commit_clusters: list[tuple[int, int]] = []
    test_clusters: list[tuple[int, int]] = []

    tot_c_bite = tot_c_dead = tot_c_err = tot_c_excl = 0
    tot_t_bite = tot_t_dead = tot_t_err = tot_t_skip = 0

    for repo_name in repo_order:
        r_results = results_by_repo[repo_name]
        scan = scan_by_repo.get(repo_name)
        repo_excl: Counter[str] = Counter()
        if scan is not None:
            repo_excl.update(scan.exclusions)

        c_bite = c_dead = c_err = c_excl = 0
        t_bite = t_dead = t_err = t_skip = 0

        for cr in r_results:
            if cr.outcome == "bite":
                c_bite += 1
            elif cr.outcome == "dead":
                c_dead += 1
            elif cr.outcome == "error":
                c_err += 1
                reason = cr.error_reason or "revert_error"
                repo_excl[f"error:{reason}"] += 1
            else:
                c_excl += 1
                reason = cr.exclusion_reason or "excluded"
                repo_excl[reason] += 1

            if cr.outcome != "excluded":
                for tc in cr.tests:
                    if tc.outcome == "bite":
                        t_bite += 1
                    elif tc.outcome == "dead":
                        t_dead += 1
                    elif tc.outcome == "error":
                        t_err += 1
                    else:
                        t_skip += 1

        overall_exclusions.update(repo_excl)
        commit_clusters.append((c_bite, c_bite + c_dead))
        test_clusters.append((t_bite, t_bite + t_dead))

        tot_c_bite += c_bite
        tot_c_dead += c_dead
        tot_c_err += c_err
        tot_c_excl += c_excl
        tot_t_bite += t_bite
        tot_t_dead += t_dead
        tot_t_err += t_err
        tot_t_skip += t_skip

        commits_scanned = scan.commits_scanned if scan is not None else len(r_results)
        candidates_count = len(scan.candidates) if scan is not None else len(r_results)
        repo_summaries.append(
            RepoSummary(
                repo=repo_name,
                commits_scanned=commits_scanned,
                candidates=candidates_count,
                commit_rate=_rate_summary(c_bite, c_dead, c_err, c_excl),
                test_rate=_rate_summary(t_bite, t_dead, t_err, t_skip),
                exclusions=dict(sorted(repo_excl.items())),
            )
        )

    commit_boot = cluster_bootstrap_interval(
        commit_clusters, n_resamples=bootstrap_resamples, seed=seed
    )
    test_boot = cluster_bootstrap_interval(
        test_clusters, n_resamples=bootstrap_resamples, seed=seed
    )

    dead_gallery: list[DeadTestEntry] = []
    # List fully dead commits first, then commits that had some dead tests alongside biting ones.
    sorted_results = sorted(
        results,
        key=lambda cr: (0 if cr.outcome == "dead" else 1, cr.repo, cr.date),
    )
    for cr in sorted_results:
        if cr.outcome == "excluded":
            continue
        dead_tests = [t.nodeid for t in cr.tests if t.outcome == "dead"]
        if cr.outcome == "dead" or dead_tests:
            dead_gallery.append(
                DeadTestEntry(
                    repo=cr.repo,
                    sha=cr.sha,
                    date=cr.date,
                    subject=cr.subject,
                    commit_outcome=cr.outcome,
                    test_files=list(cr.test_files),
                    dead_tests=dead_tests,
                )
            )

    return TestbiteReport(
        tool_version=tool_version,
        repos=repo_summaries,
        overall_commits=_rate_summary(
            tot_c_bite, tot_c_dead, tot_c_err, tot_c_excl, cluster_bootstrap=commit_boot
        ),
        overall_tests=_rate_summary(
            tot_t_bite, tot_t_dead, tot_t_err, tot_t_skip, cluster_bootstrap=test_boot
        ),
        exclusions=dict(sorted(overall_exclusions.items())),
        results=list(results),
        dead_gallery=dead_gallery,
        bootstrap_resamples=bootstrap_resamples,
        bootstrap_seed=seed,
    )

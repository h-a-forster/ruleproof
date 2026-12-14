"""Tests for ``ruleproof testbite`` using temporary synthetic git repositories."""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ruleproof import cli
from ruleproof.errors import ConfigError
from ruleproof.testbite import (
    CommitResult,
    append_result,
    cluster_bootstrap_interval,
    load_results,
    render_json,
    render_markdown,
    render_text,
    run_testbite,
    scan_repo,
    wilson_interval,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test Author")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "commit.gpgsign", "false")
    return path


def _commit(repo: Path, files: dict[str, str | None], message: str) -> str:
    for rel, content in files.items():
        full = repo / rel
        if content is None:
            if full.exists():
                full.unlink()
        else:
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(content, encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


# --------------------------------------------------------------------------- stats edge cases


def test_wilson_interval_edge_cases() -> None:
    assert wilson_interval(0, 0) is None

    ci0 = wilson_interval(0, 12)
    assert ci0 is not None
    assert ci0.lower == 0.0
    assert not math.copysign(1.0, ci0.lower) < 0
    assert 0.0 < ci0.upper < 1.0

    ci1 = wilson_interval(12, 12)
    assert ci1 is not None
    assert ci1.upper == 1.0
    assert 0.0 < ci1.lower < 1.0

    # Complementary symmetry.
    a = wilson_interval(3, 15)
    b = wilson_interval(12, 15)
    assert a is not None and b is not None
    assert a.lower == pytest.approx(1.0 - b.upper)
    assert a.upper == pytest.approx(1.0 - b.lower)

    with pytest.raises(ValueError):
        wilson_interval(-1, 5)
    with pytest.raises(ValueError):
        wilson_interval(6, 5)
    with pytest.raises(ValueError):
        wilson_interval(1, 5, z=0.0)


def test_cluster_bootstrap_edge_cases() -> None:
    assert cluster_bootstrap_interval([]) is None
    assert cluster_bootstrap_interval([(0, 0), (0, 0)]) is None
    # Single non-empty cluster cannot estimate between-cluster variance.
    assert cluster_bootstrap_interval([(5, 10)]) is None
    assert cluster_bootstrap_interval([(5, 10), (0, 0)]) is None

    # Identical 100% or 0% clusters.
    all_one = cluster_bootstrap_interval([(4, 4), (6, 6)], n_resamples=200, seed=7)
    assert all_one is not None
    assert all_one.lower == 1.0 and all_one.upper == 1.0

    all_zero = cluster_bootstrap_interval([(0, 4), (0, 6)], n_resamples=200, seed=7)
    assert all_zero is not None
    assert all_zero.lower == 0.0 and all_zero.upper == 0.0

    # Deterministic across calls with same seed; brackets pooled rate.
    clusters = [(1, 10), (9, 10), (5, 10), (6, 10)]
    c1 = cluster_bootstrap_interval(clusters, n_resamples=500, seed=42)
    c2 = cluster_bootstrap_interval(clusters, n_resamples=500, seed=42)
    assert c1 == c2 and c1 is not None
    pooled = sum(s for s, _ in clusters) / sum(n for _, n in clusters)
    assert 0.0 <= c1.lower <= pooled <= c1.upper <= 1.0

    with pytest.raises(ValueError):
        cluster_bootstrap_interval(clusters, n_resamples=0)
    with pytest.raises(ValueError):
        cluster_bootstrap_interval(clusters, alpha=1.0)
    with pytest.raises(ValueError):
        cluster_bootstrap_interval([(11, 10), (1, 10)])


# --------------------------------------------------------------------------- core protocol


def test_biting_and_dead_commits_and_working_tree_untouched(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "calc-repo")
    _commit(
        repo,
        {
            "calc.py": (
                "def clamp(x: int, lo: int, hi: int) -> int:\n"
                "    return x  # buggy: ignores bounds\n"
                "\n"
                "def double(x: int) -> int:\n"
                "    return x * 2\n"
            ),
            "tests/test_calc.py": (
                "from calc import double\n"
                "\n"
                "def test_double_existing() -> None:\n"
                "    assert double(3) == 6\n"
            ),
        },
        "initial commit",
    )

    # Commit 1: real fix + biting regression test.
    bite_sha = _commit(
        repo,
        {
            "calc.py": (
                "def clamp(x: int, lo: int, hi: int) -> int:\n"
                "    return max(lo, min(hi, x))\n"
                "\n"
                "def double(x: int) -> int:\n"
                "    return x * 2\n"
            ),
            "tests/test_calc.py": (
                "from calc import clamp, double\n"
                "\n"
                "def test_double_existing() -> None:\n"
                "    assert double(3) == 6\n"
                "\n"
                "def test_clamp_bounds() -> None:\n"
                "    assert clamp(15, 0, 10) == 10\n"
            ),
        },
        "fix: enforce upper and lower bounds in clamp",
    )

    # Commit 2: real fix + dead test (tests unaffected function).
    dead_sha = _commit(
        repo,
        {
            "calc.py": (
                "def clamp(x: int, lo: int, hi: int) -> int:\n"
                "    if lo > hi:\n"
                "        raise ValueError('lo > hi')\n"
                "    return max(lo, min(hi, x))\n"
                "\n"
                "def double(x: int) -> int:\n"
                "    return x * 2\n"
            ),
            "tests/test_calc.py": (
                "from calc import clamp, double\n"
                "\n"
                "def test_double_existing() -> None:\n"
                "    assert double(3) == 6\n"
                "\n"
                "def test_clamp_bounds() -> None:\n"
                "    assert clamp(15, 0, 10) == 10\n"
                "\n"
                "def test_dead_regression() -> None:\n"
                "    assert double(4) == 8\n"
            ),
        },
        "fix: reject inverted clamp bounds",
    )

    # Dirty the working tree before running testbite to verify it is NEVER mutated.
    (repo / "calc.py").write_text("# dirty uncommitted edit\n", encoding="utf-8")
    (repo / "untracked.txt").write_text("keep me\n", encoding="utf-8")
    head_before = _git(repo, "rev-parse", "HEAD")

    report = run_testbite([repo], runner="python")

    # Target repo working tree and worktree list remain completely clean / unchanged.
    assert _git(repo, "rev-parse", "HEAD") == head_before
    assert (repo / "calc.py").read_text(encoding="utf-8") == "# dirty uncommitted edit\n"
    assert (repo / "untracked.txt").read_text(encoding="utf-8") == "keep me\n"
    wt_list = _git(repo, "worktree", "list", "--porcelain")
    assert wt_list.count("worktree ") == 1

    by_sha = {r.sha: r for r in report.results}
    assert by_sha[bite_sha].outcome == "bite"
    assert by_sha[bite_sha].selection_mode == "diff_tests"
    assert [t.outcome for t in by_sha[bite_sha].tests] == ["bite"]

    assert by_sha[dead_sha].outcome == "dead"
    assert by_sha[dead_sha].selection_mode == "diff_tests"
    assert [t.outcome for t in by_sha[dead_sha].tests] == ["dead"]
    assert by_sha[dead_sha].tests[0].nodeid.endswith("::test_dead_regression")

    assert report.overall_commits.bites == 1
    assert report.overall_commits.dead == 1
    assert report.overall_commits.errors == 0
    assert report.overall_commits.rate == pytest.approx(0.5)
    assert report.overall_commits.wilson is not None
    # Single repo -> no cluster bootstrap CI.
    assert report.overall_commits.cluster_bootstrap is None

    assert len(report.dead_gallery) == 1
    assert report.dead_gallery[0].sha == dead_sha
    assert any("test_dead_regression" in t for t in report.dead_gallery[0].dead_tests)


def test_collection_and_import_errors_are_never_counted_as_bites(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "err-repo")
    _commit(
        repo,
        {
            "mod.py": "def existing() -> int:\n    return 1\n",
            "tests/test_mod.py": (
                "from mod import existing\n\n"
                "def test_existing() -> None:\n"
                "    assert existing() == 1\n"
            ),
        },
        "initial commit",
    )

    # Commit 1: top-level import of newly added helper -> collection ImportError on revert.
    top_import_sha = _commit(
        repo,
        {
            "mod.py": (
                "def existing() -> int:\n    return 1\n\ndef added_helper() -> int:\n    return 2\n"
            ),
            "tests/test_top_import.py": (
                "from mod import added_helper\n\n"
                "def test_added_helper() -> None:\n"
                "    assert added_helper() == 2\n"
            ),
        },
        "fix: add helper function for edge case",
    )

    # Commit 2: in-body import of newly added symbol -> runtime ImportError inside test body.
    body_import_sha = _commit(
        repo,
        {
            "mod.py": (
                "def existing() -> int:\n    return 1\n\n"
                "def added_helper() -> int:\n    return 2\n\n"
                "def second_helper() -> int:\n    return 3\n"
            ),
            "tests/test_body_import.py": (
                "def test_second_helper() -> None:\n"
                "    from mod import second_helper\n"
                "    assert second_helper() == 3\n"
            ),
        },
        "fix: add second helper",
    )

    # Commit 3: pytest.raises(SyntaxError) that fails to raise on revert -> MUST count as bite!
    raises_syntax_sha = _commit(
        repo,
        {
            "parser.py": "def parse(text: str) -> str:\n    return text\n",
            "tests/test_parser.py": (
                "from parser import parse\n\ndef test_ok() -> None:\n    assert parse('a') == 'a'\n"
            ),
        },
        "add parser module",
    )
    assert raises_syntax_sha  # baseline commit (not a fix commit)

    syntax_bite_sha = _commit(
        repo,
        {
            "parser.py": (
                "def parse(text: str) -> str:\n"
                "    if not text:\n"
                "        raise SyntaxError('empty input')\n"
                "    return text\n"
            ),
            "tests/test_parser.py": (
                "import pytest\n"
                "from parser import parse\n\n"
                "def test_ok() -> None:\n"
                "    assert parse('a') == 'a'\n\n"
                "def test_empty_raises_syntax_error() -> None:\n"
                "    with pytest.raises(SyntaxError):\n"
                "        parse('')\n"
            ),
        },
        "fix: raise SyntaxError on empty parser input",
    )

    report = run_testbite([repo], runner="python")
    by_sha = {r.sha: r for r in report.results}

    assert by_sha[top_import_sha].outcome == "error"
    assert by_sha[top_import_sha].error_reason in ("import_error", "collection_error")

    assert by_sha[body_import_sha].outcome == "error"
    assert by_sha[body_import_sha].error_reason == "import_error"

    assert by_sha[syntax_bite_sha].outcome == "bite"

    # Error commits are reported separately and NEVER counted as bites or dead.
    assert report.overall_commits.bites == 1
    assert report.overall_commits.dead == 0
    assert report.overall_commits.errors == 2
    assert report.overall_commits.evaluable == 1
    assert report.overall_commits.rate == 1.0


def test_added_and_deleted_non_test_file_revert(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "add-rm-repo")
    _commit(
        repo,
        {
            "service.py": (
                "import importlib\n"
                "from pathlib import Path\n\n"
                "def status() -> str:\n"
                "    if (Path(__file__).parent / 'legacy_flag.txt').exists():\n"
                "        return 'legacy'\n"
                "    try:\n"
                "        mod = importlib.import_module('guard_plugin')\n"
                "        return str(mod.STATUS)\n"
                "    except ModuleNotFoundError:\n"
                "        return 'unprotected'\n"
            ),
            "tests/test_service.py": (
                "from service import status\n\n"
                "def test_baseline() -> None:\n"
                "    assert status() in ('unprotected', 'protected')\n"
            ),
        },
        "initial service",
    )

    # Fix adds a brand new non-test module `guard_plugin.py` (never existed in parent).
    add_sha = _commit(
        repo,
        {
            "guard_plugin.py": "STATUS = 'protected'\n",
            "tests/test_service.py": (
                "from service import status\n\n"
                "def test_baseline() -> None:\n"
                "    assert status() in ('unprotected', 'protected')\n\n"
                "def test_guard_plugin_active() -> None:\n"
                "    assert status() == 'protected'\n"
            ),
        },
        "fix: add guard_plugin module to protect service",
    )

    # Introduce a legacy flag file in a non-fix commit, then delete it in a fix commit.
    _commit(repo, {"legacy_flag.txt": "enabled\n"}, "chore: add temporary legacy flag")
    del_sha = _commit(
        repo,
        {
            "legacy_flag.txt": None,
            "tests/test_legacy.py": (
                "from service import status\n\n"
                "def test_legacy_flag_removed() -> None:\n"
                "    assert status() == 'protected'\n"
            ),
        },
        "fix: remove legacy_flag file",
    )

    report = run_testbite([repo], runner="python", ignore_patterns=("*.md",))
    by_sha = {r.sha: r for r in report.results}
    assert by_sha[add_sha].outcome == "bite"
    assert by_sha[del_sha].outcome == "bite"
    assert report.overall_commits.bites == 2
    assert report.overall_commits.dead == 0


def test_flaky_and_failing_baseline_exclusions(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "flaky-repo")
    counter_file = tmp_path / "flaky_counter.txt"

    _commit(
        repo,
        {
            "app.py": "def val() -> int:\n    return 0\n",
            "tests/test_app.py": (
                "from app import val\n\ndef test_v() -> None:\n    assert val() == 0\n"
            ),
        },
        "initial commit",
    )

    # Flaky baseline commit: passes on 1st run, fails on 2nd run.
    flaky_sha = _commit(
        repo,
        {
            "app.py": "def val() -> int:\n    return 1\n",
            "tests/test_flaky.py": (
                "from pathlib import Path\n"
                "from app import val\n\n"
                "def test_flaky_check() -> None:\n"
                f"    p = Path({str(counter_file)!r})\n"
                "    n = int(p.read_text(encoding='utf-8')) + 1 if p.exists() else 1\n"
                "    p.write_text(str(n), encoding='utf-8')\n"
                "    assert val() == 1\n"
                "    assert n % 2 == 1\n"
            ),
        },
        "fix: update val to 1",
    )

    # Deterministically broken baseline commit: always fails on fixed commit.
    broken_sha = _commit(
        repo,
        {
            "app.py": "def val() -> int:\n    return 2\n",
            "tests/test_broken.py": (
                "from app import val\n\n"
                "def test_broken_baseline() -> None:\n"
                "    assert val() == 999\n"
            ),
        },
        "fix: update val to 2",
    )

    report = run_testbite([repo], runner="python", flaky_runs=3)
    by_sha = {r.sha: r for r in report.results}

    assert by_sha[flaky_sha].outcome == "excluded"
    assert by_sha[flaky_sha].exclusion_reason == "baseline_flaky"
    assert by_sha[flaky_sha].baseline_runs == 2  # stopped as soon as pass + fail seen

    assert by_sha[broken_sha].outcome == "excluded"
    assert by_sha[broken_sha].exclusion_reason == "baseline_failed"
    assert by_sha[broken_sha].baseline_runs == 3

    assert report.overall_commits.evaluable == 0
    assert report.overall_commits.excluded == 2
    assert report.exclusions["baseline_flaky"] == 1
    assert report.exclusions["baseline_failed"] == 1


def test_resume_skips_completed_commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _init_repo(tmp_path / "resume-repo")
    _commit(
        repo,
        {
            "m.py": "X = 0\n",
            "tests/test_m.py": "import m\n\ndef test_init() -> None:\n    assert m.X == 0\n",
        },
        "init",
    )
    sha1 = _commit(
        repo,
        {
            "m.py": "X = 1\n",
            "tests/test_m.py": "import m\n\ndef test_one() -> None:\n    assert m.X == 1\n",
        },
        "fix: set X to 1",
    )
    sha2 = _commit(
        repo,
        {
            "m.py": "X = 2\n",
            "tests/test_m.py": "import m\n\ndef test_two() -> None:\n    assert True\n",
        },
        "fix: set X to 2",
    )

    results_path = tmp_path / "results.jsonl"

    # Pre-seed sha1 in JSONL; only sha2 should be executed.
    seeded = CommitResult(
        repo="resume-repo",
        sha=sha1,
        parent_sha=None,
        subject="fix: set X to 1",
        date="2026-01-01T00:00:00Z",
        outcome="bite",
        test_files=["tests/test_m.py"],
        source_files=["m.py"],
    )
    append_result(results_path, seeded)

    executed: list[str] = []
    import ruleproof.testbite as tb_mod

    orig_eval = tb_mod.evaluate_commit

    def tracking_eval(*args: Any, **kwargs: Any) -> CommitResult:
        executed.append(args[1].sha)
        return orig_eval(*args, **kwargs)

    monkeypatch.setattr(tb_mod, "evaluate_commit", tracking_eval)

    report1 = run_testbite([repo], runner="python", results_file=results_path)
    assert executed == [sha2]
    assert len(load_results(results_path)) == 2
    assert report1.overall_commits.bites == 1
    assert report1.overall_commits.dead == 1

    # Second run: both commits are cached -> evaluate_commit must not be called at all.
    executed.clear()
    report2 = run_testbite([repo], runner="python", results_file=results_path)
    assert executed == []
    assert report2.overall_commits.bites == 1
    assert report2.overall_commits.dead == 1


def test_scan_exclusion_accounting(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "scan-repo")
    _commit(repo, {"a.py": "A = 1\n", "tests/test_a.py": "def test_a(): pass\n"}, "initial")
    _commit(repo, {"a.py": "A = 2\n", "tests/test_a.py": "def test_a(): pass\n"}, "feat: bump A")
    _commit(repo, {"a.py": "A = 3\n"}, "fix: source only without test")
    _commit(
        repo,
        {"README.md": "# docs\n", "tests/test_a.py": "def test_a(): assert True\n"},
        "fix: docs and test only",
    )
    _commit(repo, {"a.py": "A = 4\n", "tests/test_a.py": None}, "fix: delete old test")

    scan = scan_repo(repo)
    assert scan.commits_scanned == 5
    assert len(scan.candidates) == 0
    assert scan.exclusions == {
        "no_fix_signal": 1,
        "no_parent": 1,
        "no_source_files": 1,
        "no_test_files": 1,
        "only_deleted_tests": 1,
    }


def test_cli_multi_repo_reports_and_fail_under(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Two repos so cluster bootstrap CI is computed.
    repo_a = _init_repo(tmp_path / "repo-a")
    _commit(repo_a, {"a.py": "V = 0\n"}, "init a")
    _commit(
        repo_a,
        {
            "a.py": "V = 1\n",
            "tests/test_a.py": "import a\n\ndef test_a() -> None:\n    assert a.V == 1\n",
        },
        "fix: set V to 1",
    )

    repo_b = _init_repo(tmp_path / "repo-b")
    _commit(repo_b, {"b.py": "V = 0\n"}, "init b")
    _commit(
        repo_b,
        {
            "b.py": "V = 1\n",
            "tests/test_b.py": "def test_b_dead() -> None:\n    assert 1 == 1\n",
        },
        "fix: set V to 1 in b",
    )

    # JSON output + cluster bootstrap present.
    code = cli.main(
        [
            "-q",
            "testbite",
            str(repo_a),
            str(repo_b),
            "--runner",
            "python",
            "--format",
            "json",
            "--bootstrap-resamples",
            "200",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["kind"] == "testbite"
    assert payload["overall"]["commits"]["bites"] == 1
    assert payload["overall"]["commits"]["dead"] == 1
    assert payload["overall"]["commits"]["wilson_95"] is not None
    assert payload["overall"]["commits"]["cluster_bootstrap_95"] is not None
    assert len(payload["repos"]) == 2
    assert len(payload["dead_gallery"]) == 1

    # Markdown output + --fail-under triggers exit code 1 when rate (0.5) < 0.8.
    code_fail = cli.main(
        [
            "-q",
            "testbite",
            "--repo",
            str(repo_a),
            "--repo",
            str(repo_b),
            "--runner",
            "python",
            "--format",
            "markdown",
            "--fail-under",
            "0.8",
        ]
    )
    assert code_fail == 1
    md = capsys.readouterr().out
    assert "# Testbite Report" in md
    assert "cluster bootstrap 95% CI" in md
    assert "Dead-Test Gallery" in md
    assert "test_b_dead" in md

    # Text renderer smoke check + --help exit 0.
    report = run_testbite([repo_a, repo_b], runner="python", bootstrap_resamples=100)
    assert "testbite summary" in render_text(report)
    assert "cluster bootstrap" in render_markdown(report)
    assert json.loads(render_json(report))["overall"]["commits"]["evaluable"] == 2

    assert cli.main(["testbite", "--help"]) == 0
    assert "--flaky-runs" in capsys.readouterr().out


def test_store_rejects_corrupt_jsonl(tmp_path: Path) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{not valid json\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid testbite record"):
        load_results(bad)

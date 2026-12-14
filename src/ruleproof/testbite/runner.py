"""Run touched tests in a throwaway worktree and classify bite, dead, and error outcomes."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ruleproof.errors import GitError
from ruleproof.paths import normalize
from ruleproof.testbite.git_ops import ThrowawayWorktree
from ruleproof.testbite.models import (
    CandidateCommit,
    CommitResult,
    SelectionMode,
    TestCaseResult,
)

RunnerKind = Literal["auto", "uv", "pytest", "python"]
ScopeKind = Literal["touched-tests", "touched-files"]

_IMPORT_ERRORS = frozenset({"ImportError", "ModuleNotFoundError"})
_SYNTAX_ERRORS = frozenset({"SyntaxError", "IndentationError", "TabError"})
_EXC_LINE_RE = re.compile(r"^\s*E\s+(?:[A-Za-z_][\w.]*\.)?([A-Za-z_]\w*(?:Error|Exception))\b")
_MSG_EXC_RE = re.compile(r"^(?:[A-Za-z_][\w.]*\.)?([A-Za-z_]\w*(?:Error|Exception))\b")
_COLLECTION_ERR_RE = re.compile(
    r"(?:ERROR collecting|Interrupted:\s+\d+\s+error|ImportError while (?:importing|loading)|"
    r"SyntaxError:|IndentationError:|ModuleNotFoundError:)",
    re.IGNORECASE,
)


@dataclass(slots=True)
class _RunOutcome:
    returncode: int
    timed_out: bool
    tests: list[TestCaseResult]
    has_xml: bool
    output: str


def _truncate(text: str, limit: int = 300) -> str:
    cleaned = " ".join(text.strip().split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3] + "..."


def _classify_exception_name(exc_name: str | None) -> str | None:
    if not exc_name:
        return None
    short = exc_name.rsplit(".", 1)[-1]
    if short in _IMPORT_ERRORS:
        return "import_error"
    if short in _SYNTAX_ERRORS:
        return "syntax_error"
    return None


def _failure_error_kind(message: str, exc_type: str, body: str) -> str | None:
    """Return an error kind if a pytest ``<failure>`` is an import/syntax error, else ``None``.

    Explicit ``pytest.raises(...)`` failures (``DID NOT RAISE ...``) are assertion bites,
    never import/syntax errors.
    """
    if "DID NOT RAISE" in message or "Failed: DID NOT RAISE" in body:
        return None

    kind = _classify_exception_name(exc_type)
    if kind is not None:
        return kind

    m_msg = _MSG_EXC_RE.match(message.strip())
    if m_msg:
        kind = _classify_exception_name(m_msg.group(1))
        if kind is not None:
            return kind

    # Inspect the pytest short traceback `E   <ExcType>: ...` lines from bottom up.
    for line in reversed(body.splitlines()):
        m_line = _EXC_LINE_RE.match(line)
        if m_line:
            return _classify_exception_name(m_line.group(1))
    return None


def _error_element_kind(message: str, exc_type: str, body: str) -> str:
    msg_lower = message.lower()
    body_lower = body.lower()
    if (
        "collection failure" in msg_lower
        or "error collecting" in body_lower
        or "import" in msg_lower
    ):
        if "modulenotfounderror" in body_lower or "importerror" in body_lower:
            return "import_error"
        if "syntaxerror" in body_lower or "indentationerror" in body_lower:
            return "syntax_error"
        return "collection_error"
    kind = _failure_error_kind(message, exc_type, body)
    return kind or "setup_error"


def _parse_junit_xml(xml_path: Path) -> list[TestCaseResult]:
    """Parse pytest JUnit XML into ``TestCaseResult`` records."""
    try:
        tree = ET.parse(xml_path)
    except (OSError, ET.ParseError):
        return []

    results: list[TestCaseResult] = []
    for tc in tree.getroot().iter("testcase"):
        classname = (tc.attrib.get("classname") or "").strip()
        name = (tc.attrib.get("name") or "").strip()
        nodeid = f"{classname}::{name}" if classname and name else name or classname or "<unknown>"

        err_el = tc.find("error")
        fail_el = tc.find("failure")
        skip_el = tc.find("skipped")

        if err_el is not None:
            msg = err_el.attrib.get("message", "")
            exc_type = err_el.attrib.get("type", "")
            body = err_el.text or ""
            ekind = _error_element_kind(msg, exc_type, body)
            detail = _truncate(msg or body)
            results.append(
                TestCaseResult(nodeid=nodeid, outcome="error", detail=detail, error_kind=ekind)
            )
        elif fail_el is not None:
            msg = fail_el.attrib.get("message", "")
            exc_type = fail_el.attrib.get("type", "")
            body = fail_el.text or ""
            fail_kind = _failure_error_kind(msg, exc_type, body)
            detail = _truncate(msg or body)
            if fail_kind is not None:
                results.append(
                    TestCaseResult(
                        nodeid=nodeid, outcome="error", detail=detail, error_kind=fail_kind
                    )
                )
            else:
                # On baseline, a failing test is represented with outcome="bite" internally
                # to mark non-passing; the caller interprets baseline failure as exclusion.
                results.append(TestCaseResult(nodeid=nodeid, outcome="bite", detail=detail))
        elif skip_el is not None:
            msg = skip_el.attrib.get("message", "") or (skip_el.text or "")
            results.append(TestCaseResult(nodeid=nodeid, outcome="skipped", detail=_truncate(msg)))
        else:
            # Passed: on reverted code this is a dead test; on baseline it means baseline passed.
            results.append(TestCaseResult(nodeid=nodeid, outcome="dead"))
    return results


def _split_command(cmd: str) -> list[str]:
    if os.name == "nt":
        parts = shlex.split(cmd, posix=False)
        cleaned: list[str] = []
        for p in parts:
            if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'"):
                cleaned.append(p[1:-1])
            else:
                cleaned.append(p)
        return cleaned
    return shlex.split(cmd)


def _build_command(
    worktree: Path,
    test_files: Sequence[str],
    junit_path: Path,
    *,
    runner: RunnerKind,
    test_cmd: str | None,
) -> tuple[list[str], dict[str, str], bool]:
    """Return ``(argv, env, uses_junit)`` for running ``test_files`` inside ``worktree``."""
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    if test_cmd:
        tokens = _split_command(test_cmd)
        uses_junit = False
        has_files = False
        argv: list[str] = []
        for tok in tokens:
            if "{files}" in tok:
                has_files = True
                if tok == "{files}":
                    argv.extend(test_files)
                else:
                    argv.extend(tok.replace("{files}", f) for f in test_files)
            elif "{junitxml}" in tok:
                uses_junit = True
                argv.append(tok.replace("{junitxml}", str(junit_path)))
            else:
                if "--junitxml" in tok:
                    uses_junit = True
                argv.append(tok)
        if not has_files:
            argv.extend(test_files)
        _prepend_pythonpath(env, worktree)
        return argv, env, uses_junit

    pytest_args = [
        "-o",
        "junit_family=xunit2",
        f"--junitxml={junit_path}",
        "-p",
        "no:cacheprovider",
        "--tb=short",
        "-q",
        *test_files,
    ]

    use_uv = runner == "uv" or (
        runner == "auto" and (worktree / "uv.lock").is_file() and shutil.which("uv") is not None
    )
    if use_uv:
        for key in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "PYTHONHOME", "PYTHONPATH"):
            env.pop(key, None)
        return ["uv", "run", "--frozen", "pytest", *pytest_args], env, True

    _prepend_pythonpath(env, worktree)
    if runner == "pytest" and shutil.which("pytest") is not None:
        return ["pytest", *pytest_args], env, True

    return [sys.executable, "-m", "pytest", *pytest_args], env, True


def _prepend_pythonpath(env: dict[str, str], worktree: Path) -> None:
    entries: list[str] = []
    src_dir = worktree / "src"
    if src_dir.is_dir():
        entries.append(str(src_dir))
    entries.append(str(worktree))
    existing = env.get("PYTHONPATH", "")
    if existing:
        entries.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(entries)


def _run_once(
    worktree: Path,
    test_files: Sequence[str],
    *,
    runner: RunnerKind,
    test_cmd: str | None,
    timeout: float,
    mode: Literal["baseline", "reverted"],
) -> _RunOutcome:
    with tempfile.TemporaryDirectory(prefix="ruleproof-junit-") as tmp:
        junit_path = Path(tmp) / "junit.xml"
        argv, env, uses_junit = _build_command(
            worktree, test_files, junit_path, runner=runner, test_cmd=test_cmd
        )
        try:
            proc = subprocess.run(
                argv,
                cwd=worktree,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            out_s = _decode_maybe(exc.stdout) + "\n" + _decode_maybe(exc.stderr)
            return _RunOutcome(
                returncode=-1,
                timed_out=True,
                tests=[],
                has_xml=False,
                output=_truncate(out_s),
            )
        except OSError as exc:
            return _RunOutcome(
                returncode=-1,
                timed_out=False,
                tests=[
                    TestCaseResult(
                        nodeid="<runner>",
                        outcome="error",
                        detail=_truncate(str(exc)),
                        error_kind="runner_error",
                    )
                ],
                has_xml=False,
                output=_truncate(str(exc)),
            )

        combined = (proc.stdout + "\n" + proc.stderr).strip()
        has_xml = uses_junit and junit_path.is_file()
        tests = _parse_junit_xml(junit_path) if has_xml else []
        return _RunOutcome(
            returncode=proc.returncode,
            timed_out=False,
            tests=tests,
            has_xml=has_xml,
            output=_truncate(combined, limit=400),
        )


def _decode_maybe(data: str | bytes | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", "replace")
    return data


def _matches_selected(
    tc: TestCaseResult,
    selected_tests: dict[str, list[str]],
) -> bool:
    """True when ``tc`` corresponds to one of the commit's AST-matched test functions."""
    if (
        tc.outcome == "error"
        and tc.error_kind in ("collection_error", "import_error", "syntax_error")
        and "::" not in tc.nodeid
    ):
        return True

    if "::" in tc.nodeid:
        cls_part, name_part = tc.nodeid.rsplit("::", 1)
    else:
        cls_part, name_part = "", tc.nodeid
    base_name = name_part.split("[", 1)[0]

    for rel_path, names in selected_tests.items():
        mod = normalize(rel_path).removesuffix(".py").replace("/", ".")
        for target in names:
            if "::" in target:
                t_cls, t_fn = target.split("::", 1)
                expected_cls = f"{mod}.{t_cls}"
                if base_name == t_fn and (
                    cls_part in (expected_cls, t_cls) or cls_part.endswith("." + expected_cls)
                ):
                    return True
            else:
                if base_name == target and (cls_part == mod or cls_part.endswith("." + mod)):
                    return True
    return False


def _filter_tests(
    tests: list[TestCaseResult],
    selected_tests: dict[str, list[str]],
    scope: ScopeKind,
) -> tuple[list[TestCaseResult], SelectionMode]:
    if scope == "touched-files" or not selected_tests:
        return tests, "touched_files"
    matched = [tc for tc in tests if _matches_selected(tc, selected_tests)]
    if matched:
        return matched, "diff_tests"
    return tests, "touched_files"


def _fallback_tests_from_exit(
    run: _RunOutcome,
    test_files: Sequence[str],
    *,
    mode: Literal["baseline", "reverted"],
) -> list[TestCaseResult]:
    """Synthesize a single file-level ``TestCaseResult`` when no JUnit XML was emitted."""
    label = ", ".join(test_files)
    if run.returncode == 0:
        return [TestCaseResult(nodeid=label, outcome="dead")]
    if run.returncode in (2, 3, 4, 5) or (
        _COLLECTION_ERR_RE.search(run.output) and "FAILED " not in run.output
    ):
        out_lower = run.output.lower()
        if "modulenotfounderror" in out_lower or "importerror" in out_lower:
            ekind = "import_error"
        elif "syntaxerror" in out_lower or "indentationerror" in out_lower:
            ekind = "syntax_error"
        elif run.returncode == 2:
            ekind = "collection_error"
        else:
            ekind = "runner_error"
        return [
            TestCaseResult(
                nodeid=label,
                outcome="error",
                detail=run.output,
                error_kind=ekind,
            )
        ]
    # Exit 1 without collection/import errors -> test failure (bite on reverted, fail on baseline).
    return [TestCaseResult(nodeid=label, outcome="bite", detail=run.output)]


def _baseline_status(
    run: _RunOutcome,
    candidate: CandidateCommit,
    scope: ScopeKind,
) -> Literal["pass", "fail", "error", "timeout"]:
    if run.timed_out:
        return "timeout"
    tests = (
        run.tests
        if run.tests
        else _fallback_tests_from_exit(run, candidate.test_files, mode="baseline")
    )
    selected, _ = _filter_tests(tests, candidate.selected_tests, scope)
    if any(t.outcome == "error" for t in selected):
        return "error"
    if run.returncode in (2, 3, 4, 5):
        return "error"
    if any(t.outcome == "bite" for t in selected) or run.returncode != 0:
        return "fail"
    return "pass"


def evaluate_commit(
    worktree: ThrowawayWorktree,
    candidate: CandidateCommit,
    *,
    runner: RunnerKind = "auto",
    test_cmd: str | None = None,
    flaky_runs: int = 1,
    timeout: float = 120.0,
    scope: ScopeKind = "touched-tests",
) -> CommitResult:
    """Evaluate one candidate fix commit inside ``worktree``.

    Steps:
    1. Checkout ``candidate.sha`` cleanly in ``worktree``.
    2. Run touched test files ``flaky_runs`` times on the fixed commit; exclude if failing,
       flaky, errored, or timed out.
    3. Revert ONLY non-test files to ``candidate.parent_sha``, keeping new/edited tests intact.
    4. Rerun touched test files and classify per-test and per-commit bite/dead/error outcomes.
    """
    t0 = time.monotonic()

    def make_excluded(reason: str, detail: str = "", runs: int = 0) -> CommitResult:
        return CommitResult(
            repo=candidate.repo,
            sha=candidate.sha,
            parent_sha=candidate.parent_sha,
            subject=candidate.subject,
            date=candidate.date,
            outcome="excluded",
            exclusion_reason=reason,
            test_files=list(candidate.test_files),
            source_files=list(candidate.source_files),
            baseline_runs=runs,
            duration_s=time.monotonic() - t0,
            detail=detail,
        )

    try:
        worktree.checkout(candidate.sha)
    except GitError as exc:
        return make_excluded("worktree_error", _truncate(str(exc)))

    # Step (a): baseline run(s) on the fixed commit.
    runs_needed = max(1, flaky_runs)
    passes = 0
    fails = 0
    last_output = ""
    runs_done = 0
    for _ in range(runs_needed):
        runs_done += 1
        base_run = _run_once(
            worktree.path,
            candidate.test_files,
            runner=runner,
            test_cmd=test_cmd,
            timeout=timeout,
            mode="baseline",
        )
        last_output = base_run.output
        status = _baseline_status(base_run, candidate, scope)
        if status == "timeout":
            return make_excluded("baseline_timeout", last_output, runs=runs_done)
        if status == "error":
            return make_excluded("baseline_error", last_output, runs=runs_done)
        if status == "pass":
            passes += 1
        else:
            fails += 1
        # If both a pass and a fail were observed, the baseline is definitively flaky.
        if passes > 0 and fails > 0:
            return make_excluded("baseline_flaky", last_output, runs=runs_done)

    if fails > 0:
        return make_excluded("baseline_failed", last_output, runs=runs_done)

    # Step (b): revert ONLY non-test files to parent commit.
    try:
        worktree.revert_non_test(candidate.parent_sha, candidate.non_test_changes)
    except GitError as exc:
        return make_excluded("revert_failed", _truncate(str(exc)), runs=runs_done)

    # Step (c): rerun touched test files on the reverted tree.
    rev_run = _run_once(
        worktree.path,
        candidate.test_files,
        runner=runner,
        test_cmd=test_cmd,
        timeout=timeout,
        mode="reverted",
    )
    if rev_run.timed_out:
        return make_excluded("revert_timeout", rev_run.output, runs=runs_done)

    raw_tests = (
        rev_run.tests
        if rev_run.tests
        else _fallback_tests_from_exit(rev_run, candidate.test_files, mode="reverted")
    )
    tests, selection_mode = _filter_tests(raw_tests, candidate.selected_tests, scope)

    # If pytest exited with collection/usage error (2-5) alongside empty/partial XML, record error.
    has_bite = any(t.outcome == "bite" for t in tests)
    error_tests = [t for t in tests if t.outcome == "error"]
    has_dead = any(t.outcome == "dead" for t in tests)

    if has_bite:
        return CommitResult(
            repo=candidate.repo,
            sha=candidate.sha,
            parent_sha=candidate.parent_sha,
            subject=candidate.subject,
            date=candidate.date,
            outcome="bite",
            test_files=list(candidate.test_files),
            source_files=list(candidate.source_files),
            selection_mode=selection_mode,
            tests=tests,
            baseline_runs=runs_done,
            duration_s=time.monotonic() - t0,
        )

    if error_tests or rev_run.returncode in (2, 3, 4, 5):
        reason = error_tests[0].error_kind if error_tests else "collection_error"
        detail = error_tests[0].detail if error_tests else rev_run.output
        return CommitResult(
            repo=candidate.repo,
            sha=candidate.sha,
            parent_sha=candidate.parent_sha,
            subject=candidate.subject,
            date=candidate.date,
            outcome="error",
            error_reason=reason or "revert_error",
            test_files=list(candidate.test_files),
            source_files=list(candidate.source_files),
            selection_mode=selection_mode,
            tests=tests,
            baseline_runs=runs_done,
            duration_s=time.monotonic() - t0,
            detail=detail,
        )

    if has_dead:
        return CommitResult(
            repo=candidate.repo,
            sha=candidate.sha,
            parent_sha=candidate.parent_sha,
            subject=candidate.subject,
            date=candidate.date,
            outcome="dead",
            test_files=list(candidate.test_files),
            source_files=list(candidate.source_files),
            selection_mode=selection_mode,
            tests=tests,
            baseline_runs=runs_done,
            duration_s=time.monotonic() - t0,
        )

    return make_excluded("all_skipped", "all selected tests were skipped", runs=runs_done)

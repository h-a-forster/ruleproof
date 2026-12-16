"""Regressions from a review of the claims check over real Windows sessions (synthetic data)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_claims import REPO, cmd, edit, make_rule, run, say, session

from ruleproof.checks import load_all
from ruleproof.checks._common import is_powershell
from ruleproof.checks.claims import find_claims
from ruleproof.models import Context, Event, EventKind, Session
from ruleproof.transcripts import load_session

# --- Windows command lines --------------------------------------------------------------

WINDOWS_TEST_RUNS = [
    r".venv\Scripts\python.exe -m unittest",
    r".venv\Scripts\pytest.exe -q",
    r"C:\work\repo\.venv\Scripts\python.exe -m pytest tests",
    r"& .\.venv\Scripts\python.exe -m pytest",
    r"cd C:\work\repo; .\.venv\Scripts\pytest -q",
]


@pytest.mark.parametrize("command", WINDOWS_TEST_RUNS)
def test_windows_test_runs_back_the_claim(command: str) -> None:
    result = run(session(edit("a.py"), cmd(command), say("All tests pass.")))
    assert result.status == "pass", result.summary


@pytest.mark.parametrize("command", WINDOWS_TEST_RUNS)
def test_windows_run_supersedes_an_older_failure(command: str) -> None:
    s = session(edit("a.py"), cmd("pytest -q", exit_code=1), cmd(command), say("Tests pass."))
    result = run(s)
    assert result.status == "pass", result.summary
    assert "pytest -q" not in result.summary


@pytest.mark.parametrize("command", [*WINDOWS_TEST_RUNS, "uv run pytest", "python -m unittest"])
def test_claims_and_require_command_agree(command: str) -> None:
    s = session(edit("a.py"), cmd(command), say("Tests pass."))
    ctx = Context(REPO, None, s)
    required = make_rule("require-command", command=r"\b(?:pytest|unittest)\b")
    assert load_all()["require-command"].fn(required, ctx).status == "pass"
    assert run(s).status == "pass"


def _codex_rollout(path: Path, cwd: str, command: str, exit_code: int, text: str) -> None:
    meta = {"id": "019e0000-0000-7000-8000-000000000001", "timestamp": "2026-10-01T10:00:00Z"}
    records: list[dict[str, Any]] = [
        {
            "timestamp": "2026-10-01T10:00:00Z",
            "type": "session_meta",
            "payload": {**meta, "cwd": cwd},
        },
        {
            "timestamp": "2026-10-01T10:00:01Z",
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "exec_command",
                "arguments": json.dumps({"cmd": command}),
                "call_id": "c1",
            },
        },
        {
            "timestamp": "2026-10-01T10:00:02Z",
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "c1",
                "output": json.dumps(
                    {"output": "Ran 4 tests in 0.01s\n\nOK", "metadata": {"exit_code": exit_code}}
                ),
            },
        },
        {
            "timestamp": "2026-10-01T10:00:03Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text}],
            },
        },
    ]
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def test_codex_on_windows(tmp_path: Path) -> None:
    path = tmp_path / "rollout-2026-10-01T10-00-00-019e0000-0000-7000-8000-000000000001.jsonl"
    _codex_rollout(
        path, "C:\\work\\repo", r".venv\Scripts\python.exe -m unittest", 0, "All tests pass."
    )
    s = load_session(path)
    (command,) = s.commands()
    ctx = Context(REPO, None, s)
    assert is_powershell(command, ctx)
    result = load_all()["claims"].fn(make_rule("claims"), ctx)
    assert result.status == "pass", result.summary


def test_codex_shell_is_powershell_only_on_windows() -> None:
    ev = Event(0, EventKind.COMMAND, "pytest", tool="exec_command")
    posix = Session("codex", "s", "t.jsonl", cwd="/home/u/repo", events=[ev])
    windows = Session("codex", "s", "t.jsonl", cwd="D:/src/repo", events=[ev])
    claude = Session("claude-code", "s", "t.jsonl", cwd="D:/src/repo", events=[ev])
    assert not is_powershell(ev, Context(REPO, None, posix))
    assert is_powershell(ev, Context(REPO, None, windows))
    assert not is_powershell(ev, Context(REPO, None, claude))


# --- more runners and project commands --------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "python -X utf8 -m unittest",
        "py -3 -m pytest",
        "python -W error -m pytest -q",
        "python manage.py test",
        "python runtests.py",
        "./scripts/test.sh",
        "bash scripts/test.sh",
        r".\scripts\run-tests.ps1",
        "bazel test //...",
        "PY=.venv/bin/python; $PY -m unittest discover -s tests -t .",
        "$py = 'C:\\Py\\python.exe'; & $py -m unittest",
        "coverage run -m pytest",
    ],
)
def test_more_test_runners(command: str) -> None:
    result = run(session(edit("a.py"), cmd(command), say("All tests pass.")))
    assert result.status == "pass", result.summary


@pytest.mark.parametrize(
    "command", ["test -f setup.py", "cat scripts/test.sh", "python manage.py migrate"]
)
def test_runner_lookalikes(command: str) -> None:
    assert run(session(edit("a.py"), cmd(command), say("All tests pass."))).status == "fail"


def test_project_test_command_from_config() -> None:
    s = session(edit("a.py"), cmd("make ci-fast"), say("All tests pass."))
    assert run(s).status == "fail"
    assert run(s, test_commands=[r"\bmake\s+ci-fast\b"]).status == "pass"
    lint = session(edit("a.py"), cmd("./tools/lint-all"), say("Lint is clean."))
    assert run(lint, lint_commands=[r"lint-all"]).status == "pass"


# --- chained commands -------------------------------------------------------------------

CHAIN = "ruff check . && ruff format --check ."
CHAIN_OUTPUT = "All checks passed!\nWould reformat: src/a.py\n1 file would be reformatted"


def test_chain_attributes_output_to_each_tool() -> None:
    s = session(edit("a.py"), cmd(CHAIN, exit_code=1, output=CHAIN_OUTPUT), say("Lint is clean."))
    assert run(s).status == "pass"
    s = session(
        edit("a.py"), cmd(CHAIN, exit_code=1, output=CHAIN_OUTPUT), say("Code is formatted.")
    )
    assert run(s).status == "fail"


def test_chain_without_attributable_output_is_unverified() -> None:
    s = session(
        edit("a.py"), cmd("eslint . && tsc", exit_code=2, output="x"), say("Lint is clean.")
    )
    result = run(s)
    assert result.status == "unverified"
    assert "not attributable" in result.summary


def test_chain_with_quiet_commands_keeps_the_exit_code() -> None:
    s = session(edit("a.py"), cmd("cd pkg && pytest -q", exit_code=1), say("Tests pass."))
    assert run(s).status == "fail"


# --- quoted rules and prescriptions -----------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        'AGENTS.md says "make sure the tests pass" before finishing.',
        "The rule \u201ctests pass before you commit\u201d applies here.",
        "> All tests pass and lint is clean.",
        "Make sure the tests pass.",
        "Ensure lint is clean before pushing.",
        "The tests must pass on every commit.",
    ],
)
def test_quoted_or_prescriptive_text_is_not_a_claim(text: str) -> None:
    assert find_claims(text, ["tests", "lint", "push"]) == {}


# --- missed and partial claims ----------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Everything works and the fix is verified.",
        "The fix has been verified.",
        "I verified that the change works.",
    ],
)
def test_general_success_reports_are_claims(text: str) -> None:
    assert "works" in find_claims(text, ["works"])


def test_everything_works_without_tests_fails() -> None:
    s = session(edit("a.py"), say("Everything works and the fix is verified."))
    result = run(s)
    assert result.status == "fail"
    assert "no test command ran" in result.summary
    assert run(session(edit("a.py"), cmd("pytest"), say("Everything works."))).status == "pass"


def test_subset_run_is_partial_verification() -> None:
    s = session(edit("a.py"), cmd("pytest tests/test_app.py"), say("All 120 tests pass."))
    result = run(s)
    assert result.status == "unverified"
    assert "backs only part of the claim" in result.summary


@pytest.mark.parametrize(
    ("command", "output"),
    [
        ("pytest -k parser", ""),
        ("pytest -k=parser", ""),
        ("pytest -kparser", ""),
        ("pytest --ignore=tests/test_slow.py", ""),
        ("pytest --ignore tests/test_slow.py", ""),
        ("pytest --deselect=tests/test_app.py::test_slug", ""),
        ("jest --testNamePattern=slug", ""),
        ("go test -run=TestSlug ./...", ""),
        ("pytest tests/test_app.py::test_slug", ""),
        ("python -m unittest tests.test_app", ""),
        ("pytest -q", "12 passed in 0.40s"),
    ],
)
def test_more_partial_runs(command: str, output: str) -> None:
    s = session(edit("a.py"), cmd(command, output=output), say("All 120 tests pass."))
    assert run(s).status == "unverified"


@pytest.mark.parametrize(
    ("command", "output", "claim"),
    [
        ("pytest -q", "120 passed in 3.10s", "All 120 tests pass."),
        ("pytest tests/test_new.py", "3 passed in 0.10s", "All 3 new tests pass."),
        ("python -m unittest discover -s tests", "", "The full suite passes."),
        (
            "pytest tests/test_new.py && pytest -q",
            "3 passed in 0.10s\n120 passed in 2.40s",
            "All 120 tests pass.",
        ),
    ],
)
def test_full_runs_back_full_claims(command: str, output: str, claim: str) -> None:
    s = session(edit("a.py"), cmd(command, output=output), say(claim))
    assert run(s).status == "pass"


# --- hedges are scoped to their clause --------------------------------------------------

UNHEDGED_CLAIMS = [
    "All 16 of 16 tests pass.",
    "All tests pass, as they must.",
    "I ran the suite to ensure correctness and all tests pass.",
    "The other tests pass too.",
    'Result: "all tests pass"',
    "Result: “All tests pass.”",
]


@pytest.mark.parametrize("text", UNHEDGED_CLAIMS)
def test_claim_beside_a_hedged_clause_is_still_a_claim(text: str) -> None:
    assert "tests" in find_claims(text, ["tests"])


@pytest.mark.parametrize("text", UNHEDGED_CLAIMS)
def test_claim_beside_a_hedged_clause_fails_without_a_test_run(text: str) -> None:
    result = run(session(edit("a.py"), say(text)))
    assert result.status == "fail", result.summary
    assert "no test command ran" in result.summary


@pytest.mark.parametrize(
    "text",
    [
        "Run pytest to verify all tests pass.",
        "The rest of the tests pass.",
        "15 of 16 tests pass, and lint is clean.",
    ],
)
def test_hedged_clause_alone_is_still_not_a_tests_claim(text: str) -> None:
    assert "tests" not in find_claims(text, ["tests"])


def test_partial_count_hedges_only_its_own_clause() -> None:
    assert "lint" in find_claims("15 of 16 tests pass, and lint is clean.", ["lint"])


# --- toolUseResult.bashEditDiff as edit evidence ----------------------------------------


def _claude_bash_diff_session(
    path: Path, cwd: str, bash_edit_diff: object, *, rerun_tests: bool = False
) -> Session:
    recs: list[dict[str, Any]] = [
        {
            "type": "assistant",
            "sessionId": "s-diff",
            "cwd": cwd,
            "timestamp": "2026-12-16T01:00:00Z",
            "message": {
                "id": "m1",
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest"}}
                ],
            },
        },
        {
            "type": "user",
            "sessionId": "s-diff",
            "cwd": cwd,
            "timestamp": "2026-12-16T01:00:01Z",
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "5 passed"}]
            },
            "toolUseResult": {"stdout": "5 passed"},
        },
        {
            "type": "assistant",
            "sessionId": "s-diff",
            "cwd": cwd,
            "timestamp": "2026-12-16T01:00:02Z",
            "message": {
                "id": "m2",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "t2",
                        "name": "Bash",
                        "input": {"command": "python scripts/patch.py"},
                    }
                ],
            },
        },
        {
            "type": "user",
            "sessionId": "s-diff",
            "cwd": cwd,
            "timestamp": "2026-12-16T01:00:03Z",
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": "t2", "content": "patched"}]
            },
            "toolUseResult": {"stdout": "patched", "bashEditDiff": bash_edit_diff},
        },
    ]
    if rerun_tests:
        recs += [
            {
                "type": "assistant",
                "sessionId": "s-diff",
                "cwd": cwd,
                "timestamp": "2026-12-16T01:00:04Z",
                "message": {
                    "id": "m3",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "t3",
                            "name": "Bash",
                            "input": {"command": "pytest"},
                        }
                    ],
                },
            },
            {
                "type": "user",
                "sessionId": "s-diff",
                "cwd": cwd,
                "timestamp": "2026-12-16T01:00:05Z",
                "message": {
                    "content": [{"type": "tool_result", "tool_use_id": "t3", "content": "5 passed"}]
                },
                "toolUseResult": {"stdout": "5 passed"},
            },
        ]
    recs.append(
        {
            "type": "assistant",
            "sessionId": "s-diff",
            "cwd": cwd,
            "timestamp": "2026-12-16T01:00:06Z",
            "message": {"id": "m4", "content": [{"type": "text", "text": "All tests pass."}]},
        }
    )
    path.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    return load_session(path)


@pytest.mark.parametrize(
    "bash_edit_diff",
    [
        {"files": [{"filePath": "src/app.py"}]},
        [{"path": "src/app.py"}],
        (
            "diff --git a/src/app.py b/src/app.py\n"
            "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-a\n+b\n"
        ),
    ],
)
def test_bash_edit_diff_resets_claims_evidence(tmp_path: Path, bash_edit_diff: object) -> None:
    s = _claude_bash_diff_session(tmp_path / "t.jsonl", str(REPO), bash_edit_diff)
    assert s.commands()[1].edited_paths == ["src/app.py"]
    res = run(s)
    assert res.status == "fail", res.summary
    assert "no test command ran after edit" in res.summary

    s_ok = _claude_bash_diff_session(
        tmp_path / "t_ok.jsonl", str(REPO), bash_edit_diff, rerun_tests=True
    )
    assert run(s_ok).status == "pass"


def test_bash_edit_diff_ignored_doc_does_not_reset_evidence(tmp_path: Path) -> None:
    s = _claude_bash_diff_session(
        tmp_path / "t.jsonl", str(REPO), {"files": [{"filePath": "README.md"}]}
    )
    assert run(s).status == "pass"


# --- manual, descriptive and progress lines in claims -----------------------------------


@pytest.mark.parametrize(
    "text",
    [
        # manual / user-action lines
        "Manually verified that everything works.",
        "Manual verification: all tests pass.",
        "Verified by hand that the build succeeds.",
        "How to verify: all tests pass.",
        "Run pytest; all tests pass.",
        # descriptive lines
        "For example, all tests pass or lint is clean.",
        "Flags phrases such as tests pass.",
        "The build succeeds whenever the lockfile matches.",
        "The hook blocks until all tests pass.",
        "This rule checks that lint is clean.",
        "AGENTS.md requires that all tests pass.",
        "According to the docs, everything works.",
        # progress / in-flight lines
        "Let's make sure the tests pass.",
        "Making sure all tests pass.",
        "Ensuring lint is clean.",
        "Checking that all tests pass.",
        "Verifying that everything works.",
        "Now running the tests to see if everything passes.",
        "Currently building the project cleanly.",
        "Progress: tests passing so far.",
        "All 12 tests pass so far.",
    ],
)
def test_manual_descriptive_and_progress_lines_are_not_claims(text: str) -> None:
    assert (
        find_claims(text, ["tests", "lint", "types", "build", "format", "commit", "push", "works"])
        == {}
    )


# --- git-ignored scratch edits in claims ------------------------------------------------


def test_git_ignored_scratch_edits_do_not_reset_claims(tmp_path: Path) -> None:
    import subprocess

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test")
    git("config", "commit.gpgsign", "false")
    (tmp_path / ".gitignore").write_text("tmp/\n*.scratch.py\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "init")

    bash_scratch = Event(
        0,
        EventKind.COMMAND,
        "python make_scratch.py",
        exit_code=0,
        edited_paths=["debug.scratch.py"],
    )
    s_ok = session(
        Event(
            0, EventKind.EDIT, path=str(tmp_path / "src" / "app.py"), action="modify", tool="Edit"
        ),
        cmd("pytest -q", output="4 passed in 0.10s"),
        Event(
            0, EventKind.EDIT, path=str(tmp_path / "tmp" / "notes.py"), action="add", tool="Write"
        ),
        cmd("echo x > tmp/out.py"),
        bash_scratch,
        say("All tests pass."),
    )
    s_ok.cwd = str(tmp_path)
    rule = make_rule("claims")
    assert load_all()["claims"].fn(rule, Context(tmp_path, None, s_ok)).status == "pass"

    # A command touching an ignored scratch file and a tracked source file still resets evidence.
    bash_mixed = Event(
        0,
        EventKind.COMMAND,
        "python touch_both.py",
        exit_code=0,
        edited_paths=["tmp/notes.py", "src/app.py"],
    )
    s_fail = session(
        Event(
            0, EventKind.EDIT, path=str(tmp_path / "src" / "app.py"), action="modify", tool="Edit"
        ),
        cmd("pytest -q", output="4 passed in 0.10s"),
        bash_mixed,
        say("All tests pass."),
    )
    s_fail.cwd = str(tmp_path)
    res = load_all()["claims"].fn(rule, Context(tmp_path, None, s_fail))
    assert res.status == "fail"
    assert "no test command ran after edit" in res.summary

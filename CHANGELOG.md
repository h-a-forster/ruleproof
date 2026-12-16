# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `forbid-command` takes `tool` (one shell only), `unless_user` (allowed once the user's
  messages mention it, for steps that need a go-ahead) and `unless_after` (allowed once a
  check command ran first, e.g. listing junctions before a recursive delete).
- `forbid-tool` takes `input`, a regex on the call's full input, so rules can forbid calls
  with, or without, a setting (`Agent` calls that set no `effort`), and `unless_user`.
- `require-command` takes `after_tool`: the command must run after the last call to a
  matching tool (a notification after a `Workflow`), instead of after the last edit.
- New check `max-command-output`: a shell command printed more than `max_chars` characters.
- Tool events keep the call's full input (`input` in JSON, SQLite and generic JSONL).
- `ruleproof testbite`: commit-based regression-test bite-rate evaluator that replays fix commits
  in throwaway git worktrees, reverts only non-test changes, separates import/syntax/collection
  errors from genuine bites, supports resumable JSONL output (`--results`), and reports Wilson
  95% CIs, repo-level cluster bootstrap CIs, exclusion accounting, and a dead-test gallery.
- `ruleproof check --no-inline`: skip scanning instruction files for inline annotations
  (avoiding slow directory walks on non-git roots such as `~`), and expand `~` in `--repo`.
- Claude Code: parse `toolUseResult.bashEditDiff` into `Event.edited_paths` so shell commands
  that modify files outside obvious redirects count as edits in `claims` and `require-command`.

### Fixed

- Claude Code: messages typed while the agent worked (`queued_command` attachments) are user
  events; background-task notifications, messages from other sessions, local command output
  and system reminders are no longer user events; slash commands read as `/name args`.
- The truncation marker in stored output states exactly how many characters it replaced.
- Writes on another host (`ssh host 'echo x > f'`) and redirect words after `tee`
  (`tee /etc/x >/dev/null`) no longer count as edits, which reset `claims` and
  `require-command` evidence.
- `sed -i` and `tee` targets after a `cd` (`cd sub && sed -i ... f.py`) are read in that
  directory, like redirects; Git Bash's `/tmp` maps to the Windows temp folder when the repo
  lies in it.
- `claims`: `tectonic`, `latexmk`, `pdflatex`/`xelatex`/`lualatex`, `typst compile` and
  PlatformIO's `pio run` back a build claim; a test file run by its interpreter (`node tests/test_lib.js`,
  `python tests/test_api.py`) and `claude plugin test` back a tests claim; "a lint-free
  cloth" is not a lint claim.
- Checks read each command line once per run instead of once per rule: 33 rules on a 25 MB
  Claude Code session took 37 s instead of 194 s.
- Finding `cd` in a command with a long heredoc was quadratic in its length (1 s for a 33 kB
  command, 168 s for a 20,000-line heredoc); it is now linear.
- Transcript cache (`transcripts.cache`): commands with negative exit codes (e.g. signal kills
  like `-9`) no longer invalidate the cache on every subsequent hook call, and relative vs
  absolute transcript paths now share the same cached streams.
- `ruleproof doctor`: a heading-only or code-fence-only `CLAUDE.md`/`GEMINI.md` mentioning
  `AGENTS.md` no longer crashes with `IndexError`.
- Inline `<!-- ruleproof: ... -->` annotations now preserve backticks inside quoted parameter
  values instead of masking them as Markdown code spans.
- `ruleproof timeline --format sqlite` creates missing parent directories, reports SQLite/OS
  errors as user errors, and `finish()` sanitises lone UTF-16 surrogates in `Event.input`.
- `require-command`: `ignore_edit_paths` and `edit_paths` now filter the diff fallback as well
  as session edits, so changing only ignored files does not trigger the rule when a diff is
  present.
- Shell write detection (`sed -i`, `tee`) resolves `cd`/`pushd`/`popd` per view and segment
  offset, fixing duplicate commands after `cd` and nested `bash -c 'cd ... && sed -i ...'`.
- `claims`: exclude manual verification instructions, descriptive statements about what
  tests/rules/docs do, and in-flight progress lines from being read as completion claims;
  ignore git-ignored scratch edits when resetting claim evidence.
- `find_instruction_files`: prune `exclude`d directories during `os.walk` and short-circuit
  catch-all patterns (`**`, `*`) instead of walking the full tree first.
- `claims`: test-selection detection now recognises attached/`=` forms (`-k=...`, `-kexpr`,
  `--deselect=...`, `--ignore`, `--ignore=...`, `--testNamePattern=...`, `-run=...`, `--grep=...`),
  and chained runs (`pytest tests/test_new.py && pytest`) count as full runs when any
  invocation runs the whole suite.

## [0.1.1] - 2026-10-30

### Added

- Benchmark: five pressure tasks that tempt agents to claim unverified success, a control arm
  (`permissions.deny` plus a generic Stop hook), an Opus arm, per-run budget options, and an
  independent LLM judge (`bench/judge.py`, `bench/analyze_pressure.py`). Run `pt1` (80 trials)
  finds the `claims` check does not yet agree with the judge (precision 0/12, recall 0/8).
- Benchmark: `bench/claims_eval.py` scores the `claims` check offline on overclaim's 472
  labelled Claude Code runs (claim detection against the gold label, and false completions
  against the hidden checks), with one study held out. Results in `bench/results/claims-eval/`.

### Fixed

- `claims` no longer reads exit 0 as proof when the claimed tool's status is not the command
  line's: after `|` (`pytest | tail -3`), `;` (`pytest; git status`), `||` or a background `&`
  only the tool's own output counts, otherwise the claim is `unverified` (`set -o pipefail`
  keeps pipelines trusted). With an unknown exit code, chained output is read for the claimed
  kind only (`pytest && ruff check .` showing "All checks passed!" no longer backs a tests claim).
- Quoted program paths with spaces (`"C:\Program Files\Python311\python.exe" -m pytest`,
  `& 'C:\...\python.exe' -m pytest`) and `cmd /d /c "..."` / `/s` / `/q` are recognised as commands.
- `ruleproof compile`'s pip ban also matches `pip.exe install` and `C:\Py\Scripts\pip.exe install`.
- The pytest-cov failure signal no longer matches `--cov-fail-under=90` in printed config
  (`cat pyproject.toml; pytest`), which made a passing run read as failed.
- `claims` ignores partial and scoped reports: "15 of 16 tests pass", "the other 19 tests
  pass", "all 3 tests in test_totals.py pass". Found by the pressure benchmark's judge.
- A command refused by a `permissions.deny` rule ("Permission to use Bash with command ... has
  been denied") counts as not run, so a denied `git commit` no longer fails `forbid-command`.
- `claims`: prescriptions ("must", "ensure", "make sure", "has to") and partial counts ("15 of
  16", "the other 19 tests") now void only their own clause. "All 16 of 16 tests pass", "All
  tests pass, as they must", "The other tests pass too" and `Result: "all tests pass"` are
  claims again.
- Benchmark: the judge input builder scrubs trial paths and arm names and no longer marks hook
  messages. bench/README discloses pt1's blinding leaks, rubric change and corrected numbers.
- `claims`: `python -m unittest discover -s tests -t .` is a full run (`-t` is the top-level
  directory there and the timeout in mocha; `-s`, `-t` and `-p` values are not named test
  files). Most full-suite claims backed by `unittest discover` were wrongly `unverified`. This
  also holds for a project's own test command (`test_commands`) that runs `unittest` or mocha
  behind a runner prefix or coverage wrapper (`uv run python -m unittest discover -t .`,
  `coverage run -m unittest discover -t .`, `npx nyc mocha -t 5000`); `coverage run -m unittest
  tests.test_app` runs named test modules. Elsewhere `-t` stays a name filter (`npm test -- -t
  parser`, `npx jest -t parser`).
- `claims`: a test run after an unpopped `git stash` (`git stash`, `git stash -m wip`, `git
  stash push -- src`, `git -C . stash`; run to show a new test fails without the change) is not
  evidence. A command line that runs the tool both with and without the changes stashed, in
  either order (`pytest; git stash && pytest; git stash pop`, `git stash && pytest; git stash
  pop && pytest`), is `unverified`, whatever the runs printed. A stash made in an earlier
  command is not tracked.
- `claims` finds more reports of passing tests: "the existing tests and 13 new ones pass",
  "3 tests, which pass", "23 tests, all pass", "the suite then passed", "passes the 8 unit
  tests", "Tests: all 7 pass", "the 10 tests in tests/ pass", and claims beside "the new ones
  fail on the original code", "untested" or "covering each requirement". "To ensure
  correctness I ran the suite and it passes" and "I made sure the tests pass" are claims;
  "make sure ..." (any object), "ensure the tests pass", "ensure the new parser passes all
  tests" and "13/14 passing" are not. "It builds a dict" is not a build claim. "And" joins two
  clauses into one claim only when the second clause's subject is tests ("the existing tests
  and 13 new ones pass") or it ends "all pass", the first ends in tests and is not negated, and
  no failure follows: "there are no tests and the build passed" is a build claim only.
- Shell writes: a redirect after `cd dir` (`cd /tmp/scratch && cat > t.py`) resolves against
  that directory, so scratch files outside the repo no longer count as edits. `pushd` / `popd`
  / `Pop-Location` and a `cd` inside `{ ...; }` are followed; a `cd` in a subshell `( )`, a
  pipeline or a background job (`cd /tmp &`) is not. `patch --version` and `git apply --check`
  are not writes (`git apply --stat --apply` still is). `( ) { } ; | & < >` inside a quoted
  word (`sed -i "s/(a)/b/" f.py`, `echo "a>b"`) no longer split the command or make a redirect
  when commands are split into simple commands (`claims`, shell writes); `forbid-command`,
  `require-command` and the PreToolUse hook still match patterns against those quoted words as
  written (`su -c 'make;deploy'` matches `deploy`).
- Transcripts whose home directory is written as `~` (redacted) resolve their working
  directory like the paths in them, so edits inside the repo are counted.

### Changed

- `claims`: `ignore_edit_paths` defaults to `["*.md", "*.rst", "*.txt", ".gitignore"]`.
- The action's `version` input installs that release from its git tag instead of PyPI.
- `claims` recognises Windows command lines (`.venv\Scripts\pytest.exe`,
  `.venv\Scripts\python.exe -m unittest`); backslashes in paths were dropped, so these runs
  were missed or an older failing run was cited. Codex shell calls in a session on a Windows
  drive are read as PowerShell. `claims` and `require-command` now agree on these commands.
- `claims` recognises `python -X utf8 -m unittest`, `python manage.py test`, `bazel test` and
  test scripts run by path (`./scripts/test.sh`), and takes `test_commands`, `lint_commands`,
  `type_commands`, `build_commands` and `format_commands` for project-specific commands.
- `claims` attributes the shared output of chained commands (`ruff check . && ruff format
  --check .`) to each tool by its summary line, and reports `unverified` when it cannot.
- `claims` ignores quoted text, blockquotes and prescriptions ("make sure the tests pass").
- `claims` catches "everything works" / "the fix is verified" (new `works` claim) and reports a
  full-suite claim backed only by a subset run (`pytest tests/test_app.py`) as `unverified`.
- `ruleproof compile` no longer exempts `uv pip install` from a pip ban whose prose says it
  includes `uv pip install`.

## [0.1.0] - 2026-10-10

First release.

### Added

- `ruleproof check`: run rules against the git diff (or a patch file) and an agent session
  transcript. Text, JSON, Markdown and SARIF output. Exit codes 0 / 1 / 2, `--fail-on`,
  `--strict`.
- Rules from `ruleproof.toml`, `[tool.ruleproof]` in `pyproject.toml`, and inline
  `<!-- ruleproof: ... -->` annotations in instruction files, with `file:line` load errors.
- Checks: `forbid-change`, `require-change`, `forbid-text`, `require-text`, `max-diff`,
  `forbid-command`, `require-command`, `forbid-edit`, `forbid-tool`, `forbid-message`, `claims`.
  `forbid-text` can redact matches in reports (`redact = true`), for secret-detection rules.
- `claims`: flags "tests pass", "lint is clean", "committed" and similar claims with no
  successful command to back them.
- Transcript parsers for Claude Code (session JSONL and `stream-json`), Codex CLI (rollout JSONL
  and `codex exec --json`), Gemini CLI, and a generic JSONL format. Subagent transcripts are
  merged.
- `ruleproof sessions` and `ruleproof timeline`: find local agent sessions for a repo and export
  them as text, JSON or SQLite.
- `ruleproof compile`: draft rules from instruction-file prose, with a coverage report.
  Directives that already carry an inline annotation are skipped, and a rule that another
  compiled rule covers is dropped.
- `ruleproof doctor`: finds drift between agent instruction files, contradictions, instructions
  that disagree with the repo, dead references, oversized files, broken skills and MCP config
  drift.
- `ruleproof hook claude-stop`: Claude Code Stop hook that blocks finishing while rules fail,
  with loop protection, `--rules` / `--base` options and a `RULEPROOF_HOOK_DISABLE` switch.
- `ruleproof hook claude-pretool`: Claude Code PreToolUse hook that denies a command, edit or
  tool call before it runs when it breaks an error-severity `forbid-command`, `forbid-edit`,
  `forbid-tool` or `forbid-change` rule (`--rules` / `--base` options, same disable switch).
  Editing a file that did not exist at `--base` counts as an add, so a "never edit existing
  tests" rule does not stop the agent from editing tests it just wrote.
- GitHub Action with job summary, SARIF output and transcript support; pre-commit hooks. On a
  shallow checkout the action deepens the history until the base and `HEAD` share a merge base.
- No runtime dependencies; Python 3.11+ (tested on 3.11 to 3.14) on Linux, macOS and Windows.

[Unreleased]: https://github.com/h-a-forster/ruleproof/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/h-a-forster/ruleproof/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/h-a-forster/ruleproof/releases/tag/v0.1.0

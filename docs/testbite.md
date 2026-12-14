# Testbite (`ruleproof testbite`)

`ruleproof testbite` checks whether regression tests added or modified in fix commits actually
fail when only the non-test changes of each commit are reverted.

A test that still passes without its fix guards nothing: it may restate the implementation,
assert on a mock, or exercise an unrelated path. `testbite` measures the **bite rate** across
one or more repositories without modifying any target repository's working tree.

## How it works

For each repository, `ruleproof testbite`:

1. **Scans git history** over the requested commit range or time window (`--range`, `--since`,
   `--until`, `--max-commits`) for single-parent fix commits that touch both non-test source
   files and runnable test files. Every skipped commit is counted under an explicit exclusion
   reason (`no_parent`, `merge_commit`, `no_fix_signal`, `no_test_files`, `no_source_files`,
   `only_deleted_tests`, `no_runnable_test_files`).
2. **Evaluates each candidate in a throwaway git worktree** created in a temporary directory
   and removed on exit. The target repository's working tree, index, and `HEAD` are never
   touched.
   - **(a) Baseline run:** checks out the fixed commit and runs the touched test files
     `--flaky-runs N` times. Commits whose baseline tests fail (`baseline_failed`), flake
     across repeats (`baseline_flaky`), error (`baseline_error`), or time out
     (`baseline_timeout`) are excluded with their exact reason.
   - **(b) Non-test revert:** reverts *only* non-test files to `commit^` (`git checkout <parent>`
     for modified/deleted files, `git rm` for added files, and both for renames) while keeping
     the commit's new and edited tests intact.
   - **(c) Reverted run & classification:** reruns the touched test files and classifies each
     selected test and commit as:
     - **`bite`**: a test fails without the fix (caught the reverted bug).
     - **`dead`**: the test still passes without the fix.
     - **`error`**: a collection, import, syntax, or setup error (e.g. the test imports a new
       symbol added by the fix). Errors are reported separately and **never counted as bites**.
3. **Aggregates statistics:** computes per-repository and overall commit-level and test-level
   bite rates with **95% Wilson score intervals**, plus a **repository-level cluster bootstrap
   95% CI** when two or more repositories have evaluable commits.

## Quick start

```sh
# Evaluate recent fix commits in the current repository
ruleproof testbite --since "8 weeks ago"

# Evaluate multiple repositories with 3 baseline flaky-check runs, resumable JSONL storage,
# and a Markdown report including the dead-test gallery
ruleproof testbite repo-a repo-b repo-c \
  --since "8 weeks ago" \
  --flaky-runs 3 \
  --results testbite-results.jsonl \
  --format markdown \
  --output testbite-report.md
```

Rerunning with the same `--results FILE` skips `(repo, sha)` pairs already recorded in the
JSONL file and appends newly completed commits as they finish.

## Options

| Flag | Default | Meaning |
| --- | --- | --- |
| `REPO...` / `--repo DIR` | `.` | One or more git repositories to evaluate. |
| `--range REF..REF` | all reachable | Git revision range to scan (e.g. `v0.1.0..HEAD`). |
| `--since DATE` / `--until DATE` | none | Commit date window passed to `git log`. |
| `--max-commits N` | unlimited | Maximum commits scanned per repository. |
| `--max-candidates N` | unlimited | Maximum candidate fix commits evaluated per repository. |
| `--fix-pattern REGEX` | fix/bug/patch/... | Case-insensitive regex matched against commit messages. |
| `--all-commits` | off | Skip fix-message filtering; evaluate all source+test commits. |
| `--test-pattern GLOB` | standard test globs | Repeatable glob matching test files (overrides defaults). |
| `--ignore-pattern GLOB` | docs/markdown/license | Repeatable glob ignored when checking for source changes. |
| `--scope touched-tests\|touched-files` | `touched-tests` | Score only diff-touched Python `test_*` functions (falling back to the touched file when only fixtures/helpers changed), or score all tests in touched files. |
| `--runner auto\|uv\|pytest\|python` | `auto` | Runner inside the worktree (`auto` uses `uv run --frozen pytest` when `uv.lock` is present, else `python -m pytest`). |
| `--test-cmd CMD` | none | Custom command template; supports `{files}` and `{junitxml}` placeholders. |
| `--flaky-runs N` | `1` | Baseline runs on the fixed commit to detect flaky tests. |
| `--timeout SECONDS` | `120` | Per-run subprocess timeout. |
| `--results FILE` | none | JSONL file for incremental append and resume. |
| `--bootstrap-resamples N` | `2000` | Number of repo-level cluster bootstrap resamples. |
| `--seed N` | `0` | RNG seed for deterministic cluster bootstrap intervals. |
| `--format text\|markdown\|json` | `text` | Output format. |
| `--output FILE` | stdout | Write report to `FILE`. |
| `--max-gallery N` | `20` | Maximum dead-test gallery rows in text/Markdown output. |
| `--fail-under RATE` | none | Exit `1` if the overall commit bite rate is below `RATE` (`0.0`–`1.0`). |

## Interpreting outcomes

- **Bite rate denominator:** `bites / (bites + dead)`. Error commits (`import_error`,
  `syntax_error`, `collection_error`, `setup_error`) and excluded commits (`baseline_failed`,
  `baseline_flaky`, `baseline_error`, `baseline_timeout`, `revert_failed`, `revert_timeout`)
  are reported separately and never inflate the bite rate.
- **Cluster bootstrap CI:** commits inside the same repository share authors, frameworks, and
  conventions. When evaluating multiple repositories, the repo-level cluster bootstrap reflects
  between-repository variance better than a pooled Wilson interval alone. With fewer than two
  evaluable repositories, `cluster_bootstrap_95` is `null` / `n/a`.
- **Dead-test gallery:** lists dead commits and dead test node IDs so you can inspect concrete
  examples directly.

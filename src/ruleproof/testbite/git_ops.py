"""Git history scanning, diff-to-test AST matching, and throwaway worktree management."""

from __future__ import annotations

import ast
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from ruleproof.diff import repo_root
from ruleproof.errors import ConfigError, GitError
from ruleproof.paths import GlobError, match_any, normalize
from ruleproof.testbite.models import CandidateCommit, FileChangeInfo, ScanSummary

DEFAULT_TEST_PATTERNS: tuple[str, ...] = (
    "tests/**",
    "test/**",
    "test_*.py",
    "*_test.py",
    "*_test.go",
    "*.test.*",
    "*.spec.*",
    "__tests__/**",
)

DEFAULT_IGNORE_PATTERNS: tuple[str, ...] = (
    "*.md",
    "*.rst",
    "*.txt",
    ".gitignore",
    ".gitattributes",
    "LICENSE*",
    "CHANGELOG*",
    "backlog.md",
)

DEFAULT_FIX_PATTERN = (
    r"\b(?:fix(?:e[ds]|ing)?|bug(?:fix)?|hotfix|regress(?:ion)?|"
    r"patch|repair|correct(?:ed|s|ing)?|resolve[ds]?)\b"
)

_NON_RUNNABLE_TEST_EXTS = frozenset(
    {
        ".md",
        ".rst",
        ".txt",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".xml",
        ".csv",
        ".tsv",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".svg",
        ".pdf",
        ".snap",
        ".sql",
        ".lock",
        ".html",
        ".css",
        ".bin",
    }
)
_NON_RUNNABLE_TEST_NAMES = frozenset({"conftest.py", "__init__.py"})
_FIXTURE_DIRS = frozenset({"fixtures", "testdata", "__snapshots__", "__fixtures__"})

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_REPO_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
)


def _git(repo: Path, *args: str, readonly: bool = True) -> subprocess.CompletedProcess[bytes]:
    env = {k: v for k, v in os.environ.items() if k not in _REPO_ENV_VARS}
    if readonly:
        env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        return subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            cwd=repo,
            capture_output=True,
            env=env,
            check=False,
        )
    except FileNotFoundError:
        raise GitError("git is not installed or not on PATH") from None
    except NotADirectoryError:
        raise GitError(f"not a directory: {repo}") from None


def _git_ok(repo: Path, *args: str, readonly: bool = True) -> bytes:
    proc = _git(repo, *args, readonly=readonly)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {' '.join(args)} failed in {repo}: {err or f'exit {proc.returncode}'}")
    return proc.stdout


def _validate_globs(patterns: Sequence[str], label: str) -> None:
    for pat in patterns:
        try:
            match_any("probe.py", [pat])
        except GlobError as exc:
            raise ConfigError(f"invalid {label} pattern {pat!r}: {exc}") from None


def _is_runnable_test_file(path: str) -> bool:
    posix = PurePosixPath(normalize(path))
    if posix.name in _NON_RUNNABLE_TEST_NAMES:
        return False
    if any(part.lower() in _FIXTURE_DIRS for part in posix.parts[:-1]):
        return False
    return posix.suffix.lower() not in _NON_RUNNABLE_TEST_EXTS


def _select_runnable_tests(test_changes: Sequence[FileChangeInfo]) -> list[str]:
    """Choose runnable test file paths from non-deleted test changes."""
    candidates = [
        c.path for c in test_changes if c.status != "D" and _is_runnable_test_file(c.path)
    ]
    if not candidates:
        return []
    py_files = [p for p in candidates if p.endswith(".py")]
    non_py = [p for p in candidates if not p.endswith(".py")]
    named_py = [
        p
        for p in py_files
        if PurePosixPath(p).name.startswith("test_") or PurePosixPath(p).name.endswith("_test.py")
    ]
    if named_py:
        return sorted(set(named_py + non_py))
    return sorted(set(candidates))


def _parse_name_status(out: bytes) -> list[FileChangeInfo]:
    fields = [f.decode("utf-8", "replace") for f in out.split(b"\0")]
    changes: list[FileChangeInfo] = []
    i = 0
    while i < len(fields) and fields[i]:
        code = fields[i][:1]
        if code in ("R", "C"):
            if i + 2 >= len(fields):
                break
            old_path = normalize(fields[i + 1])
            new_path = normalize(fields[i + 2])
            changes.append(FileChangeInfo(status=code, path=new_path, old_path=old_path))
            i += 3
        else:
            if i + 1 >= len(fields):
                break
            path = normalize(fields[i + 1])
            changes.append(FileChangeInfo(status=code, path=path, old_path=None))
            i += 2
    return changes


def _changed_lines_in_commit(repo: Path, parent_sha: str, sha: str, path: str) -> set[int]:
    """Line numbers in ``sha:path`` touched by the commit diff against ``parent_sha``."""
    proc = _git(
        repo,
        "diff",
        "--no-color",
        "--no-ext-diff",
        "-U0",
        parent_sha,
        sha,
        "--",
        path,
    )
    if proc.returncode != 0:
        return set()
    lines: set[int] = set()
    for raw in proc.stdout.decode("utf-8", "replace").splitlines():
        m = _HUNK_RE.match(raw)
        if not m:
            continue
        start = int(m.group(1))
        count = int(m.group(2)) if m.group(2) is not None else 1
        if count == 0:
            if start > 0:
                lines.add(start)
        else:
            lines.update(range(start, start + count))
    return lines


def _touched_python_tests(source: str, changed_lines: set[int]) -> list[str]:
    """Return ``test_*`` functions/methods in ``source`` intersecting ``changed_lines``."""
    if not changed_lines:
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    found: list[str] = []

    def span(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[int, int]:
        starts = [node.lineno] + [d.lineno for d in node.decorator_list]
        end = node.end_lineno if node.end_lineno is not None else node.lineno
        return min(starts), end

    for item in tree.body:
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
            if item.name.startswith("test_"):
                lo, hi = span(item)
                if any(lo <= ln <= hi for ln in changed_lines):
                    found.append(item.name)
        elif isinstance(item, ast.ClassDef):
            for sub in item.body:
                if isinstance(sub, ast.FunctionDef | ast.AsyncFunctionDef) and sub.name.startswith(
                    "test_"
                ):
                    lo, hi = span(sub)
                    if any(lo <= ln <= hi for ln in changed_lines):
                        found.append(f"{item.name}::{sub.name}")
    return found


def _extract_selected_tests(
    repo: Path, parent_sha: str, sha: str, test_files: Sequence[str]
) -> dict[str, list[str]]:
    selected: dict[str, list[str]] = {}
    for path in test_files:
        if not path.endswith(".py"):
            continue
        changed_lines = _changed_lines_in_commit(repo, parent_sha, sha, path)
        if not changed_lines:
            continue
        proc = _git(repo, "show", f"{sha}:{path}")
        if proc.returncode != 0:
            continue
        source = proc.stdout.decode("utf-8", "replace")
        matched = _touched_python_tests(source, changed_lines)
        if matched:
            selected[path] = matched
    return selected


def scan_repo(
    repo_path: Path,
    *,
    repo_name: str | None = None,
    rev_range: str | None = None,
    since: str | None = None,
    until: str | None = None,
    max_commits: int | None = None,
    max_candidates: int | None = None,
    test_patterns: Sequence[str] = DEFAULT_TEST_PATTERNS,
    ignore_patterns: Sequence[str] = DEFAULT_IGNORE_PATTERNS,
    fix_pattern: str | None = DEFAULT_FIX_PATTERN,
) -> ScanSummary:
    """Scan git history of ``repo_path`` for candidate fix commits touching source and tests.

    Never mutates ``repo_path``.
    """
    root = repo_root(repo_path)
    label = repo_name or root.name

    _validate_globs(test_patterns, "test")
    _validate_globs(ignore_patterns, "ignore")

    fix_re: re.Pattern[str] | None = None
    if fix_pattern:
        try:
            fix_re = re.compile(fix_pattern, re.IGNORECASE)
        except re.error as exc:
            raise ConfigError(f"invalid fix regex {fix_pattern!r}: {exc.msg}") from None

    if rev_range and rev_range.startswith("-"):
        raise ConfigError(f"invalid git rev range: {rev_range!r}")

    log_args = ["log", "-z", "--format=%H%x1f%P%x1f%aI%x1f%s%x1f%B"]
    if since:
        log_args.append(f"--since={since}")
    if until:
        log_args.append(f"--until={until}")
    if max_commits is not None:
        if max_commits < 1:
            raise ConfigError(f"max_commits must be >= 1, got {max_commits}")
        log_args.append(f"--max-count={max_commits}")
    if rev_range:
        log_args.append(rev_range)

    out = _git_ok(root, *log_args)
    records = [r for r in out.split(b"\0") if r]

    exclusions: Counter[str] = Counter()
    candidates: list[CandidateCommit] = []
    scanned = 0

    for raw in records:
        if max_candidates is not None and len(candidates) >= max_candidates:
            break
        parts = raw.decode("utf-8", "replace").split("\x1f", 4)
        if len(parts) < 5:
            continue
        sha, parents_raw, date_str, subject, body = parts
        sha = sha.strip()
        scanned += 1
        parents = parents_raw.strip().split()
        if len(parents) == 0:
            exclusions["no_parent"] += 1
            continue
        if len(parents) > 1:
            exclusions["merge_commit"] += 1
            continue
        parent_sha = parents[0]

        if fix_re is not None and not fix_re.search(body):
            exclusions["no_fix_signal"] += 1
            continue

        diff_out = _git_ok(
            root,
            "diff-tree",
            "--no-commit-id",
            "-r",
            "-M",
            "--name-status",
            "-z",
            parent_sha,
            sha,
        )
        changes = _parse_name_status(diff_out)

        test_changes: list[FileChangeInfo] = []
        non_test_changes: list[FileChangeInfo] = []
        for change in changes:
            if match_any(change.path, test_patterns):
                test_changes.append(change)
            else:
                non_test_changes.append(change)

        source_files = [
            c.path
            for c in non_test_changes
            if not (ignore_patterns and match_any(c.path, ignore_patterns))
        ]

        if not test_changes:
            exclusions["no_test_files"] += 1
            continue
        if not source_files:
            exclusions["no_source_files"] += 1
            continue
        if all(c.status == "D" for c in test_changes):
            exclusions["only_deleted_tests"] += 1
            continue

        runnable_tests = _select_runnable_tests(test_changes)
        if not runnable_tests:
            exclusions["no_runnable_test_files"] += 1
            continue

        selected_tests = _extract_selected_tests(root, parent_sha, sha, runnable_tests)
        candidates.append(
            CandidateCommit(
                repo=label,
                sha=sha,
                parent_sha=parent_sha,
                subject=subject.strip(),
                date=date_str.strip(),
                test_files=runnable_tests,
                source_files=sorted(set(source_files)),
                non_test_changes=non_test_changes,
                selected_tests=selected_tests,
            )
        )

    return ScanSummary(
        repo=label,
        commits_scanned=scanned,
        candidates=candidates,
        exclusions=dict(sorted(exclusions.items())),
    )


def _force_remove_readonly(func: Callable[[str], Any], path: str, _exc: object) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _purge_pycache(root: Path) -> None:
    """Remove ``__pycache__`` directories under ``root`` (outside ``.venv`` and ``.git``)."""
    for dirpath, dirnames, _filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", ".venv")]
        if "__pycache__" in dirnames:
            target = Path(dirpath) / "__pycache__"
            dirnames.remove("__pycache__")
            shutil.rmtree(target, onerror=_force_remove_readonly)


class ThrowawayWorktree:
    """Isolated detached git worktree in a temporary directory.

    The target repository's working tree, index, and HEAD are never modified.
    """

    def __init__(self, repo: Path, initial_sha: str, *, keep_venv: bool = True) -> None:
        self._repo = repo_root(repo)
        self._initial_sha = initial_sha
        self._keep_venv = keep_venv
        self._tmp_dir: Path | None = None
        self._path: Path | None = None

    @property
    def path(self) -> Path:
        if self._path is None:
            raise GitError("ThrowawayWorktree is not open")
        return self._path

    def __enter__(self) -> ThrowawayWorktree:
        tmp = Path(tempfile.mkdtemp(prefix="ruleproof-testbite-"))
        wt = tmp / "wt"
        self._tmp_dir = tmp
        try:
            _git_ok(
                self._repo,
                "worktree",
                "add",
                "--detach",
                "--force",
                str(wt),
                self._initial_sha,
                readonly=False,
            )
        except Exception:
            shutil.rmtree(tmp, onerror=_force_remove_readonly)
            self._tmp_dir = None
            raise
        self._path = wt
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.close()

    def close(self) -> None:
        if self._path is not None:
            _git(self._repo, "worktree", "remove", "--force", str(self._path), readonly=False)
            _git(self._repo, "worktree", "prune", readonly=False)
            self._path = None
        if self._tmp_dir is not None:
            shutil.rmtree(self._tmp_dir, onerror=_force_remove_readonly)
            self._tmp_dir = None

    def checkout(self, sha: str) -> None:
        """Reset the throwaway worktree cleanly to ``sha``."""
        wt = self.path
        _git_ok(wt, "checkout", "--detach", "--force", sha, readonly=False)
        clean_args = ["clean", "-fdx"]
        if self._keep_venv:
            clean_args.extend(["-e", ".venv"])
        _git_ok(wt, *clean_args, readonly=False)
        _purge_pycache(wt)

    def revert_non_test(self, parent_sha: str, changes: Sequence[FileChangeInfo]) -> None:
        """Revert ONLY non-test changes to ``parent_sha``, keeping new/edited tests intact."""
        wt = self.path
        to_remove: list[str] = []
        to_checkout: list[str] = []

        for change in changes:
            if change.status in ("A", "C"):
                to_remove.append(change.path)
            elif change.status == "R":
                to_remove.append(change.path)
                if change.old_path:
                    to_checkout.append(change.old_path)
            else:  # M, D, T, etc.
                to_checkout.append(change.path)

        if to_remove:
            _git_ok(wt, "rm", "-f", "--ignore-unmatch", "--", *to_remove, readonly=False)
            for rel in to_remove:
                full = wt / rel
                if full.is_file() or full.is_symlink():
                    full.unlink(missing_ok=True)

        if to_checkout:
            _git_ok(wt, "checkout", parent_sha, "--", *to_checkout, readonly=False)

        _purge_pycache(wt)

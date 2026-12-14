"""JSONL persistence for incremental / resumable testbite runs."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from ruleproof.errors import ConfigError
from ruleproof.testbite.models import CommitResult


def load_results(path: Path) -> list[CommitResult]:
    """Read previously recorded ``CommitResult`` rows from a JSONL file.

    Returns an empty list when ``path`` does not exist yet.
    """
    if not path.exists():
        return []
    results: list[CommitResult] = []
    try:
        with open(path, encoding="utf-8") as fh:
            for lineno, raw in enumerate(fh, 1):
                line = raw.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    if not isinstance(data, dict):
                        raise ValueError("expected a JSON object")
                    results.append(CommitResult.from_dict(data))
                except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                    raise ConfigError(f"{path}:{lineno}: invalid testbite record: {exc}") from None
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc.strerror}") from None
    return results


def completed_keys(results: Sequence[CommitResult]) -> set[tuple[str, str]]:
    """Set of ``(repo, sha)`` pairs already present in ``results``."""
    return {(r.repo, r.sha) for r in results}


def append_result(path: Path, result: CommitResult) -> None:
    """Append one ``CommitResult`` as a JSONL line, flushing immediately."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(result.to_dict(), ensure_ascii=False) + "\n"
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
    except OSError as exc:
        raise ConfigError(f"cannot write {path}: {exc.strerror}") from None

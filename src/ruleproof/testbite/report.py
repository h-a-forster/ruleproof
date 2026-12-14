"""Report renderers (text, Markdown, JSON) for ``ruleproof testbite``."""

from __future__ import annotations

import json
from collections.abc import Sequence

from ruleproof.testbite.models import Interval, RateSummary, TestbiteReport


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:.1f}%"


def _fmt_ci(ci: Interval | None) -> str:
    if ci is None:
        return "n/a"
    return f"[{ci.lower * 100:.1f}%, {ci.upper * 100:.1f}%]"


def _fmt_rate_cell(rate: RateSummary) -> str:
    if rate.evaluable == 0:
        return "n/a (0/0)"
    return f"{_fmt_pct(rate.rate)} ({rate.bites}/{rate.evaluable}, Wilson {_fmt_ci(rate.wilson)})"


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").replace("\r", "")


def render_json(report: TestbiteReport) -> str:
    """Serialize ``report`` to pretty-printed JSON."""
    payload = {
        "kind": "testbite",
        "tool_version": report.tool_version,
        "overall": {
            "commits": report.overall_commits.to_dict(),
            "tests": report.overall_tests.to_dict(),
            "bootstrap_resamples": report.bootstrap_resamples,
            "bootstrap_seed": report.bootstrap_seed,
        },
        "repos": [r.to_dict() for r in report.repos],
        "exclusions": dict(sorted(report.exclusions.items())),
        "dead_gallery": [d.to_dict() for d in report.dead_gallery],
        "results": [r.to_dict() for r in report.results],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def render_markdown(report: TestbiteReport, *, max_gallery: int = 20) -> str:
    """Render a crisp Markdown report with intervals, exclusions, and dead-test gallery."""
    lines: list[str] = ["# Testbite Report", ""]

    oc = report.overall_commits
    ot = report.overall_tests

    lines.append("## Summary")
    lines.append("")
    if oc.evaluable > 0:
        boot_c = (
            f"; cluster bootstrap 95% CI {_fmt_ci(oc.cluster_bootstrap)}"
            if oc.cluster_bootstrap is not None
            else " (cluster bootstrap requires >= 2 repos with evaluable commits)"
        )
        lines.append(
            f"- **Commit bite rate:** {_fmt_pct(oc.rate)} ({oc.bites}/{oc.evaluable}) "
            f"— 95% Wilson CI {_fmt_ci(oc.wilson)}{boot_c}"
        )
    else:
        lines.append("- **Commit bite rate:** n/a (0 evaluable commits)")

    if ot.evaluable > 0:
        boot_t = (
            f"; cluster bootstrap 95% CI {_fmt_ci(ot.cluster_bootstrap)}"
            if ot.cluster_bootstrap is not None
            else ""
        )
        lines.append(
            f"- **Test bite rate:** {_fmt_pct(ot.rate)} ({ot.bites}/{ot.evaluable}) "
            f"— 95% Wilson CI {_fmt_ci(ot.wilson)}{boot_t}"
        )
    else:
        lines.append("- **Test bite rate:** n/a (0 evaluable tests)")

    lines.append(
        f"- **Separate error commits (never counted as bites):** {oc.errors} "
        f"(test-level errors: {ot.errors})"
    )
    lines.append(f"- **Excluded candidate commits (runtime/baseline):** {oc.excluded}")
    lines.append("")

    if report.repos:
        lines.append("## Per-Repository Breakdown")
        lines.append("")
        lines.append(
            "| Repository | Scanned | Candidates | Bite | Dead | Error | Excluded | "
            "Commit Bite Rate (95% Wilson) | Test Bite Rate (95% Wilson) |"
        )
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |")
        for r in report.repos:
            cr = r.commit_rate
            lines.append(
                f"| `{_md_escape(r.repo)}` | {r.commits_scanned} | {r.candidates} | "
                f"{cr.bites} | {cr.dead} | {cr.errors} | {cr.excluded} | "
                f"{_fmt_rate_cell(cr)} | {_fmt_rate_cell(r.test_rate)} |"
            )
        lines.append("")

    if report.exclusions:
        lines.append("## Exclusion & Error Accounting")
        lines.append("")
        lines.append("| Reason | Count |")
        lines.append("| --- | ---: |")
        for reason, count in sorted(report.exclusions.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"| `{_md_escape(reason)}` | {count} |")
        lines.append("")

    lines.append("## Dead-Test Gallery")
    lines.append("")
    if not report.dead_gallery:
        lines.append("No dead tests observed.")
        lines.append("")
    else:
        shown = report.dead_gallery[: max(0, max_gallery)]
        lines.append("| Repository | Commit | Outcome | Subject | Dead Tests |")
        lines.append("| --- | --- | --- | --- | --- |")
        for entry in shown:
            tests_str = ", ".join(f"`{_md_escape(t)}`" for t in entry.dead_tests[:5])
            if len(entry.dead_tests) > 5:
                tests_str += f" (+{len(entry.dead_tests) - 5} more)"
            if not tests_str:
                tests_str = ", ".join(f"`{_md_escape(f)}`" for f in entry.test_files)
            lines.append(
                f"| `{_md_escape(entry.repo)}` | `{entry.sha[:10]}` | {entry.commit_outcome} | "
                f"{_md_escape(entry.subject)} | {tests_str} |"
            )
        remaining = len(report.dead_gallery) - len(shown)
        if remaining > 0:
            lines.append("")
            lines.append(f"*{remaining} additional dead-test entries omitted.*")
        lines.append("")

    return "\n".join(lines)


def _format_plain_table(rows: Sequence[Sequence[str]]) -> list[str]:
    if not rows:
        return []
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]) - 1)]
    return [
        "  ".join(
            [cell.ljust(w) for cell, w in zip(row, widths, strict=False)] + [row[-1]]
        ).rstrip()
        for row in rows
    ]


def render_text(report: TestbiteReport, *, max_gallery: int = 20) -> str:
    """Render a compact plain-text report for terminal output."""
    lines: list[str] = ["testbite summary", ""]
    oc = report.overall_commits
    ot = report.overall_tests

    c_line = f"commits: {_fmt_rate_cell(oc)}"
    if oc.cluster_bootstrap is not None:
        c_line += f", cluster-bootstrap {_fmt_ci(oc.cluster_bootstrap)}"
    c_line += f" | errors={oc.errors}, excluded={oc.excluded}"
    lines.append(c_line)

    t_line = f"tests:   {_fmt_rate_cell(ot)}"
    if ot.cluster_bootstrap is not None:
        t_line += f", cluster-bootstrap {_fmt_ci(ot.cluster_bootstrap)}"
    t_line += f" | errors={ot.errors}, skipped={ot.excluded}"
    lines.append(t_line)

    if report.repos:
        lines.append("")
        rows: list[tuple[str, ...]] = [
            ("REPO", "SCAN", "CAND", "BITE", "DEAD", "ERR", "EXCL", "COMMIT RATE", "TEST RATE")
        ]
        for r in report.repos:
            cr = r.commit_rate
            tr = r.test_rate
            rows.append(
                (
                    r.repo,
                    str(r.commits_scanned),
                    str(r.candidates),
                    str(cr.bites),
                    str(cr.dead),
                    str(cr.errors),
                    str(cr.excluded),
                    f"{_fmt_pct(cr.rate)} ({cr.bites}/{cr.evaluable})",
                    f"{_fmt_pct(tr.rate)} ({tr.bites}/{tr.evaluable})",
                )
            )
        lines.extend(_format_plain_table(rows))

    if report.exclusions:
        lines.append("")
        lines.append("exclusions & errors:")
        for reason, count in sorted(report.exclusions.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"  {reason}: {count}")

    if report.dead_gallery and max_gallery > 0:
        lines.append("")
        lines.append("dead-test gallery:")
        for entry in report.dead_gallery[:max_gallery]:
            tests_preview = ", ".join(entry.dead_tests[:3])
            if len(entry.dead_tests) > 3:
                tests_preview += f" (+{len(entry.dead_tests) - 3} more)"
            lines.append(
                f"  {entry.repo} {entry.sha[:10]} [{entry.commit_outcome}] {entry.subject}"
            )
            if tests_preview:
                lines.append(f"    dead: {tests_preview}")
        extra = len(report.dead_gallery) - max_gallery
        if extra > 0:
            lines.append(f"  ... and {extra} more")

    return "\n".join(lines) + "\n"


def render_report(
    report: TestbiteReport,
    fmt: str = "text",
    *,
    max_gallery: int = 20,
) -> str:
    """Dispatch report rendering by format (``text``, ``markdown``, ``json``)."""
    if fmt == "json":
        return render_json(report)
    if fmt == "markdown":
        return render_markdown(report, max_gallery=max_gallery)
    if fmt == "text":
        return render_text(report, max_gallery=max_gallery)
    raise ValueError(f"unsupported testbite format: {fmt!r}")

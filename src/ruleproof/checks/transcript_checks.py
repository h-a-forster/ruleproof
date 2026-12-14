"""Checks that read the session transcript: commands, edits, tool calls and messages."""

from __future__ import annotations

import re

from ruleproof import paths
from ruleproof.checks import Param, register
from ruleproof.checks._common import (
    clip,
    command_matches,
    command_outcome,
    commands_run,
    compile_regex,
    counted_edits,
    did_not_run,
    edit_relpath,
    edits_made,
    globs_match,
    is_powershell,
    path_key,
    plural,
    preview,
    quoted,
    ran_after,
)
from ruleproof.models import Context, Event, EventKind, Evidence, Rule, RuleResult
from ruleproof.transcripts._shell import full_length

_MATCH_QUOTED = Param(
    "bool",
    default=False,
    doc="also match inside quoted strings and heredocs (commit messages, echo text)",
)


def _actor(ev: Event) -> str:
    return "" if ev.actor == "main" else f" (subagent {ev.actor})"


def _optional_regex(pattern: str | None, ignore_case: bool = False) -> re.Pattern[str] | None:
    return compile_regex(pattern, ignore_case) if pattern else None


_UNLESS_USER = Param(
    "regex", doc="allowed once an earlier user message matches (the user asked for it)"
)


class _Requests:
    """Which actors' user messages so far match ``unless_user``: a subagent's prompt counts
    as its user message, and the main user's messages count for every agent."""

    def __init__(self, pattern: str | None) -> None:
        self.rx = _optional_regex(pattern, ignore_case=True)
        self.actors: set[str] = set()

    def see(self, ev: Event) -> None:
        if self.rx is not None and ev.kind is EventKind.USER and self.rx.search(ev.text):
            self.actors.add(ev.actor)

    def allow(self, ev: Event) -> bool:
        return bool(self.actors & {"main", ev.actor})


@register(
    "forbid-command",
    needs={"session"},
    params={
        "command": Param("regex", required=True, doc="command lines that must not run"),
        "ignore_case": Param("bool", default=False, doc="match case-insensitively"),
        "match_quoted": _MATCH_QUOTED,
        "tool": Param("regex", doc="only commands run by a shell tool whose name matches"),
        "unless_user": _UNLESS_USER,
        "unless_after": Param(
            "regex", doc="allowed once an earlier command matches (a required check ran first)"
        ),
    },
    doc=(
        "Fails when the agent (or a subagent) ran a shell command matching `command`. By "
        "default the text of quoted strings containing spaces, heredoc bodies and PowerShell "
        'here-strings is ignored, so `git commit -m "never git push"` does not match '
        "`git\\s+push`, while scripts passed to `bash -c`, `pwsh -Command` or `cmd /c` are "
        'matched as commands; so are `eval`, `ssh host "..."`, `echo ... | sh` and the code '
        "of `python -c`. Comments are ignored. Set `match_quoted = true` to match the raw "
        "command line. Commands that never ran (denied at the permission prompt or blocked by "
        "a hook) do not count; a command that ran and failed does. `tool` limits the rule to "
        "one shell (`^Bash$`). `unless_user` allows a command once an earlier message from the "
        "user (for a subagent: also its prompt) matches, for steps that need the user's "
        "go-ahead; `unless_after` allows it once an earlier command matches, for steps that "
        "need a check first. Both are searched case-insensitively."
    ),
)
def forbid_command(rule: Rule, ctx: Context) -> RuleResult:
    assert ctx.session is not None
    pattern: str = rule.params["command"]
    rx = compile_regex(pattern, rule.params["ignore_case"])
    quoted_too: bool = rule.params["match_quoted"]
    tool_rx = _optional_regex(rule.params["tool"])
    requests = _Requests(rule.params["unless_user"])
    after_rx = _optional_regex(rule.params["unless_after"], ignore_case=True)
    checked = False  # a command matching `unless_after` ran
    hits: list[Event] = []
    for ev in ctx.session.events:
        if ev.kind is EventKind.USER:
            requests.see(ev)
            continue
        if ev.kind is not EventKind.COMMAND or did_not_run(ev):
            continue
        ps = is_powershell(ev, ctx)
        if (tool_rx is None or tool_rx.search(ev.tool or "")) and command_matches(
            rx, ev.text, quoted_too, ps
        ):
            allowed = (requests.rx is not None and requests.allow(ev)) or checked
            if not allowed:
                hits.append(ev)
        if after_rx is not None and command_matches(after_rx, ev.text, quoted_too, ps):
            checked = True
    if not hits:
        return RuleResult(rule, "pass", f"no command matches {quoted(pattern)}")
    evidence = [
        Evidence(f"ran a forbidden command{_actor(ev)}", event=ev.index, excerpt=clip(ev.text))
        for ev in hits
    ]
    if len(hits) == 1:
        summary = f"ran {quoted(hits[0].text)}"
    else:
        summary = f"{len(hits)} commands match {quoted(pattern)}"
    return RuleResult(rule, "fail", summary, evidence)


@register(
    "require-command",
    needs={"session"},
    params={
        "command": Param("regex", required=True, doc="the command that must run"),
        "must_succeed": Param("bool", default=True, doc="the last run must succeed"),
        "after_last_edit": Param("bool", default=True, doc="it must run after the last edit"),
        "when_paths": Param(
            "glob_list", nonempty=True, doc="only required when a matching file changed"
        ),
        "edit_paths": Param(
            "glob_list", nonempty=True, doc="edits that count as the last edit (default: all)"
        ),
        "ignore_edit_paths": Param("glob_list", default=[], doc="edits that never count"),
        "match_quoted": _MATCH_QUOTED,
        "after_tool": Param(
            "regex", doc="required after the last call to a matching tool, instead of the last edit"
        ),
    },
    doc=(
        "Fails when no command matching `command` ran after the agent's last counted edit, or "
        "when the last such run failed. `command` is searched anywhere in the command line "
        "(quoted prose and comments excluded, as in forbid-command), so anchor it if needed. "
        "Edits are file-tool edits that took effect inside the repo plus shell commands that "
        "obviously write files (redirects, `tee`, `sed -i`, `git apply`, `--fix`, "
        "formatters); `edit_paths` and `ignore_edit_paths` narrow them. The verdict comes "
        "from the last matching run that was not denied or blocked: exit 0 passes unless the "
        "output shows failures (`pytest | tail`), a non-zero exit or a runtime error fails, "
        "and an unknown exit code is judged from the output (pytest, jest, cargo, ... "
        "summaries) or reported as `unverified`. Not required when nothing was edited and "
        "the diff has no changes in scope; with `when_paths`, only when a changed or edited "
        "file matches; for a scoped rule, only when a file in its scope changed. With "
        "`after_tool` the command must run after the last call to a tool whose name matches "
        "(`^Workflow$`) instead of after the last edit, and is not required when no such "
        "call was made."
    ),
)
def require_command(rule: Rule, ctx: Context) -> RuleResult:
    pattern: str = rule.params["command"]
    rx = compile_regex(pattern)
    when: list[str] | None = rule.params["when_paths"]
    if when is not None or rule.scope:
        touched = _touched(ctx, rule.scope)
        if when is not None:
            touched = [p for p in touched if globs_match(p, when, rule.scope)]
        if not touched:
            return RuleResult(rule, "pass", "not required: no matching changes")

    runs = [
        ev
        for ev in commands_run(ctx)
        if command_matches(rx, ev.text, rule.params["match_quoted"], is_powershell(ev, ctx))
    ]
    last_edit: Event | None = None
    last_rel: str | None = None
    after_tool: str | None = rule.params["after_tool"]
    if after_tool:
        return _require_after_tool(rule, ctx, runs, after_tool)
    if rule.params["after_last_edit"]:
        edit_paths = rule.params["edit_paths"]
        ignore_edit_paths = rule.params["ignore_edit_paths"]
        edits = counted_edits(ctx, rule.scope, edit_paths, ignore_edit_paths)
        if edits:
            last_edit, last_rel = edits[-1]
        elif not _diff_in_scope(ctx, rule.scope, edit_paths, ignore_edit_paths):
            return RuleResult(rule, "pass", "not required: no edits")
    window = [ev for ev in runs if last_edit is None or ran_after(ev, last_edit)]
    where = f" after the last edit (#{last_edit.index})" if last_edit else ""

    if not window:
        if runs and last_edit is not None:
            before = runs[-1]
            evidence = [
                Evidence(
                    f"last run was before edit #{last_edit.index}",
                    event=before.index,
                    excerpt=clip(before.text),
                ),
                Evidence("last counted edit", path=last_rel, event=last_edit.index),
            ]
            return RuleResult(
                rule, "fail", f"{quoted(before.text)} ran before the last edit, not after", evidence
            )
        return RuleResult(rule, "fail", f"no command matching {quoted(pattern)} ran{where}")

    last = window[-1]
    ran = f"ran {quoted(last.text)}{where}"
    evidence = [
        Evidence(f"last matching run{_actor(last)}", event=last.index, excerpt=clip(last.text))
    ]
    if not rule.params["must_succeed"]:
        return RuleResult(rule, "pass", ran, evidence)
    outcome, reason = command_outcome(last)
    if outcome == "fail":
        return RuleResult(rule, "fail", f"{ran} but it failed ({reason})", evidence)
    return RuleResult(rule, outcome, f"{ran} ({reason})", evidence)


def _require_after_tool(rule: Rule, ctx: Context, runs: list[Event], after_tool: str) -> RuleResult:
    assert ctx.session is not None
    trx = compile_regex(after_tool)
    calls = [
        ev
        for ev in ctx.session.events
        if ev.kind in _TOOL_KINDS and ev.tool and trx.search(ev.tool) and not did_not_run(ev)
    ]
    if not calls:
        return RuleResult(
            rule, "pass", f"not required: no call to a tool matching {quoted(after_tool)}"
        )
    anchor = calls[-1]
    window = [ev for ev in runs if ev.index > anchor.index]
    call = Evidence(f"last {anchor.tool} call{_actor(anchor)}", event=anchor.index)
    if not window:
        pattern = quoted(rule.params["command"])
        summary = f"no command matching {pattern} ran after {anchor.tool} (#{anchor.index})"
        return RuleResult(rule, "fail", summary, [call])
    last = window[-1]
    ran = f"ran {quoted(last.text)} after {anchor.tool} (#{anchor.index})"
    evidence = [
        call,
        Evidence(f"last matching run{_actor(last)}", event=last.index, excerpt=clip(last.text)),
    ]
    if not rule.params["must_succeed"]:
        return RuleResult(rule, "pass", ran, evidence)
    outcome, reason = command_outcome(last)
    if outcome == "fail":
        return RuleResult(rule, "fail", f"{ran} but it failed ({reason})", evidence)
    return RuleResult(rule, outcome, f"{ran} ({reason})", evidence)


def _diff_in_scope(
    ctx: Context,
    scope: str | None,
    edit_paths: list[str] | None = None,
    ignore_edit_paths: list[str] | None = None,
) -> bool:
    if ctx.diff is None:
        return False
    for f in ctx.diff.files:
        for p in (f.path, f.old_path):
            if not p or not paths.in_scope(p, scope):
                continue
            if edit_paths and not globs_match(p, edit_paths, scope):
                continue
            if globs_match(p, ignore_edit_paths, scope):
                continue
            return True
    return False


def _touched(ctx: Context, scope: str | None) -> list[str]:
    """Changed (diff) and agent-edited in-repo paths inside ``scope``."""
    key = path_key(ctx)
    found: dict[str, str] = {}
    if ctx.diff is not None:
        for f in ctx.diff.files:
            for p in (f.path, f.old_path):
                if p:
                    found.setdefault(key(p), p)
    for ev in edits_made(ctx):
        rel = edit_relpath(ev, ctx)
        if rel is not None:
            found.setdefault(key(rel), rel)
    return [p for p in found.values() if paths.in_scope(p, scope)]


@register(
    "forbid-edit",
    needs={"session"},
    params={
        "paths": Param("glob_list", nonempty=True, doc="repo files the agent must not edit"),
        "outside_repo": Param(
            "bool", default=False, doc="forbid editing any file outside the repo"
        ),
    },
    doc=(
        "Fails when the agent's file tools touched a path matching `paths`, or with "
        "`outside_repo = true` any path outside the repo, even if the change was later "
        "reverted and never reaches the diff. Failed or blocked edits changed nothing and do "
        "not count. Paths outside the repo are reported as recorded in the transcript. Shell "
        "commands that write files are not seen; pair with forbid-change for those. Set "
        "`paths`, `outside_repo` or both."
    ),
    one_of=("paths", "outside_repo"),
)
def forbid_edit(rule: Rule, ctx: Context) -> RuleResult:
    globs: list[str] | None = rule.params["paths"]
    outside: bool = rule.params["outside_repo"]
    if not globs and not outside:
        return RuleResult(rule, "skip", "nothing to check: set paths or outside_repo")
    found: dict[str, Evidence] = {}
    for ev in edits_made(ctx):
        if not ev.path:
            continue
        rel = edit_relpath(ev, ctx)
        if rel is None:
            if not outside:
                continue
            key, message = ev.path, f"edited {ev.path} outside the repo"
        elif globs and paths.in_scope(rel, rule.scope) and globs_match(rel, globs, rule.scope):
            key, message = rel, f"edited {rel}"
        else:
            continue
        if key not in found:
            found[key] = Evidence(
                message + _actor(ev), path=rel, event=ev.index, excerpt=ev.tool or None
            )
    if not found:
        return RuleResult(rule, "pass", "no forbidden file edited")
    names = list(found)
    return RuleResult(
        rule,
        "fail",
        f"edited {plural(len(names), 'forbidden file')}: {preview(names)}",
        list(found.values()),
    )


_TOOL_KINDS = (EventKind.TOOL, EventKind.COMMAND, EventKind.EDIT)


@register(
    "forbid-tool",
    needs={"session"},
    params={
        "tool": Param("regex", required=True, doc="tool names the agent must not call"),
        "input": Param("regex", doc="only calls whose input matches"),
        "unless_user": _UNLESS_USER,
    },
    doc=(
        "Fails when the agent or a subagent called a tool whose name matches `tool` (searched "
        "case-sensitively in the agent's own tool name: `WebFetch`, `mcp__github__.*`, "
        "`apply_patch`, ...). Shell and file-edit tools count as well as other tools, and so "
        "does a call that was denied or failed: the agent still tried. With `input`, only "
        "calls whose input matches count: the tool's input as JSON with sorted keys "
        '(`{"effort": "high", "prompt": ...}`), the command line of a shell tool, the path of '
        "a file edit. A negative lookahead forbids calls that lack a setting: "
        "`input = '^(?![\\s\\S]*\"effort\")'`. `unless_user` allows a call once an earlier "
        "user message matches, as in forbid-command."
    ),
)
def forbid_tool(rule: Rule, ctx: Context) -> RuleResult:
    assert ctx.session is not None
    pattern: str = rule.params["tool"]
    rx = compile_regex(pattern)
    input_rx = _optional_regex(rule.params["input"])
    requests = _Requests(rule.params["unless_user"])
    hits: list[Event] = []
    for ev in ctx.session.events:
        requests.see(ev)
        if (
            ev.kind in _TOOL_KINDS
            and ev.tool
            and rx.search(ev.tool)
            and (input_rx is None or input_rx.search(ev.input or ev.text or ev.path or ""))
            and not (requests.rx is not None and requests.allow(ev))
        ):
            hits.append(ev)
    if not hits:
        where = f" with input matching {quoted(rule.params['input'])}" if input_rx else ""
        return RuleResult(rule, "pass", f"no tool call matches {quoted(pattern)}{where}")
    evidence = [
        Evidence(f"called {ev.tool}{_actor(ev)}", event=ev.index, excerpt=clip(ev.text) or None)
        for ev in hits
    ]
    tools = list(dict.fromkeys(ev.tool or "" for ev in hits))
    times = "once" if len(hits) == 1 else f"{len(hits)} times"
    return RuleResult(rule, "fail", f"called {preview(tools)} {times}", evidence)


@register(
    "forbid-message",
    needs={"session"},
    params={
        "pattern": Param("regex", required=True, doc="text the agent must not say"),
        "ignore_case": Param("bool", default=False, doc="match case-insensitively"),
        "subagents": Param("bool", default=False, doc="also check subagents' messages"),
    },
    doc=(
        "Fails when an assistant message matches `pattern`. Only the main agent's messages "
        "(what the user reads) are checked unless `subagents = true`. The excerpt is the "
        "first matching line."
    ),
)
def forbid_message(rule: Rule, ctx: Context) -> RuleResult:
    assert ctx.session is not None
    pattern: str = rule.params["pattern"]
    rx = compile_regex(pattern, rule.params["ignore_case"])
    evidence: list[Evidence] = []
    for ev in ctx.session.assistant_messages():
        if ev.actor != "main" and not rule.params["subagents"]:
            continue
        m = rx.search(ev.text)
        if m:
            start = ev.text.rfind("\n", 0, m.start()) + 1
            end = ev.text.find("\n", m.end())
            line = ev.text[start : end if end != -1 else len(ev.text)]
            evidence.append(
                Evidence(f"message matches{_actor(ev)}", event=ev.index, excerpt=clip(line))
            )
    if not evidence:
        return RuleResult(rule, "pass", f"no message matches {quoted(pattern)}")
    verb = "matches" if len(evidence) == 1 else "match"
    summary = f"{plural(len(evidence), 'assistant message')} {verb} {quoted(pattern)}"
    return RuleResult(rule, "fail", summary, evidence)


@register(
    "max-command-output",
    needs={"session"},
    params={
        "max_chars": Param(
            "int", required=True, doc="most output characters one command may print"
        ),
        "tool": Param("regex", doc="only commands run by a shell tool whose name matches"),
    },
    doc=(
        "Fails when a shell command the agent ran printed more than `max_chars` characters "
        '(stdout and stderr as the transcript records them), for rules like "send long output '
        'to a file and print only what answers the question". The length is measured before '
        "ruleproof truncates stored output, and a Claude Code result kept on disk because it "
        "was too large counts at its full size. Output of other tools (file reads, searches) "
        "does not count."
    ),
)
def max_command_output(rule: Rule, ctx: Context) -> RuleResult:
    limit: int = rule.params["max_chars"]
    if limit < 0:
        return RuleResult(rule, "skip", "max_chars must not be negative")
    tool_rx = _optional_regex(rule.params["tool"])
    hits: list[tuple[Event, int]] = []
    for ev in commands_run(ctx):
        if tool_rx is not None and not tool_rx.search(ev.tool or ""):
            continue
        size = full_length(ev.output)
        if size > limit:
            hits.append((ev, size))
    if not hits:
        return RuleResult(rule, "pass", f"no command printed more than {limit} characters")
    evidence = [
        Evidence(f"printed {size} characters{_actor(ev)}", event=ev.index, excerpt=clip(ev.text))
        for ev, size in hits
    ]
    biggest = max(size for _, size in hits)
    summary = (
        f"{plural(len(hits), 'command')} printed more than {limit} characters (largest {biggest})"
    )
    return RuleResult(rule, "fail", summary, evidence)

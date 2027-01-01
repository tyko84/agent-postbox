#!/usr/bin/env python3
"""Edit-time claim guard: stop before editing a file another agent has claimed.

A CLAIM in the mailbox only records who is editing what. This adapter puts that
record between an agent and the edit: a host that runs it before a file edit
(Claude Code's PreToolUse on Edit, Write, MultiEdit and NotebookEdit) learns
that the file is under another agent's live claim before it touches it. A notes
file cannot do that.

Which claims count: an unexpired, unsuperseded CLAIM, from a sender other than
AGENT_MAIL_IDENTITY, whose scope is exactly the file's path relative to the
project root (forward slashes), or that path with a `file:` prefix. Matching is
exact and case-sensitive, like the CLAIM refusal itself (PROTOCOL.md sections 5
and 30). The claim rows are the ones `status` reports, read through
`agent_mail.build_status`; nothing is parsed here.

AGENT_MAIL_GUARD selects what happens:
  ask (default)  the host asks the human before the edit, with the holder named
  block          refuse the edit while the holder is active; a stalled holder
                 (silent past status' threshold) is downgraded to ask
  off            do nothing (the escape hatch: never lock anyone out)

NEVER FAILS CLOSED. A broken mailbox, a missing identity or an unexpected input
prints nothing and exits 0, so the edit goes ahead as if no guard were
installed. A claim is evidence, never permission: the guard keeps an agent from
walking into someone else's edit by accident; it is not access control.

Reads only. Never writes to the mailbox.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
MAX_FIELD = 128   # characters of a sender or scope the reason may carry


def _clip(value: object) -> str:
    text = str(value)
    return text if len(text) <= MAX_FIELD else text[:MAX_FIELD] + "..."


def git_common_dir(worktree: Path) -> Path | None:
    """The repository a checkout belongs to: `<root>/.git` for a main checkout, or the
    `commondir` a linked worktree's `.git` file points through. Read from files, no git."""
    dot = worktree / ".git"
    try:
        if dot.is_dir():
            return dot.resolve()
        if dot.is_file():
            line = dot.read_text(encoding="utf-8").strip()
            if not line.startswith("gitdir:"):
                return None
            gitdir = (worktree / line[len("gitdir:"):].strip()).resolve()
            common = gitdir / "commondir"
            if common.is_file():
                return (gitdir / common.read_text(encoding="utf-8").strip()).resolve()
            return gitdir
    except (OSError, ValueError):
        return None
    return None


def checkout_root(path: Path, root: Path) -> Path:
    """Where `path` is relative to. The project root, unless `path` sits in another
    checkout of the same repository (a linked worktree, the house rule for agents):
    a claim names a repository path, whichever worktree the edit happens in."""
    resolved = path.resolve()
    for parent in resolved.parents:
        if (parent / ".git").exists():
            if parent != root.resolve():
                mine = git_common_dir(root.resolve())
                if mine is not None and git_common_dir(parent) == mine:
                    return parent
            break
    return root


def candidate_scopes(path: Path, root: Path) -> list[str]:
    """The scopes that name this file: its repository-relative path, bare and `file:`."""
    try:
        rel = path.resolve().relative_to(checkout_root(path, root).resolve()).as_posix()
    except ValueError:
        return []
    return [rel, f"file:{rel}"]


def foreign_claims(agent_mail: Any, me: str, scopes: list[str], now: dt.datetime) -> list[dict[str, Any]]:
    """Live claims on any of `scopes` held by someone other than `me`, one row per
    (sender, scope): an alias fan-out files the same claim once per reader."""
    everything, _rejects = agent_mail.load_messages()
    box = agent_mail.mail_dir()
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    states: dict[str, str] = {}
    for scope in scopes:
        st = agent_mail.build_status(everything, [], box, now, scope_filter=scope)
        states.update({a["agent"]: a["state"] for a in st["agents"]})
        for r in st["claims_held"]:
            if r["sender"] != me:
                seen.setdefault((r["sender"], r["scope"]), r)
    rows = list(seen.values())
    for r in rows:
        r["holder_state"] = states.get(r["sender"], "unknown")
    return rows


def decide(rows: list[dict[str, Any]], mode: str) -> tuple[str, str] | None:
    """(permissionDecision, reason), or None to stay out of the way."""
    if not rows or mode == "off":
        return None
    held = "; ".join(f"'{_clip(r['sender'])}' holds {_clip(r['scope'])} until {r['expires']} "
                     f"({r['holder_state']}, claim {r['id']})" for r in rows)
    reason = (f"Agent mail: this file is under another agent's live claim: {held}. "
              "Ask the holder (send an ASK to them) or wait for the claim to expire or be released. "
              "A claim is evidence, not permission; set AGENT_MAIL_GUARD=off to bypass.")
    if mode == "block" and any(r["holder_state"] == "active" for r in rows):
        return "deny", reason
    return "ask", reason


def main() -> int:
    try:
        mode = (os.environ.get("AGENT_MAIL_GUARD") or "ask").strip().lower()
        if mode not in ("ask", "block"):
            return 0
        event = json.loads(sys.stdin.read() or "{}")
        if event.get("tool_name") not in EDIT_TOOLS:
            return 0
        tool_input = event.get("tool_input") or {}
        target = tool_input.get("file_path") or tool_input.get("notebook_path")
        if not isinstance(target, str) or not target:
            return 0
        here = Path(__file__).resolve()
        for candidate in (here.parent, here.parent.parent):
            if (candidate / "agent_mail.py").exists():
                sys.path.insert(0, str(candidate))
                break
        import agent_mail  # noqa: E402

        me = (os.environ.get("AGENT_MAIL_IDENTITY") or "").strip().lower()
        if not me:
            return 0
        path = Path(target)
        if not path.is_absolute():
            path = Path(event.get("cwd") or os.getcwd()) / path
        scopes = candidate_scopes(path, agent_mail.project_root())
        if not scopes:
            return 0
        now = dt.datetime.now(dt.timezone.utc)
        verdict = decide(foreign_claims(agent_mail, me, scopes, now), mode)
        if verdict is None:
            return 0
        decision, reason = verdict
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }}))
        return 0
    except Exception:
        return 0


if __name__ == "__main__":
    try:
        main()
        sys.stdout.flush()
    except Exception:
        pass
    raise SystemExit(0)

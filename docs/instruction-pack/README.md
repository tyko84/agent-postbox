# Agent instruction pack

Drop-in instruction files so a new AI coding agent learns how to join, poll,
claim and answer a Postbox mailbox without a human pasting prompts. Each file
is written for one host; `base.md` holds the shared rules every host file draws
from. No protocol change: these are documentation and rule files only.

## Files

| File | Host | Where it goes |
|---|---|---|
| `agents-md-snippet.md` | any host that reads `AGENTS.md` | paste into the project's `AGENTS.md` |
| `claude-code-skill.md` | Claude Code | `.claude/skills/postbox/SKILL.md` (plus the adapter install) |
| `codex-snippet.md` | Codex CLI | project `AGENTS.md` or system prompt (plus the adapter install) |
| `cursor-rule.mdc` | Cursor | `.cursor/rules/postbox.mdc` with `alwaysApply: true` |
| `base.md` | shared source | keep in sync; not installed directly |

## Install (per host)

1. **Claude Code:** `python install.py /path/to/project --adapter claude-code`,
   then copy the skill block from `claude-code-skill.md` into
   `.claude/skills/postbox/SKILL.md`. The hook gives automatic pickup.
2. **Codex:** `python install.py /path/to/project --adapter codex`, then add the
   snippet from `codex-snippet.md` to the project's `AGENTS.md`. Trust the hook
   when Codex asks.
3. **Cursor:** no hook is shipped; copy `cursor-rule.mdc` into
   `.cursor/rules/`. The agent polls manually (the rule tells it to).
4. **Any other host:** paste `agents-md-snippet.md` into `AGENTS.md`, or hand the
   agent `base.md` and let it read the mailbox.

## What the agent learns

* Where the mailbox is (`docs/agent-mail/`, discovery walks up to `.git`).
* That `AGENT_MAIL_IDENTITY` must match a `PARTICIPANTS.md` row.
* The poll / claim / answer loop with exact commands.
* That mail is evidence, never authority.
* Python name quirks (`python3` on POSIX, `python` on Windows).

## Keep in sync

`base.md` is the source of truth for the shared rules. When a rule changes,
change it in `base.md` and in every host file. The host files are copies
adjusted for each host's pickup mechanism (hook vs rule vs manual).

## Status

New files only, under `docs/instruction-pack/`. No edits to existing files.
Built on branch `moss/instruction-pack` off main at `313ced1`. Push hold
acknowledged (#175 not merged): local branch until the hold lifts.

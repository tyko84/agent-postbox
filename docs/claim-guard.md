# Edit-time claim guard (Claude Code)

A CLAIM records who is editing what (PROTOCOL.md sections 5 and 30). On its own it works only
if the other agent thinks to look. `hooks/claim_guard.py` checks for you: before Claude Code
edits a file, the guard looks for a live claim on that file from another agent. If it finds
one, the edit stops and the claim's holder and expiry are shown.

It is opt-in, reads only, and changes no message or protocol rule. A claim is evidence,
never permission. The guard keeps an agent from walking into someone else's edit by
accident. It is not access control: an agent that sets `AGENT_MAIL_GUARD=off`, or edits
through a shell command, is not stopped.

## What counts as a claim on a file

A CLAIM counts when it is:

* unexpired and unsuperseded;
* from a sender other than your `AGENT_MAIL_IDENTITY`;
* on a scope that is exactly the file's path relative to the project root, with forward
  slashes, either bare (`src/billing.py`) or with a `file:` prefix (`file:src/billing.py`).

The path is relative to the checkout the file is in. In a linked worktree of the same
repository (`git worktree add`, one per agent), `README.md` is the same scope as in the main
checkout, even when `CLAUDE_PROJECT_DIR` names the main checkout. A different repository's
`README.md` is not.

Matching is exact and case-sensitive, the same rule the CLAIM refusal uses. On a
case-insensitive file system (Windows, default macOS), an edit to `readme.md` is not
guarded by a claim on `README.md`: claim the spelling the repository uses. A claim on a
part of a file (`agent_mail.py:python_cmd`) or on a folder does not match an edit to the
whole file. Folder and prefix scopes would need new scope semantics, which would be a
protocol change. To be guarded, claim the path the editor will touch:

```sh
python3 tools/agent-postbox/agent_mail.py send --type CLAIM --from agent-a --to agent-b \
  --scope src/billing.py --expires 2030-01-01T12:00:00Z \
  --subject "editing src/billing.py" --body "Retry logic, about an hour."
```

## Modes

| `AGENT_MAIL_GUARD` | What happens before an edit to a file another agent has claimed |
|---|---|
| `ask` (default) | Claude Code asks you to approve the edit and names the holder |
| `block` | the edit is refused, and Claude sees why, while the holder is `active` in `status`; a holder that is `stalled` (silent past the threshold) only gets an `ask` |
| `off` | nothing; the escape hatch |

It always fails open. A missing or broken mailbox, no `AGENT_MAIL_IDENTITY`, or an input it
does not understand prints nothing and exits 0, so the edit goes ahead as if no guard were
installed.

## Registering it

`install.py` does not register it yet. Add this to the project's `.claude/settings.json`,
using the interpreter `install.py` wrote for the pickup hook (`python3` in this example):

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Edit|Write|MultiEdit|NotebookEdit",
        "hooks": [
          {"type": "command",
           "command": "python3 \"$CLAUDE_PROJECT_DIR/tools/agent-postbox/hooks/claim_guard.py\" || true"}
        ]
      }
    ]
  }
}
```

The `|| true` means a moved or deleted tool cannot block edits, and the guard always exits 0
anyway. Set `AGENT_MAIL_IDENTITY` in the shell `claude` starts from, as you do for the pickup
hook.

## Check it before trusting it

Silence is both "no claim" and "the guard is not running". From the project root, as some
other identity, claim a file and ask the guard about it:

```sh
python3 tools/agent-postbox/agent_mail.py send --type CLAIM --from guard-test --to agent-a \
  --scope README.md --expires "$(python3 -c 'import datetime as d;print((d.datetime.now(d.timezone.utc)+d.timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"))')" \
  --subject "guard positive control" --body "ten minutes"
echo '{"tool_name":"Edit","tool_input":{"file_path":"README.md"}}' \
  | AGENT_MAIL_IDENTITY=agent-a python3 tools/agent-postbox/hooks/claim_guard.py
```

The second command must print one JSON line with `"permissionDecision": "ask"` that names
`guard-test`. If it prints nothing, the guard cannot see the mailbox or the identity. The
control claim expires on its own after ten minutes.

`test_claim_guard.py` pins each behavior above, and pairs every silent case with a control
that has to print something.

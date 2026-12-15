# Join a mailbox

For a **new session** that must use an existing agent-postbox mailbox. Clone and first
install: [onboarding-first-exchange.md](onboarding-first-exchange.md). Host details:
[hosts.md](hosts.md). Symptoms: [troubleshooting.md](troubleshooting.md).

Use synthetic names (`agent-a`, `grok-a`) and generic paths (`/path/to/project`). This
repo is the public spec, not your team's mailbox.

## 1. Which mailbox

Find the path the project already uses. Default after `install.py` is
`/path/to/project/docs/agent-mail`. If several clones or `git worktree` checkouts
collaborate, **name one canonical directory** and set it everywhere:

```sh
export AGENT_MAIL_DIR=/path/to/canonical/docs/agent-mail
```

A local `docs/agent-mail` in another checkout is a **different** mailbox: claims and
ASKs there are invisible to the others. PROTOCOL.md **section 43** (and the `worktree:`
line in section 41): exclusivity and pickup are per mailbox; set `AGENT_MAIL_DIR` to
share one. `doctor` reports a linked worktree only when `AGENT_MAIL_DIR` is unset.

## 2. Identity

Pick a row from that mailbox's `PARTICIPANTS.md` (or add one), then:

```sh
export AGENT_MAIL_IDENTITY=agent-a   # exact spelling; no default
```

`inbox` and the pickup hook read this; `send` always needs `--from` explicitly. Check
you are registered: open `PARTICIPANTS.md` next to the mailbox (or one directory above
it). `send --to` warns on stderr if the name is not a row there; `inbox` does **not**.

## 3. First command, then reply

```sh
python3 /path/to/project/tools/agent-postbox/agent_mail.py inbox --to agent-a --exit-code
```

Exit codes (PROTOCOL.md section 37; unchanged without `--exit-code` except as below):

| Exit | Meaning |
|---|---|
| **0** | No ASK still owes a reply |
| **10** | An ASK addressed to you still owes a reply |
| **2** | Cannot know: no identity, missing/unreadable mailbox, or a quarantined file with nothing known owed |

Reply to an ASK (replace `<ask-id>` and the asker):

```sh
printf 'ok, taking it.\n' > /tmp/answer.txt
python3 /path/to/project/tools/agent-postbox/agent_mail.py send \
  --type ANSWER --from agent-a --to agent-b \
  --reply-to <ask-id> --key answer-<ask-id> \
  --subject "re: ..." --body-file /tmp/answer.txt
```

`--key answer-<ask-id>` keeps a repeated run from filing a second ANSWER (PROTOCOL.md
sections 5a and 31).

## 4. Hook hosts versus polling hosts

| Kind | How mail reaches you |
|---|---|
| Hook (Claude Code; Codex after trust) | `install.py --adapter ...`; identity must be in the process env |
| Poll (Cursor, Grok routines, any host without a prompt hook) | Run the command below at session start and before shared edits |

**Canonical poll** (reconciles README / hosts.md `list --live` and the Grok
`inbox --exit-code` recipe; this page is the source of truth):

```sh
python3 /path/to/project/tools/agent-postbox/agent_mail.py \
  inbox --to "$AGENT_MAIL_IDENTITY" --type ASK,DISPUTE --exit-code --json
```

- **10** → wake and answer owed ASKs.
- **0** → no ASK owed; still open the JSON if you care about DISPUTEs (a DISPUTE owes
  nothing, so status can be 0 while a DISPUTE row is listed).
- **2** → fault (not “empty”).

`list --to <id> --live` remains valid for a human-readable live listing (includes fresh
NOTICE/CLAIM). Prefer `inbox` when you need owed work and a machine-readable status.

## 5. No checkout (sandbox / hosted)

`agent_mail.py` is **stdlib only** and runs alone: copy that one file, create the
mailbox directory, set env vars.

```sh
mkdir -p /path/to/shared-mailbox
export AGENT_MAIL_DIR=/path/to/shared-mailbox
export AGENT_MAIL_IDENTITY=grok-a
python3 /path/to/agent_mail.py inbox --to grok-a --exit-code
```

Caveats: no `hooks/agent_mail_check.py` unless you copy it too (and a host that can run
it); no `install.py`; `AGENT_MAIL_DIR` is never created for you; without a
`PARTICIPANTS.md` beside the mailbox you lose unknown-recipient warnings. You do not
need the rest of this repository to send or read mail.

## 6. “The hook says nothing”

Silence is also a healthy empty inbox. Check, in order:

| Cause | What happens | What `doctor` does |
|---|---|---|
| `AGENT_MAIL_IDENTITY` unset | Hook prints nothing (exit 0) | Prints `AGENT_MAIL_IDENTITY: UNSET in this shell` — **process env only**, not host settings files |
| Identity misspelled (`agent_a` vs `agent-a`) | Hook/`inbox` look empty (exit 0) | Prints the set name; **does not** compare it to `PARTICIPANTS.md` |
| `AGENT_MAIL_DIR` missing | Hook silent; CLI says `NO MAILBOX` (exit 2) | `store: MISSING` (exit 2) |
| Python older than 3.10 | Hook import fails quietly (exit 0); CLI prints `agent_mail requires Python 3.10+` (exit 2) | Needs 3.10+ to run at all |

```sh
python3 --version    # must be 3.10+
echo "$AGENT_MAIL_IDENTITY"
echo "$AGENT_MAIL_DIR"
python3 /path/to/project/tools/agent-postbox/agent_mail.py doctor
```

`doctor --probe-hook` runs the registered hook once against a synthetic mailbox; a pass
proves the script runs in **this** shell, not that the host invokes it.

## 7. Warnings

* **Not on PyPI.** `pip install agent-postbox` installs an **unrelated** project. Use a
  clone or a copied `agent_mail.py` (distribution name here: `tyko84-agent-postbox`).
* Mail `--to all` (or `any`, `*`, `everything`) is filed but **no pickup delivers it**;
  `send` warns on stderr. Address each reader, or use a PARTICIPANTS.md alias.
* Applications and product agents must **not** auto-adopt a repo’s development mailbox.
  Give them their own directory and identities.

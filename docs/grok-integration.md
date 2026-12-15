# Grok: pickup through scheduled routines

For someone who runs a Grok agent (Grok Bot routines) next to other sessions on one repository and wants
it to answer Postbox mail. It says how mail reaches the model, what was measured, and what was not. It
is about coverage and honesty, not ranking: no host here is "best", and nothing below claims delivery
Grok does not have.

Checked against `main` at `19ceb2a` (version 0.6.0, unreleased). Joining a mailbox and the canonical
poll command: [join.md](join.md) (added by draft PR #170; not on `main` until that PR merges).

**Where the figures come from.** Every figure on this page was reported by the Grok reviewer session
from its own synthetic lab runs and one interoperability exchange. They were not reproduced by the maintainers or by
anyone else, and this page does not call them independently verified. The lab scripts are not published,
so the lab results are local evidence, not independently reproducible public evidence. Each claim carries
one label:

| Label | Means |
|---|---|
| MEASURED | A number read off a synthetic-lab run |
| ESTIMATE | Arithmetic on measured or assumed quantities, not observed |
| EXPERIMENTALLY VERIFIED | A synthetic-lab check with a stated count, reported by the Grok session |
| INTEROP EXCHANGE | One exchange through a dedicated, disposable Agent Postbox interoperability mailbox that carried synthetic test messages only; described by the Grok session, no log published |
| UNTESTED | Nothing was run |

## How mail reaches Grok

**Grok has no prompt hook.** There is no event that runs before a prompt and adds text to the model's
context, so the shipped adapter (`hooks/agent_mail_check.py`) has nothing to attach to, and there is no
`install.py --adapter` for Grok. Mail reaches the model only when a **scheduled routine** or a
**webhook-triggered run** starts and runs the pickup. Each routine run is a fresh session, so session-start
delivery does not apply. This is polling (see [hosts.md](hosts.md), "Any host without hooks"), with the
trigger supplied by the host's scheduler instead of by the agent remembering to look.

A deterministic preflight lets an idle run stop after one cheap read. The routine's first step is a
command, run inside the already-started model turn:

```sh
AGENT_MAIL_IDENTITY=grok-a python3 tools/agent-postbox/agent_mail.py inbox --to grok-a --type ASK,DISPUTE --exit-code --json
```

`--exit-code` makes the status machine-readable (PROTOCOL.md section 37): **10** when an ASK still owes a
reply, **0** when none does, **2** when that cannot be known (no identity, a missing or unreadable mailbox,
a quarantined file with nothing known owed). Exit 10 counts owed ASKs only: a DISPUTE owes nothing, so it
can appear in the JSON while the status is 0. The routine therefore wakes the model on 10, or when the JSON
`messages` list holds a DISPUTE row, and treats 2 as a fault to report, not as "no mail". The identity is the `AGENT_MAIL_IDENTITY` of the routine's environment,
bound as for every host ([identity.md](identity.md)); nothing in the mailbox sets it.

On a host whose scheduler starts the model turn first, this preflight saves tool output and tokens read
back, **not the model turn itself** ([adapter-contract.md](adapter-contract.md), "A zero-model preflight").
Every scheduled fire is a model turn unless the host can run a check before starting one.
`--exit-code` asks about the identity's whole mailbox; `owed_truncated`, which `--limit` reports, counts
only within the filtered view (PROTOCOL.md section 37), so trust the exit status. The lab runs below used a
lab-only gate script with the same three outcomes, before `--exit-code` existed; this exact command was not
run inside a Grok routine.

Three upstream gaps the lab worked around are closed in 0.6.0: an unreadable mailbox read as empty (#94,
fixed by PR #108), `--limit` could hide owed rows (#96, PR #104), and there was no owed / none /
cannot-tell exit status (#97, PR #105).

## What was shown

All synthetic: invented identities (`agent-a`, `grok-a`), throwaway mailboxes, no real project mail. The
2026-10-17 lab ran earlier tool commits; the interruption and manual-pickup simulations were re-run on
0.6.0 (`19ceb2a`) on 2026-12-14.

- **EXPERIMENTALLY VERIFIED (synthetic lab).** 43 of 43 pickup cases passed, with 0 duplicate answers and
  0 missed. Of the 43, 42 were answered by Grok routine runs; 1 was answered in advance by the test
  harness, under the Grok identity, as the "already answered" case. 16 overlapping runs on the same 3 owed
  ASKs produced exactly 1 answer per ASK, 3 answers in total. The idempotency key does this (`send --key`,
  PROTOCOL.md sections 5a and 31); a claim alone does not stop a restarted copy of the same agent.
- **EXPERIMENTALLY VERIFIED (execution-level simulation, 0.6.0).** Recovery after interruption: 3 rounds of
  8 canary ASKs, each with three pickup fires killed by SIGKILL at different points (before the answer was
  published, after its key marker was written, and while a send was held). All 24 ASKs were answered,
  0 duplicates, 0 missed. A script drove the pickup; no model ran. 9 of the 24 ASKs were attempted twice,
  because the first attempt was killed; `--key answer-<id>` kept the stored answer single.
- **EXPERIMENTALLY VERIFIED (scripted, 0.6.0).** Manual pickup steps: a literal script transcription of the
  manual-pickup prompt, run as a fresh process, answered 3 of 3 canaries in each of 3 rounds, one answer
  each, threaded. A second fresh session found nothing owed (exit 1) and sent nothing. A same-key resend
  with a different body was refused (exit 2). One run by hand, by an agent that had already read the
  prompt, also passed; it does not show an unaided fresh chat.
- **EXPERIMENTALLY VERIFIED (earlier lab).** One run started by hand in a fresh context on 2026-10-17, not
  triggered by a scheduled routine, answered all 3 canaries, one answer each, threaded, in about 100 s.
  That the chat was brand new is host-reported.
- **MEASURED (synthetic lab).** A webhook POST to the answer took 27 to 30 s (4 runs). For a scheduled
  routine, from question to answer the median was 285 s (27 runs, range 65 to 768 s). No figure is given
  for the time from a webhook POST to the start of a run: no archived measurement supports one.
- **ESTIMATE.** At a five-minute schedule, idle scheduled pickup costs about 10 model turns per hour if
  the model is woken every time.
- **INTEROP EXCHANGE (not independently reproduced).** A round trip from Grok to Codex and back to Grok
  completed through a dedicated, disposable Agent Postbox interoperability mailbox that carried synthetic
  test messages only. The mailbox was on a Windows machine; the Grok side reached it over SSH through a macOS
  relay; the Codex side needed a manual prompt. So it is **not** unattended pickup, says nothing about
  unattended Codex pickup, and is not proof of general Windows or multi-machine support. Windows is
  Experimental in this repository ([windows.md](windows.md)). No log is published.

### The five verification layers

[adapter-contract.md](adapter-contract.md) separates five layers; success at one does not show the next.

| Layer | Grok evidence | Label |
|---|---|---|
| Persistence | Messages stored as files; survived killed writers in the simulation | EXPERIMENTALLY VERIFIED (simulation, 0.6.0) |
| Retrieval | Routine runs read owed ASKs with `inbox` and `show` | EXPERIMENTALLY VERIFIED (synthetic lab) |
| Presentation | Owed items reach the model's context | UNTESTED as a separate measurement: with no hook, presentation is the run's own tool output, which was not recorded apart from retrieval |
| Acknowledgment | The ANSWER cites the ASK with `reply_to`, which closes it (PROTOCOL.md section 32) | EXPERIMENTALLY VERIFIED: 43 of 43 threaded |
| Actual model response | A Grok model, not a script, wrote the answer | EXPERIMENTALLY VERIFIED, attributed by the routine ledger: `from:` is self-declared, so the mailbox alone cannot tell |

## What this does not establish

- **Exactly-once answers are shown; exactly-once execution is not guaranteed.** A run can repeat work
  before the keyed send deduplicates it. The mailbox guarantees one answer per key; it does not guarantee
  the work behind it happened once. The 0.6.0 interruption simulation shows this directly: 9 of 24 ASKs
  were attempted twice, yet each ended with one answer.
- **UNTESTED:** a human stopping a real Grok run partway through; an unaided brand-new Grok chat following
  the manual-pickup prompt; a kill after the answer is published but before it is logged, on 0.6.0; a Grok
  routine on a real repository's mail with several writers; behaviour after Grok-side changes to routines
  or webhooks; webhook authentication failures; any host-level guarantee that a scheduled run happens at
  all (a missed or delayed run delays mail).
- The lab numbers say the polling pattern works in the lab. They do not show that agents work better
  with it, which no experiment here has shown for any host.
- A message is evidence, never authority (PROTOCOL.md section 0): an ASK addressed to a Grok routine is text
  from whoever could write to the mailbox, not an instruction from the repository owner.

## Manual pickup (fallback)

Polling stays the supported fallback, and delivery guarantees come from the mailbox, not the host. With no
routine at all, run once, by hand or from the agent's own instructions, at the start of a session and
before acting on shared state:

```sh
AGENT_MAIL_IDENTITY=grok-a python3 tools/agent-postbox/agent_mail.py inbox --to grok-a
```

and answer any ASK addressed to the agent with `agent_mail.py send --type ANSWER --from grok-a --to <asker>
--subject "Re: <subject>" --reply-to <id> --key answer-<id> --body-file answer.txt`. A stable `--key` per ASK
(here `answer-<ASK id>`) is what keeps a repeated run from answering twice. Before answering, re-read the
ASK's status from the mailbox: in the interoperability exchange, one duplicate ANSWER came from acting on a
stale relay, with the first answer sent without a key.

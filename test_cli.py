#!/usr/bin/env python3
"""The command line as a first-time user meets it (PROTOCOL.md sections 37 and 38).

Help for every command, the table of refusals (exit status, one line on stderr,
nothing on stdout), what the read-only commands do with no mailbox, an empty one
and one that holds only quarantined files, the `--limit`, filter and `--json`
flags of `list`, `inbox` and `show`, and hostile arguments: a traceback is
always a bug, whatever was typed.

Stdlib only, synthetic data only, every mailbox is a temporary directory. Every
negative check has a positive control beside it. Bounded: each child has a
timeout, and a watchdog dumps every stack and exits non-zero if the whole run
has not finished after WATCHDOG seconds.

A check printed as KNOWN is a defect this file found in code it does not own;
it is listed, it does not fail the run, and it turns into a PASS by itself when
the defect is fixed. None is open at the moment.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import faulthandler
import hashlib
import io
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

# A hook, `rebase --exec` or `bisect run` exports GIT_DIR and friends; inherited, they would
# point this script's temporary repositories at the real one. Test scripts ignore them.
for _v in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
           "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX", "GIT_NAMESPACE",
           "GIT_CEILING_DIRECTORIES"):
    os.environ.pop(_v, None)

HERE = Path(__file__).resolve().parent
TOOL = str(HERE / "agent_mail.py")
IS_SPEC_CHECKOUT = (HERE / "install.py").is_file()
STEP_TIMEOUT = 120   # seconds; any single child
WATCHDOG = 900       # seconds; the whole run
FAILS: list[str] = []
KNOWN: list[str] = []

NOW = "2030-01-01T12:00:00Z"
P = "01ARZ3NDEKTSV4RRFFQ69G5F"   # 24 characters; a two-character tail makes an id
ROW_KEYS = ["date", "expires", "from", "id", "oversize", "owes_reply", "reply_to", "result",
            "scope", "status", "subject", "supersedes", "to", "type"]   # "result": section 39
TOP_KEYS = ["filters", "limit", "mailbox", "matched", "messages", "now", "owed_truncated",
            "quarantined", "returned", "schema", "total", "truncated", "view"]
FILTER_KEYS = ["from", "live", "scope", "since", "status", "to", "type"]
SHOW_KEYS = ["body_untrusted", "headers", "mailbox", "message", "notice", "now", "quarantined",
             "reason", "result", "schema", "view"]   # "reason", "result": section 39
BASE_ENV = {k: v for k, v in os.environ.items()
            if not k.startswith("AGENT_MAIL") and k != "CLAUDE_PROJECT_DIR"}


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        FAILS.append(f"{name}: {detail[:400]}")


def can_symlink(directory: Path) -> bool:
    """False only where Windows withholds the symlink privilege (WinError 1314); any other error is real."""
    probe = directory / ".symlink-probe"
    try:
        probe.symlink_to(directory, target_is_directory=True)
    except OSError as e:
        if getattr(e, "winerror", None) == 1314:
            return False
        raise
    probe.unlink()
    return True


def known(name: str, ok: bool, detail: str = "") -> None:
    """A defect outside this file's reach: reported, never silent, never fatal."""
    print(f"  {'PASS' if ok else 'KNOWN'} {name}")
    if not ok:
        KNOWN.append(f"{name}: {detail[:300]}")


def run(box: Path | None, *argv: str | bytes, env: dict[str, str] | None = None,
        cwd: Path | None = None, stdin: str | None = None,
        isolated: bool = True) -> subprocess.CompletedProcess[str]:
    """Run the tool. `isolated=False` lets a PYTHON* variable in `env` take effect
    (-I ignores them), for the checks that narrow stdout's encoding."""
    e = dict(BASE_ENV)
    if box is not None:
        e["AGENT_MAIL_DIR"] = str(box)
    e.update(env or {})
    flags = ["-I"] if isolated else []
    return subprocess.run([sys.executable, *flags, TOOL, *argv], capture_output=True, text=True,
                          env=e, cwd=cwd, input=stdin if stdin is not None else "",
                          timeout=STEP_TIMEOUT, errors="backslashreplace")


def doc(r: subprocess.CompletedProcess[str]) -> dict:
    try:
        got = json.loads(r.stdout)
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def hand(box: Path, tail: str, mtype: str, sender: str, to: str, date: str | None,
         subject: str, body: str = "BODY-TOKEN", mid: str = "", **extra: str) -> str:
    """Write one message file by hand, the way a file that did not come through
    `send` arrives. Returns its id."""
    mid = mid or P + tail
    lines = ["---", f"id: {mid}", f"type: {mtype}", f"from: {sender}", f"to: {to}"]
    if date is not None:
        lines.append(f"date: {date}")
    lines.append(f"subject: {subject}")
    lines += [f"{k}: {v}" for k, v in extra.items()]
    (box / f"{mid.upper()}-m.md").write_text("\n".join(lines + ["---", "", body, ""]),
                                             encoding="utf-8")
    return mid


def example_box(root: Path, name: str = "example") -> Path:
    """The mailbox of the example in PROTOCOL.md section 37."""
    box = root / name
    box.mkdir()
    hand(box, "A0", "NOTICE", "carol", "bob", "2029-12-20T08:00:00Z",
         "FINDING: the retry loop never backs off")
    hand(box, "A1", "ASK", "alice", "bob", "2030-01-01T09:00:00Z", "who owns the billing client?")
    hand(box, "A2", "ANSWER", "bob", "alice", "2030-01-01T09:05:00Z", "re: billing client",
         reply_to=P + "A1")
    hand(box, "A3", "CLAIM", "alice", "all", "2030-01-01T09:10:00Z", "editing the billing client",
         scope="billing/client.py", expires="2030-01-01T20:00:00+02:00")
    hand(box, "A4", "ASK", "carol", "bob", "2030-01-01T11:00:00Z", "may I rename retry()?")
    return box


def snapshot(box: Path) -> dict[str, tuple[int, int, str]]:
    out = {}
    for f in sorted(box.iterdir()):
        st = f.lstat()
        digest = hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else ""
        out[f.name] = (st.st_size, st.st_mtime_ns, digest)
    return out


def commands() -> list[str]:
    """The commands the parser accepts, asked of the parser itself, so a command
    added later is covered without editing this file."""
    r = run(None, "no-such-command")
    m = re.search(r"\(choose from (.*)\)", r.stderr)
    return re.findall(r"[a-z][a-z0-9_-]*", m.group(1)) if m else []


def option_entries(help_text: str) -> dict[str, str]:
    """{flag: its help string} from one `--help` page. An option whose help is
    missing maps to ""."""
    entries: dict[str, str] = {}
    current = ""
    in_options = False
    for line in help_text.splitlines():
        if line in ("options:", "optional arguments:", "positional arguments:"):
            in_options, current = True, ""
            continue
        if in_options and line and not line.startswith(" "):
            in_options = False
        if not in_options or not line.strip():
            continue
        m = re.match(r"^  (-h, --help|--[a-z][a-z-]*|[a-z]+)(?: \S+)?(?:  +(.*))?$", line)
        if m and not line.startswith("   "):
            current = m.group(1)
            entries[current] = (m.group(2) or "").strip()
        elif current:
            entries[current] = (entries[current] + " " + line.strip()).strip()
    return entries


# ---------------------------------------------------------------------------
def test_help(root: Path) -> None:
    print("\nhelp (section 38 a, b)")
    cmds = commands()
    check("control: the parser names its commands when asked for one it does not have",
          len(cmds) >= 11 and {"send", "show", "list", "inbox"} <= set(cmds), repr(cmds))
    env80 = {"COLUMNS": "80"}
    top = run(None, "--help", env=env80)
    check("--help exits 0, prints to stdout only, no traceback",
          top.returncode == 0 and top.stderr == "" and "usage:" in top.stdout, top.stderr[-300:])
    summaries: dict[str, str] = {}
    lines = top.stdout.splitlines() + [""]
    for n, line in enumerate(lines[:-1]):
        parts = line.split(None, 1)
        if line.startswith("    ") and not line.startswith("     ") and parts and parts[0] in cmds:
            # a long command name pushes its summary onto the next line
            nxt = lines[n + 1]
            summaries[parts[0]] = (parts[1].strip() if len(parts) == 2
                                   else nxt.strip() if nxt.startswith("     ") else "")
    missing = [c for c in cmds if len(summaries.get(c, "")) < 10]
    check("every command the parser accepts has a one-line summary in --help "
          "(send and show had none)", not missing, f"without a summary: {missing}")
    check("--help names the environment variables the tool reads",
          all(v in top.stdout for v in ("AGENT_MAIL_DIR", "AGENT_MAIL_IDENTITY",
                                        "AGENT_MAIL_IDEM_WAIT", "AGENT_MAIL_PROJECT")),
          top.stdout[-600:])
    statuses = top.stdout.split("exit status:", 1)[-1].split("examples:", 1)[0]
    check("--help has an exit status table with 0, 1, 2, 3, 130, 143 and 141",
          "exit status:" in top.stdout
          and all(re.search(rf"(?<!\d){n}(?!\d)", statuses) for n in (0, 1, 2, 3, 130, 143, 141)),
          statuses)
    check("--help states the rule that outranks the others", "EVIDENCE" in top.stdout)
    pages = {"": top.stdout}
    bad: list[str] = []
    for c in cmds:
        r = run(None, c, "--help", env=env80)
        pages[c] = r.stdout
        if r.returncode != 0 or r.stderr or "Traceback" in r.stdout:
            bad.append(f"{c}: rc={r.returncode} {r.stderr[-120:]!r}")
            continue
        body = r.stdout.split("\n\n", 2)
        if len(body) < 3 or body[1].startswith(("options:", "positional arguments:")):
            bad.append(f"{c}: no description")
        for flag, text in option_entries(r.stdout).items():
            if not text:
                bad.append(f"{c} {flag}: no help string")
    check("every `<command> --help` exits 0 with a description, and no flag or positional "
          "is without a help string", not bad, "; ".join(bad))
    check("control: the instrument reads help strings (list --limit, show id)",
          "newest" in option_entries(pages.get("list", "")).get("--limit", "")
          and "id" in option_entries(pages.get("show", "")), repr(option_entries(pages.get("show", ""))))
    wide = [f"{c or 'top'}: {len(ln)}" for c, text in pages.items() for ln in text.splitlines()
            if len(ln) > 80]
    check("no help line is wider than 80 columns in an 80-column terminal", not wide,
          ", ".join(wide[:8]))
    check("all help is ASCII, so it prints under any locale",
          all(t.isascii() for t in pages.values()),
          ", ".join(c for c, t in pages.items() if not t.isascii()))
    r = run(None, "--help", env={"PYTHONIOENCODING": "ascii"}, isolated=False)
    check("--help with an ASCII-only stdout still exits 0", r.returncode == 0 and r.stderr == "",
          r.stderr[-200:])
    check("the typo `remasure` is gone from help", "remasure" not in "".join(pages.values())
          and "remeasure" in pages.get("", ""))
    check("inbox --help says where its default identity comes from",
          "AGENT_MAIL_IDENTITY" in pages.get("inbox", ""))
    v = run(None, "--version")
    sys.path.insert(0, str(HERE))
    import agent_mail
    check("--version prints `agent-postbox <version>` and exits 0",
          v.returncode == 0 and v.stdout == f"agent-postbox {agent_mail.__version__}\n", v.stdout)
    readme = (HERE / "README.md").read_text(encoding="utf-8") if (HERE / "README.md").is_file() else ""
    if readme:
        summary = readme.split("Command summary:", 1)[-1].split("\n\n", 1)[0]
        check("the README's command summary names every command",
              all(f"`{c}`" in summary for c in cmds),
              "missing: " + ", ".join(c for c in cmds if f"`{c}`" not in summary))
        table = readme.split("### Exit statuses", 1)[-1].split("\n## ", 1)[0]
        check("the README's exit status table and --help list the same statuses",
              all(re.search(rf"\| {n}[ ,|]|, {n} \|", table) for n in (0, 1, 2, 3, 130, 143, 141)),
              table[:300])
    for argv, why in ((["send"], "required"), (["show"], "required"), ([], "required"),
                      (["list", "--no-such-flag"], "unrecognized"),
                      (["status", "--stalled-hours", "abc"], "invalid")):
        r = run(root / "nobox", *argv)
        lines = r.stderr.splitlines()
        check(f"a usage error (`{' '.join(argv) or '(no command)'}`) is exit 2: the one "
              "error: line first, then usage, nothing on stdout",
              r.returncode == 2 and r.stdout == "" and ": error: " in lines[0]
              and why in lines[0] and any(ln.startswith("usage: ") for ln in lines[1:])
              and sum(": error: " in ln for ln in lines) == 1, r.stderr[:300])


# ---------------------------------------------------------------------------
def test_parser_error_first(root: Path) -> None:
    print("\nargument errors: the error: line is the first stderr line, usage follows")
    for label, argv, needle, prog in (
            ("no command", [], "required", "agent_mail.py"),
            ("send, missing required args", ["send"], "the following arguments are required",
             "send"),
            ("list, unknown flag", ["list", "--no-such-flag"], "unrecognized arguments", None),
            ("status, bad value type", ["status", "--stalled-hours", "abc"], "invalid", "status")):
        r = run(root / "nobox", *argv)
        lines = r.stderr.splitlines() or [""]
        usage_at = next((i for i, ln in enumerate(lines) if ln.startswith("usage: ")), -1)
        check(f"{label}: error: line first, then the usage block, exit 2, stdout empty",
              r.returncode == 2 and r.stdout == "" and ": error: " in lines[0]
              and needle in lines[0] and usage_at == 1
              and (prog is None or prog in lines[0].split(": error: ")[0])
              and sum(": error: " in ln for ln in lines) == 1, repr(r.stderr[:300]))
    # Positive control: a successful run has no error line at all.
    r = run(root / "nobox", "--version")
    check("control: --version prints no error: line", r.returncode == 0 and ": error: " not in
          r.stderr, repr(r.stderr[:200]))


# ---------------------------------------------------------------------------
def test_refusals(root: Path) -> None:
    print("\nthe table of refusals: exit status, one line on stderr, nothing on stdout")
    box = root / "refusals"
    box.mkdir()
    nobox = root / "never-made"
    lease = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    note = ["send", "--type", "NOTICE", "--from", "alice", "--to", "bob", "--subject", "s"]
    claim = ["send", "--type", "CLAIM", "--from", "alice", "--to", "bob", "--subject", "s",
             "--body", "b"]

    ok = run(box, *note, "--body", "b")
    held = run(box, *claim, "--expires", lease, "--scope", "billing/client.py")
    keyed = run(box, *note, "--body", "b", "--key", "k1")
    check("control: a plain send, a scoped claim and a keyed send all succeed (exit 0, "
          "two lines on stdout, empty stderr)",
          all(r.returncode == 0 and r.stdout.count("\n") == 2 and r.stderr == ""
              for r in (ok, held, keyed)), ok.stderr + held.stderr + keyed.stderr)
    msg_id = next(ln.split(": ", 1)[1] for ln in ok.stdout.splitlines() if ln.startswith("id: "))
    again = run(box, *note, "--body", "b", "--key", "k1")
    check("control: the keyed send again is a duplicate, exit 0",
          again.returncode == 0 and again.stdout.startswith("duplicate of "), again.stderr)

    # (label, argv, mailbox, exit status, what the one line must contain)
    table: list[tuple[str, list[str], Path, int, str]] = [
        ("send: unknown type", ["send", "--type", "PING", "--from", "alice", "--to", "bob",
                                "--subject", "s", "--body", "b"], box, 2, "type must be one of ASK"),
        ("send: CLAIM without --expires", claim, box, 2, "CLAIM requires --expires"),
        ("send: --expires not ISO", claim + ["--expires", "tomorrow"], box, 2,
         "--expires 'tomorrow': must be ISO-8601"),
        ("send: --expires in the past", claim + ["--expires", "2001-01-01T00:00:00Z"], box, 2,
         "is already in the past"),
        ("send: --expires too far away", claim + ["--expires", "2999-01-01T00:00:00Z"], box, 2,
         "is more than 168h away"),
        ("send: control character in --subject",
         ["send", "--type", "NOTICE", "--from", "alice", "--to", "bob", "--subject",
          "a\x1b[31mb", "--body", "b"], box, 2, "--subject contains control/format character U+001B"),
        ("send: newline in --subject (header injection)",
         ["send", "--type", "NOTICE", "--from", "alice", "--to", "bob", "--subject",
          "a\nfrom: carol", "--body", "b"], box, 2, "--subject contains control/format character"),
        ("send: --from is not an identity",
         ["send", "--type", "NOTICE", "--from", "Alice Smith", "--to", "bob", "--subject", "s",
          "--body", "b"], box, 2, "--from 'Alice Smith' is not a valid identity"),
        ("send: empty --to",
         ["send", "--type", "NOTICE", "--from", "alice", "--to", "", "--subject", "s",
          "--body", "b"], box, 2, "--to '' is not a valid identity"),
        ("send: --subject too long",
         ["send", "--type", "NOTICE", "--from", "alice", "--to", "bob", "--subject", "s" * 501,
          "--body", "b"], box, 2, "--subject is longer than 500"),
        ("send: no body", note, box, 2, "refusing to send an empty message"),
        ("send: --body and --body-file", note + ["--body", "b", "--body-file", "-"], box, 2,
         "use either --body-file or --body"),
        ("send: multi-line --body", note + ["--body", "a\nb"], box, 2, "refusing multi-line --body"),
        ("send: shell metacharacters in --body", note + ["--body", "see $HOME"], box, 2,
         "shell metacharacters"),
        ("send: --body-file is a directory", note + ["--body-file", str(root)], box, 2,
         "cannot read --body-file"),
        ("send: --body-file does not exist", note + ["--body-file", str(root / "nope.txt")], box, 2,
         "cannot read --body-file"),
        ("send: --supersedes names no message", note + ["--body", "b", "--supersedes", P + "ZZ"],
         box, 2, "no such message"),
        ("send: --reply-to is not an id", note + ["--body", "b", "--reply-to", "../x"], box, 2,
         "is not a plain message id"),
        ("send: --scope on a NOTICE", note + ["--body", "b", "--scope", "x"], box, 2,
         "--scope only applies to CLAIM"),
        ("send: scope held by another sender (contended: exit 3)",
         ["send", "--type", "CLAIM", "--from", "bob", "--to", "alice", "--subject", "s",
          "--body", "b", "--expires", lease, "--scope", "billing/client.py"], box, 3,
         "is already held by alice"),
        ("send: key reused with different content", note + ["--body", "other", "--key", "k1"],
         box, 2, "already used with different content"),
        ("send: --key-wait not a number", note + ["--body", "b", "--key", "k2", "--key-wait", "x"],
         box, 2, "--key-wait 'x': the key wait must be"),
        ("send: --key-wait out of range", note + ["--body", "b", "--key", "k2", "--key-wait", "61"],
         box, 2, "from 0 to 60"),
        ("send: --key-wait without --key", note + ["--body", "b", "--key-wait", "1"], box, 2,
         "--key-wait only applies with --key"),
        ("send: no mailbox", note + ["--body", "b"], nobox, 2, f"NO MAILBOX at {nobox}"),
        ("canary: --hours 0", ["canary", "--from", "alice", "--to", "bob", "--hours", "0"], box, 2,
         "--hours must be positive"),
        ("canary: --hours beyond a week",
         ["canary", "--from", "alice", "--to", "bob", "--hours", "200"], box, 2,
         "is more than 168h away"),
        ("show: no such message", ["show", "NOSUCHID"], box, 1, "no message with id NOSUCHID"),
        ("show --json: no such message", ["show", "NOSUCHID", "--json"], box, 1,
         "no message with id NOSUCHID"),
        ("verify: no such message", ["verify", "NOSUCHID"], box, 1, "no message with id NOSUCHID"),
        ("status: --now not ISO", ["status", "--now", "yesterday"], box, 2,
         "--now 'yesterday': not parseable ISO-8601"),
        ("status: --now outside what UTC can represent",
         ["status", "--json", "--now", "0001-01-01T00:00:00+14:00"], box, 2, "outside the range"),
        ("status: --stalled-hours -1", ["status", "--stalled-hours", "-1"], box, 2,
         "--stalled-hours must be positive"),
        ("status: --stalled-hours nan", ["status", "--json", "--stalled-hours", "nan"], box, 2,
         "--stalled-hours must be positive"),
        ("status: --stalled-hours inf", ["status", "--json", "--stalled-hours", "inf"], box, 2,
         "--stalled-hours must be positive"),
        ("status: empty --scope", ["status", "--scope", ""], box, 2, "--scope must not be empty"),
        ("inbox: empty --to and no identity", ["inbox", "--to", ""], box, 2,
         "inbox requires --to <identity>"),
        ("inbox: no --to and no identity", ["inbox"], box, 2, "inbox requires --to <identity>"),
        ("list: --limit -1", ["list", "--limit", "-1"], box, 2, "--limit '-1': must be a whole number"),
        ("list: --limit 1.5", ["list", "--limit", "1.5"], box, 2, "must be a whole number"),
        ("list: --limit of forty digits", ["list", "--limit", "9" * 40], box, 2,
         "must be a whole number"),
        ("list: empty --limit", ["list", "--limit", ""], box, 2, "must be a whole number"),
        ("list: --type PING", ["list", "--type", "PING"], box, 2,
         "--type 'PING': must be one or more of ASK, ANSWER, NOTICE, CLAIM, DISPUTE"),
        ("list: --type with one bad member", ["list", "--type", "ASK,PING"], box, 2,
         "must be one or more of"),
        ("list: empty --type", ["list", "--type", ","], box, 2, "must be one or more of"),
        ("list: --status done", ["list", "--status", "done"], box, 2,
         "must be one or more of open, answered, held, expired, blocked, superseded, fresh, stale"),
        ("list: --since soon", ["list", "--since", "soon"], box, 2,
         "--since 'soon': not parseable ISO-8601"),
        ("list: empty --now", ["list", "--now", ""], box, 2, "--now '': not parseable ISO-8601"),
        ("list: --json with a bad --now", ["list", "--json", "--now", "never"], box, 2,
         "not parseable ISO-8601"),
        ("list: blank --scope", ["list", "--scope", "  "], box, 2, "--scope must not be empty"),
        ("inbox: --limit x", ["inbox", "--to", "bob", "--limit", "x"], box, 2,
         "must be a whole number"),
        ("inbox: --type x", ["inbox", "--to", "bob", "--type", "x"], box, 2, "must be one or more of"),
        ("show --json: bad --now", ["show", msg_id, "--json", "--now", "x"], box, 2,
         "not parseable ISO-8601"),
    ]
    before = snapshot(box)
    for label, argv, where, status, needle in table:
        r = run(where, *argv)
        lines = r.stderr.splitlines()
        check(f"{label}: exit {status}, one line on stderr, nothing on stdout",
              r.returncode == status and r.stdout == "" and len(lines) == 1 and needle in lines[0]
              and "Traceback" not in r.stderr,
              repr((r.returncode, r.stdout[:80], r.stderr[-300:])))
    check("no refusal wrote, changed or removed anything in the mailbox",
          snapshot(box) == before and not nobox.exists())

    # refusals the argument parser words: its usage, then one `error:` line
    for label, argv, needle in (
            ("canary: --hours soon", ["canary", "--from", "alice", "--to", "bob", "--hours", "soon"],
             "is not a finite number of hours"),
            ("canary: --hours nan", ["canary", "--from", "alice", "--to", "bob", "--hours", "nan"],
             "is not a finite number of hours"),
            ("canary: --hours inf", ["canary", "--from", "alice", "--to", "bob", "--hours", "inf"],
             "is not a finite number of hours"),
            ("canary: --hours 1e99", ["canary", "--from", "alice", "--to", "bob", "--hours", "1e99"],
             "is not a finite number of hours"),
            ("ask: --to names nobody", ["ask", "--from", "alice", "--to", ",", "--subject", "s",
                                        "--body", "b"], "names no recipient"),
            ("ask: empty --to", ["ask", "--from", "alice", "--to", "", "--subject", "s",
                                 "--body", "b"], "names no recipient"),
            ("send: a value that starts with a dash", note + ["--body", "-x"],
             "expected one argument")):
        r = run(box, *argv)
        lines = r.stderr.splitlines() or [""]
        check(f"{label}: exit 2, one error: line then usage, nothing on stdout, nothing written",
              r.returncode == 2 and r.stdout == "" and ": error: " in lines[0]
              and needle in lines[0] and any(ln.startswith("usage: ") for ln in lines[1:])
              and "Traceback" not in r.stderr
              and snapshot(box) == before, repr((r.returncode, r.stderr[-300:])))
    r = run(box, "ask", "--from", "alice", "--to", "bob", "--subject", "s", "--body", "b",
            "--capability", "push")
    check("ask: no recipient declares the capability: exit 2, a line per recipient and the "
          "refusal, nothing on stdout, nothing written",
          r.returncode == 2 and r.stdout == "" and r.stderr.splitlines()
          == ["bob: CANNOT_VERIFY", "refusing ask --capability 'push': no declared can: "
                                    "recipients remain"] and snapshot(box) == before, r.stderr)
    r = run(box, *note, "--body", "b", "--reply-to", P + "ZZ")
    st = doc(run(box, "status", "--json"))
    check("by design (section 32) --reply-to may cite an id that is not here: written, exit 0, "
          "and status reports it as DANGLING_REPLY",
          r.returncode == 0 and {"code": "DANGLING_REPLY", "count": 1} in st.get("problems", []),
          r.stderr + repr(st.get("problems")))
    before = snapshot(box)
    r = run(box, *note, "--body=-x")
    check("control: the same value in the = form is accepted (send --help says so)",
          r.returncode == 0 and "id: " in r.stdout
          and "--subject=" in run(None, "send", "--help").stdout, r.stderr)
    r = run(box, "canary", "--from", "alice", "--to", "bob", "--hours", "0.5")
    check("control: canary --hours 0.5 is still accepted", r.returncode == 0 and "id: " in r.stdout,
          r.stderr)
    r = run(box, "ask", "--from", "alice", "--to", "bob,carol", "--subject", "s", "--body", "b")
    check("control: ask with two recipients files two ASKs",
          r.returncode == 0 and r.stdout.count("id: ") == 2, r.stderr)
    r = run(box, "status", "--json", "--stalled-hours", "0.25", "--now", NOW)
    check("control: status --json with valid --now and --stalled-hours parses",
          r.returncode == 0 and doc(r).get("stalled_hours") == 0.25, r.stderr)

    r = run(box, "show", "a\x1b[31mb\nc")
    check("an id with an escape sequence and a newline is echoed quoted and escaped: one line",
          r.returncode == 1 and r.stderr == "no message with id 'a\\x1b[31mb\\nc'\n", repr(r.stderr))
    r = run(box, "show", "x" * 5000)
    check("a very long id is echoed shortened: one short line",
          r.returncode == 1 and len(r.stderr) < 200 and r.stderr.count("\n") == 1, repr(r.stderr[:120]))
    r = run(box, "list", "--type", "P\x1b[2J" + "x" * 400)
    check("a refused value is echoed escaped and shortened",
          r.returncode == 2 and "\x1b" not in r.stderr and len(r.stderr) < 300, repr(r.stderr[:160]))
    r = run(box, "show", "--", "-x")
    check("`--` ends the options: show -- -x looks the id -x up",
          r.returncode == 1 and r.stderr == "no message with id -x\n", repr(r.stderr))

    print("\nrefusals that depend on where the mailbox is")
    r = run(nobox, "list")
    check("no mailbox, AGENT_MAIL_DIR set: NO MAILBOX first, then a hint that says mkdir",
          r.returncode == 2 and r.stdout == "" and r.stderr.splitlines()[0] == f"NO MAILBOX at {nobox}"
          and len(r.stderr.splitlines()) == 2 and r.stderr.splitlines()[1].startswith("hint: ")
          and "mkdir" in r.stderr, repr(r.stderr))
    lonely = root / "lonely"
    lonely.mkdir()
    r = run(None, "list", cwd=lonely)
    check("no mailbox, AGENT_MAIL_DIR unset: the hint names AGENT_MAIL_DIR and install.py",
          r.returncode == 2 and r.stdout == "" and r.stderr.startswith("NO MAILBOX at ")
          and os.path.join("docs", "agent-mail") in r.stderr.splitlines()[0]
          and "AGENT_MAIL_DIR" in r.stderr.splitlines()[1] and "install.py" in r.stderr, repr(r.stderr))
    afile = root / "a-file"
    afile.write_text("x", encoding="utf-8")
    r = run(afile, "list")
    check("AGENT_MAIL_DIR names a file: NO MAILBOX, exit 2, no traceback",
          r.returncode == 2 and r.stderr.startswith(f"NO MAILBOX at {afile}\n"), repr(r.stderr))
    proj = root / "proj"
    (proj / "docs" / "agent-mail").mkdir(parents=True)
    (proj / "sub" / ".git").mkdir(parents=True)
    r = run(None, *note, "--body", "b", cwd=proj / "sub")
    check("send from a nested .git under an ancestor mailbox: ABORT, exit 2, one line, "
          "nothing minted",
          r.returncode == 2 and r.stdout == "" and len(r.stderr.splitlines()) == 1
          and r.stderr.startswith("ABORT: ancestor mailbox exists")
          and not (proj / "sub" / "docs").exists(), repr(r.stderr))
    r = run(None, *note, "--body", "b", cwd=proj)
    check("control: from the project itself the same send is written to its mailbox",
          r.returncode == 0 and len(list((proj / "docs" / "agent-mail").glob("*.md"))) == 1, r.stderr)
    # Only where the walk from HERE can end nowhere but HERE/docs/agent-mail: this
    # directory is its own git checkout and no directory above it has a mailbox.
    # Anywhere else the same command would find, or mint, somebody's real mailbox.
    safe_here = (IS_SPEC_CHECKOUT and (HERE / ".git").exists()
                 and not any((p / "docs" / "agent-mail").exists() for p in [HERE, *HERE.parents]))
    if safe_here:
        r = run(None, *note, "--body", "b", cwd=HERE)
        check("send inside the spec checkout: ABORT, exit 2, one line, nothing minted",
              r.returncode == 2 and r.stdout == "" and len(r.stderr.splitlines()) == 1
              and "refusing to file into the spec checkout" in r.stderr
              and not (HERE / "docs" / "agent-mail").exists(), repr(r.stderr))
    else:
        print("  SKIP  send inside the spec checkout (not a git checkout of the spec, or a "
              "mailbox exists at or above it)")


# ---------------------------------------------------------------------------
def test_empty(root: Path) -> None:
    print("\nno mailbox, an empty mailbox, and a mailbox of quarantined files only")
    nobox = root / "absent"
    empty = root / "empty"
    empty.mkdir()
    quar = root / "quarantined"
    quar.mkdir()
    (quar / "REPLACE_ID-draft.md").write_text(
        "---\nid: REPLACE_ID\ntype: ASK\nfrom: alice\nto: bob\nsubject: QUARANTINED-SUBJECT\n"
        "---\n\nQUARANTINED-BODY\n", encoding="utf-8")
    (quar / "notes.md").write_text("no frontmatter at all\n", encoding="utf-8")
    quar_before = snapshot(quar)

    for argv in (["list"], ["list", "--live"], ["list", "--json"], ["inbox", "--to", "bob"],
                 ["inbox", "--to", "bob", "--json"], ["show", "X"], ["show", "X", "--json"],
                 ["verify", "X"], ["status"], ["status", "--json"], ["latency"]):
        r = run(nobox, *argv)
        check(f"no mailbox: `{' '.join(argv)}` exits 2, NO MAILBOX and a hint on stderr, "
              "nothing on stdout",
              r.returncode == 2 and r.stdout == "" and len(r.stderr.splitlines()) == 2
              and r.stderr.startswith(f"NO MAILBOX at {nobox}\nhint: "), repr((r.stdout, r.stderr)))
    r = run(nobox, "doctor")
    check("no mailbox: doctor reports store: MISSING with the next step under it, ends with "
          "FAIL, exit 2, empty stderr",
          r.returncode == 2 and r.stderr == "" and "store: MISSING\n  - AGENT_MAIL_DIR" in r.stdout
          and r.stdout.rstrip().endswith("FAIL: mailbox missing"), r.stdout + r.stderr)
    r = run(nobox, "capability", "--identity", "alice", "--capability", "push")
    check("no mailbox: capability needs none and answers CANNOT_VERIFY, exit 0",
          r.returncode == 0 and r.stdout == "CANNOT_VERIFY\n", r.stdout + r.stderr)
    check("no read-only command created the missing mailbox", not nobox.exists())

    r = run(empty, "list")
    check("empty mailbox: list prints its header line and nothing else, exit 0",
          r.returncode == 0 and r.stdout == f"# mailbox: {empty}  (AGENT_MAIL_DIR)\n"
          and r.stderr == "", r.stdout + r.stderr)
    r = run(empty, "inbox", "--to", "bob")
    check("empty mailbox: inbox prints its header line and nothing else, exit 0",
          r.returncode == 0 and r.stdout == f"# inbox: bob  mailbox: {empty}  (AGENT_MAIL_DIR)\n"
          and r.stderr == "", r.stdout + r.stderr)
    for view, argv in (("list", ["list", "--json", "--now", NOW]),
                       ("inbox", ["inbox", "--to", "bob", "--json", "--now", NOW])):
        r = run(empty, *argv)
        d = doc(r)
        check(f"empty mailbox: {view} --json is a complete document with no rows and zero "
              "counts, exit 0",
              r.returncode == 0 and r.stderr == "" and sorted(d) == TOP_KEYS
              and d["messages"] == [] and (d["total"], d["matched"], d["returned"],
                                           d["truncated"], d["quarantined"]) == (0, 0, 0, 0, 0)
              and d["view"] == view and d["mailbox"] == str(empty) and d["now"] == NOW,
              r.stdout + r.stderr)
    for cmd in ("show", "verify"):
        r = run(empty, cmd, "X")
        check(f"empty mailbox: {cmd} X is exit 1 with one line", r.returncode == 1
              and r.stdout == "" and r.stderr == "no message with id X\n", r.stdout + r.stderr)
    r = run(empty, "status", "--json")
    check("empty mailbox: status --json parses, total 0, no problems, exit 0",
          r.returncode == 0 and doc(r).get("messages", {}).get("total") == 0
          and doc(r).get("problems") == [], r.stderr)
    r = run(empty, "latency")
    check("empty mailbox: latency says there is nothing to measure, exit 0",
          r.returncode == 0 and "(no answered ASKs)" in r.stdout and r.stderr == "", r.stdout)
    r = run(empty, "doctor")
    check("empty mailbox: doctor is healthy but says pickup is UNVERIFIED and how to verify, exit 0",
          r.returncode == 0 and r.stderr == ""
          and "canary: UNVERIFIED\n  - install is healthy; pickup has not been verified: file one with "
              "`canary --from <you> --to <you>`" in r.stdout
          and r.stdout.rstrip().endswith("PASS (pickup unverified: no canary has been filed)")
          and "FAIL" not in r.stdout, r.stdout + r.stderr)
    c = run(empty, "canary", "--from", "alice", "--to", "alice")
    r = run(empty, "doctor")
    check("control: after the canary that line names, doctor PASSes and prints no next step",
          c.returncode == 0 and r.returncode == 0 and r.stdout.rstrip().endswith("PASS")
          and "file one with" not in r.stdout and r.stderr == "", r.stdout + r.stderr)
    expired = Path(tempfile.mkdtemp()) / "expired"
    expired.mkdir()
    run(expired, "canary", "--from", "alice", "--to", "alice", "--hours", "0.0003")
    time.sleep(2)
    r = run(expired, "doctor")
    check("a canary that was filed and has lapsed is still a FAIL (verification existed and lapsed), "
          "naming the lapsed canary",
          r.returncode == 2 and "canary: MISSING_OR_STALE" in r.stdout
          and "last canary" in r.stdout and "expired" in r.stdout
          and r.stdout.rstrip().endswith("FAIL: pickup canary missing or stale"), r.stdout + r.stderr)

    for argv, header in ((["list"], f"# mailbox: {quar}  (AGENT_MAIL_DIR)\n"),
                         (["inbox", "--to", "bob"], f"# inbox: bob  mailbox: {quar}  (AGENT_MAIL_DIR)\n")):
        r = run(quar, *argv)
        err = r.stderr.splitlines()
        check(f"quarantine only: `{argv[0]}` prints its header, a REJECT line per file and a "
              "hint, exit 2",
              r.returncode == 2 and r.stdout == header and len(err) == 3
              and err[0].startswith("REJECT REPLACE_ID-draft.md: malformed id")
              and err[1].startswith("REJECT notes.md: missing id")
              and err[2].startswith("hint: 2 quarantined file(s)"), r.stdout + r.stderr)
    r = run(quar, "list", "--json", "--now", NOW)
    d = doc(r)
    check("quarantine only: list --json is complete, quarantined is 2, no row, exit 2, and "
          "nothing of the quarantined files is in it",
          r.returncode == 2 and sorted(d) == TOP_KEYS and d["quarantined"] == 2
          and d["messages"] == [] and d["total"] == 0 and "QUARANTINED" not in r.stdout
          and r.stderr.count("\nREJECT ") + r.stderr.startswith("REJECT ") == 2,
          r.stdout + r.stderr)
    r = run(quar, "show", "REPLACE_ID")
    check("quarantine only: a quarantined file is not a message: show is exit 1",
          r.returncode == 1 and r.stdout == "" and r.stderr == "no message with id REPLACE_ID\n",
          r.stdout + r.stderr)
    r = run(quar, "status")
    check("quarantine only: status counts them, names the problem, exit 0",
          r.returncode == 0 and "quarantined: 2" in r.stdout
          and "PROBLEMS: QUARANTINED=2" in r.stdout, r.stdout)
    r = run(quar, "latency")
    check("quarantine only: latency reports, then exits 2 with the REJECT lines and the hint",
          r.returncode == 2 and "(no answered ASKs)" in r.stdout
          and [ln.split(" ", 1)[0] for ln in r.stderr.splitlines()] == ["REJECT", "REJECT", "hint:"],
          r.stderr)
    r = run(quar, "doctor")
    check("quarantine only: doctor lists the rejects on stdout and FAILs, exit 2",
          r.returncode == 2 and "rejects: 2" in r.stdout
          and "FAIL: reject envelopes present" in r.stdout and r.stderr == "", r.stdout + r.stderr)
    check("the quarantined files are untouched: never deleted, never rewritten",
          snapshot(quar) == quar_before)


# ---------------------------------------------------------------------------
def test_name_order(root: Path) -> None:
    print("\nfiles are read in the order of their names, the same on every platform")
    box = root / "name-order"
    box.mkdir()
    # Not messages: each is quarantined, and the REJECT lines come out in read order. Path
    # objects fold case on Windows, so sorting them gives a.md, B.md, c.md there and
    # B.md, a.md, c.md (byte order) on POSIX; sorting the plain names is the same everywhere.
    for name in ("c.md", "a.md", "B.md"):
        (box / name).write_text("no frontmatter at all\n", encoding="utf-8")
    r = run(box, "list")
    rejects = [ln.split(":")[0].removeprefix("REJECT ") for ln in r.stderr.splitlines()
               if ln.startswith("REJECT ")]
    check("quarantined files are named in byte order of their names (B.md before a.md before c.md)",
          rejects == ["B.md", "a.md", "c.md"], repr(rejects))


def test_views(root: Path) -> None:
    print("\nlist, inbox, show: --limit, filters, --json (section 37)")
    box = example_box(root)
    before = snapshot(box)
    ids = [P + t for t in ("A0", "A1", "A2", "A3", "A4")]

    def listing(*argv: str) -> dict:
        return doc(run(box, "list", "--json", "--now", NOW, *argv))

    def tails(d: dict) -> list[str]:
        return [m["id"][-2:] for m in d.get("messages", [])]

    r = run(box, "list", "--to", "bob", "--limit", "2", "--json", "--now", NOW)
    want: dict = {
        "filters": {"from": None, "live": False, "scope": None, "since": None, "status": None,
                    "to": "bob", "type": None},
        "limit": 2, "mailbox": str(box), "matched": 3, "now": NOW, "quarantined": 0,
        "returned": 2, "schema": 1, "total": 5, "truncated": 1, "owed_truncated": 0,
        "view": "list",
        "messages": [
            {"date": "2030-01-01T09:00:00Z", "expires": None, "from": "alice", "id": ids[1],
             "oversize": [], "owes_reply": False, "reply_to": None, "result": None, "scope": None,
             "status": "answered", "subject": "who owns the billing client?", "supersedes": None,
             "to": "bob", "type": "ASK"},
            {"date": "2030-01-01T11:00:00Z", "expires": None, "from": "carol", "id": ids[4],
             "oversize": [], "owes_reply": True, "reply_to": None, "result": None, "scope": None,
             "status": "open", "subject": "may I rename retry()?", "supersedes": None,
             "to": "bob", "type": "ASK"},
        ],
    }
    check("(a) the example of section 37, value for value", r.returncode == 0 and r.stderr == ""
          and doc(r) == want, r.stdout[:500] + r.stderr)
    protocol = (HERE / "PROTOCOL.md").read_text(encoding="utf-8")
    block = protocol.split("## 37.", 1)[-1].split("```json\n", 1)[-1].split("\n```", 1)[0]
    try:
        printed = json.loads(block)
    except ValueError:
        printed = {}
    check("(a) ...and it is the document printed in PROTOCOL.md, but for the mailbox path",
          printed and {**printed, "mailbox": str(box)} == want, block[:200])

    everything = listing()
    check("(b) top-level keys, filter keys and row keys are exactly the documented sets",
          sorted(everything) == TOP_KEYS and sorted(everything["filters"]) == FILTER_KEYS
          and len(everything["messages"]) == 5
          and all(sorted(m) == ROW_KEYS for m in everything["messages"]), repr(everything)[:300])
    check("rows are oldest first, by id", tails(everything) == ["A0", "A1", "A2", "A3", "A4"])
    by = {m["id"][-2:]: m for m in everything["messages"]}
    check("each row's status is the one the text listing shows",
          [by[t]["status"] for t in ("A0", "A1", "A2", "A3", "A4")]
          == ["stale", "answered", "fresh", "held", "open"]
          and [by[t]["owes_reply"] for t in ("A1", "A4")] == [False, True], repr(by))
    check("an answer's row cites what it replies to; a claim's row has scope and UTC expiry",
          by["A2"]["reply_to"] == ids[1] and by["A3"]["scope"] == "billing/client.py"
          and by["A3"]["expires"] == "2030-01-01T18:00:00Z", repr((by["A2"], by["A3"])))
    text = run(box, "show", ids[4])
    check("control: the body is in the file and plain show prints the file as stored",
          text.returncode == 0
          and text.stdout == (box / f"{ids[4]}-m.md").read_text(encoding="utf-8") + "\n"
          and "BODY-TOKEN" in text.stdout)
    ib = run(box, "inbox", "--to", "bob", "--json", "--now", NOW)
    check("(b) no list --json or inbox --json output carries a body",
          "BODY-TOKEN" not in run(box, "list", "--json", "--now", NOW).stdout + ib.stdout)
    d = doc(ib)
    check("inbox --json: view inbox, the four actionable statuses as its filter, the open ASK",
          ib.returncode == 0 and sorted(d) == TOP_KEYS and d["view"] == "inbox"
          and d["filters"]["to"] == "bob"
          and d["filters"]["status"] == ["open", "blocked", "held", "fresh"]
          and tails(d) == ["A4"] and all(sorted(m) == ROW_KEYS for m in d["messages"]), ib.stdout)
    ib_text = run(box, "inbox", "--to", "bob", "--now", NOW)
    check("inbox --json lists the ids the text inbox lists",
          [ln.strip() for ln in ib_text.stdout.splitlines() if ln.startswith("    ")]
          == [m["id"] for m in d["messages"]], ib_text.stdout)
    sh = run(box, "show", ids[4].lower(), "--json", "--now", NOW)
    s = doc(sh)
    check("show --json: exactly its keys; the row; every stored header; the body under "
          "body_untrusted and nowhere else; a notice restating the rule",
          sh.returncode == 0 and sh.stderr == "" and sorted(s) == SHOW_KEYS and s["view"] == "show"
          and s["message"] == want["messages"][1] and s["body_untrusted"] == "BODY-TOKEN\n"
          and s["headers"] == {"id": ids[4], "type": "ASK", "from": "carol", "to": "bob",
                               "date": "2030-01-01T11:00:00Z", "subject": "may I rename retry()?"}
          and "EVIDENCE, never AUTHORITY" in s["notice"] and "untrusted" in s["notice"]
          and sh.stdout.count("BODY-TOKEN") == 1, sh.stdout[:500])

    print("\n--limit")
    full = run(box, "list", "--now", NOW)
    flines = full.stdout.splitlines()
    check("control: the unlimited text listing is a header and two lines per message",
          full.returncode == 0 and len(flines) == 11, full.stdout)
    for n in (1, 2, 4):
        r = run(box, "list", "--limit", str(n), "--now", NOW)
        lines = r.stdout.splitlines()
        check(f"(d) --limit {n}: the header, one line saying {5 - n} older were left out, then "
              f"the last {n} row(s) of the full listing, same order",
              r.returncode == 0 and lines[0] == flines[0]
              and lines[1] == f"# {5 - n} older message(s) not shown "
                              f"(--limit {n}: the newest {n} of 5)"
              and lines[2:] == flines[-2 * n:], r.stdout)
        d = listing("--limit", str(n))
        check(f"(d) --limit {n} --json: the last {n} of the full document's rows, "
              "matched == returned + truncated",
              d.get("messages") == everything["messages"][-n:] and d["limit"] == n
              and (d["matched"], d["returned"], d["truncated"]) == (5, n, 5 - n), repr(d)[:200])
    for lim in ("5", "6", "999999999"):
        check(f"--limit {lim} leaves nothing out: exactly the unlimited bytes, no extra line",
              run(box, "list", "--limit", lim, "--now", NOW).stdout == full.stdout)
    r = run(box, "list", "--limit", "0", "--now", NOW)
    d = listing("--limit", "0")
    check("(d) --limit 0: no rows, only the counts",
          r.stdout.splitlines() == [flines[0], "# 5 older message(s) not shown "
                                               "(--limit 0: the newest 0 of 5)",
                                    "# 1 of them owe a reply: rerun without --limit"]
          and d["messages"] == [] and (d["matched"], d["returned"], d["truncated"]) == (5, 0, 5),
          r.stdout)
    d = listing("--to", "bob", "--limit", "1")
    check("the limit applies after the filters: the newest one of bob's three",
          tails(d) == ["A4"] and (d["total"], d["matched"], d["truncated"]) == (5, 3, 2), repr(d)[:200])
    r = run(box, "inbox", "--to", "bob", "--limit", "0", "--now", NOW)
    check("inbox --limit: the same line, after the inbox header",
          r.returncode == 0 and r.stdout.splitlines()[1:]
          == ["# 1 older message(s) not shown (--limit 0: the newest 0 of 1)",
              "# 1 of them owe a reply: inbox --to bob --type ASK lists them"], r.stdout)

    print("\nfilters")
    check("control: with no filter all five are listed and filters says so",
          tails(everything) == ["A0", "A1", "A2", "A3", "A4"]
          and everything["filters"] == {"from": None, "live": False, "scope": None, "since": None,
                                        "status": None, "to": None, "type": None})
    cases: list[tuple[str, list[str], list[str]]] = [
        ("--type ASK", ["--type", "ASK"], ["A1", "A4"]),
        ("--type ask (any case)", ["--type", "ask"], ["A1", "A4"]),
        ("--type CLAIM,notice (several)", ["--type", "CLAIM, notice"], ["A0", "A3"]),
        ("--status open", ["--status", "open"], ["A4"]),
        ("--status answered,stale", ["--status", "answered,stale"], ["A0", "A1"]),
        ("--status held", ["--status", "HELD"], ["A3"]),
        ("--status expired (none here)", ["--status", "expired"], []),
        ("--scope billing/client.py", ["--scope", "billing/client.py"], ["A3"]),
        ("--scope with surrounding blanks", ["--scope", " billing/client.py "], ["A3"]),
        ("--scope is exact, not a prefix", ["--scope", "billing"], []),
        ("--scope is case-sensitive", ["--scope", "Billing/client.py"], []),
        ("--since 2030-01-01T09:05:00Z (inclusive)", ["--since", "2030-01-01T09:05:00Z"],
         ["A2", "A3", "A4"]),
        ("--since with another offset", ["--since", "2030-01-01T12:00:00+01:00"], ["A4"]),
        ("--since after everything", ["--since", "2031-01-01T00:00:00Z"], []),
        ("--to bob", ["--to", "bob"], ["A0", "A1", "A4"]),
        ("--to BOB (identities have no case)", ["--to", "BOB"], ["A0", "A1", "A4"]),
        ("--from carol", ["--from", "carol"], ["A0", "A4"]),
        ("--live", ["--live"], ["A2", "A3", "A4"]),
        ("--to bob --type ASK --status open (open questions to bob)",
         ["--to", "bob", "--type", "ASK", "--status", "open"], ["A4"]),
        ("--type CLAIM --status held --scope ... (who claims this file)",
         ["--type", "CLAIM", "--status", "held", "--scope", "billing/client.py"], ["A3"]),
        ("--to bob --since ... (mail to me since X)",
         ["--to", "bob", "--since", "2030-01-01T00:00:00Z"], ["A1", "A4"]),
        ("--from carol --type NOTICE --live (filters are ANDed)",
         ["--from", "carol", "--type", "NOTICE", "--live"], []),
    ]
    for label, argv, expect in cases:
        d = listing(*argv)
        check(f"(e) {label} keeps exactly {expect or 'nothing'}",
              tails(d) == expect and d.get("matched") == len(expect) and d.get("total") == 5,
              repr(tails(d)))
        t = run(box, "list", "--now", NOW, *argv)
        check("    ...and the text form lists the same ids, exit 0",
              t.returncode == 0 and [ln.strip()[-2:] for ln in t.stdout.splitlines()
                                     if ln.startswith("    ")] == expect, t.stdout)
    d = listing("--type", "notice,ASK", "--status", "stale,OPEN", "--since", "2029-01-01T00:00:00+00:00")
    check("filters reports what was asked, normalised: types and statuses in their own order, "
          "since as UTC", d["filters"]["type"] == ["ASK", "NOTICE"]
          and d["filters"]["status"] == ["open", "stale"]
          and d["filters"]["since"] == "2029-01-01T00:00:00Z", repr(d["filters"]))
    d = listing("--type", "ASK")
    check("(e) a status is derived from the whole mailbox: with its ANSWER filtered out, the "
          "ASK is still answered", [(m["id"][-2:], m["status"]) for m in d["messages"]]
          == [("A1", "answered"), ("A4", "open")], repr(d["messages"]))
    d = doc(run(box, "inbox", "--to", "bob", "--json", "--now", NOW, "--type", "CLAIM"))
    check("inbox --type narrows the inbox (bob has no claim addressed to him)",
          d.get("messages") == [] and d.get("matched") == 0 and d["filters"]["type"] == ["CLAIM"])
    d = doc(run(box, "inbox", "--to", "bob", "--json", "--now", NOW, "--since", "2030-01-01T11:00:00Z"))
    check("inbox --since keeps the ASK dated at that instant", tails(d) == ["A4"])
    r = run(box, "list", "--liv", "--now", NOW)
    check("control: an unambiguous prefix of a flag still works (--liv is --live)",
          r.returncode == 0 and [ln.strip()[-2:] for ln in r.stdout.splitlines()
                                 if ln.startswith("    ")] == ["A2", "A3", "A4"], r.stderr)
    for prefix, both in (("--li", ("--live", "--limit")), ("--t", ("--to", "--type"))):
        r = run(box, "list", prefix, "bob")
        check(f"the prefix {prefix} is now ambiguous: refused, exit 2, both flags named "
              "(section 37, compatibility)",
              r.returncode == 2 and r.stdout == "" and "ambiguous option" in r.stderr
              and all(b in r.stderr for b in both), r.stderr[-200:])
    for flag in ("--status", "--scope"):
        r = run(box, "inbox", "--to", "bob", flag, "x")
        check(f"inbox does not take {flag} (its statuses are what make it the inbox): usage "
              "error, exit 2", r.returncode == 2 and "unrecognized arguments" in r.stderr, r.stderr)

    print("\n--now, determinism, encoding")
    later = "2030-01-10T00:00:00Z"
    d = doc(run(box, "list", "--json", "--now", later))
    check("--now moves the evaluation instant: nine days on, the claim has expired and the "
          "answer is stale; an open ASK stays open",
          [m["status"] for m in d["messages"]] == ["stale", "answered", "stale", "expired", "open"]
          and d["now"] == later, repr([m["status"] for m in d["messages"]]))
    check("--live honours --now too", tails(doc(run(box, "list", "--json", "--live", "--now", later)))
          == ["A4"])
    check("inbox honours --now: at that instant alice's inbox no longer shows bob's answer",
          tails(doc(run(box, "inbox", "--to", "alice", "--json", "--now", NOW))) == ["A2"]
          and tails(doc(run(box, "inbox", "--to", "alice", "--json", "--now", later))) == [])
    sh_later = doc(run(box, "show", ids[3], "--json", "--now", later))
    check("show --json honours --now", sh_later.get("message", {}).get("status") == "expired"
          and doc(run(box, "show", ids[3], "--json", "--now", NOW))["message"]["status"] == "held")
    d = doc(run(box, "list", "--json", "--now", "2030-01-01T14:00:00+02:00"))
    check("now is reported as UTC whatever offset it was given in", d.get("now") == NOW)
    for argv in (["list", "--json", "--now", NOW], ["list", "--now", NOW, "--limit", "3"],
                 ["inbox", "--to", "bob", "--json", "--now", NOW],
                 ["show", ids[3], "--json", "--now", NOW]):
        a, b = run(box, *argv), run(box, *argv)
        check(f"(f) `{' '.join(argv[:2])} ...` twice with the same --now: the same bytes",
              a.returncode == 0 and a.stdout == b.stdout and len(a.stdout) > 50, a.stderr)
    raw = run(box, "list", "--json", "--now", NOW).stdout
    mlines = raw.split('  "messages": [\n', 1)[-1].splitlines()
    check("the counts come before `messages`, and each row is one line that parses alone",
          raw.index('"total"') < raw.index('"messages"') and len(mlines) == 7
          and all(sorted(json.loads(ln.rstrip(","))) == ROW_KEYS for ln in mlines[:5]), raw[-300:])

    odd = root / "odd"
    odd.mkdir()
    hostile = 'say "hi" \\ <b>&amp;</b> {"id": "x"} \'; rm -rf ~ # $(id) `id` %s'
    hand(odd, "B0", "NOTICE", "alice", "bob", "2030-01-01T09:00:00Z", hostile)
    hand(odd, "B1", "NOTICE", "alice", "bob", "2030-01-01T09:00:01Z", "café ☃ 日本語 \U0001f4ec")
    hand(odd, "B2", "ASK", "Alice", "BOB", "2030-01-01T10:00:00+01:00", "upper-case identities",
         mid=(P + "b2").lower())
    hand(odd, "B3", "NOTICE", "alice", "bob", None, "no date at all")
    hand(odd, "B4", "CLAIM", "alice", "all", "2030-01-01T09:00:00Z", "unreadable expiry",
         expires="tomorrow")
    hand(odd, "B5", "ANSWER", "bob", "alice", "2030-01-01T09:00:00Z", "legacy re: header",
         re=P + "B2")
    r = run(odd, "list", "--json", "--now", NOW)
    rows = {m["id"][-2:].upper(): m for m in doc(r).get("messages", [])}
    check("(f) a subject full of quotes, backslashes, markup and shell syntax round-trips exactly",
          r.returncode == 0 and rows.get("B0", {}).get("subject") == hostile, repr(rows.get("B0")))
    check("(f) the output is ASCII for a non-ASCII subject, which round-trips exactly",
          r.stdout.isascii() and "\\u2603" in r.stdout
          and rows["B1"]["subject"] == "café ☃ 日本語 \U0001f4ec", r.stdout[:300])
    r_ascii = run(odd, "list", "--json", "--now", NOW, env={"PYTHONIOENCODING": "ascii"},
                  isolated=False)
    check("...so the same bytes come out when stdout can only carry ASCII",
          r_ascii.returncode == 0 and r_ascii.stdout == r.stdout, r_ascii.stderr[-200:])
    r_text = run(odd, "list", "--now", NOW, env={"PYTHONIOENCODING": "ascii"}, isolated=False)
    check("the text listing of that mailbox when stdout can only carry ASCII: escaped, not a "
          "traceback", r_text.returncode == 0 and "Traceback" not in r_text.stderr
          and r_text.stdout.isascii() and "caf\\xe9" in r_text.stdout,
          repr((r_text.returncode, r_text.stderr[-120:], r_text.stdout[-200:])))
    check("a hand-written file: id as stored, type upper case, from and to lower case, date "
          "as UTC", rows["B2"]["id"] == (P + "b2").lower() and rows["B2"]["from"] == "alice"
          and rows["B2"]["to"] == "bob" and rows["B2"]["date"] == "2030-01-01T09:00:00Z"
          and rows["B2"]["status"] == "answered", repr(rows["B2"]))
    check("a message without a date has date null; an unreadable expiry is null and the "
          "claim is not held", rows["B3"]["date"] is None and rows["B4"]["expires"] is None
          and rows["B4"]["status"] == "expired", repr((rows["B3"], rows["B4"])))
    check("the legacy re: header is reported as reply_to", rows["B5"]["reply_to"] == P + "B2")
    check("--since leaves out a message that has no date (control: it is listed without)",
          "B3" not in [t.upper() for t in tails(doc(run(odd, "list", "--json", "--now", NOW,
                                                         "--since", "2000-01-01T00:00:00Z")))]
          and "B3" in rows)

    big = root / "oversize"
    big.mkdir()
    hand(big, "C0", "NOTICE", "alice", "bob", "2030-01-01T09:00:00Z", "s" * 500,
         scope="x" * 4096, reply_to="r" * 64)
    hand(big, "C1", "CLAIM", "a" * 129, "bob", "2030-01-01T09:00:00Z", "s" * 501,
         scope="x" * 4097, reply_to="r" * 65, supersedes="z" * 65, expires="2030-01-02T00:00:00Z")
    r = run(big, "list", "--json", "--now", NOW)
    rows = {m["id"][-2:]: m for m in doc(r).get("messages", [])}
    check("control: values at the limits send enforces are reported whole, oversize []",
          r.returncode == 0 and rows["C0"]["oversize"] == [] and rows["C0"]["subject"] == "s" * 500
          and rows["C0"]["scope"] == "x" * 4096 and rows["C0"]["reply_to"] == "r" * 64, r.stderr)
    check("(g) hand-written values one character over are null and named in oversize; the "
          "row keeps its keys",
          sorted(rows["C1"]) == ROW_KEYS
          and rows["C1"]["oversize"] == ["from", "reply_to", "scope", "subject", "supersedes"]
          and all(rows["C1"][k] is None for k in rows["C1"]["oversize"])
          and rows["C1"]["to"] == "bob" and rows["C1"]["status"] == "held", repr(rows["C1"])[:300])
    check("(g) ...the message is still filtered by its real value, and show --json has all of it",
          tails(doc(run(big, "list", "--json", "--now", NOW, "--scope", "x" * 4097))) == ["C1"]
          and doc(run(big, "show", P + "C1", "--json")).get("headers", {}).get("scope") == "x" * 4097)
    check("a row stays bounded: the oversize one is shorter than the one at the limits",
          len(json.dumps(rows["C1"])) < 400 < len(json.dumps(rows["C0"])))

    print("\nquarantine, unchanged bytes, read-only")
    mixed = example_box(root, "mixed")
    (mixed / "broken.md").write_text("---\nid: REPLACE_ID\ntype: ASK\nfrom: a\nto: b\n---\nx\n",
                                     encoding="utf-8")
    r = run(mixed, "list", "--json", "--now", NOW)
    d = doc(r)
    check("(h) with a quarantined file present: the document is complete for the admitted "
          "mail, quarantined is 1, REJECT and a hint on stderr, exit 2",
          r.returncode == 2 and d.get("quarantined") == 1 and d["total"] == 5
          and d["messages"] == everything["messages"] and r.stderr.startswith("REJECT broken.md: ")
          and r.stderr.splitlines()[-1].startswith("hint: 1 quarantined file(s)"), r.stderr)
    r = run(mixed, "show", ids[4], "--json", "--now", NOW)
    check("show --json of an admitted message still works there, counts the quarantine, exit 0",
          r.returncode == 0 and doc(r).get("quarantined") == 1 and r.stderr == "", r.stderr)

    still = root / "timeless"   # every status here is the same whatever the clock says
    still.mkdir()
    hand(still, "D0", "NOTICE", "carol", "bob", "2001-01-01T00:00:00Z", "an old finding")
    hand(still, "D1", "ASK", "alice", "bob", "2001-01-01T00:00:01Z", "answered long ago")
    hand(still, "D2", "ANSWER", "bob", "alice", "2001-01-01T00:00:02Z", "re", reply_to=P + "D1")
    hand(still, "D3", "CLAIM", "alice", "all", "2001-01-01T00:00:03Z", "ran out",
         expires="2001-01-02T00:00:00Z")
    hand(still, "D4", "ASK", "carol", "bob", "2001-01-01T00:00:04Z", "still open")
    head = f"# mailbox: {still}  (AGENT_MAIL_DIR)\n"
    golden = (head
              + f"  NOTICE  [stale     ] carol -> bob  an old finding\n    {P}D0\n"
              + f"  ASK     [answered  ] alice -> bob  answered long ago\n    {P}D1\n"
              + f"  ANSWER  [stale     ] bob -> alice  re\n    {P}D2\n"
              + f"  CLAIM   [expired   ] alice -> all  ran out\n    {P}D3\n"
              + f"! ASK     [open      ] carol -> bob  still open\n    {P}D4\n")
    r = run(still, "list")
    check("(c) list without the new flags prints exactly the bytes it always printed",
          r.returncode == 0 and r.stdout == golden and r.stderr == "", r.stdout)
    r = run(still, "list", "--to", "bob", "--live")
    check("(c) list --to bob --live likewise",
          r.stdout == head + f"! ASK     [open      ] carol -> bob  still open\n    {P}D4\n", r.stdout)
    r = run(still, "inbox", "--to", "bob")
    check("(c) inbox likewise", r.returncode == 0 and r.stdout
          == f"# inbox: bob  mailbox: {still}  (AGENT_MAIL_DIR)\n"
             f"! ASK     [open      ] carol -> bob  still open\n    {P}D4\n", r.stdout)
    r = run(still, "show", P + "D4")
    check("(c) show likewise: the file as stored, and one newline",
          r.stdout == (still / f"{P}D4-m.md").read_text(encoding="utf-8") + "\n")

    for argv in (["list"], ["list", "--json"], ["list", "--limit", "1", "--type", "ASK",
                                                "--status", "open", "--since", NOW],
                 ["inbox", "--to", "bob", "--json", "--limit", "1"], ["show", ids[4], "--json"],
                 ["status", "--json"], ["doctor"], ["latency"], ["verify", ids[4]]):
        run(box, *argv)
    check("(k) every read-only command, with every new flag, left each file, mtime and hash "
          "unchanged and created nothing", snapshot(box) == before)

    print("\nidentity for inbox (section 38 d)")
    named = run(box, "inbox", "--to", "bob", "--now", NOW)
    env_only = run(box, "inbox", "--now", NOW, env={"AGENT_MAIL_IDENTITY": " Bob "})
    check("inbox without --to is the inbox of AGENT_MAIL_IDENTITY: the same bytes as --to",
          named.returncode == 0 and len(named.stdout.splitlines()) == 3
          and env_only.returncode == 0 and env_only.stdout == named.stdout, env_only.stdout)
    other = run(box, "inbox", "--to", "alice", "--now", NOW, env={"AGENT_MAIL_IDENTITY": "bob"})
    check("--to wins over the variable", other.stdout.startswith("# inbox: alice ")
          and P + "A2" in other.stdout and P + "A4" not in other.stdout, other.stdout)
    r = run(box, "inbox", env={"AGENT_MAIL_IDENTITY": "  "})
    check("a blank variable is no identity: refused, exit 2, one line, no guess",
          r.returncode == 2 and r.stdout == ""
          and r.stderr == "inbox requires --to <identity> (or set AGENT_MAIL_IDENTITY)\n", r.stderr)


# ---------------------------------------------------------------------------
def test_results(root: Path) -> None:
    print("\nresult on ANSWER: claimed, not proven (section 39)")
    box = root / "results"
    box.mkdir()

    def sent(r: subprocess.CompletedProcess[str]) -> str:
        return next((ln.split("id: ", 1)[1] for ln in r.stdout.splitlines()
                     if ln.startswith("id: ")), "")

    def rows(b: Path, *argv: str) -> dict[str, dict]:
        return {m["id"]: m for m in doc(run(b, "list", "--json", *argv)).get("messages", [])}

    def owed(b: Path, identity: str) -> dict:
        code = ("import json, sys\n"
                f"sys.path.insert(0, {str(HERE)!r})\n"
                "import agent_mail\n"
                "everything, _ = agent_mail.load_messages()\n"
                f"slow = [m.id for m in everything if m.type == 'ASK' and m.to == {identity!r}\n"
                "        and agent_mail.owes_reply(m, everything)]\n"
                f"fast = [m.id for m in agent_mail.open_asks(everything, {identity!r})]\n"
                "print(json.dumps({'slow': slow, 'fast': fast}))\n")
        r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True,
                           env={**BASE_ENV, "AGENT_MAIL_DIR": str(b)}, timeout=STEP_TIMEOUT)
        try:
            return json.loads(r.stdout)
        except ValueError:
            return {"error": r.stderr[-300:]}

    # (a) positive: the whole path through send, list, inbox, show and status
    ask = sent(run(box, "send", "--type", "ASK", "--from", "alice", "--to", "bob",
                   "--subject", "add the retry test", "--body", "please"))
    r = run(box, "send", "--type", "ANSWER", "--from", "bob", "--to", "alice", "--subject", "re",
            "--reply-to", ask, "--result", "done", "--reason", "tests/test_retry.py, 3 cases",
            "--body", "added")
    ans = sent(r)
    stored = next(box.glob(f"{ans}-*.md")).read_text(encoding="utf-8") if ans else ""
    check("(a) send --type ANSWER --result done stores result: DONE (upper-cased) and the reason",
          r.returncode == 0 and "\nresult: DONE\n" in stored
          and "\nreason: tests/test_retry.py, 3 cases\n" in stored,
          repr((r.returncode, r.stderr[-200:], stored[:300])))
    by = rows(box)
    check("(a) the ASK's row: status answered, owes_reply false, result DONE; the ANSWER's row "
          "carries its own result",
          by.get(ask, {}).get("status") == "answered" and by.get(ask, {}).get("owes_reply") is False
          and by.get(ask, {}).get("result") == "DONE" and by.get(ans, {}).get("result") == "DONE",
          repr(by)[:400])
    check("(a) every list --json and inbox --json row has exactly the fourteen keys",
          bool(by) and all(sorted(m) == ROW_KEYS for m in by.values())
          and all(sorted(m) == ROW_KEYS
                  for m in doc(run(box, "inbox", "--to", "alice", "--json")).get("messages", [])),
          repr(by)[:300])
    sh, sha = doc(run(box, "show", ask, "--json")), doc(run(box, "show", ans, "--json"))
    check("(a) show --json: the ASK carries the standing result and its reason, the ANSWER its own, "
          "and headers are still as stored",
          sorted(sh) == SHOW_KEYS and sh.get("result") == "DONE"
          and sh.get("reason") == "tests/test_retry.py, 3 cases"
          and sha.get("result") == "DONE" and sha.get("reason") == "tests/test_retry.py, 3 cases"
          and sha.get("headers", {}).get("result") == "DONE"
          and sh.get("message", {}).get("result") == "DONE",
          repr((sorted(sh), sh.get("result"), sh.get("reason"), sha.get("headers")))[:400])
    st = run(box, "status")
    check("(a) text status: one results line, worded as a claim, DONE=1, nothing to look at",
          st.returncode == 0 and st.stderr == ""
          and "ask results (claimed, not proven): with_result=1 (DONE=1)  answered=0  unanswered=0"
          in st.stdout and "results attention" not in st.stdout, st.stdout + st.stderr)
    sj = doc(run(box, "status", "--json"))
    check("(a) status --json: no problem code, asks.open 0, and no new top-level key",
          sj.get("problems") == [] and sj.get("asks") == {"open": 0, "oldest_open_id": None,
                                                           "oldest_open_age_seconds": None}
          and not any("result" in k for k in sj), repr((sj.get("problems"), sj.get("asks"))))
    check("(a) the answered ASK is out of bob's inbox and owes nothing, exactly as without a result",
          doc(run(box, "inbox", "--to", "bob", "--json")).get("messages") == []
          and owed(box, "bob") == {"slow": [], "fast": []}, repr(owed(box, "bob")))
    text = run(box, "list")
    check("control: the text listing is unchanged in shape (two lines per message, no result)",
          text.returncode == 0 and len(text.stdout.splitlines()) == 5
          and "DONE" not in text.stdout, text.stdout)

    # (b) negative: refused at send, flagged when planted
    nbox = root / "results-neg"
    nbox.mkdir()
    nask = sent(run(nbox, "send", "--type", "ASK", "--from", "alice", "--to", "bob",
                    "--subject", "s", "--body", "b"))
    before = snapshot(nbox)
    for label, value in (("MAYBE", "MAYBE"), ("a value with an escape", "\x1b[31mDONE"),
                         ("a 5000-character value", "x" * 5000), ("DONE,PARTIAL", "DONE,PARTIAL")):
        r = run(nbox, "send", "--type", "ANSWER", "--from", "bob", "--to", "alice", "--subject", "re",
                "--reply-to", nask, "--result", value, "--body", "x")
        check(f"(b) --result {label} on an ANSWER: exit 2, one line naming the five values, "
              "nothing on stdout, nothing written",
              r.returncode == 2 and r.stdout == "" and len(r.stderr.splitlines()) == 1
              and "DONE, PARTIAL, FAILED, DECLINED, CANNOT_VERIFY" in r.stderr
              and "Traceback" not in r.stderr and len(r.stderr) < 400 and snapshot(nbox) == before,
              repr((r.returncode, r.stdout[:80], r.stderr[-300:])))
    r = run(nbox, "send", "--type", "ANSWER", "--from", "bob", "--to", "alice", "--subject", "re",
            "--reply-to", nask, "--result", "partial", "--reason", "one case left", "--body", "x")
    check("control: --result partial (any case) is written and the ASK reports PARTIAL",
          r.returncode == 0 and rows(nbox).get(nask, {}).get("result") == "PARTIAL",
          r.stderr + repr(rows(nbox).get(nask)))
    for mtype, value in (("NOTICE", "CANNOT_VERIFY"), ("NOTICE", "whatever the sender likes"),
                         ("ASK", "DONE"), ("DISPUTE", "nope")):
        r = run(nbox, "send", "--type", mtype, "--from", "carol", "--to", "bob", "--subject", "s",
                "--result", value, "--body", "b")
        rid = sent(r)
        check(f"control: --result on a {mtype} is still the free field it was (written, row result null)",
              r.returncode == 0 and rid in rows(nbox) and rows(nbox)[rid]["result"] is None,
              r.stderr + repr(rows(nbox).get(rid)))

    mbox = root / "results-malformed"
    mbox.mkdir()
    hand(mbox, "M1", "ASK", "alice", "bob", "2030-01-01T09:00:00Z", "one")
    hand(mbox, "M2", "ANSWER", "bob", "alice", "2030-01-01T09:05:00Z", "re", reply_to=P + "M1",
         result="maybe")
    hand(mbox, "M3", "ASK", "alice", "bob", "2030-01-01T09:10:00Z", "two")
    hand(mbox, "M4", "ANSWER", "bob", "alice", "2030-01-01T09:15:00Z", "re", reply_to=P + "M3",
         result="x" * 5000)
    hand(mbox, "M5", "ASK", "alice", "bob", "2030-01-01T09:20:00Z", "three")
    hand(mbox, "M6", "ANSWER", "bob", "alice", "2030-01-01T09:25:00Z", "re", reply_to=P + "M5",
         result='DONE "or" \\ not {"id": 1} <b>')
    mrows = rows(mbox, "--now", NOW)
    sj = doc(run(mbox, "status", "--json", "--now", NOW))
    check("(b) a planted result outside the five is MALFORMED_RESULT: the problem code counts "
          "three, each ASK stays answered with result null, each ANSWER's row has result null",
          sj.get("problems") == [{"code": "MALFORMED_RESULT", "count": 3}]
          and all(mrows[P + t]["status"] == "answered" and mrows[P + t]["result"] is None
                  for t in ("M1", "M3", "M5"))
          and all(mrows[P + t]["result"] is None for t in ("M2", "M4", "M6")),
          repr((sj.get("problems"), {k: (v["status"], v["result"]) for k, v in mrows.items()})))
    st = run(mbox, "status", "--now", NOW)
    att = [ln for ln in st.stdout.splitlines() if ln.startswith("  MALFORMED_RESULT")]
    check("(b) text status lists each one on one bounded line, quoted and escaped, the ASK as -",
          st.returncode == 0 and len(att) == 3 and all(len(ln) < 200 for ln in att)
          and f"  MALFORMED_RESULT  -  {P}M2  bob  'maybe'" in att
          and "\x1b" not in st.stdout and "ask results (claimed, not proven): with_result=0"
          "  answered=3  unanswered=0" in st.stdout, st.stdout)
    for argv in (["status", "--now", NOW], ["status", "--json", "--now", NOW], ["list", "--now", NOW],
                 ["list", "--json", "--now", NOW], ["inbox", "--to", "bob", "--now", NOW],
                 ["inbox", "--to", "alice", "--json", "--now", NOW],
                 ["show", P + "M4", "--json", "--now", NOW], ["show", P + "M4"], ["latency"]):
        r = run(mbox, *argv)
        check(f"(b) `{' '.join(argv)}` with malformed results: exit 0, no traceback",
              r.returncode == 0 and "Traceback" not in r.stderr,
              repr((r.returncode, r.stderr[-300:])))

    # (c) compatibility: a mailbox written by the 0.4.0 CLI, with no result, derives identically
    g = subprocess.run(["git", "-C", str(HERE), "show", "v0.4.0:agent_mail.py"],
                       capture_output=True, timeout=STEP_TIMEOUT)
    if os.name == "nt":
        print("  SKIP  (c) the 0.4.0 CLI predates the Windows port and cannot run here")
    elif g.returncode != 0 or not g.stdout.startswith(b"#!"):
        print("  SKIP  (c) the 0.4.0 CLI is not available here (git show v0.4.0:agent_mail.py)")
    else:
        old_dir = root / "old-cli"
        old_dir.mkdir()
        old = old_dir / "agent_mail.py"
        old.write_bytes(g.stdout)
        cbox = root / "compat"
        cbox.mkdir()

        def old_run(*argv: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, "-I", str(old), *argv], capture_output=True,
                                  text=True, env={**BASE_ENV, "AGENT_MAIL_DIR": str(cbox)},
                                  timeout=STEP_TIMEOUT, input="")

        soon = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        cask = sent(old_run("send", "--type", "ASK", "--from", "alice", "--to", "bob",
                            "--subject", "who owns the billing client?", "--body", "q"))
        cans = sent(old_run("send", "--type", "ANSWER", "--from", "bob", "--to", "alice",
                            "--subject", "re", "--reply-to", cask, "--body", "me"))
        old_run("send", "--type", "NOTICE", "--from", "carol", "--to", "bob", "--subject", "n",
                "--body", "b")
        old_run("send", "--type", "CLAIM", "--from", "alice", "--to", "all", "--subject", "c",
                "--scope", "billing/client.py", "--expires", soon, "--body", "b")
        old_run("send", "--type", "ASK", "--from", "dave", "--to", "bob", "--subject", "open?",
                "--body", "q")
        check("control: the 0.4.0 CLI wrote the fixture (five messages, one ANSWER citing the ASK)",
              bool(cask) and bool(cans) and len(list(cbox.glob("*.md"))) == 5
              and f"reply_to: {cask}" in next(cbox.glob(f"{cans}-*.md")).read_text(encoding="utf-8"),
              repr(sorted(f.name for f in cbox.iterdir())))
        pairs = [("status --json", ["status", "--json", "--now", NOW]),
                 ("status (text)", ["status", "--now", NOW]),
                 ("list (text)", ["list", "--now", NOW]),
                 ("inbox (text)", ["inbox", "--to", "bob", "--now", NOW]),
                 ("show (text)", ["show", cask])]
        for label, argv in pairs:
            o, n = old_run(*argv), run(cbox, *argv)
            check(f"(c) {label}: byte-identical under 0.4.0 and now, same exit status",
                  o.returncode == n.returncode == 0 and o.stdout == n.stdout and o.stderr == n.stderr,
                  repr((o.returncode, n.returncode, o.stdout[-200:], n.stdout[-200:])))

        def strip(d: dict, keys: tuple[str, ...]) -> dict:
            out = {k: v for k, v in d.items() if k not in keys}
            if "messages" in out:
                out["messages"] = [{k: v for k, v in m.items() if k not in keys} for m in out["messages"]]
            if "message" in out:
                out["message"] = {k: v for k, v in out["message"].items() if k not in keys}
            return out

        for label, argv in (("list --json", ["list", "--json", "--now", NOW]),
                            ("inbox --json", ["inbox", "--to", "bob", "--json", "--now", NOW]),
                            ("show --json", ["show", cask, "--json", "--now", NOW])):
            od, nd = doc(old_run(*argv)), doc(run(cbox, *argv))
            if argv[0] == "show":
                added, extra = {"result", "reason"}, set(nd) - set(od)
                nulls = [nd.get("result"), nd.get("reason")]
            else:
                added = {"result"}
                extra = {k for m in nd.get("messages", []) for k in m} - {
                    k for m in od.get("messages", []) for k in m}
                nulls = [m.get("result") for m in nd.get("messages", [])]
            check(f"(c) {label}: identical but for the added key(s) {sorted(added)}, which are null",
                  bool(od) and bool(nd) and strip(nd, (*added, "owed_truncated")) == od and extra == added
                  and all(v is None for v in nulls) and bool(nulls),
                  repr((sorted(extra), nulls))[:300])

    # (d) adversarial: planted results that must attach to nothing, or be flagged
    abox = root / "results-adv"
    abox.mkdir()
    hand(abox, "R1", "ASK", "alice", "bob", "2030-01-01T09:00:00Z", "one")
    hand(abox, "R2", "ANSWER", "bob", "alice", "2030-01-01T09:05:00Z", "re", reply_to=P + "R1",
         result="DONE", reason="done it")
    hand(abox, "R3", "ANSWER", "bob", "alice", "2030-01-01T09:06:00Z", "re",
         reply_to="01ARZ3NDEKTSV4RRFFQ69G5ZZZ", result="DONE")           # a foreign ASK id
    hand(abox, "R4", "ANSWER", "bob", "alice", "2030-01-01T09:07:00Z", "re", reply_to=P + "R4",
         result="DONE")                                                   # cites itself
    hand(abox, "R5", "ANSWER", "bob", "alice", "2030-01-01T09:08:00Z", "re", result="FAILED")  # cites nothing
    hand(abox, "R6", "ASK", "alice", "bob", "2030-01-01T09:10:00Z", "two")
    hand(abox, "R7", "ANSWER", "carol", "alice", "2030-01-01T09:15:00Z", "re", reply_to=P + "R6",
         result="DECLINED")                                               # a third party
    hand(abox, "R8", "ASK", "alice", "bob", "2030-01-01T09:20:00Z", "three")
    hand(abox, "R9", "ANSWER", "bob", "alice", "2030-01-01T10:00:00Z", "re", reply_to=P + "R8",
         result="DONE")
    hand(abox, "RA", "ANSWER", "bob", "alice", "2030-01-01T11:00:00Z", "re", reply_to=P + "R8",
         result="FAILED")                                                 # the latest by date
    hand(abox, "RB", "ANSWER", "bob", "alice", "2030-01-01T10:30:00Z", "re", reply_to=P + "R8",
         result="FAILED")                                                 # a higher id, an earlier date
    hand(abox, "RE", "ASK", "alice", "bob", "2030-01-01T09:30:00Z", "four")
    hand(abox, "RF", "NOTICE", "bob", "alice", "2030-01-01T09:35:00Z", "fyi", reply_to=P + "RE",
         result="DONE")                                                   # not an ANSWER
    hand(abox, "RH", "ASK", "alice", "bob", "2030-01-01T09:40:00Z", "five", mid="not-a-ulid")  # quarantined
    hand(abox, "RG", "ANSWER", "bob", "alice", "2030-01-01T09:45:00Z", "re", reply_to="not-a-ulid",
         result="DONE")
    hand(abox, "RJ", "ANSWER", "bob", "alice", "2030-01-01T09:50:00Z", "re", reply_to=P + "R2",
         result="DONE")                                                   # cites an ANSWER
    hand(abox, "RK", "ASK", "alice", "bob", "2030-01-01T09:55:00Z", "six")   # still open
    hand(abox, "RM", "ASK", "alice", "bob", "2030-01-01T09:56:00Z", "seven")
    hand(abox, "RN", "ANSWER", "bob", "alice", "0001-01-01T00:00:00+14:00", "re",
         reply_to=P + "RM", result="DONE")                                # an instant UTC cannot hold
    hand(abox, "RP", "ANSWER", "bob", "alice", "9999-12-31T23:59:59-12:00", "re",
         reply_to=P + "RM", result="PARTIAL")                             # ...and another
    before = snapshot(abox)
    arows = rows(abox, "--now", NOW)
    sj = doc(run(abox, "status", "--json", "--now", NOW))
    want_applied = {"R1": "DONE", "R6": "DECLINED", "R8": "FAILED", "RE": None, "RK": None,
                    "RM": "PARTIAL"}
    check("(d) what stands: R1 DONE; R6 the third party's DECLINED; R8 the latest by date (FAILED, "
          "not the higher id); the NOTICE-cited and the open ASK nothing",
          {t: arows.get(P + t, {}).get("result") for t in want_applied} == want_applied
          and arows[P + "RE"]["status"] == "answered" and arows[P + "RK"]["status"] == "open"
          and arows[P + "RM"]["status"] == "answered",
          repr({t: arows.get(P + t, {}).get("result") for t in want_applied}))
    check("(d) the five unattached results are applied to nothing and each ANSWER still shows its own",
          all(arows[P + t]["result"] == v for t, v in
              (("R3", "DONE"), ("R4", "DONE"), ("R5", "FAILED"), ("RG", "DONE"), ("RJ", "DONE")))
          and arows[P + "RF"]["result"] is None,
          repr({t: arows[P + t]["result"] for t in ("R3", "R4", "R5", "RG", "RJ", "RF")}))
    check("(d) problems: the planted conditions, counted, in the fixed order after the old codes",
          sj.get("problems") == [{"code": "QUARANTINED", "count": 1},
                                 {"code": "DANGLING_REPLY", "count": 2},
                                 {"code": "UNATTACHED_RESULT", "count": 5},
                                 {"code": "CONTESTED_RESULT", "count": 2},
                                 {"code": "RESULT_FROM_THIRD_PARTY", "count": 1}],
          repr(sj.get("problems")))
    st = run(abox, "status", "--now", NOW)
    lines = st.stdout.splitlines()
    att = [ln.strip() for ln in lines
           if ln.startswith("  ") and ("_RESULT" in ln or "THIRD_PARTY" in ln)]
    check("(d) text status: with_result=3 (DONE=1 FAILED=1 DECLINED=1), answered=1, unanswered=1, "
          "and the attention rows name reason, ask, answer, sender and result in the fixed order",
          st.returncode == 0
          and "ask results (claimed, not proven): with_result=4 (DONE=1 PARTIAL=1 FAILED=1 "
              "DECLINED=1)  answered=1  unanswered=1" in st.stdout
          and att == [f"UNATTACHED_RESULT  -  {P}R3  bob  DONE",
                      f"UNATTACHED_RESULT  -  {P}R4  bob  DONE",
                      f"UNATTACHED_RESULT  -  {P}R5  bob  FAILED",
                      f"UNATTACHED_RESULT  -  {P}RG  bob  DONE",
                      f"UNATTACHED_RESULT  -  {P}RJ  bob  DONE",
                      f"CONTESTED_RESULT  {P}R8  {P}RA  bob  DONE/FAILED",
                      f"CONTESTED_RESULT  {P}RM  {P}RP  bob  DONE/PARTIAL",
                      f"RESULT_FROM_THIRD_PARTY  {P}R6  {P}R7  carol  DECLINED"]
          and "PROBLEMS: QUARANTINED=1 DANGLING_REPLY=2 UNATTACHED_RESULT=5 CONTESTED_RESULT=2 "
              "RESULT_FROM_THIRD_PARTY=1" in st.stdout, st.stdout)
    sh = doc(run(abox, "show", P + "R8", "--json", "--now", NOW))
    check("(d) show --json of the contested ASK: the standing value, no reason (its ANSWER has none)",
          sh.get("result") == "FAILED" and sh.get("reason") is None
          and doc(run(abox, "show", P + "R1", "--json")).get("reason") == "done it", repr(sh)[:300])
    check("(e) open_asks is what it was: the one uncited ASK, by both definitions",
          owed(abox, "bob") == {"slow": [P + "RK"], "fast": [P + "RK"]}, repr(owed(abox, "bob")))
    again = doc(run(abox, "status", "--json", "--now", NOW))
    check("(f) deterministic and read-only: the same document twice; no file, mtime or hash changed",
          again == sj and snapshot(abox) == before)


# ---------------------------------------------------------------------------
def test_reader_gone(root: Path) -> None:
    print("\na reader that goes away (section 35) with the new flags")
    box = root / "pipes"
    box.mkdir()
    for n in range(400):   # more than a pipe holds, in text and in JSON, even filtered
        hand(box, "", "NOTICE" if n % 2 else "ASK", "alice", "bob", "2030-01-01T09:00:00Z",
             f"message number {n} " + "x" * 400, mid=f"01ARZ3NDEKTSV4RRFFQ{n:07d}")
    last = "01ARZ3NDEKTSV4RRFFQ0000399"
    env = {**BASE_ENV, "AGENT_MAIL_DIR": str(box)}

    def gone(*argv: str) -> tuple[int, str]:
        r_fd, w_fd = os.pipe()
        os.close(r_fd)
        try:
            r = subprocess.run([sys.executable, "-I", TOOL, *argv], stdout=w_fd,
                               stderr=subprocess.PIPE, text=True, env=env, timeout=STEP_TIMEOUT)
        finally:
            os.close(w_fd)
        return r.returncode, r.stderr

    def head(n: int, *argv: str) -> tuple[int, str, str]:
        """Read `n` lines, then leave while the command is still writing."""
        p = subprocess.Popen([sys.executable, "-I", TOOL, *argv], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=env)
        assert p.stdout is not None and p.stderr is not None
        got = "".join(p.stdout.readline() for _ in range(n))
        p.stdout.close()
        err = p.stderr.read()
        p.stderr.close()
        return p.wait(timeout=STEP_TIMEOUT), err, got

    views = (["list", "--json", "--now", NOW], ["list", "--limit", "300", "--now", NOW],
             ["list", "--type", "ASK", "--status", "open", "--now", NOW],
             ["inbox", "--to", "bob", "--json", "--now", NOW],
             ["inbox", "--to", "bob", "--limit", "300", "--now", NOW])
    for argv in views:
        full = run(box, *argv)
        check(f"control: `{' '.join(argv[:3])}` read to the end is exit 0 and larger than a pipe",
              full.returncode == 0 and len(full.stdout) > 65536 and full.stderr == "",
              f"{full.returncode} {len(full.stdout)}")
        got = gone(*argv)
        check("    its reader gone before the first byte: exit 141, empty stderr",
              got == (141, ""), repr(got))
        rc, err, part = head(3, *argv)
        check("    its reader gone after three lines: exit 141, empty stderr, and what was "
              "read is a prefix", (rc, err) == (141, "") and bool(part) and full.stdout.startswith(part),
              repr((rc, err, part[:80])))
    d = doc(run(box, "list", "--json", "--now", NOW))
    check("control: the JSON read to the end parses and holds all 400 rows",
          len(d.get("messages", [])) == 400 and d["returned"] == 400)
    for argv in (["show", last, "--json"], ["list", "--limit", "1"], ["list", "--limit", "0", "--json"],
                 ["inbox", "--to", "bob", "--limit", "1", "--json"]):
        got = gone(*argv)
        check(f"`{' '.join(argv)}` (small output) with its reader gone: exit 141, empty stderr",
              got == (141, ""), repr(got))
    got = gone("list", "--limit", "many")
    check("a refusal keeps its own status and its line with the reader gone",
          got[0] == 2 and got[1].startswith("--limit 'many': must be a whole number"), repr(got))
    got = gone("show", "NOSUCHID", "--json")
    check("...and so does show --json of a missing id",
          got == (1, "no message with id NOSUCHID\n"), repr(got))
    r = run(box, "list", "--limit", "20")
    whole = run(box, "list")
    check("what --limit is for: 20 rows of a 400-message mailbox are 42 lines, not 801",
          r.returncode == 0 and len(r.stdout.splitlines()) == 42 + (
              "owe a reply" in r.stdout)   # the one added line (#96), only when owed rows were cut
          and len(whole.stdout.splitlines()) == 801 and len(r.stdout) * 15 < len(whole.stdout))


# ---------------------------------------------------------------------------
HOSTILE = [
    "", " ", "-", "--", "-x", "--to", "--help-me", "=", ",", ", ,", "a b", "x" * 100_000,
    "café ☃ 日本語", "\U0001f4ec", "‮gnp.exe", "​", "﻿",
    "\x1b[31mred\x1b[0m", "\x07", "a\nb", "a\r\nb", "a\tb", "\udcff", "nan", "inf", "-inf", "-1",
    "0", "1e999", "9" * 5000, "0x10", "1_000", "../../etc/passwd", "/", ".", "%s%n%d", "{0}{x}",
    "$(id)", "`id`", "$HOME", "'; exit 9 #", "\\", '"', "REPLACE_ID", "01ARZ3NDEKTSV4RRFFQ69G5FAV",
    "2030-01-01", "2030-01-01T00:00:00", "9999-12-31T23:59:59-23:59", "0001-01-01T00:00:00+23:59",
    "ASK", "ask,", "open,,held", "all", "ALICE",
]


def test_fuzz(root: Path) -> None:
    """Hostile values in every argument slot of every command. Run in this
    process through `agent_mail.main`, which is what the console script calls:
    an exception that escapes it is the traceback a user would see."""
    print("\nhostile arguments: a traceback is always a bug (section 38 f)")
    sys.path.insert(0, str(HERE))
    import agent_mail

    seed_id = P + "F0"
    lease = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    send = ["send", "--type", "NOTICE", "--from", "alice", "--to", "bob", "--subject", "s",
            "--body", "b"]
    claim = ["send", "--type", "CLAIM", "--from", "alice", "--to", "bob", "--subject", "s",
             "--body", "b", "--expires", lease]
    # command -> (a valid command line, the flags that take a value, positional slots)
    slots: dict[str, tuple[list[str], list[str], int]] = {
        "send": (send, ["--type", "--from", "--to", "--subject", "--reply-to", "--re", "--scope",
                        "--key", "--key-wait", "--supersedes", "--expires", "--body", "--body-file",
                        "--result", "--reason", "--namespace", "--resolved-at", "--falsifier",
                        "--do-not-infer", "--artifact-class", "--claim-currentness",
                        "--evidence-scope", "--fingerprint-head", "--fingerprint-worktree",
                        "--blocked-action", "--blocker", "--not-blocked", "--unblock-condition",
                        "--safe-parallel-work"], 0),
        "claim": (claim, ["--scope", "--expires", "--supersedes", "--key"], 0),
        "list": (["list"], ["--to", "--from", "--type", "--status", "--scope", "--since", "--limit",
                            "--now"], 0),
        "list --json": (["list", "--json"], ["--to", "--from", "--type", "--status", "--scope",
                                             "--since", "--limit", "--now"], 0),
        "inbox": (["inbox", "--to", "bob"], ["--to", "--type", "--since", "--limit", "--now"], 0),
        "inbox --json": (["inbox", "--to", "bob", "--json"], ["--to", "--limit", "--now"], 0),
        "watch": (["watch", "--to", "bob", "--type", "NOTICE", "--timeout", "0"], ["--to", "--type"], 0),
        "digest": (["digest", "--to", "bob"], ["--to", "--type", "--limit", "--ack"], 0),
        "show": (["show", seed_id], ["--now"], 1),
        "show --json": (["show", seed_id, "--json"], ["--now"], 1),
        "verify": (["verify", seed_id], ["--repo"], 1),
        "doctor": (["doctor"], [], 0),
        "status": (["status"], ["--now", "--scope", "--stalled-hours"], 0),
        "status --json": (["status", "--json"], ["--now", "--scope", "--stalled-hours"], 0),
        "canary": (["canary", "--from", "alice", "--to", "bob"], ["--from", "--to", "--hours"], 0),
        "latency": (["latency"], ["--to"], 0),
        "capability": (["capability", "--identity", "alice", "--capability", "push"],
                       ["--identity", "--capability"], 0),
        "ask": (["ask", "--from", "alice", "--to", "bob", "--subject", "s", "--body", "b"],
                ["--from", "--to", "--subject", "--capability", "--body", "--body-file"], 0),
        # init --dir is not fuzzed: hostile values could mkdir outside the temp tree.
        "init": (["init"], [], 0),
        "invite": (["invite"], [], 0),
    }
    covered = {name.split()[0] for name in slots} | {"send"}
    check("control: the table has a row for every command the parser accepts",
          set(commands()) <= covered, f"not covered: {sorted(set(commands()) - covered)}")

    saved_env = dict(os.environ)
    saved_in = sys.stdin
    saved_cwd = os.getcwd()
    runs = 0
    statuses: dict[int, int] = {}
    bad: list[str] = []

    def call(box: Path, argv: list[str], label: str) -> tuple[int, str, str]:
        nonlocal runs
        out, err = io.StringIO(), io.StringIO()
        os.environ["AGENT_MAIL_DIR"] = str(box)
        sys.stdin = io.StringIO("")
        rc: object
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    rc = agent_mail.main(argv)
                except SystemExit as exc:   # the argument parser's own exit
                    rc = exc.code
        except BaseException as exc:   # anything else is the bug this test exists for
            bad.append(f"{label}: {type(exc).__name__}: {str(exc)[:120]}")
            return -1, out.getvalue(), err.getvalue()
        finally:
            sys.stdin = saved_in
        runs += 1
        code = 0 if rc is None else rc
        accepted = (0, 1, 2, 3, 10) if argv and argv[0] == "watch" else (0, 1, 2, 3)
        if not isinstance(code, int) or code not in accepted:
            bad.append(f"{label}: exit status {rc!r}")
            return -1, out.getvalue(), err.getvalue()
        statuses[code] = statuses.get(code, 0) + 1
        if "Traceback (most recent call last)" in err.getvalue() + out.getvalue():
            bad.append(f"{label}: a traceback was printed")
        return code, out.getvalue(), err.getvalue()

    def fresh(name: str) -> Path:
        box = root / "fuzz" / name
        box.mkdir(parents=True)
        hand(box, "F0", "ASK", "alice", "bob", "2030-01-01T09:00:00Z", "seed")
        return box

    try:
        for k in [k for k in os.environ if k.startswith("AGENT_MAIL")]:
            del os.environ[k]
        os.environ["AGENT_MAIL_STATE_DIR"] = str(root / "fuzz-state")
        os.chdir(root)
        n = 0
        for name, (base, flags, positionals) in slots.items():
            box = fresh(f"valid-{n}")
            n += 1
            rc, _, err = call(box, base, f"{name} (valid)")
            if rc not in (0, 2) or (rc == 2 and name != "doctor"):
                bad.append(f"control {name}: the valid command line is exit {rc}: {err[-120:]!r}")
            for flag in flags:
                box = fresh(f"box-{n}")
                n += 1
                for value in HOSTILE:
                    shown = value if len(value) < 24 else value[:20] + "..."
                    call(box, base + [flag, value], f"{name} {flag} {shown!r}")
                    call(box, base + [f"{flag}={value}"], f"{name} {flag}={shown!r}")
            if positionals:
                box = fresh(f"box-{n}")
                n += 1
                for value in HOSTILE:
                    shown = value if len(value) < 24 else value[:20] + "..."
                    argv = [base[0], value] + base[2:]
                    call(box, argv, f"{name} <id>={shown!r}")
                    call(box, [base[0], "--", value] + base[2:], f"{name} -- {shown!r}")
        box = fresh("extra")
        for argv in ([], ["--"], ["-"], [""], ["list", "list"], ["show"], ["show", "a", "b"],
                     ["--version", "list"], ["list", "--json", "--json"], ["LIST"], ["lis"],
                     ["list", "--to"], ["list", "--limit"], ["list", "--limit", "1", "--limit", "2"],
                     ["send"] + ["--subject", "s"] * 50,
                     ["x" * (30_000 if os.name == "nt" else 100_000)]):   # Windows: 32,767 per command line
            call(box, argv, f"argv {argv[:3]!r}")
        for var, values in (("AGENT_MAIL_IDENTITY", HOSTILE), ("AGENT_MAIL_IDEM_WAIT", HOSTILE)):
            for value in values:
                if "\x00" in value or (os.name == "nt" and len(value) > 30_000):   # 32,767-char limit
                    continue
                os.environ[var] = value
                try:
                    shown = value if len(value) < 24 else value[:20] + "..."
                    call(box, ["inbox"], f"{var}={shown!r} inbox")
                    call(box, send + ["--key", "k"], f"{var}={shown!r} send --key")
                finally:
                    del os.environ[var]
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        sys.stdin = saved_in
        os.chdir(saved_cwd)
    check(f"no hostile value in any argument slot of any command escapes as an exception, "
          f"a traceback or an unlisted exit status ({runs} command lines)",
          not bad and runs > 5000, f"{len(bad)} bad of {runs}: " + "; ".join(bad[:6]))
    check("control: the same loop saw commands succeed and commands refuse (exit 0 and exit 2 "
          "both occurred, many times)", statuses.get(0, 0) > 200 and statuses.get(2, 0) > 200,
          repr(statuses))
    # Positive control: plant a defect and the same instrument must report it.
    real, seen = agent_mail.load_messages, len(bad)

    def planted() -> tuple[list, list]:
        raise RuntimeError("planted defect")

    agent_mail.load_messages = planted
    try:
        os.environ["AGENT_MAIL_DIR"] = str(root / "fuzz" / "extra")
        call(root / "fuzz" / "extra", ["list"], "planted")
    finally:
        agent_mail.load_messages = real
        os.environ.clear()
        os.environ.update(saved_env)
    check("control: with a defect planted in the tool, the instrument reports it",
          bad[seen:] == ["planted: RuntimeError: planted defect"], repr(bad[seen:]))

    print("\nhostile bytes and descriptors, as real processes")
    box = fresh("bytes")
    mbox = root / "fuzz"
    undecodable: tuple[tuple[str, list[str | bytes]], ...] = (
        ("show <an undecodable byte>", ["show", b"\xff\xfe"]),
        ("list --to <an undecodable byte>", ["list", "--to", b"a\xffb"]),
        ("list --json --from <an undecodable byte>", ["list", "--json", "--from", b"\xff"]),
        ("list --type <an undecodable byte>", ["list", "--type", b"\xff"]),
        ("send --subject <an undecodable byte>",
         ["send", "--type", "NOTICE", "--from", "alice", "--to", "bob",
          "--subject", b"a\xffb", "--body", "b"]),
        ("send --from <an undecodable byte>",
         ["send", "--type", "NOTICE", "--from", b"\xff", "--to", "bob",
          "--subject", "s", "--body", "b"]))
    # Windows command lines are UTF-16: an undecodable byte cannot reach the process at all.
    for label, bargv in (() if os.name == "nt" else undecodable):
        r = run(box, *bargv)
        check(f"{label}: no traceback, exit 0, 1 or 2",
              r.returncode in (0, 1, 2) and "Traceback" not in r.stderr,
              repr((r.returncode, r.stderr[-200:])))
    for label, value in (("a very long AGENT_MAIL_DIR", "d" * 5000),
                         ("an AGENT_MAIL_DIR in another alphabet", str(mbox / "日本語")),
                         ("an AGENT_MAIL_DIR with a newline", str(mbox / "a\nb"))):
        for argv in (["list"], ["status", "--json"], ["doctor"], ["inbox", "--to", "bob", "--json"]):
            r = run(None, *argv, env={"AGENT_MAIL_DIR": value}, cwd=root)
            if r.returncode != 2 or "Traceback" in r.stderr + r.stdout:
                check(f"{label}: `{' '.join(argv)}` is exit 2 without a traceback", False,
                      repr((r.returncode, r.stderr[-200:])))
                break
        else:
            check(f"{label}: every read-only command is exit 2 without a traceback", True)
    uni = mbox / "café ☃"
    uni.mkdir()
    hand(uni, "G0", "ASK", "alice", "bob", "2030-01-01T09:00:00Z", "seed")
    r = run(uni, "list", "--json", "--now", NOW)
    check("control: a mailbox whose path is not ASCII works, and --json reports the path in ASCII",
          r.returncode == 0 and doc(r).get("mailbox") == str(uni) and r.stdout.isascii(), r.stderr)

    def closed(fd: int, *argv: str) -> subprocess.CompletedProcess[str]:
        keep = {0: subprocess.DEVNULL, 1: subprocess.PIPE, 2: subprocess.PIPE}
        if os.name == "nt":
            # No preexec_fn on Windows, so a descriptor cannot be closed in the child: the
            # nearest thing is one that reads nothing / swallows everything (a weaker check).
            keep[fd] = subprocess.DEVNULL
            return subprocess.run(
                [sys.executable, "-I", TOOL, *argv], stdin=keep.get(0), stdout=keep.get(1),
                stderr=keep.get(2), text=True, env={**BASE_ENV, "AGENT_MAIL_DIR": str(box)},
                timeout=STEP_TIMEOUT)
        del keep[fd]
        return subprocess.run(
            [sys.executable, "-I", TOOL, *argv], stdin=keep.get(0), stdout=keep.get(1),
            stderr=keep.get(2), text=True, env={**BASE_ENV, "AGENT_MAIL_DIR": str(box)},
            timeout=STEP_TIMEOUT, preexec_fn=lambda: os.close(fd))

    for argv in (["list", "--json"], ["inbox", "--to", "bob"], ["show", seed_id, "--json"],
                 ["status"], ["--help"]):
        r = closed(0, *argv)
        check(f"`{' '.join(argv)}` with stdin closed: exit 0, no traceback",
              r.returncode == 0 and r.stderr == "" and bool(r.stdout), repr((r.returncode, r.stderr[-200:])))
        r = closed(1, *argv)
        check(f"`{' '.join(argv)}` with stdout closed: exit 0, nothing on stderr",
            r.returncode == 0 and not r.stderr, repr((r.returncode, r.stderr[:80])))
    r = closed(2, "list", "--limit", "x")
    check("a refusal with stderr closed keeps its exit status and writes nothing to stdout",
          r.returncode == 2 and r.stdout == "", repr((r.returncode, r.stdout)))

    evil = fresh("hostile-content")
    hand(evil, "H0", "NOTICE", "alice", "bob", "2030-01-01T09:00:00Z", "a finding",
         evidence_scope="e" * 5000 + ",../../../../etc/hosts,/dev/null", fingerprint_head="0" * 64,
         fingerprint_worktree="0" * 64, artifact_class="HEAD_OR_WORKTREE")
    r = run(evil, "verify", P + "H0", "--repo", str(evil))
    check("verify of a message whose evidence_scope is hostile: reports, no traceback",
          r.returncode in (0, 1) and "Traceback" not in r.stderr and "id: " in r.stdout,
          repr((r.returncode, r.stderr[-200:])))
    r = run(evil, "verify", P + "H0", "--repo", "r" * 5000)
    check("verify --repo with a path the OS refuses: no traceback",
          r.returncode in (0, 1, 2) and "Traceback" not in r.stderr, repr((r.returncode, r.stderr[-200:])))

    print("\ninputs that are not arguments: the write path (section 38)")
    r = run(None, *send, env={"AGENT_MAIL_DIR": "d" * 5000}, cwd=root)
    check("send with a very long AGENT_MAIL_DIR: NO MAILBOX, not a traceback",
          r.returncode == 2 and "Traceback" not in r.stderr and r.stdout == ""
          and r.stderr.startswith("NO MAILBOX at ") and r.stderr.count("\n") == 1, r.stderr[-120:])
    if can_symlink(root):
        loop = root / "mailbox-symlink-loop"
        loop.symlink_to(loop)
        for cmdline in (send, ("list",), ("status",), ("doctor",)):
            r = run(None, *cmdline, env={"AGENT_MAIL_DIR": str(loop)}, cwd=root)
            check(f"{cmdline[0]} with AGENT_MAIL_DIR a symlink loop: NO MAILBOX, exit 2, no traceback "
                  "(`send` used to end in RuntimeError, exit 1)",
                  r.returncode == 2 and "Traceback" not in r.stderr
                  and (f"NO MAILBOX at {loop}" in r.stderr
                       or (cmdline[0] == "doctor" and "store: MISSING" in r.stdout)), r.stderr[-160:])
    else:
        print("  SKIP  AGENT_MAIL_DIR a symlink loop (no symlink privilege)")
    for cmdline in (send, ("list",), ("status",), ("doctor",)):
        r = run(None, *cmdline, env={"AGENT_MAIL_DIR": "~no-such-user-zz/mail"}, cwd=root)
        check(f"{cmdline[0]} with AGENT_MAIL_DIR=~<a user nobody has>: exit 2 and no traceback "
              "(it used to end in RuntimeError, exit 1)",
              r.returncode == 2 and "Traceback" not in r.stderr and "RuntimeError" not in r.stderr
              # Windows' expanduser turns ~name into a sibling of the profile directory instead
              and (os.name == "nt" or "~no-such-user-zz/mail" in r.stdout + r.stderr), r.stderr[-160:])
    r = run(None, "list", env={"AGENT_MAIL_PROJECT": "d" * 5000}, cwd=root)
    check("a very long AGENT_MAIL_PROJECT with no AGENT_MAIL_DIR: NO MAILBOX, not a traceback",
          r.returncode == 2 and "Traceback" not in r.stderr and r.stdout == ""
          and r.stderr.startswith("NO MAILBOX at "), r.stderr[-120:])
    r = closed(0, *send[:-2])
    check("send with stdin closed and no body: a refusal, not a traceback",
          r.returncode == 2 and "Traceback" not in r.stderr, r.stderr[-160:])
    r = closed(0, *send[:-2], "--body-file", "-")
    check("send --body-file - with stdin closed: a refusal, not a traceback",
          r.returncode == 2 and "Traceback" not in r.stderr, r.stderr[-160:])
    p = subprocess.run([sys.executable, "-I", TOOL, *send[:-2], "--body-file", "-"], input=b"x\xff",
                       capture_output=True, env={**BASE_ENV, "AGENT_MAIL_DIR": str(box)},
                       timeout=STEP_TIMEOUT)
    check("send --body-file - given bytes that are not UTF-8: one line, exit 2, no traceback",
          p.returncode == 2 and b"Traceback" not in p.stderr and p.stdout == b""
          and p.stderr.startswith(b"cannot read the body from stdin: ")
          and p.stderr.count(b"\n") == 1, repr(p.stderr[-160:]))
    base = [sys.executable, "-I", TOOL, *send[:-2]]
    env = {**BASE_ENV, "AGENT_MAIL_DIR": str(box)}
    for label, data in (("a truncated sequence", "café".encode()[:-1]),
                        ("Latin-1 text", "café".encode("latin-1")),
                        ("an overlong form", b"\xc0\x80")):
        for how, extra in (("--body-file -", ["--body-file", "-"]), ("piped, no flag", [])):
            q = subprocess.run(base + extra, input=b"ok " + data, capture_output=True, env=env,
                               timeout=STEP_TIMEOUT)
            check(f"stdin holding {label} ({how}) is refused, exit 2, nothing stored",
                  q.returncode == 2 and q.stderr.startswith(b"cannot read the body from stdin: ")
                  and b"Traceback" not in q.stderr and q.stdout == b"", repr(q.stderr[-120:]))
    before = {f for f in box.rglob("*") if f.is_file()}
    text = "café ☃ \U0001F600\r\nline2\rline3\n"
    q = subprocess.run(base + ["--body-file", "-"], input=text.encode(), capture_output=True,
                       env=env, timeout=STEP_TIMEOUT)
    stored = b"".join(f.read_bytes() for f in box.rglob("*") if f.is_file() and f not in before)
    check("valid UTF-8 on stdin is stored as the same characters, newlines translated",
          q.returncode == 0 and "café ☃ \U0001F600\nline2\nline3".encode() in stored,
          repr((q.returncode, q.stderr[-120:])))
    # in process: the caller's own stdin is neither closed nor detached afterwards
    saved = sys.stdin
    try:
        for fed in (io.TextIOWrapper(io.BytesIO(b"x\xff"), encoding="latin-1"),
                    io.TextIOWrapper(io.BytesIO(b"ok"), encoding="latin-1"),
                    io.StringIO("ok")):
            sys.stdin = fed
            ns = argparse.Namespace(body_file="-", body=None)
            with contextlib.redirect_stderr(io.StringIO()):
                got = agent_mail.resolve_body(ns)
            usable = not fed.closed
            if hasattr(fed, "buffer"):
                usable = usable and not fed.buffer.closed   # .buffer raises if detached
            check(f"in-process stdin ({type(fed).__name__}) stays open and attached; got {got!r}",
                  usable and got in (None, "ok"))
    finally:
        sys.stdin = saved


def test_participants_not_utf8(root: Path) -> None:
    print("\na PARTICIPANTS.md that is not UTF-8: one line, exit 2, never a traceback")
    box = root / "participants-latin1"
    box.mkdir()
    table = "| Identity | can |\n|---|---|\n| bob | push caf\u00e9 |\n\n## Aliases\n"
    (box / "PARTICIPANTS.md").write_bytes(table.encode("latin-1"))    # 0xe9: not UTF-8
    hand(box, "P0", "ASK", "alice", "bob", "2030-01-01T09:00:00Z", "a real question")
    send = ("send", "--type", "NOTICE", "--from", "alice", "--to", "bob", "--subject", "s",
            "--body", "b")
    cases = {
        "send": send, "list": ("list",), "list --json": ("list", "--json"),
        "inbox": ("inbox", "--to", "bob"), "inbox --json": ("inbox", "--to", "bob", "--json"),
        "ask": ("ask", "--from", "alice", "--to", "bob", "--subject", "q", "--body", "b"),
        "ask --capability": ("ask", "--from", "alice", "--to", "bob", "--subject", "q",
                             "--body", "b", "--capability", "push"),
        "capability": ("capability", "--identity", "bob", "--capability", "push"),
    }
    before = snapshot(box)
    for name, argv in cases.items():
        r = run(box, *argv)
        lines = r.stderr.splitlines()
        check(f"{name}: exit 2, nothing on stdout, one line naming the file and UTF-8",
              r.returncode == 2 and r.stdout == "" and len(lines) == 1
              and "PARTICIPANTS.md" in lines[0] and "not UTF-8" in lines[0]
              and "Traceback" not in r.stderr, f"rc={r.returncode} {r.stdout!r} {r.stderr[-300:]!r}")
    check("...and nothing was written to the mailbox", snapshot(box) == before)
    (box / "PARTICIPANTS.md").write_text(table, encoding="utf-8")       # positive control
    r = run(box, "list")
    check("control: the same table saved as UTF-8 lists the ASK, exit 0",
          r.returncode == 0 and "a real question" in r.stdout, r.stderr[-200:])
    r = run(box, "capability", "--identity", "bob", "--capability", "push")
    check("control: ...and capability answers from it", (r.returncode, r.stdout) == (0, "can\n"),
          r.stdout + r.stderr)
    r = run(box, *send)
    check("control: ...and send writes", r.returncode == 0 and "wrote " in r.stdout, r.stderr)


def test_participants_table(root: Path) -> None:
    print("\nPARTICIPANTS.md edited by hand: duplicate rows, a duplicated alias, an alias that is also an identity")
    box = root / "participants-table"
    box.mkdir()
    ids = "| Identity | can | cannot |\n|---|---|---|\n| `a` | | |\n| `bob` | | |\n| `c1` | | |\n| `c2` | | |\n"

    def table(extra: str) -> None:
        (box / "PARTICIPANTS.md").write_text(ids + extra, encoding="utf-8")

    def send(to: str, subject: str) -> subprocess.CompletedProcess[str]:
        return run(box, "send", "--type", "NOTICE", "--from", "a", "--to", to, "--subject", subject,
                   "--body", "b")

    def sees(who: str, subject: str) -> bool:
        return subject in run(box, "list", "--to", who).stdout

    table("\n## Aliases\n\n| Alias | Writers |\n|---|---|\n| `team` | `c1` |\n| `team` | `c2` |\n")
    r = send("team", "dup-alias")
    check("an alias with two rows reaches the writers of both (the second used to replace the first, "
          "so c1 silently got nothing)",
          r.returncode == 0 and r.stdout.count("wrote ") == 2 and sees("c1", "dup-alias")
          and sees("c2", "dup-alias"), r.stdout + r.stderr)
    table("\n## Aliases\n\n| Alias | Writers |\n|---|---|\n| `team` | `c1`, `c1` |\n")
    r = send("team", "twice")
    check("control: a writer named twice in one row is one recipient, one copy",
          r.returncode == 0 and r.stdout.count("wrote ") == 1, r.stdout + r.stderr)

    table("\n## Aliases\n\n| Alias | Writers |\n|---|---|\n| `bob` | `c1`, `c2` |\n")
    r = send("bob", "collide")
    check("an alias that is also an Identity row (section 27 forbids it): the send still fans out, exit 0, "
          "and one stderr line says bob itself receives nothing",
          r.returncode == 0 and r.stdout.count("wrote ") == 2 and r.stderr.startswith("warning: --to 'bob'")
          and "alias and an Identity row" in r.stderr and len(r.stderr.splitlines()) == 1, r.stdout + r.stderr)
    table("\n## Aliases\n\n| Alias | Writers |\n|---|---|\n| `team` | `c1`, `c2` |\n")
    r = send("team", "fine")
    check("control: an alias that is not an Identity row warns about nothing",
          r.returncode == 0 and r.stderr == "", r.stderr)
    r = send("alias", "word")
    check("the Aliases table's own header word is not an identity: sending to it is a warned typo",
          r.returncode == 0 and r.stderr.startswith("warning: --to 'alias'")
          and "(Known: a, bob, c1, c2.)" in r.stderr, r.stderr)
    r = run(box, "capability", "--identity", "team", "--capability", "read")
    check("...and an alias has no capability row of its own", (r.returncode, r.stdout) == (0, "CANNOT_VERIFY\n"),
          r.stdout + r.stderr)

    (box / "PARTICIPANTS.md").write_text(
        "| Identity | can | cannot |\n|---|---|---|\n| `x` | review | |\n| `X` | | review |\n", encoding="utf-8")
    r = run(box, "capability", "--identity", "x", "--capability", "review")
    check("two rows for one identity, one saying can and one cannot: cannot, whichever comes first",
          (r.returncode, r.stdout) == (0, "cannot\n"), r.stdout + r.stderr)
    (box / "PARTICIPANTS.md").write_text(
        "| Identity | can | cannot |\n|---|---|---|\n| `x` | | review |\n| `x` | review, ro | |\n", encoding="utf-8")
    r = run(box, "capability", "--identity", "x", "--capability", "review")
    r2 = run(box, "capability", "--identity", "x", "--capability", "ro")
    check("...and each row's other capabilities still count (the later row no longer erases the earlier)",
          r.stdout == "cannot\n" and r2.stdout == "can\n", r.stdout + r2.stdout)


def test_visibility(root: Path) -> None:
    print("\na mistyped recipient and a dead pickup are visible (section 41)")
    box = root / "visibility-box"
    box.mkdir()
    table = "| Identity | can | cannot |\n|---|---|---|\n| agent-a | read | push |\n| agent-b | read | push |\n"
    (box / "PARTICIPANTS.md").write_text(table, encoding="utf-8")

    def send(to: str, where: Path = box) -> subprocess.CompletedProcess[str]:
        return run(where, "send", "--type", "NOTICE", "--from", "agent-a", "--to", to,
                   "--subject", "s", "--body", "b")

    r = send("agent_b")
    warn = r.stderr.splitlines()
    check("send --to <typo>: still exit 0, the message is filed, stdout is unchanged",
          r.returncode == 0 and r.stdout.startswith("wrote ") and "\nid: " in r.stdout
          and len(list(box.glob("*-s.md"))) == 1, f"{r.returncode} {r.stdout!r} {r.stderr!r}")
    check("...and exactly one stderr line says nobody may read it and names the near match",
          len(warn) == 1 and warn[0].startswith("warning: --to 'agent_b'")
          and "nobody by that name" in warn[0] and "Did you mean 'agent-b'" in warn[0], r.stderr)
    r = send("agent-b")
    check("control: a name that has a row warns about nothing", r.returncode == 0 and r.stderr == "",
          r.stderr)
    r = send("AGENT-B")
    check("control: the row is matched case-insensitively", r.returncode == 0 and r.stderr == "",
          r.stderr)
    r = send("all")
    check("`all` is not a typo, but it is not an identity either: exit 0, filed, and one stderr line "
          "says no pickup shows it to anyone (a broadcast word reaches nobody)",
          r.returncode == 0 and r.stdout.startswith("wrote ") and len(r.stderr.splitlines()) == 1
          and r.stderr.startswith("warning: --to 'all' is a broadcast word") and "Did you mean" not in r.stderr,
          r.stderr)
    exp = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def claim_as(who: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", TOOL, "send", "--type", "CLAIM", "--from", who, "--to", "all",
             "--subject", f"claim by {who}", "--body", "b", "--scope", "billing/client.py",
             "--expires", exp],
            capture_output=True, text=True, env={**os.environ, "AGENT_MAIL_DIR": str(box)}, timeout=60)

    first, second = claim_as("agent-a"), claim_as("agent-b")
    check("control: a CLAIM to `all` is not warned about (its effect is the scope lock, not an "
          "inbox), and the lease does hold against a second claimant",
          first.returncode == 0 and first.stderr == "" and second.returncode != 0
          and "already held by agent-a" in second.stderr, first.stderr + second.stderr)
    every = send("everything")
    hook_out = subprocess.run(
        [sys.executable, "-I", str(HERE / "hooks" / "agent_mail_check.py")], capture_output=True,
        text=True, env={**os.environ, "AGENT_MAIL_DIR": str(box), "AGENT_MAIL_IDENTITY": "agent-b"},
        timeout=60)
    check("control: the warning is true: agent-b's pickup hook shows the two messages addressed to "
          "its name and nothing for the ones sent to `all` and `everything`",
          every.stderr.startswith("warning: --to 'everything' is a broadcast word")
          and hook_out.stdout.count("NOTICE from agent-a") == 2, hook_out.stdout)
    bare = root / "visibility-bare"
    bare.mkdir()
    r = send("anyone-at-all", bare)
    check("control: a mailbox with no PARTICIPANTS.md has nothing to compare with, so no warning",
          r.returncode == 0 and r.stderr == "", r.stderr)

    proj = root / "visibility-project"
    (proj / ".git").mkdir(parents=True)
    cmd = ('python3 \\"$CLAUDE_PROJECT_DIR/tools/agent-postbox/hooks/agent_mail_check.py\\" || true')
    settings = ('{"theme": "dark", "hooks": {"UserPromptSubmit": [{"hooks": '
                '[{"type": "command", "command": "' + cmd + '"}]}]}}')

    def doctor(env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return run(box, "doctor", cwd=proj, env=env)

    base = doctor()
    check("doctor with no hook: says none is registered and that pickup is poll, informational",
          "pickup_hook: none registered (pickup is poll" in base.stdout, base.stdout[-300:])
    check("doctor with no identity: says UNSET and why it matters",
          "AGENT_MAIL_IDENTITY: UNSET in this shell" in base.stdout and "empty inbox" in base.stdout,
          base.stdout[-300:])
    (proj / ".claude").mkdir()
    (proj / ".claude" / "settings.json").write_text(settings, encoding="utf-8")
    r = doctor({"AGENT_MAIL_IDENTITY": "Agent-B"})
    check("doctor with the hook registered but its script missing: says MISSING and where",
          "pickup_hook: registered" in r.stdout
          and "script is MISSING at tools/agent-postbox/hooks/agent_mail_check.py" in r.stdout,
          r.stdout[-400:])
    check("...and prints the identity it will use", "AGENT_MAIL_IDENTITY: 'agent-b'" in r.stdout)
    script = proj / "tools" / "agent-postbox" / "hooks" / "agent_mail_check.py"
    script.parent.mkdir(parents=True)
    script.write_text("# stand-in\n", encoding="utf-8")
    r = doctor()
    check("control: with the script present it says so",
          "script present at tools/agent-postbox/hooks/agent_mail_check.py" in r.stdout
          and "script is MISSING" not in r.stdout, r.stdout[-400:])
    (proj / ".claude" / "settings.json").write_text("{not json", encoding="utf-8")
    r = doctor()
    check("an unparseable settings file: UNREADABLE, never a traceback",
          "settings.json is UNREADABLE" in r.stdout and "Traceback" not in r.stderr, r.stdout[-300:])
    check("the exit status does not depend on any of this (same as with no hook at all)",
          r.returncode == base.returncode, f"{r.returncode} vs {base.returncode}")


def test_keyed_retry_of_quarantined_original(root: Path) -> None:
    """A keyed retry whose landed original is quarantined is refused (exit 2), not reported as a
    duplicate of mail nobody will ever be shown (PROTOCOL.md section 31)."""
    box = root / "kq"
    box.mkdir()
    argv = ("send", "--type", "ASK", "--from", "alice", "--to", "bob", "--subject", "do it",
            "--body", "please", "--key", "k1")
    first = run(box, *argv)
    landed = sorted(box.glob("*.md"))
    mid = first.stdout.split("id:")[-1].strip().split()[0] if "id:" in first.stdout else ""
    check("setup: the keyed send lands one message", first.returncode == 0 and len(landed) == 1
          and mid != "", repr((first.returncode, first.stdout, first.stderr)))
    control = run(box, *argv)
    check("control: a retry of an intact original is still `duplicate of`, exit 0",
          control.returncode == 0 and control.stdout.startswith("duplicate of ")
          and len(list(box.glob("*.md"))) == 1, repr((control.returncode, control.stdout)))
    path = landed[0]
    good = path.read_text(encoding="utf-8")
    marker = next(box.glob(".idem.*"))
    marker_before = marker.read_bytes()
    for what, damaged in (
            ("loses its from:", "\n".join(ln for ln in good.split("\n") if not ln.startswith("from:"))),
            ("is truncated before the closing ---", good.split("\n---\n")[0]),
            ("has an unknown type", good.replace("type: ASK", "type: WHATEVER", 1))):
        path.write_text(damaged, encoding="utf-8")
        r = run(box, *argv)
        check(f"a retry whose original {what} exits 2 and says quarantined, not `duplicate of`",
              r.returncode == 2 and "quarantined" in r.stderr and "duplicate of" not in r.stdout
              and mid in r.stderr, repr((r.returncode, r.stdout, r.stderr)))
        check(f"...and writes nothing: one file, same bytes, same marker ({what})",
              list(box.glob("*.md")) == [path] and path.read_text(encoding="utf-8") == damaged
              and marker.read_bytes() == marker_before
              and not any(p.name.startswith(".tmp") for p in box.iterdir()),
              repr(sorted(p.name for p in box.iterdir())))
    path.write_text(good, encoding="utf-8")
    again = run(box, *argv)
    check("once the original is repaired the same key answers `duplicate of` again",
          again.returncode == 0 and again.stdout.startswith("duplicate of "),
          repr((again.returncode, again.stdout, again.stderr)))


def test_keyed_retry_recovers_from_the_header(root: Path) -> None:
    """A keyed retry whose marker is gone or damaged finds the message it already published by
    that message's own `idem:` header, and publishes nothing a second time (PROTOCOL.md section 31)."""
    argv = ("send", "--type", "ASK", "--from", "alice", "--to", "bob", "--subject", "do it",
            "--body", "please", "--key", "k1")

    def fresh(name: str) -> tuple[Path, str]:
        b = root / f"hr-{name}"
        b.mkdir()
        first = run(b, *argv)
        mid = first.stdout.split("id:")[-1].split()[0] if first.returncode == 0 else ""
        return b, mid

    for what, damage in (("deleted", lambda m: m.unlink()),
                         ("emptied", lambda m: m.write_bytes(b"")),
                         ("garbage", lambda m: m.write_bytes(b"\x00\xffnot a marker\n")),
                         ("truncated", lambda m: m.write_bytes(m.read_bytes()[:30]))):
        b, mid = fresh(what)
        damage(next(b.glob(".idem.*")))
        r = run(b, *argv)
        check(f"marker {what}: the retry is a duplicate of the message already published",
              r.returncode == 0 and r.stdout.startswith(f"duplicate of {mid}")
              and len(list(b.glob("*.md"))) == 1, repr((r.returncode, r.stdout, r.stderr)))
        again = run(b, *argv)
        check(f"marker {what}: and so is every later retry (one file, one open ASK)",
              again.returncode == 0 and len(list(b.glob("*.md"))) == 1
              and doc(run(b, "status", "--json"))["asks"]["open"] == 1, repr(again.stdout))

    b, mid = fresh("scope")
    next(b.glob(".idem.*")).unlink()
    other = run(b, "send", "--type", "ASK", "--from", "carol", "--to", "bob", "--subject", "do it",
                "--body", "please", "--key", "k1")
    check("the same key from another sender is its own send, not a duplicate",
          other.returncode == 0 and other.stdout.startswith("wrote") and len(list(b.glob("*.md"))) == 2,
          repr((other.returncode, other.stdout, other.stderr)))
    near = run(b, *argv[:-1], "k10")
    check("a key that only starts like the original ('k10' vs 'k1') matches nothing",
          near.returncode == 0 and near.stdout.startswith("wrote"), repr((near.returncode, near.stdout)))

    b, mid = fresh("content")
    next(b.glob(".idem.*")).unlink()
    r = run(b, *argv[:-3], "different", "--key", "k1")
    check("marker gone, same key, different content: refused as a present marker would (exit 2)",
          r.returncode == 2 and "different content" in r.stderr and len(list(b.glob("*.md"))) == 1,
          repr((r.returncode, r.stderr)))

    b, mid = fresh("twin")
    next(b.glob(".idem.*")).unlink()
    src = next(b.glob("*.md"))
    twin_id = "01ARZ3NDEKTSV4RRFFQ69G5FA2"
    (b / f"{twin_id}-do-it.md").write_text(src.read_text(encoding="utf-8").replace(mid, twin_id),
                                           encoding="utf-8")
    before = snapshot(b)
    r = run(b, *argv)
    check("two messages carry the key: exit 2, both named, nothing written, none chosen",
          r.returncode == 2 and mid in r.stderr and twin_id in r.stderr
          and "duplicate of" not in r.stdout and snapshot(b) == before
          and not list(b.glob(".idem.*")), repr((r.returncode, r.stdout, r.stderr)))

    b, mid = fresh("quarantined")
    next(b.glob(".idem.*")).unlink()
    src = next(b.glob("*.md"))
    src.write_text(src.read_text(encoding="utf-8").replace("type: ASK", "type: WHAT"), encoding="utf-8")
    before = snapshot(b)
    r = run(b, *argv)
    check("the original is quarantined and the marker is gone: exit 2, never `duplicate of`, file untouched",
          r.returncode == 2 and "quarantined" in r.stderr and "duplicate of" not in r.stdout
          and snapshot(b) == before, repr((r.returncode, r.stdout, r.stderr)))

    b, mid = fresh("header")
    next(b.glob(".idem.*")).unlink()
    src = next(b.glob("*.md"))
    src.write_text(src.read_text(encoding="utf-8").replace(f"id: {mid}", "id: 01ARZ3NDEKTSV4RRFFQ69G5FA9"),
                   encoding="utf-8")
    r = run(b, *argv)
    check("a file whose `id:` disagrees with its name is no evidence: the retry publishes (as before)",
          r.returncode == 0 and r.stdout.startswith("wrote"), repr((r.returncode, r.stdout, r.stderr)))

    if can_symlink(root):
        b = root / "hr-link"
        b.mkdir()
        outside = root / "hr-outside"
        outside.mkdir()
        first = run(b, *argv)
        mid = first.stdout.split("id:")[-1].split()[0]
        src = next(b.glob("*.md"))
        (outside / "x.md").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        src.unlink()
        next(b.glob(".idem.*")).unlink()
        (b / f"{mid}-link.md").symlink_to(outside / "x.md")
        r = run(b, *argv)
        check("a symlink out of the mailbox is never followed as the original: the retry publishes",
              r.returncode == 0 and r.stdout.startswith("wrote"), repr((r.returncode, r.stdout, r.stderr)))
    else:
        print("  SKIP  a symlink out of the mailbox is never followed as the original (no symlink privilege)")

    if hasattr(os, "mkfifo"):
        b, mid = fresh("fifo")
        next(b.glob(".idem.*")).unlink()
        os.mkfifo(b / "01ARZ3NDEKTSV4RRFFQ69G5FB1-fifo.md")
        r = run(b, *argv)
        check("a FIFO named like a message is never opened (no hang) and the real original is still found",
              r.returncode == 0 and r.stdout.startswith(f"duplicate of {mid}"),
              repr((r.returncode, r.stdout, r.stderr)))
    else:
        print("  SKIP  a FIFO named like a message is never opened (no FIFOs on this platform)")

    b, mid = fresh("race")
    next(b.glob(".idem.*")).unlink()
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as pool:
        outs = list(pool.map(lambda _: run(b, *argv), range(8)))
    check("8 concurrent retries after marker loss leave exactly one message and publish none",
          len(list(b.glob("*.md"))) == 1
          and all(o.returncode in (0, 3) for o in outs)
          and any(o.stdout.startswith(f"duplicate of {mid}") for o in outs),
          repr([(o.returncode, o.stdout.strip()[:40]) for o in outs]))

    b, mid = fresh("window")
    next(b.glob(".idem.*")).unlink()
    for i in range(70):
        hand(b, f"W{i:03d}", "NOTICE", "zed", "all", "2030-01-01T00:00:00Z", f"n{i}",
             mid="01ZZZZZZZZZZZZZZZZZZZZ" + f"{i:04d}")
    r = run(b, *argv)
    check("only the newest 64 messages are read: an original buried deeper is not found (bounded; as before)",
          r.returncode == 0 and r.stdout.startswith("wrote"), repr((r.returncode, r.stdout, r.stderr)))


def test_answer_from_third_party(root: Path) -> None:
    """A bare ANSWER from someone the ASK was not addressed to is reported, never undone
    (PROTOCOL.md section 45)."""
    box = root / "a3p"
    box.mkdir()
    hand(box, "T1", "ASK", "alice", "bob", "2030-01-01T09:00:00Z", "who owns billing?")
    hand(box, "T2", "ASK", "alice", "bob", "2030-01-01T09:01:00Z", "who owns retry?")
    hand(box, "T3", "ANSWER", "carol", "alice", "2030-01-01T09:05:00Z", "re: billing",
         reply_to=P + "T1")                       # bare, from a third party
    hand(box, "T4", "ANSWER", "bob", "alice", "2030-01-01T09:06:00Z", "re: retry",
         reply_to=P + "T2")                       # bare, from the addressee
    hand(box, "T5", "ANSWER", "carol", "alice", "2030-01-01T09:07:00Z", "re: nothing",
         reply_to=P + "NOSUCH")                   # cites no ASK here: nothing to flag
    before = snapshot(box)
    sj = doc(run(box, "status", "--json", "--now", "2030-01-02T00:00:00Z"))
    check("a bare ANSWER from a non-addressee is counted once; the addressee's and a dangling one are not",
          sj.get("problems", [])[-1:] == [{"code": "ANSWER_FROM_THIRD_PARTY", "count": 1}]
          and sum(q["code"] == "ANSWER_FROM_THIRD_PARTY" for q in sj.get("problems", [])) == 1,
          repr(sj.get("problems")))
    check("the ASK it answered is still closed: the flag changes no status",
          sj["asks"]["open"] == 0, repr(sj.get("asks")))
    txt = run(box, "status", "--now", "2030-01-02T00:00:00Z").stdout
    check("text status names reason, ask, answer and sender, with no result column value",
          f"ANSWER_FROM_THIRD_PARTY  {P}T1  {P}T3  carol  -" in txt and f"{P}T4" not in
          "".join(ln for ln in txt.splitlines() if "ANSWER_FROM_THIRD_PARTY" in ln), txt[-400:])
    check("status stays read-only", snapshot(box) == before)


def test_citation_from_third_party(root: Path) -> None:
    """Any citation closes an ASK; from a party to neither side it is reported too, whatever the
    type (PROTOCOL.md section 45). Closing is unchanged: only the report is new."""
    box = root / "c3p"
    box.mkdir()
    for n, (typ, extra) in enumerate([
            ("ANSWER", {}), ("NOTICE", {}), ("DISPUTE", {}), ("ASK", {}),
            ("CLAIM", {"scope": "x", "expires": "2030-01-01T10:00:00Z"})], start=1):
        hand(box, f"Q{n}", "ASK", "alice", "bob", f"2030-01-01T09:0{n}:00Z", f"question {n}")
        hand(box, f"R{n}", typ, "carol", "alice", f"2030-01-01T09:1{n}:00Z", f"third {typ}",
             reply_to=P + f"Q{n}", **extra)
    hand(box, "Q6", "ASK", "alice", "bob", "2030-01-01T09:06:00Z", "question 6")
    hand(box, "R6", "NOTICE", "bob", "alice", "2030-01-01T09:16:00Z", "addressee",
         reply_to=P + "Q6")                        # the addressee: normal closure
    hand(box, "Q7", "ASK", "alice", "bob", "2030-01-01T09:07:00Z", "question 7")
    hand(box, "R7", "NOTICE", "alice", "bob", "2030-01-01T09:17:00Z", "never mind",
         reply_to=P + "Q7")                        # the asker withdrawing: not a third party
    hand(box, "R8", "NOTICE", "carol", "alice", "2030-01-01T09:18:00Z", "dangling",
         reply_to=P + "NOSUCH")                    # cites no ASK here: nothing to flag
    before = snapshot(box)
    sj = doc(run(box, "status", "--json", "--now", "2030-01-02T00:00:00Z"))
    check("one row per non-addressee citation, any type; ANSWER keeps its own code",
          {q["code"]: q["count"] for q in sj["problems"]
           if q["code"].endswith("_FROM_THIRD_PARTY")}
          == {"ANSWER_FROM_THIRD_PARTY": 1, "CITATION_FROM_THIRD_PARTY": 4}, repr(sj["problems"]))
    check("every one of them still closed its ASK: the flag changes no status (only R4, itself an "
          "ASK to alice, is open)",
          sj["asks"]["open"] == 1 and sj["asks"]["oldest_open_id"] == P + "R4", repr(sj["asks"]))
    txt = run(box, "status", "--now", "2030-01-02T00:00:00Z").stdout
    rows = [ln for ln in txt.splitlines() if ln.startswith("  CITATION_FROM_THIRD_PARTY")]
    check("text status names reason, ask, citing message and sender",
          f"CITATION_FROM_THIRD_PARTY  {P}Q2  {P}R2  carol  -" in "\n".join(rows)
          and len(rows) == 4 and not any(P + t in ln for ln in rows for t in ("Q6", "Q7", "R6", "R7", "R8")),
          txt[-600:])
    check("status stays read-only: no stored message changed", snapshot(box) == before)
    r = run(box, "inbox", "--to", "bob", "--exit-code", "--now", "2030-01-02T00:00:00Z")
    check("inbox --exit-code for bob: nothing owed, exit 0 (closure unchanged)",
          r.returncode == 0, f"{r.returncode} {r.stdout[-200:]}")
    r = run(box, "inbox", "--to", "alice", "--exit-code", "--now", "2030-01-02T00:00:00Z")
    check("inbox --exit-code for alice: R4 is owed, exit 10 (unchanged)",
          r.returncode == 10, f"{r.returncode} {r.stdout[-200:]}")


def test_alias_mail_undelivered(root: Path) -> None:
    """Mail filed to an alias before it was declared is reported (PROTOCOL.md section 46)."""
    box = root / "amu"
    box.mkdir()
    NOW = "2030-01-02T00:00:00Z"
    hand(box, "W1", "ASK", "alice", "crew", "2030-01-01T09:00:00Z", "who owns billing?")
    hand(box, "W2", "NOTICE", "alice", "bob", "2030-01-01T09:01:00Z", "addressed to a writer")
    before_decl = doc(run(box, "status", "--json", "--now", NOW))
    check("no alias declared: nothing is reported (an undeclared alias is an ordinary name)",
          all(q["code"] != "ALIAS_MAIL_UNDELIVERED" for q in before_decl.get("problems", [])),
          repr(before_decl.get("problems")))
    (box / "PARTICIPANTS.md").write_text(
        "## Aliases\n\n| Alias | Writers |\n|---|---|\n| `crew` | `bob`, `carol` |\n",
        encoding="utf-8")
    hand(box, "W3", "ASK", "alice", "bob", "2030-01-01T09:02:00Z", "a copy filed after the alias")
    snap = snapshot(box)
    sj = doc(run(box, "status", "--json", "--now", NOW))
    check("once declared, the one live message filed to it earlier is counted, nothing else",
          [q for q in sj.get("problems", []) if q["code"] == "ALIAS_MAIL_UNDELIVERED"]
          == [{"code": "ALIAS_MAIL_UNDELIVERED", "count": 1}], repr(sj.get("problems")))
    dr = run(box, "doctor").stdout
    check("doctor names it by id and alias, with the way out",
          "alias_mail_undelivered: 1" in dr and f"{P}W1 (to crew)" in dr and "re-send" in dr, dr[-500:])
    hand(box, "W4", "ANSWER", "bob", "alice", "2030-01-01T09:10:00Z", "re: billing", reply_to=P + "W1")
    sj = doc(run(box, "status", "--json", "--now", NOW))
    check("an ASK that was answered is no longer live, so it is no longer reported",
          all(q["code"] != "ALIAS_MAIL_UNDELIVERED" for q in sj.get("problems", [])),
          repr(sj.get("problems")))
    check("status and doctor wrote nothing", all(snapshot(box).get(k) == v for k, v in snap.items()))


def test_fanout_holds(root: Path) -> None:
    """One alias fan-out is one hold, not one per writer (PROTOCOL.md section 47)."""
    box = root / "holds"
    box.mkdir()
    NOW = "2030-01-01T10:00:00Z"
    EXP = "2030-01-01T20:00:00Z"
    plain = doc(run(box, "status", "--json", "--now", NOW))
    check("an empty mailbox has no holds key (output as before)", "holds" not in plain, repr(plain.keys()))
    for n, to in (("H1", "bob"), ("H2", "carol")):   # the two copies of one fan-out to `crew`
        hand(box, n, "CLAIM", "alice", to, "2030-01-01T09:00:00Z", "hold", scope="file:x.py", expires=EXP)
    hand(box, "H3", "CLAIM", "alice", "bob", "2030-01-01T09:01:00Z", "other", scope="file:y.py", expires=EXP)
    hand(box, "H4", "CLAIM", "dave", "bob", "2030-01-01T09:02:00Z", "unscoped", expires=EXP)
    hand(box, "H5", "CLAIM", "dave", "carol", "2030-01-01T09:02:00Z", "unscoped too", expires=EXP)
    snap = snapshot(box)
    sj = doc(run(box, "status", "--json", "--now", NOW))
    check("five held messages are four holds: the two copies are one, unscoped claims are never merged",
          sj.get("claims", {}).get("held") == 5 and sj.get("holds") == 4
          and len(sj.get("claims_held", [])) == 5, repr((sj.get("claims"), sj.get("holds"))))
    txt = run(box, "status", "--now", NOW).stdout
    check("text status says so beside the count", "held=5" in txt and "(4 holds: " in txt, txt[:300])
    only = doc(run(box, "status", "--json", "--now", NOW, "--scope", "file:x.py"))
    check("--scope keeps the count over the whole mailbox, as claims does",
          only.get("holds") == 4 and len(only.get("claims_held", [])) == 2, repr(only.get("holds")))
    check("status wrote nothing", snapshot(box) == snap)


def test_silent_recipient(root: Path) -> None:
    """A name that was asked, has not answered and never wrote is reported (PROTOCOL.md section 48)."""
    box = root / "silent"
    box.mkdir()
    LATE, EARLY = "2030-01-05T00:00:00Z", "2030-01-01T10:00:00Z"   # 86 h, then 14 h after the ASKs
    hand(box, "S1", "ASK", "alice", "ghost", "2030-01-01T09:00:00Z", "are you there?")
    hand(box, "S2", "ASK", "alice", "bob", "2030-01-01T09:01:00Z", "and you?")
    hand(box, "S3", "ASK", "alice", "late", "2030-01-04T20:00:00Z", "asked an hour before LATE")
    hand(box, "S4", "ASK", "alice", "gone", "2030-01-01T09:02:00Z", "answered by someone else")
    hand(box, "S5", "ANSWER", "carol", "alice", "2030-01-01T09:03:00Z", "re", reply_to=P + "S4")
    hand(box, "S6", "NOTICE", "bob", "alice", "2030-01-01T09:04:00Z", "bob has written")
    snap = snapshot(box)

    def silent(now: str) -> list[dict]:
        return [q for q in doc(run(box, "status", "--json", "--now", now)).get("problems", [])
                if q["code"] == "SILENT_RECIPIENT"]

    check("early (14 h): nobody is reported, the threshold is the stalled threshold", silent(EARLY) == [])
    check("later (86 h): ghost only; bob wrote, late was asked an hour ago, gone's ASK was answered",
          silent(LATE) == [{"code": "SILENT_RECIPIENT", "count": 1}], repr(silent(LATE)))
    hand(box, "S7", "NOTICE", "ghost", "alice", "2030-01-04T23:00:00Z", "hello")
    check("once the name writes anything it is no longer silent", silent(LATE) == [])
    sj = doc(run(box, "status", "--json", "--now", LATE))
    check("no key or agents row is added: a name appears in agents when it writes, as before",
          "silent_recipients" not in sj and "ghost" in {a["agent"] for a in sj["agents"]})
    check("status wrote nothing", all(snapshot(box).get(k) == v for k, v in snap.items()))


def test_listing_race(root: Path) -> None:
    """The readability gate can pass and the listing still fail (a mode change, a network
    filesystem, an ACL `os.access` does not see). That is the same refusal, never an empty
    mailbox (issue #94). The gate is bypassed in-process to make the race deterministic."""
    print("\nlisting fails after the gate: a refusal, never an empty mailbox")
    if os.name != "posix" or os.geteuid() == 0:   # root reads any file; Windows has no mode 000
        print("  SKIP  running as root, or not POSIX: a listing cannot be denied there")
        return
    import importlib.util
    spec = importlib.util.spec_from_file_location("am_race", str(TOOL))
    assert spec is not None and spec.loader is not None
    am: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(am)
    box = root / "race"
    box.mkdir()
    hand(box, "R1", "ASK", "carol", "bob", "2030-01-01T09:00:00Z", "owed through the race")
    saved_env = os.environ.get("AGENT_MAIL_DIR")
    os.environ["AGENT_MAIL_DIR"] = str(box)

    def call(*argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = am.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    rc, so, se = call("inbox", "--to", "bob", "--now", NOW)
    check("control: the readable mailbox shows the owed ASK through the same harness",
          rc == 0 and "owed through the race" in so, repr((rc, so, se)))
    gate = am._readable_mailbox
    am._readable_mailbox = lambda _b: True      # the gate says yes; the listing then fails
    box.chmod(0o000)
    try:
        for argv in (("list",), ("inbox", "--to", "bob"), ("list", "--json"),
                     ("inbox", "--to", "bob", "--json")):
            rc, so, se = call(*argv, "--now", NOW)
            check(f"{' '.join(argv)}: exit 2 and a REJECT line that says the mailbox cannot be listed",
                  rc == 2 and "REJECT" in se and "cannot be listed" in se,
                  repr((rc, so[:120], se[:200])))
        rows, rejects = am.load_messages()
        check("load_messages: no rows and ONE reject that names the cause, not (0, 0)",
              rows == [] and len(rejects) == 1 and "cannot be listed" in rejects[0], repr((rows, rejects)))
    finally:
        box.chmod(0o700)
        am._readable_mailbox = gate
    rc, so, se = call("inbox", "--to", "bob", "--now", NOW)
    check("recovery: once readable again the same command shows the owed ASK",
          rc == 0 and "owed through the race" in so, repr((rc, so, se)))
    if saved_env is None:
        os.environ.pop("AGENT_MAIL_DIR", None)
    else:
        os.environ["AGENT_MAIL_DIR"] = saved_env


def test_unreadable_mailbox(root: Path) -> None:
    """A mailbox directory this account cannot list is not an empty mailbox (PROTOCOL.md
    section 15: a silent broker is not an empty inbox). Every reader says so and exits 2, the
    way it does for a missing directory; a readable empty one still exits 0."""
    if os.name != "posix" or os.geteuid() == 0:   # root reads any file; Windows has no mode 000
        print("\nan unreadable mailbox: skipped (permission bits do not bind root)")
        return
    print("\nan unreadable mailbox is reported, never read as empty")
    base = root / "unreadable"
    base.mkdir()
    box = base / "box"
    box.mkdir()
    sent = run(box, "send", "--type", "ASK", "--from", "alice", "--to", "bob", "--subject",
               "CTRL-MSG", "--body", "b")
    check("control: a message is filed in the mailbox", sent.returncode == 0, sent.stderr)
    readers = (["list", "--to", "bob"], ["list", "--json"], ["inbox", "--to", "bob"],
               ["inbox", "--to", "bob", "--json"], ["status"], ["status", "--json"],
               ["latency"], ["show", "X"], ["verify", "X"])
    for argv in readers:
        r = run(box, *argv)
        check(f"control, readable: `{' '.join(argv)}` does not call it unreadable",
              "UNREADABLE" not in r.stdout + r.stderr, r.stdout + r.stderr)
    ctl = run(box, "inbox", "--to", "bob")
    check("control, readable: inbox lists the ASK, exit 0",
          ctl.returncode == 0 and "CTRL-MSG" in ctl.stdout, ctl.stdout + ctl.stderr)

    # mode 000: cannot list or open. 100: can open a file by name, cannot list. 400: can list
    # names, cannot open a file in it. Each reads as an empty or all-rejected store without the check.
    for mode in (0o000, 0o100, 0o400):
        box.chmod(mode)
        try:
            if os.access(box, os.R_OK | os.X_OK):
                check(f"mode {mode:03o}: the permission could not be applied here", False)
                continue
            for argv in readers:
                r = run(box, *argv)
                check(f"mode {mode:03o}: `{' '.join(argv)}` exits 2, UNREADABLE MAILBOX and a hint "
                      "on stderr, nothing on stdout",
                      r.returncode == 2 and r.stdout == "" and len(r.stderr.splitlines()) == 2
                      and r.stderr.startswith(f"UNREADABLE MAILBOX at {box}\nhint: "),
                      repr((r.returncode, r.stdout, r.stderr)))
            d = run(box, "doctor")
            check(f"mode {mode:03o}: doctor and the readers agree: store: UNREADABLE, exit 2",
                  d.returncode == 2 and "store: UNREADABLE" in d.stdout, d.stdout[-300:])
        finally:
            box.chmod(0o700)
    rec = run(box, "inbox", "--to", "bob")
    check("recovery: with the permission restored the same command lists the ASK again",
          rec.returncode == 0 and "CTRL-MSG" in rec.stdout, rec.stdout + rec.stderr)

    gone = base / "absent"
    r = run(gone, "list")
    check("control: a missing directory is still NO MAILBOX, not UNREADABLE",
          r.returncode == 2 and r.stderr.startswith(f"NO MAILBOX at {gone}\n"), r.stderr)
    empty = base / "empty"
    empty.mkdir()
    for argv in (["list"], ["inbox", "--to", "bob"], ["status"]):
        r = run(empty, *argv)
        check(f"control: a readable EMPTY mailbox is unchanged: `{' '.join(argv)}` exits 0",
              r.returncode == 0 and "UNREADABLE" not in r.stdout + r.stderr, r.stdout + r.stderr)
    afile = base / "afile"
    afile.write_text("x", encoding="utf-8")
    r = run(afile, "list")
    check("a path that is a file is still NO MAILBOX", r.stderr.startswith(f"NO MAILBOX at {afile}\n"),
          r.stderr)
    r = run(base / ("d" * 5000), "list")
    check("a path the OS refuses to look at is still NO MAILBOX, not a traceback",
          r.returncode == 2 and r.stderr.startswith("NO MAILBOX at ") and "Traceback" not in r.stderr,
          r.stderr[-200:])

    link = base / "link"
    dangling = base / "dangling"
    try:
        link.symlink_to(box, target_is_directory=True)
        dangling.symlink_to(base / "nowhere", target_is_directory=True)
    except OSError:
        return   # no symlinks on this platform
    box.chmod(0o000)
    try:
        r = run(link, "list")
        check("a symlink to an unreadable mailbox is UNREADABLE, exit 2",
              r.returncode == 2 and r.stderr.startswith(f"UNREADABLE MAILBOX at {link}\n"), r.stderr)
    finally:
        box.chmod(0o700)
    r = run(dangling, "list")
    check("a dangling symlink is NO MAILBOX", r.stderr.startswith(f"NO MAILBOX at {dangling}\n"), r.stderr)
    before = snapshot(box)
    run(box, "list")
    check("reading wrote nothing", snapshot(box) == before)
_VANISH_SEAM = (
    "import os, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import agent_mail\n"
    "real, done = os.lstat, []\n"
    "def lstat(p, *a, **k):\n"
    "    if str(p).endswith('-m.md') and not done:\n"
    "        done.append(1); os.unlink(p)\n"
    "    return real(p, *a, **k)\n"
    "os.lstat = lstat\n"
    "sys.exit(agent_mail.main(sys.argv[2:]))\n")


def test_vanished_file(root: Path) -> None:
    """A file removed between the listing and the read is not an unreadable file."""
    box = root / "vanish"
    box.mkdir()
    hand(box, "V1", "NOTICE", "alice", "bob", "2030-01-01T09:00:00Z", "first")
    hand(box, "V2", "NOTICE", "alice", "bob", "2030-01-01T09:01:00Z", "second")
    ctl = run(box, "list")
    check("control: both messages list, exit 0", ctl.returncode == 0 and "second" in ctl.stdout,
          ctl.stdout + ctl.stderr)
    for cmd in (["list"], ["inbox", "--to", "bob"], ["doctor"]):
        r = subprocess.run([sys.executable, "-I", "-c", _VANISH_SEAM, str(HERE), *cmd],
                           capture_output=True, text=True, timeout=STEP_TIMEOUT,
                           env=dict(BASE_ENV, AGENT_MAIL_DIR=str(box)))
        check(f"{cmd[0]}: a file removed after the listing is no reject and no exit 2",
              r.returncode == 0 and "REJECT" not in r.stdout + r.stderr, r.stdout + r.stderr)
        # the next round starts from both files again
        hand(box, "V1", "NOTICE", "alice", "bob", "2030-01-01T09:00:00Z", "first")
        hand(box, "V2", "NOTICE", "alice", "bob", "2030-01-01T09:01:00Z", "second")
    unreadable = box / (P + "V3-m.md")
    unreadable.write_bytes(b"\xff\xfe not utf-8")
    r = run(box, "list")
    check("control: a file that exists but cannot be read is still REJECTed (exit 2)",
          r.returncode == 2 and "REJECT" in r.stdout + r.stderr, r.stdout + r.stderr)


def test_doctor_writable_line(root: Path) -> None:
    """`doctor` names a mailbox this account cannot write (PROTOCOL.md section 44)."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return   # permission bits do not bind root
    if os.name == "nt":
        # chmod does nothing to a directory there, and os.access ignores ACLs: doctor cannot
        # see an ACL-denied mailbox (send still fails loudly with EACCES). See the Windows notes.
        print("  SKIP  doctor names a mailbox this account cannot write (no POSIX permission bits)")
        return
    box = root / "dw" / "docs" / "agent-mail"
    box.mkdir(parents=True)
    (root / "dw" / ".git").mkdir()
    base = run(None, "doctor", cwd=root / "dw")
    check("a writable mailbox: doctor prints no writable line", "writable:" not in base.stdout,
          base.stdout[-200:])
    box.chmod(0o555)
    try:
        r = run(None, "doctor", cwd=root / "dw")
    finally:
        box.chmod(0o755)
    check("a read-only mailbox: doctor says writable: NO and keeps its exit status",
          "writable: NO" in r.stdout and r.returncode == base.returncode, f"{r.returncode} {r.stdout[-300:]}")


def test_claim_in_linked_worktree_warns(root: Path) -> None:
    """A scoped CLAIM in a linked worktree's own default mailbox excludes nobody else, and
    `send` now says so on stderr (PROTOCOL.md section 43). Stderr only: exit and stdout as before."""
    def fresh(name: str, git_is_file: bool) -> Path:
        d = root / name
        (d / "docs" / "agent-mail").mkdir(parents=True)
        if git_is_file:
            (d / ".git").write_text("gitdir: /elsewhere/.git/worktrees/wt\n", encoding="utf-8")
        else:
            (d / ".git").mkdir()
        return d

    exp = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    claim = ("send", "--type", "CLAIM", "--from", "alice", "--to", "bob", "--subject", "taking x",
             "--scope", "x", "--expires", exp, "--body", "mine")
    tag = "is filed in THIS linked git worktree's own mailbox"
    wt = fresh("cw-linked", True)
    r = run(None, *claim, cwd=wt)
    check("a scoped CLAIM in a linked worktree succeeds and warns on stderr, naming AGENT_MAIL_DIR",
          r.returncode == 0 and tag in r.stderr and "AGENT_MAIL_DIR" in r.stderr
          and "wrote " in r.stdout and tag not in r.stdout, r.stderr[-400:])
    main_co = fresh("cw-main", False)
    check("control: the same CLAIM in a main checkout prints no such warning",
          tag not in run(None, *claim, cwd=main_co).stderr)
    named = run(wt / "docs" / "agent-mail", *claim[:-1], "mine2", cwd=wt)
    check("control: with the mailbox directory named (AGENT_MAIL_DIR) there is no warning",
          tag not in named.stderr, named.stderr[-300:])
    noscope = fresh("cw-noscope", True)
    r = run(None, "send", "--type", "NOTICE", "--from", "alice", "--to", "bob", "--subject", "hi",
            "--body", "x", cwd=noscope)
    check("control: a NOTICE in a linked worktree prints no claim warning", tag not in r.stderr)


def test_send_permission_line(root: Path) -> None:
    """`doctor` says whether Claude Code's allow rules cover `send` (PROTOCOL.md section
    41). Informational only: it never changes the exit status and never writes a rule."""
    head = "send_permission: claude-code"

    def project(name: str, settings: str | None) -> Path:
        d = root / name
        (d / "docs" / "agent-mail").mkdir(parents=True)
        (d / ".git").mkdir()
        if settings is not None:
            (d / ".claude").mkdir()
            (d / ".claude" / "settings.json").write_text(settings, encoding="utf-8")
        return d

    bare = project("sp-none", None)
    r_bare = run(None, "doctor", cwd=bare)
    check("no .claude directory: no send_permission line (not a Claude Code project)",
          head not in r_bare.stdout, r_bare.stdout[-300:])
    nodes = project("sp-norule", '{"permissions": {"defaultMode": "dontAsk"}}')
    r = run(None, "doctor", cwd=nodes)
    check("dontAsk and no rule: says every send is refused, names the exact rule to add, "
          "and that Postbox adds nothing",
          "defaultMode 'dontAsk'" in r.stdout and "refuses every `send`" in r.stdout
          and "Bash(python3 \"" in r.stdout and "never adds a rule for you" in r.stdout,
          r.stdout[-700:])
    check("it warns that a heading line inside --body is refused even with a rule",
          "starts with `#`" in r.stdout and "--body-file -" in r.stdout, r.stdout[-400:])
    check("it is information: same exit status as a project with no .claude directory",
          r.returncode == r_bare.returncode, f"{r.returncode} vs {r_bare.returncode}")
    spelled = f'Bash(python3 "{os.path.abspath(TOOL)}" *)'
    ruled = project("sp-rule", json.dumps({"permissions": {"allow": [spelled]}}))
    r = run(None, "doctor", cwd=ruled)
    check("an identical rule is reported as allowing send, without telling the user to add one",
          f"allowed by an identical rule: {spelled}" in r.stdout and "no rule allows" not in r.stdout,
          r.stdout[-500:])
    broad = project("sp-broad", '{"permissions": {"allow": ["Bash(python3 *agent_mail.py *)"]}}')
    r = run(None, "doctor", cwd=broad)
    check("a different rule that names agent_mail is listed, not claimed to cover either "
          "spelling, and the identical spellings are offered",
          "other rule naming agent_mail (not compared)" in r.stdout
          and "spellings without an identical rule" in r.stdout, r.stdout[-600:])
    allbash = project("sp-allbash", '{"permissions": {"allow": ["Bash(*)"]}}')
    r = run(None, "doctor", cwd=allbash)
    check("Bash(*) is reported as broader than needed", "broader than Postbox needs" in r.stdout,
          r.stdout[-300:])
    bad = project("sp-bad", "{not json")
    r = run(None, "doctor", cwd=bad)
    check("unparseable settings: UNREADABLE, never a traceback",
          "UNREADABLE" in r.stdout and "Traceback" not in r.stderr, r.stdout[-300:])
    # An installed copy under the project: both spellings are wanted. With only the absolute
    # quoted rule (the spelling the pickup hook's Reply line prints; measured to allow the
    # send under dontAsk, docs/data/permission-probe/) doctor used to ALSO say "no rule allows
    # `send`" and "refuses every `send`", contradicting its own "allowed by an identical rule".
    inst = project("sp-installed", None)
    (inst / "tools" / "agent-postbox").mkdir(parents=True)
    copy = inst / "tools" / "agent-postbox" / "agent_mail.py"
    shutil.copy(TOOL, copy)
    (inst / ".claude").mkdir()
    abs_rule = f'Bash(python3 "{os.path.abspath(copy)}" *)'
    (inst / ".claude" / "settings.local.json").write_text(
        json.dumps({"permissions": {"defaultMode": "dontAsk", "allow": [abs_rule]}}), encoding="utf-8")
    r = subprocess.run([sys.executable, "-I", str(copy), "doctor"], capture_output=True, text=True,
                       env={**BASE_ENV}, cwd=inst, timeout=STEP_TIMEOUT)
    check("one of two spellings has its rule: reported as allowed, the other as missing, and "
          "never as 'no rule allows send'",
          f"allowed by an identical rule: {abs_rule}" in r.stdout
          and "no rule allows" not in r.stdout and "refuses every `send`" not in r.stdout
          and "Bash(python3 tools/agent-postbox/agent_mail.py *)" in r.stdout
          and "spellings without an identical rule" in r.stdout, r.stdout[-900:])
    check("it says which spelling the pickup hook's Reply line prints",
          "Reply line prints" in r.stdout, r.stdout[-500:])
    check("the settings files are never modified by doctor",
          (nodes / ".claude" / "settings.json").read_text(encoding="utf-8")
          == '{"permissions": {"defaultMode": "dontAsk"}}')


def test_linked_worktree(root: Path) -> None:
    """Two agents in two linked worktrees of one repository each get their own copy of the
    default mailbox directory: mail filed in one is not in the other, and `doctor` would
    PASS in both. `doctor` now says so (PROTOCOL.md section 41). Reported, never a FAIL."""
    note = "worktree: this checkout is a linked git worktree"

    def fresh(name: str) -> Path:
        d = root / name
        (d / "docs" / "agent-mail").mkdir(parents=True)
        return d

    # Hand-made: a `.git` FILE is what a linked worktree has; a `.git` directory is a main checkout.
    linked = fresh("wt-linked")
    (linked / ".git").write_text("gitdir: /elsewhere/.git/worktrees/wt\n", encoding="utf-8")
    main_co = fresh("wt-main")
    (main_co / ".git").mkdir()
    r_linked = run(None, "doctor", cwd=linked)
    r_main = run(None, "doctor", cwd=main_co)
    check("doctor in a linked worktree, mailbox found by walking up: says the mailbox is this "
          "worktree's own and how to share one (AGENT_MAIL_DIR)",
          note in r_linked.stdout and "AGENT_MAIL_DIR" in r_linked.stdout.split(note)[1].splitlines()[0],
          r_linked.stdout[-500:])
    check("control: a main checkout (.git is a directory) prints no such line",
          note not in r_main.stdout, r_main.stdout[-300:])
    r_named = run(linked / "docs" / "agent-mail", "doctor", cwd=linked)
    check("control: with AGENT_MAIL_DIR named, the worktree line is not printed (the box is shared on purpose)",
          note not in r_named.stdout, r_named.stdout[-300:])
    check("the line is information: the exit status and every other line are as in the main checkout",
          r_linked.returncode == r_main.returncode
          and [ln for ln in r_linked.stdout.splitlines() if not ln.startswith(("worktree:", "# doctor"))]
          == [ln for ln in r_main.stdout.splitlines() if not ln.startswith("# doctor")],
          f"{r_linked.returncode} vs {r_main.returncode}")

    # Real: a repository, a linked worktree made by the tool that makes them, one mailbox
    # committed in the repository.
    if shutil.which("git") is None:
        print("  SKIP  real linked worktree: no git on PATH")
        return
    repo = root / "wt-real"
    wt = root / "wt-real-b"

    def g(*a: str, cwd: Path = repo) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a],
                              cwd=cwd, capture_output=True, text=True, env=dict(BASE_ENV),
                              timeout=STEP_TIMEOUT)

    (repo / "docs" / "agent-mail").mkdir(parents=True)
    (repo / "docs" / "agent-mail" / ".gitkeep").write_text("", encoding="utf-8")
    ok = g("init", "-q", "-b", "main").returncode == 0 and g("add", "-A").returncode == 0 \
        and g("commit", "-q", "-m", "x").returncode == 0 \
        and g("worktree", "add", "-q", str(wt)).returncode == 0
    if not ok:
        print("  SKIP  real linked worktree: this git could not make one")
        return
    sent = run(None, "send", "--type", "NOTICE", "--from", "alice", "--to", "bob",
               "--subject", "across", "--body", "b", cwd=repo)
    there = run(None, "list", "--to", "bob", "--live", cwd=wt)
    here = run(None, "list", "--to", "bob", "--live", cwd=repo)
    check("control: the message is in the main checkout's mailbox", sent.returncode == 0
          and "across" in here.stdout, here.stdout)
    check("a real linked worktree does not see it (two mailboxes: the failure this line exists for)",
          there.returncode == 0 and "across" not in there.stdout, there.stdout)
    r = run(None, "doctor", cwd=wt)
    check("...and its doctor names the cause", note in r.stdout, r.stdout[-400:])
    shared = run(repo / "docs" / "agent-mail", "list", "--to", "bob", "--live", cwd=wt)
    check("pointing AGENT_MAIL_DIR at the one mailbox is the documented way across: now it is seen",
          "across" in shared.stdout, shared.stdout)


def test_limit_owed(root: Path) -> None:
    print("\n--limit and owed ASKs (#96): the cut says how many omitted rows owe a reply")
    box = root / "limit-owed"
    box.mkdir()

    def send(mtype: str, subject: str, *extra: str) -> None:
        r = run(box, "send", "--type", mtype, "--from", "alice", "--to", "bob",
                "--subject", subject, "--body", "x", *extra)
        assert r.returncode == 0, r.stderr

    for i in range(3):
        send("ASK", f"owed {i}")
    for i in range(25):
        send("NOTICE", f"newer {i}")
    r = run(box, "inbox", "--to", "bob", "--limit", "5", "--json")
    d = doc(r)
    check("inbox --limit 5 hides the 3 oldest owed ASKs and says so in JSON",
          r.returncode == 0 and d["returned"] == 5 and d["truncated"] == 23
          and d["owed_truncated"] == 3, repr({k: d.get(k) for k in ("returned", "truncated",
                                                                    "owed_truncated")}))
    r = run(box, "inbox", "--to", "bob", "--limit", "5")
    check("inbox --limit 5 text footer: the omitted rows that owe a reply, and the command to "
          "list them",
          "3 of them owe a reply" in r.stdout and "inbox --to bob --type ASK" in r.stdout,
          r.stdout[:400])
    r = run(box, "inbox", "--to", "bob", "--type", "ASK", "--json")
    check("the retrieval command named lists all three owed ASKs",
          doc(r)["returned"] == 3 and all(m["owes_reply"] for m in doc(r)["messages"]), r.stdout[:300])
    r = run(box, "inbox", "--to", "bob", "--limit", "26", "--json")
    d = doc(r)
    t = run(box, "inbox", "--to", "bob", "--limit", "26").stdout
    check("a limit that cuts 2 of the 3 owed ASKs says 2 owe a reply",
          d["truncated"] == 2 and d["owed_truncated"] == 2 and "2 of them owe a reply" in t,
          r.stdout[:200] + t[:200])
    r = run(box, "inbox", "--to", "bob", "--json")
    check("no --limit: truncated 0, owed_truncated 0",
          doc(r)["truncated"] == 0 and doc(r)["owed_truncated"] == 0, r.stdout[:200])
    r = run(box, "list", "--to", "bob", "--limit", "5", "--json")
    check("list --limit carries the same owed count",
          doc(r)["owed_truncated"] >= 3, r.stdout[:200])
    # an answered ASK in the omitted rows does not count as owed
    asks = [m for m in doc(run(box, "inbox", "--to", "bob", "--type", "ASK", "--json"))["messages"]]
    run(box, "send", "--type", "ANSWER", "--from", "bob", "--to", "alice", "--subject", "re",
        "--body", "x", "--reply-to", asks[0]["id"])
    d = doc(run(box, "inbox", "--to", "bob", "--limit", "5", "--json"))
    check("an ASK that has been answered stops counting as owed in the omitted rows",
          d["owed_truncated"] == 2, repr(d["owed_truncated"]))


def test_exit_code(root: Path) -> None:
    print("\ninbox --exit-code (#97): owed (10), none (0), cannot tell (2); read-only")
    box = root / "exit-code"
    box.mkdir()
    idle = run(box, "inbox", "--to", "bob", "--exit-code")
    check("an empty mailbox: exit 0 (nothing owed)", idle.returncode == 0, idle.stderr)
    run(box, "send", "--type", "NOTICE", "--from", "alice", "--to", "carol", "--subject", "n",
        "--body", "x")
    r = run(box, "inbox", "--to", "bob", "--exit-code")
    check("mail only for someone else: exit 0", r.returncode == 0, r.stdout + r.stderr)
    run(box, "send", "--type", "NOTICE", "--from", "alice", "--to", "bob", "--subject", "fyi",
        "--body", "x")
    r = run(box, "inbox", "--to", "bob", "--exit-code")
    check("a NOTICE to bob is not owed work: exit 0", r.returncode == 0, r.stdout + r.stderr)
    run(box, "send", "--type", "ASK", "--from", "alice", "--to", "bob", "--subject", "q",
        "--body", "x")
    before = snapshot(box)
    r = run(box, "inbox", "--to", "bob", "--exit-code")
    check("an owed ASK: exit 10, the normal listing on stdout", r.returncode == 10
          and "q" in r.stdout and r.stderr == "", repr((r.returncode, r.stdout[:200], r.stderr)))
    r = run(box, "inbox", "--to", "bob", "--exit-code", "--json")
    check("an owed ASK, --json: exit 10 and valid JSON with owes_reply true",
          r.returncode == 10 and any(m["owes_reply"] for m in doc(r)["messages"]), r.stdout[:200])
    r = run(box, "inbox", "--to", "bob")
    check("without the flag the exit status is still 0 for an owed ASK", r.returncode == 0)
    r = run(box, "inbox", "--to", "carol", "--exit-code")
    check("another identity with no owed ASK: exit 0", r.returncode == 0, r.stdout)
    r = run(box, "inbox", "--exit-code")
    check("no identity: exit 2 (cannot tell)", r.returncode == 2, r.stderr)
    r = run(root / "absent-box", "inbox", "--to", "bob", "--exit-code")
    check("missing mailbox: exit 2", r.returncode == 2 and "NO MAILBOX" in r.stderr, r.stderr)
    check("the checks wrote nothing", snapshot(box) == before)
    # an ASK that was superseded but never answered still owes a reply (PROTOCOL.md section 29):
    # the pickup hook lists it, so the preflight must not say "nothing owed" (C2 review)
    sup = root / "exit-code-superseded"
    sup.mkdir()
    r = run(sup, "send", "--type", "ASK", "--from", "alice", "--to", "bob", "--subject", "q",
            "--body", "x")
    ask_id = next(ln.split(": ", 1)[1] for ln in r.stdout.splitlines() if ln.startswith("id: "))
    run(sup, "send", "--type", "NOTICE", "--from", "alice", "--to", "bob", "--subject", "never mind",
        "--body", "x", "--supersedes", ask_id)
    r = run(sup, "inbox", "--to", "bob", "--exit-code")
    check("a superseded, unanswered ASK: exit 10 (the hook lists it, so the preflight agrees)",
          r.returncode == 10, repr((r.returncode, r.stdout[:200])))
    r = run(sup, "inbox", "--to", "bob", "--exit-code", "--type", "NOTICE", "--limit", "0")
    check("filters and --limit 0 do not hide owed work from the exit status: still 10",
          r.returncode == 10, repr(r.returncode))
    # a quarantined file hides what it might have said: cannot tell, unless an owed ASK is known
    q = root / "exit-code-quarantine"
    q.mkdir()
    (q / "notes.md").write_text("no frontmatter at all\n", encoding="utf-8")
    r = run(q, "inbox", "--to", "bob", "--exit-code")
    check("only a quarantined file: exit 2 (cannot tell), REJECT on stderr",
          r.returncode == 2 and "REJECT" in r.stderr, r.stderr)
    run(q, "send", "--type", "ASK", "--from", "alice", "--to", "bob", "--subject", "q2",
        "--body", "x")
    r = run(q, "inbox", "--to", "bob", "--exit-code")
    check("an owed ASK beside a quarantined file: exit 10 (act; the REJECT is still on stderr)",
          r.returncode == 10 and "REJECT" in r.stderr, repr((r.returncode, r.stderr)))
    if os.name == "posix" and os.geteuid() != 0:
        locked = root / "exit-code-locked"
        locked.mkdir()
        locked.chmod(0)
        try:
            r = run(locked, "inbox", "--to", "bob", "--exit-code")
            check("unreadable mailbox: exit 2 (never 0, which would read as nothing owed)",
                  r.returncode == 2 and r.stderr.startswith("UNREADABLE MAILBOX"), r.stderr)
        finally:
            locked.chmod(0o700)


def test_inbox_shows_owed_superseded(root: Path) -> None:
    print("\ninbox shows a superseded ASK that is still owed (it agrees with the gate)")

    def send(box: Path, mtype: str, frm: str, to: str, subject: str, *extra: str) -> str:
        r = run(box, "send", "--type", mtype, "--from", frm, "--to", to, "--subject", subject,
                "--body", "x", *extra)
        return next((ln.split(": ", 1)[1] for ln in r.stdout.splitlines() if ln.startswith("id: ")), "")

    def hook_ids(box: Path) -> set[str]:
        env = dict(BASE_ENV, AGENT_MAIL_DIR=str(box), AGENT_MAIL_IDENTITY="bob")
        out = subprocess.run([sys.executable, "-I", str(HERE / "hooks" / "agent_mail_check.py")],
                             capture_output=True, text=True, env=env, input="{}",
                             timeout=STEP_TIMEOUT).stdout
        return set(re.findall(r"^  ([0-9A-Z]{26}) from ", out, re.M))

    def view(box: Path) -> dict[str, Any]:
        rows = doc(run(box, "inbox", "--to", "bob", "--json")).get("messages", [])
        return {
            "shown": {m["id"] for m in rows if m["type"] == "ASK"},
            "owed": {m["id"] for m in rows if m["owes_reply"]},
            "rc": run(box, "inbox", "--to", "bob", "--exit-code").returncode,
            "status_open": doc(run(box, "status", "--json")).get("asks", {}).get("open"),
            "hook": hook_ids(box),
        }

    def agrees(v: dict[str, Any]) -> bool:
        """The view, the exit status, status and the hook all name the same owed set."""
        return (v["owed"] == v["hook"] and v["status_open"] == len(v["owed"])
                and v["rc"] == (10 if v["owed"] else 0))

    # 1. a foreign NOTICE supersedes an ASK: the ASK is still owed, so it is still shown
    a = root / "owed-sup-foreign"
    a.mkdir()
    ask = send(a, "ASK", "alice", "bob", "orig")
    send(a, "NOTICE", "mallory", "bob", "never mind", "--supersedes", ask)
    v = view(a)
    check("foreign NOTICE supersedes an ASK: the inbox still lists the ASK as owed",
          v["shown"] == {ask} and v["owed"] == {ask}, repr(v))
    check("...and the view, inbox --exit-code (10), status and the hook agree", agrees(v), repr(v))
    text = run(a, "inbox", "--to", "bob").stdout
    check("...the text row keeps its format: '!' owed mark and the derived status",
          f"! ASK     [superseded] alice -> bob  orig\n    {ask}" in text, text)
    meta = doc(run(a, "inbox", "--to", "bob", "--json"))
    check("--json filters.status stays what was asked (the four of section 19) while the superseded "
          "owed ASK is in messages: the metadata is the selection, not the returned statuses",
          meta["filters"]["status"] == ["open", "blocked", "held", "fresh"]
          and [(m["status"], m["owes_reply"]) for m in meta["messages"] if m["type"] == "ASK"]
          == [("superseded", True)], repr(meta["filters"]))
    # 6. nothing is created by looking: no new message, no new obligation
    before = snapshot(a)
    view(a)
    check("reading it again writes nothing", snapshot(a) == before)

    # 2-4. the same sender re-asks and supersedes its earlier ASK
    b = root / "owed-sup-reask"
    b.mkdir()
    first = send(b, "ASK", "alice", "bob", "first")
    second = send(b, "ASK", "alice", "bob", "second", "--supersedes", first)
    v = view(b)
    check("same-sender ASK supersedes an earlier ASK: both are listed, both owed (no duplicate)",
          v["shown"] == {first, second} and v["owed"] == {first, second}, repr(v))
    check("...and the gate agrees (2 owed)", agrees(v) and v["status_open"] == 2, repr(v))
    run(b, "send", "--type", "ANSWER", "--from", "bob", "--to", "alice", "--subject", "re second",
        "--body", "x", "--reply-to", second)
    v = view(b)
    check("answering only the replacement leaves the original owed and listed",
          v["shown"] == {first} and v["owed"] == {first} and agrees(v), repr(v))
    run(b, "send", "--type", "ANSWER", "--from", "bob", "--to", "alice", "--subject", "re first",
        "--body", "x", "--reply-to", first)
    v = view(b)
    check("answering the original too closes it: nothing listed, exit 0, nothing owed",
          v["shown"] == set() and v["owed"] == set() and agrees(v), repr(v))

    # controls: what stays hidden. A superseded NOTICE/CLAIM never owes, and an answered ASK is closed
    c = root / "owed-sup-controls"
    c.mkdir()
    note = send(c, "NOTICE", "alice", "bob", "old notice")
    send(c, "NOTICE", "alice", "bob", "new notice", "--supersedes", note)
    done = send(c, "ASK", "alice", "bob", "answered ask")
    run(c, "send", "--type", "ANSWER", "--from", "bob", "--to", "alice", "--subject", "re",
        "--body", "x", "--reply-to", done)
    send(c, "NOTICE", "alice", "bob", "replaces the answered ask", "--supersedes", done)
    listed = {m["id"] for m in doc(run(c, "inbox", "--to", "bob", "--json")).get("messages", [])}
    check("control: a superseded NOTICE and a superseded-but-answered ASK stay out of the inbox",
          note not in listed and done not in listed, repr(listed))
    check("control: with nothing owed the gate exits 0", run(c, "inbox", "--to", "bob", "--exit-code").returncode == 0)
    other = doc(run(a, "inbox", "--to", "carol", "--json")).get("messages", [])
    check("control: another identity does not see bob's owed ASK", other == [], repr(other))
    # the original contradiction: `--type ASK --exit-code` listed nothing yet exited 10
    r = run(a, "inbox", "--to", "bob", "--type", "ASK", "--exit-code", "--json")
    check("inbox --type ASK --exit-code: exit 10 and the owed ASK is in the list",
          r.returncode == 10 and [m["id"] for m in doc(r).get("messages", [])] == [ask], r.stdout[:300])
    r = run(a, "inbox", "--to", "bob", "--type", "NOTICE", "--json")
    check("control: --type NOTICE still filters the ASK out",
          ask not in {m["id"] for m in doc(r).get("messages", [])}, r.stdout[:300])


def _py310_fromisoformat(text: str) -> dt.datetime:
    """What Python 3.10's `datetime.fromisoformat` accepts, in outline: a fraction of
    exactly 3 or 6 digits, a zone only as +HH:MM[:SS], no comma. Used to emulate 3.10 on
    an interpreter that is not 3.10 (and to prove the fix does not depend on it)."""
    if re.search(r"[.,]", text) and not re.search(r"\.(\d{3}|\d{6})(?!\d)", text):
        raise ValueError(f"Invalid isoformat string: {text!r}")
    if "," in text or re.search(r"[+-]\d{4}$", text) or re.search(r"[+-]\d{2}$", text[10:]):
        raise ValueError(f"Invalid isoformat string: {text!r}")
    return dt.datetime.fromisoformat(text)


def test_timestamps(root: Path) -> None:
    """One timestamp grammar on every Python (3.10's fromisoformat is stricter than
    3.11+'s): a lease `send` accepts must read back as the same instant everywhere."""
    print("\ntimestamps parse identically on every supported Python (PROTOCOL.md section 5)")
    sys.path.insert(0, str(HERE))
    import types

    import agent_mail

    def utc(text: str | None) -> str | None:
        got = agent_mail._parse_iso(text)
        return None if got is None else got.astimezone(dt.timezone.utc).isoformat(timespec="microseconds")

    base = "2030-01-01T12:00:00"
    cases: list[tuple[str, str | None]] = [
        # fractional precision: 0, 1, 3, 6, 7, 9 and very long digits (truncated, never rounded)
        (base + "Z", "2030-01-01T12:00:00.000000+00:00"),
        (base + ".5Z", "2030-01-01T12:00:00.500000+00:00"),
        (base + ".123Z", "2030-01-01T12:00:00.123000+00:00"),
        (base + ".123456Z", "2030-01-01T12:00:00.123456+00:00"),
        (base + ".1234567Z", "2030-01-01T12:00:00.123456+00:00"),
        (base + ".1234569Z", "2030-01-01T12:00:00.123456+00:00"),
        (base + ".123456789Z", "2030-01-01T12:00:00.123456+00:00"),
        (base + "." + "9" * 5000 + "Z", "2030-01-01T12:00:00.999999+00:00"),
        (base + ".12Z", "2030-01-01T12:00:00.120000+00:00"),
        (base + ".12345Z", "2030-01-01T12:00:00.123450+00:00"),
        (base + ",5Z", "2030-01-01T12:00:00.500000+00:00"),
        # zone designators
        (base + "+00:00", "2030-01-01T12:00:00.000000+00:00"),
        (base + "+0000", "2030-01-01T12:00:00.000000+00:00"),
        (base + "+02:00", "2030-01-01T10:00:00.000000+00:00"),
        (base + "+0200", "2030-01-01T10:00:00.000000+00:00"),
        (base + "+02", "2030-01-01T10:00:00.000000+00:00"),
        (base + "-0530", "2030-01-01T17:30:00.000000+00:00"),
        (base + "-05:30:15", "2030-01-01T17:30:15.000000+00:00"),
        (base + ".1234567+0200", "2030-01-01T10:00:00.123456+00:00"),
        (base, "2030-01-01T12:00:00.000000+00:00"),                 # zone-less reads as UTC
        ("2030-01-01 12:00:00Z", "2030-01-01T12:00:00.000000+00:00"),
        ("2030-01-01T12:00Z", "2030-01-01T12:00:00.000000+00:00"),
        ("2030-01-01", "2030-01-01T00:00:00.000000+00:00"),
        ("  " + base + "Z\n", "2030-01-01T12:00:00.000000+00:00"),
        # malformed: never an exception, always None
        ("", None), ("tomorrow", None), ("2030-13-01T00:00:00Z", None),
        ("2030-02-30T00:00:00Z", None), ("2030-01-01T24:00:00Z", None),
        ("2030-01-01T12:60:00Z", None), (base + "z", None), (base + ".Z", None),
        (base + "+24:00", None), (base + "+02:60", None), (base + "+0", None),
        (base + "Z junk", None), ("20300101T120000Z", None), ("2030-01-01T12:00:00.1.2Z", None),
        ("2030-W01-1", None), ("0000-01-01T00:00:00Z", None), ("-2030-01-01", None),
        ("\u0662030-01-01T12:00:00Z", None),                         # non-ASCII digits
    ]
    for text, want in cases:
        got = utc(text)
        check(f"parse {text[:44]!r} -> {want}", got == want, str(got))
    check("a missing value is None", agent_mail._parse_iso(None) is None)

    # The parse must not depend on the interpreter's fromisoformat: swap in 3.10's
    # restrictions and every answer stays the same (this fails on the old implementation).
    class Old(dt.datetime):
        @classmethod
        def fromisoformat(cls, text: str) -> dt.datetime:  # type: ignore[override]
            return _py310_fromisoformat(text)

    real = agent_mail.dt
    shim = types.SimpleNamespace(**{k: getattr(dt, k) for k in dir(dt) if not k.startswith("_")})
    shim.datetime = Old
    setattr(agent_mail, "dt", shim)  # noqa: B010
    try:
        drift = [t for t, w in cases if utc(t) != w]
    finally:
        setattr(agent_mail, "dt", real)  # noqa: B010
    check("the results are the same when fromisoformat is limited the way 3.10's is",
          not drift, str(drift[:3]))
    check("(emulation sanity) 3.10's rules do reject a 7-digit fraction and +0000",
          all(_raises(_py310_fromisoformat, t) for t in (base + ".1234567+00:00", base + "+0000",
                                                         base + ".5+00:00")))

    print("send takes, and every reader sees, the same lease")
    box = root / "ts"
    box.mkdir()
    hour = dt.datetime.now(dt.timezone.utc).replace(microsecond=0) + dt.timedelta(hours=2)
    stem = hour.strftime("%Y-%m-%dT%H:%M:%S")
    for n, tail in enumerate((".5Z", ".123Z", ".123456Z", ".1234567Z", ".123456789Z", "Z", "+0000", ".1234567+0000")):
        sent = run(box, "send", "--type", "CLAIM", "--from", "ann", "--to", "bob", "--subject", f"h{n}",
                   "--body", "b", "--scope", f"s{n}", "--expires", stem + tail)
        check(f"send --expires {tail!r} is accepted", sent.returncode == 0, sent.stderr)
    held = {r["scope"]: r for r in doc(run(box, "status", "--json")).get("claims_held", [])}
    check("all eight leases are held and none reads as malformed", len(held) == 8, str(sorted(held)))
    check("each is reported as the same UTC second (fractions dropped from the text)",
          {r["expires"] for r in held.values()} == {hour.strftime("%Y-%m-%dT%H:%M:%SZ")},
          str({r["expires"] for r in held.values()}))
    check("a malformed lease is still refused at send with the one message",
          "ISO-8601" in run(box, "send", "--type", "CLAIM", "--from", "ann", "--to", "bob",
                            "--subject", "x", "--body", "b", "--scope", "z", "--expires",
                            stem + ".Z").stderr)

    print("expiry arithmetic keeps the fraction")
    arith = root / "ts-arith"
    arith.mkdir()
    hand(arith, "A1", "CLAIM", "ann", "bob", "2030-01-01T11:00:00.1234567Z", "frac", scope="a",
         expires="2030-01-01T12:00:00.9999999+0000")
    hand(arith, "A2", "CLAIM", "cat", "bob", "2030-01-01T11:00:00Z", "edge", scope="b",
         expires="2030-01-01T12:00:00.000001Z")
    hand(arith, "A3", "CLAIM", "dan", "bob", "2030-01-01T11:00:00Z", "gone", scope="c",
         expires="2030-01-01T11:59:59.9999999Z")
    rows = {r["scope"]: r for r in doc(run(arith, "status", "--json", "--now",
                                           "2030-01-01T11:59:00.5Z")).get("claims_held", [])}
    check("the 7-digit +0000 lease is held with 60 whole seconds left (60.49, rounded down)",
          rows.get("a", {}).get("seconds_left") == 60, str(rows.get("a")))
    check("a lease 1 microsecond past the hour is held; one just short of it is held too "
          "until the moment passes", set(rows) == {"a", "b", "c"}, str(sorted(rows)))
    after = doc(run(arith, "status", "--json", "--now", "2030-01-01T12:00:00Z")).get("claims_held", [])
    check("at 12:00:00 the one expiring 1 microsecond later is still held, the others are not",
          sorted(r["scope"] for r in after) == ["a", "b"], str([r["scope"] for r in after]))


def _raises(fn: Callable[[str], object], *args: str) -> bool:
    try:
        fn(*args)
    except ValueError:
        return True
    return False


def _section_between(text: str, start: str, end: str) -> str:
    """Body of a markdown `##` section, trimmed; empty if the heading is missing."""
    if start not in text:
        return ""
    body = text.split(start, 1)[1]
    if end in body:
        body = body.split(end, 1)[0]
    return body.strip()


def _ps_single_quote_for_test(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _powershell_body_lines(block: str) -> list[str]:
    """Command/comment lines of the PowerShell section only."""
    out: list[str] = []
    in_ps = False
    for ln in block.splitlines():
        if ln.startswith("Join the agent-postbox mailbox (Windows PowerShell)"):
            in_ps = True
            continue
        if in_ps and (ln.startswith("cmd.exe:")
                      or ln.startswith("Join the agent-postbox mailbox (POSIX")):
            break
        if in_ps:
            out.append(ln)
    return out


def _assert_windows_invite_quoting(label: str, block: str, box_abs: str, py: str,
                                   tool_abs: str) -> None:
    """Pin PowerShell/cmd/POSIX quoting for one invite block (every platform)."""
    want = f"$env:AGENT_MAIL_DIR = {_ps_single_quote_for_test(box_abs)}"
    check(f"{label}: PowerShell always single-quotes AGENT_MAIL_DIR",
          want in block
          and f"$env:AGENT_MAIL_DIR = {box_abs}\n" not in block + "\n"
          and f'$env:AGENT_MAIL_DIR = "{box_abs}"' not in block, block[:500])
    cmds = [ln for ln in _powershell_body_lines(block) if ln.startswith("& ")]
    check(f"{label}: PowerShell tool lines use & and a single-quoted exe",
          bool(cmds) and all(ln.startswith("& '") for ln in cmds), "\n".join(cmds[:6]))
    check(f"{label}: cmd.exe uses set \"NAME=value\"",
          f'set "AGENT_MAIL_DIR={box_abs}"' in block
          and not re.search(r"^set AGENT_MAIL_DIR=", block, re.M), block)
    export_lines = [ln for ln in block.splitlines() if ln.startswith("export AGENT_MAIL_DIR=")]
    check(f"{label}: Windows invite also prints POSIX/Git Bash with forward slashes",
          "POSIX shell or Git Bash" in block and len(export_lines) == 1
          and "\\" not in export_lines[0], repr(export_lines))
    check(f"{label}: invite names canary, list --live, and the canonical inbox poll; not join",
          " canary " in block and " list " in block and " --live" in block
          and " inbox " in block and "--type ASK,DISPUTE" in block
          and "--exit-code" in block and " join " not in block, block[-600:])
    check(f"{label}: invite names this interpreter and tool path",
          py in block and tool_abs.replace("\\", "/") in block.replace("\\", "/"),
          block[:300])


def _run_powershell_invite_canary(root: Path, box: Path, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Execute the printed PowerShell env+canary lines; positive control for §51 quoting."""
    sys.path.insert(0, str(HERE))
    import agent_mail
    init = run(None, "init", "--dir", str(box), cwd=cwd)
    assert init.returncode == 0, init.stderr
    block = agent_mail.format_invite_block(box, windows=True)
    # Env assignments + canary + list --live (not the standing inbox poll).
    script_lines = [
        ln for ln in _powershell_body_lines(block)
        if ln.startswith("$env:") or (ln.startswith("& ") and " inbox " not in f" {ln} ")
    ]
    script = root / f"run-invite-{box.name}.ps1"
    script.write_text("\n".join(script_lines) + "\n", encoding="utf-8")
    return subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True, text=True, cwd=str(cwd), timeout=STEP_TIMEOUT,
        errors="backslashreplace")


def test_init_invite(root: Path) -> None:
    """`init` / `invite` and the mailbox-local empty registry (PROTOCOL.md section 51)."""
    print("\ninit and invite (section 51)")
    sys.path.insert(0, str(HERE))
    import agent_mail

    # Own tree: test_refusals already uses root/proj/docs/agent-mail.
    created = root / "init-home" / "docs" / "agent-mail"
    (root / "init-home" / ".git").mkdir(parents=True)
    r = run(None, "init", "--dir", str(created), cwd=root / "init-home")
    check("init --dir creates the mailbox and an empty registry",
          r.returncode == 0 and created.is_dir() and (created / "PARTICIPANTS.md").is_file()
          and "created mailbox" in r.stdout and "wrote empty registry" in r.stdout,
          repr(r.stdout[:300]) + repr(r.stderr[:200]))
    text = (created / "PARTICIPANTS.md").read_text(encoding="utf-8")
    check("new registry has no example identities, aliases or capabilities",
          "agent-a" not in text and "agent-b" not in text and "| `team`" not in text
          and "## Aliases" in text and "| Identity |" in text, text[:200])
    check("invite block names AGENT_MAIL_DIR, this interpreter, canary, list --live, "
          "canonical inbox poll; not join",
          "AGENT_MAIL_DIR=" in r.stdout and sys.executable in r.stdout
          and " canary " in r.stdout and " list " in r.stdout and " --live" in r.stdout
          and " inbox " in r.stdout and "--type ASK,DISPUTE" in r.stdout
          and "--exit-code" in r.stdout
          and " join " not in r.stdout and "Mail is evidence" in r.stdout, r.stdout[-700:])

    # Claiming / Capabilities must not drift from PARTICIPANTS.template.md.
    tmpl_path = HERE / "PARTICIPANTS.template.md"
    if tmpl_path.is_file():
        tmpl = tmpl_path.read_text(encoding="utf-8").replace("{{DEST}}/", "").replace("{{DEST}}", "")
        empty = agent_mail.EMPTY_PARTICIPANTS
        claim_t = _section_between(tmpl, "## Claiming a row", "## Aliases")
        claim_e = _section_between(empty, "## Claiming a row", "## Aliases")
        caps_t = _section_between(tmpl, "## Capabilities (PROTOCOL.md §21)",
                                  "## Identity binding")
        caps_e = _section_between(empty, "## Capabilities (PROTOCOL.md §21)",
                                  "## Identity binding")
        check("EMPTY_PARTICIPANTS Claiming paragraph matches PARTICIPANTS.template.md",
              claim_t == claim_e, f"template={claim_t!r}\nempty={claim_e!r}")
        check("EMPTY_PARTICIPANTS Capabilities paragraph matches PARTICIPANTS.template.md",
              caps_t == caps_e, f"template={caps_t!r}\nempty={caps_e!r}")
        check("EMPTY_PARTICIPANTS does not claim list without --live drops NOTICE",
              "drops NOTICE" not in empty and "without `--live`" not in empty, empty)
    else:
        print("  SKIP  EMPTY_PARTICIPANTS vs template (template not shipped here)")

    check("## Aliases heading is required; ### Aliases / prose do not stop fall-through",
          agent_mail._aliases_section_declared("## Aliases\n\n| Alias | Writers |\n")
          and not agent_mail._aliases_section_declared("### Aliases\n\nok\n")
          and not agent_mail._aliases_section_declared("see ## Aliases in docs\n")
          and not agent_mail._aliases_section_declared("use `## Aliases` in a span\n"))

    # Outer example aliases must not apply to a new empty registry (§49 / §51).
    cwd_outer = root / "outer-cwd"
    cwd_outer.mkdir()
    (cwd_outer / "PARTICIPANTS.md").write_text(
        "## Aliases\n\n| Alias | Writers |\n|---|---|\n| `team` | `bob` |\n", encoding="utf-8")
    prev = os.environ.get("AGENT_MAIL_DIR")
    os.environ["AGENT_MAIL_DIR"] = str(created)
    try:
        saved = os.getcwd()
        os.chdir(cwd_outer)
        try:
            aliases = agent_mail.load_aliases()
            source = agent_mail._alias_table_source()[1]
        finally:
            os.chdir(saved)
    finally:
        if prev is None:
            os.environ.pop("AGENT_MAIL_DIR", None)
        else:
            os.environ["AGENT_MAIL_DIR"] = prev
    check("empty init registry does not fall through to outer aliases",
          aliases == {} and source is not None
          and source.resolve() == (created / "PARTICIPANTS.md").resolve(),
          f"aliases={aliases!r} source={source!r}")

    before = snapshot(created)
    reg_bytes = (created / "PARTICIPANTS.md").read_bytes()
    again = run(None, "init", "--dir", str(created), cwd=root / "init-home")
    check("idempotent re-init keeps the registry and messages, reprints invite",
          again.returncode == 0 and "kept existing registry" in again.stdout
          and "wrote empty registry" not in again.stdout
          and snapshot(created) == before
          and (created / "PARTICIPANTS.md").read_bytes() == reg_bytes
          and sys.executable in again.stdout, again.stdout + again.stderr)

    adopted = root / "adopt"
    adopted.mkdir()
    mid = hand(adopted, "I0", "NOTICE", "alice", "bob", "2030-01-01T09:00:00Z", "keep-me")
    legacy = adopted.parent / "PARTICIPANTS.md"
    legacy.write_text(
        "| Identity | Reachable | Mechanism | Verified | can | cannot | uid |\n"
        "|---|---|---|---|---|---|---|\n"
        "| `alice` | no | poll | no | | | |\n", encoding="utf-8")
    before_adopt = snapshot(adopted)
    legacy_bytes = legacy.read_bytes()
    ad = run(None, "init", "--dir", str(adopted))
    check("adopt keeps messages and a legacy parent registry; does not write an inner one",
          ad.returncode == 0 and "adopted mailbox" in ad.stdout
          and "kept existing registry" in ad.stdout
          and snapshot(adopted) == before_adopt
          and legacy.read_bytes() == legacy_bytes
          and not (adopted / "PARTICIPANTS.md").exists()
          and mid in "".join(p.name for p in adopted.iterdir()), ad.stdout + ad.stderr)

    # Own parent so the adopt test's legacy root/PARTICIPANTS.md is not this mailbox's.
    no_reg = root / "bare-parent" / "bare-box"
    no_reg.mkdir(parents=True)
    (no_reg / f"{P}N0-m.md").write_text(
        f"---\nid: {P}N0\ntype: NOTICE\nfrom: a\nto: b\ndate: 2030-01-01T00:00:00Z\n"
        "subject: x\n---\n\nbody\n", encoding="utf-8")
    msg_before = {p.name: p.read_bytes() for p in no_reg.iterdir()}
    br = run(None, "init", "--dir", str(no_reg))
    check("adopt without a registry writes an empty inner one and leaves messages",
          br.returncode == 0 and (no_reg / "PARTICIPANTS.md").is_file()
          and "agent-a" not in (no_reg / "PARTICIPANTS.md").read_text(encoding="utf-8")
          and {p.name: p.read_bytes() for p in no_reg.iterdir()
               if p.name != "PARTICIPANTS.md"} == msg_before, br.stdout + br.stderr)

    if IS_SPEC_CHECKOUT and (HERE / ".git").exists():
        spec_box = HERE / "docs" / "agent-mail"
        refused = run(None, "init", "--dir", str(spec_box), cwd=HERE)
        check("init refuses the spec checkout mailbox (same as send)",
              refused.returncode == 2 and "refusing to init the spec checkout" in refused.stderr
              and refused.stdout == "", refused.stderr)
    else:
        print("  SKIP  init refuses the spec checkout (not a git checkout of the spec)")

    # Quoting unit tests on every platform (forced Windows formatting).
    plain_box = root / "plainmail"
    plain_box.mkdir()
    (plain_box / "PARTICIPANTS.md").write_text(agent_mail.EMPTY_PARTICIPANTS, encoding="utf-8")
    spaced_box = root / "path with spaces" / "mail"
    spaced_box.mkdir(parents=True)
    (spaced_box / "PARTICIPANTS.md").write_text(agent_mail.EMPTY_PARTICIPANTS, encoding="utf-8")
    tool_abs = str((HERE / "agent_mail.py").resolve())
    py = sys.executable
    for label, box in (("plain path", plain_box), ("path with spaces", spaced_box)):
        block = agent_mail.format_invite_block(box, windows=True)
        _assert_windows_invite_quoting(label, block, str(box.resolve()), py, tool_abs)

    spaced = root / "another spaced" / "mail"
    sp = run(None, "init", "--dir", str(spaced))
    export = next((ln for ln in sp.stdout.splitlines()
                   if ln.startswith("export AGENT_MAIL_DIR=")), "")
    check("init quotes a mailbox path that contains spaces (host form)",
          sp.returncode == 0 and "another spaced" in export
          and (export.startswith("export AGENT_MAIL_DIR='")
               or export.startswith('export AGENT_MAIL_DIR="')),
          export or sp.stdout)

    inv_box = root / "invite-box"
    inv_box.mkdir()
    (inv_box / "PARTICIPANTS.md").write_text(agent_mail.EMPTY_PARTICIPANTS, encoding="utf-8")
    before_inv = snapshot(inv_box)
    inv = run(inv_box, "invite")
    check("invite is read-only and reprints paths + canary/list/inbox steps",
          inv.returncode == 0 and snapshot(inv_box) == before_inv
          and str(inv_box.resolve()) in inv.stdout
          and sys.executable in inv.stdout
          and " canary " in inv.stdout and " list " in inv.stdout
          and " inbox " in inv.stdout and " join " not in inv.stdout, inv.stdout + inv.stderr)
    missing = run(root / "no-such-mailbox", "invite")
    check("invite with no mailbox exits 2 and writes nothing",
          missing.returncode == 2 and "NO MAILBOX" in missing.stderr and missing.stdout == "",
          missing.stderr)

    # Atomic create: a pre-existing registry is never replaced (FileExists via _publish).
    atom = root / "atomic"
    atom.mkdir()
    marker = b"DO-NOT-REPLACE\n"
    (atom / "PARTICIPANTS.md").write_bytes(marker)
    ar = run(None, "init", "--dir", str(atom))
    check("init never overwrites an existing registry (atomic create)",
          ar.returncode == 0 and (atom / "PARTICIPANTS.md").read_bytes() == marker
          and "kept existing registry" in ar.stdout, ar.stdout + ar.stderr)

    # Windows: execute the printed PowerShell lines (plain and spaced paths).
    if os.name == "nt":
        for name in ("psplain", "ps with spaces"):
            cwd = root / f"cwd-{name.replace(' ', '_')}"
            cwd.mkdir()
            box = root / name / "mail"
            before_docs = (cwd / "docs" / "agent-mail").exists()
            cp = _run_powershell_invite_canary(root, box, cwd)
            md_files = list(box.glob("*.md"))
            canaries = [p for p in md_files if p.name != "PARTICIPANTS.md"]
            check(f"PowerShell invite ({name}): canary lands in the named mailbox",
                  cp.returncode == 0 and len(canaries) >= 1
                  and any("PICKUP-CANARY" in p.read_text(encoding="utf-8", errors="replace")
                          or "canary" in p.read_text(encoding="utf-8", errors="replace").lower()
                          for p in canaries),
                  repr(cp.stdout[-300:]) + repr(cp.stderr[-300:]) + f" files={ [p.name for p in md_files] }")
            check(f"PowerShell invite ({name}): no docs/agent-mail under cwd",
                  not (cwd / "docs" / "agent-mail").exists() or before_docs,
                  f"cwd={cwd} leaked={(cwd / 'docs' / 'agent-mail')}")
    else:
        print("  SKIP  PowerShell invite execution (not Windows; quoting unit-tested above)")


def test_reader_pickup(root: Path) -> None:
    """Real CLI coverage for reader-local state, digest and watch."""
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import patch

    import agent_mail

    print("\nreader-local acknowledgment, digest and watch:")
    box = root / "reader-pickup"
    box.mkdir()
    state = root / "pickup-state"
    env = BASE_ENV | {"AGENT_MAIL_DIR": str(box), "AGENT_MAIL_IDENTITY": "bob",
                      "AGENT_MAIL_STATE_DIR": str(state)}
    now = dt.datetime.now(dt.timezone.utc).isoformat()

    def cli(*args: str, **overrides: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-X", "utf8", TOOL, *args], env=env | overrides,
                              capture_output=True, encoding="utf-8", timeout=STEP_TIMEOUT)

    def ids(result: subprocess.CompletedProcess[str]) -> list[str]:
        return [row["id"] for row in doc(result).get("messages", [])]

    ask = hand(box, "D2", "ASK", "alice", "bob", now, "retry § question", "private-body-token")
    mine = hand(box, "D3", "NOTICE", "bob", "bob", now, "self canary")
    answer = hand(box, "D4", "ANSWER", "alice", "bob", now, "réponse", reply_to=P + "D0")
    baseline = snapshot(box)
    first = cli("digest", "--new", "--json")
    check("digest contains the backlog and escapes Unicode without printing bodies or creating state",
          first.returncode == 0 and ids(first) == [ask, mine, answer] and first.stdout.isascii()
          and doc(first)["messages"][0]["subject"] == "retry § question"
          and doc(first)["schema"] == "agent-postbox-digest-v1"
          and "private-body-token" not in first.stdout and not state.exists())
    text = cli("digest", "--limit", "1")
    check("text digest is ASCII-safe and counts omitted owed work",
          text.returncode == 0 and text.stdout.isascii() and answer in text.stdout
          and "1 of them owe a reply" in text.stdout and "private-body-token" not in text.stdout)
    bad = cli("digest", "--ack", ask, "--ack", P + "ZZ")
    check("ack validates every ID before writing",
          bad.returncode == 2 and not state.exists() and snapshot(box) == baseline)
    check("a matching answer triggers watch immediately without output",
          (watched := cli("watch", "--type", "ANSWER", "--timeout", "0")).returncode == 10
          and watched.stdout == "" and not state.exists())
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda mid: cli("digest", "--ack", mid), [ask, answer, ask]))
    check("concurrent disjoint acks and a duplicate all succeed without mutating the mailbox",
          all(result.returncode == 0 for result in results) and snapshot(box) == baseline
          and ids(cli("digest", "--new", "--json")) == [mine])
    check("an acknowledged, unanswered ASK remains in ordinary views and the owed exit status",
          ask in ids(cli("digest", "--json")) and ask in ids(cli("inbox", "--json"))
          and (owed := cli("inbox", "--new", "--exit-code", "--json")).returncode == 10
          and ids(owed) == [mine])
    check("watch ignores self-mail even when it is unacknowledged",
          cli("watch", "--timeout", "0").returncode == 0)
    default_root = root / ("local-" + "a" * max(1, 158 - len(str(root)) - 7))
    state_env = "LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME"
    default_env = {"AGENT_MAIL_STATE_DIR": "", state_env: str(default_root)}
    default_state = default_root / "agent-mail"
    if os.name == "nt":
        default_state /= "state"
    default_rows = cli("digest", "--new", "--json", **default_env)
    no_write = not default_root.exists()
    default_ack = cli("digest", "--ack", ask, **default_env)
    markers = list(default_state.glob("*/" + ask))
    check("default per-user state works under a deep directory, and reads do not create it",
          no_write and ask in ids(default_rows) and default_ack.returncode == 0
          and len(markers) == 1 and markers[0].read_bytes() == b""
          and ask not in ids(cli("digest", "--new", "--json", **default_env)),
          default_ack.stderr)

    late = hand(box, "D1", "NOTICE", "alice", "bob", now, "late same-second filing")
    check("a lower ID filed after acknowledgment survives type filtering and the row limit",
          ids(cli("list", "--new", "--type", "NOTICE", "--limit", "1", "--json")) == [mine]
          and ids(cli("list", "--new", "--type", "NOTICE", "--json")) == [late, mine]
          and ids(cli("digest", "--new", "--type", "NOTICE", "--json")) == [late, mine])
    other = root / "reader-pickup-other"
    other.mkdir()
    hand(other, "D2", "ASK", "alice", "bob", now, "same ID in another mailbox")
    check("one state root keeps mailboxes and reader names separate",
          ids(cli("digest", "--new", "--json", AGENT_MAIL_DIR=str(other))) == [ask]
          and cli("digest", "--ack", ask, "--to", "alice").returncode == 2)
    aliases = box / "PARTICIPANTS.md"
    aliases.write_text("## Aliases\n\n| Alias | Writers |\n|---|---|\n| team | bob, alice |\n",
                       encoding="utf-8")
    check("a reader alias has its own acknowledgment namespace",
          ids(cli("digest", "--to", "team", "--type", "ASK", "--new", "--json")) == [ask])
    check("state inside the mailbox and unusable state both fail closed",
          cli("watch", "--timeout", "0", AGENT_MAIL_STATE_DIR=str(box / "state")).returncode == 2
          and cli("watch", "--timeout", "0", AGENT_MAIL_STATE_DIR=str(aliases)).returncode == 2)
    check("a failed --new read does not emit a partial text view",
          all((result := cli(command, "--new", AGENT_MAIL_STATE_DIR=str(box / "state"))).returncode == 2
              and result.stdout == "" for command in ("list", "inbox")))
    check("bad timeout, missing directory and a non-directory are faults",
          cli("watch", "--timeout", "3601").returncode == 2
          and cli("watch", "--timeout", "0", AGENT_MAIL_DIR=str(root / "absent-pickup")).returncode == 2
          and cli("watch", "--timeout", "0", AGENT_MAIL_DIR=str(aliases)).returncode == 2)
    corrupt = box / "broken.md"
    corrupt.write_text("not a message", encoding="utf-8")
    rejected = cli("watch", "--type", "ANSWER", "--timeout", "1")
    check("quarantine warns once and leaves watch usable",
          rejected.returncode == 0 and rejected.stderr.count("quarantined mail skipped") == 1
          and cli("watch", "--type", "NOTICE", "--timeout", "0").returncode == 10)

    scandir = os.scandir

    def deny_mailbox(directory: str | Path) -> Any:
        if Path(directory) == box:
            raise PermissionError("synthetic directory-listing fault")
        return scandir(directory)

    with patch.dict(os.environ, env, clear=True), patch.object(agent_mail.os, "scandir", side_effect=deny_mailbox):
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            denied = agent_mail.main(["watch", "--timeout", "0"])
    check("watch distinguishes a directory-listing failure from a quarantined message",
          denied == 2 and "cannot list mailbox" in stderr.getvalue())

    with_reject = cli("digest", "--type", "NOTICE", "--new", "--json")
    ack_late = cli("digest", "--ack", late)
    check("quarantine never blocks the watch, digest and ack loop for admitted mail",
          with_reject.returncode == 0 and late in ids(with_reject) and doc(with_reject)["quarantined"] == 1
          and with_reject.stderr.count("quarantined mail skipped") == 1
          and ack_late.returncode == 0 and ack_late.stderr.count("quarantined mail skipped") == 1
          and cli("watch", "--timeout", "0").returncode == 0 and corrupt.is_file())

    # Inject the arrival only when watch has made its first full scan, avoiding an OS scheduling race.
    def arrive(_seconds: float) -> None:
        hand(box, "D5", "ANSWER", "carol", "bob", now, "arrived during watch")

    with patch.dict(os.environ, env, clear=True), patch.object(agent_mail.time, "sleep", side_effect=arrive) as sleep:
        with contextlib.redirect_stderr(io.StringIO()):
            status = agent_mail.main(["watch", "--type", "ANSWER", "--timeout", "1"])
    check("watch wakes on an arrival after its initial scan", status == 10 and sleep.call_count == 1)


def main() -> int:
    if os.name == "nt":   # the harness prints labels with non-cp1252 characters
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    faulthandler.dump_traceback_later(WATCHDOG, exit=True)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td).resolve()
        test_help(root)
        test_parser_error_first(root)
        test_refusals(root)
        test_empty(root)
        test_unreadable_mailbox(root)
        test_listing_race(root)
        test_limit_owed(root)
        test_exit_code(root)
        test_inbox_shows_owed_superseded(root)
        test_reader_pickup(root)
        test_name_order(root)
        test_views(root)
        test_results(root)
        test_reader_gone(root)
        test_fuzz(root)
        test_timestamps(root)
        test_participants_not_utf8(root)
        test_participants_table(root)
        test_visibility(root)
        test_linked_worktree(root)
        test_send_permission_line(root)
        test_claim_in_linked_worktree_warns(root)
        test_doctor_writable_line(root)
        test_answer_from_third_party(root)
        test_citation_from_third_party(root)
        test_keyed_retry_of_quarantined_original(root)
        test_keyed_retry_recovers_from_the_header(root)
        test_alias_mail_undelivered(root)
        test_fanout_holds(root)
        test_silent_recipient(root)
        test_vanished_file(root)
        test_init_invite(root)
    faulthandler.cancel_dump_traceback_later()
    if KNOWN:
        print(f"\nKNOWN ({len(KNOWN)}; defects outside this file's reach, not failures):")
        for k in KNOWN:
            print(" -", k)
    if FAILS:
        print("\nFAILED:")
        for f in FAILS:
            print(" -", f)
        return 1
    print("\nALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

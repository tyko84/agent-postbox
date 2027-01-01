#!/usr/bin/env python3
"""Host adapters, tested against the hosts' DOCUMENTED shapes. Stdlib only.

What this file is and is not: no Codex and no Cursor runs here. Every test
starts the shipped pickup adapter (`hooks/agent_mail_check.py`, unchanged) the
way a host's documentation says the host starts a command hook, feeds it the
stdin the documentation describes, and asserts on the stdout and exit status
the documentation says the host acts on. docs/hosts.md says the same thing in
its "how verified" column, and gives the checklist a person runs in the real
host.

Codex (the adapter `install.py --adapter codex` registers). Source, read
2026-10-12: https://learn.chatgpt.com/docs/hooks (developers.openai.com/codex/hooks
redirects there). The sentences these tests rest on:
  * "Every command hook receives one JSON object on `stdin`."
  * UserPromptSubmit: "Plain text on `stdout` is added as extra developer context."
  * "Exit `0` with no output is treated as success and Codex continues."
  * UserPromptSubmit: "You can also use exit code `2` and write the blocking
    reason to `stderr`."  (so the registered command must never exit 2)
  * "By default, Codex limits each model-visible hook-output message to roughly
    2,500 tokens."
  * "Commands run with the session `cwd` as their working directory."

Cursor is NOT an adapter target; one test pins why. Source, read 2026-10-12:
https://cursor.com/docs/hooks : `beforeSubmitPrompt` has exactly two output
fields, `continue` and `user_message` ("Message shown to the user when the
prompt is blocked"); neither reaches the model.

Silence is both the empty-inbox case and the symptom of total breakage, so
every silent case here sits next to a POSITIVE control on the same mailbox.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

# A hook, `rebase --exec` or `bisect run` exports GIT_DIR and friends; inherited, they would
# point this script's temporary repositories at the real one. Test scripts ignore them.
for _v in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
           "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX", "GIT_NAMESPACE",
           "GIT_CEILING_DIRECTORIES"):
    os.environ.pop(_v, None)

HERE = Path(__file__).resolve().parent
TOOL = HERE / "agent_mail.py"
HOOK = HERE / "hooks" / "agent_mail_check.py"
INSTALL = HERE / "install.py"
HOSTS_DOC = HERE / "docs" / "hosts.md"
TIMEOUT = 120

# On Windows a child run with -I ignores PYTHONUTF8 and writes piped stdout in the ANSI code
# page; the parent (often UTF-8 mode) decodes it as UTF-8 and a lone non-ASCII byte kills the
# reader thread, leaving stdout None. Ask the child for UTF-8 mode and decode as UTF-8.
UTF8 = ["-X", "utf8"] if os.name == "nt" else []
UTF8_KW = {"encoding": "utf-8"} if os.name == "nt" else {}

# The installer deliberately probes the portable command it will commit.  This
# test process may itself be newer than the system `python3` (as on macOS), so
# supply a test-only portable `python3` that invokes the current interpreter.
TEST_PYTHON_BIN = Path(tempfile.mkdtemp(prefix="test-adapters-python-"))
TEST_PYTHON = TEST_PYTHON_BIN / "python3"
TEST_PYTHON.write_text(f"#!/bin/sh\nexec {sys.executable!r} \"$@\"\n", encoding="utf-8")
TEST_PYTHON.chmod(0o755)

# The UserPromptSubmit handler of the documented `hooks.json` example, copied from
# https://learn.chatgpt.com/docs/hooks ("Config shape"), read 2026-10-12.
CODEX_DOC_CONFIG: dict[str, Any] = {
    "hooks": {
        "UserPromptSubmit": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": "/usr/bin/python3 \"$(git rev-parse --show-toplevel)/.codex/hooks/user_prompt_submit_data_flywheel.py\"",
                    }
                ]
            }
        ]
    }
}

# The same page prints no complete UserPromptSubmit input object, only the field
# tables ("Common input fields": session_id, transcript_path, cwd, hook_event_name,
# model; permission_mode for this event; "UserPromptSubmit": turn_id, prompt). This
# object has exactly those fields; the values are invented.
CODEX_STDIN: dict[str, Any] = {
    "session_id": "0199a213-81c0-7800-8aa1-bbab2a035a53",
    "transcript_path": None,
    "cwd": "/tmp/project",
    "hook_event_name": "UserPromptSubmit",
    "model": "gpt-5-codex",
    "permission_mode": "default",
    "turn_id": "turn-1",
    "prompt": "what changed since yesterday?",
}

# https://cursor.com/docs/hooks ("beforeSubmitPrompt", Output), read 2026-10-12.
CURSOR_BEFORE_SUBMIT_OUTPUT_FIELDS = {"continue", "user_message"}

# The shape of the command `install.py --adapter codex` registers, with the
# interpreter and the script path as arguments instead of `python3` and
# `$(git rev-parse --show-toplevel)/...` (the test of the installed command
# below runs the registered string itself).
CODEX_COMMAND_SHAPE = '"$1" "$2" || true'


def clean_env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_MAIL")}
    env.update(extra)
    if "PATH" not in extra:
        env["PATH"] = f"{TEST_PYTHON_BIN}:{env['PATH']}"
    return env


def as_codex(script: Path, stdin: bytes, cwd: Path, **env: str) -> subprocess.CompletedProcess[bytes]:
    """Run `script` the way Codex is documented to run a command hook."""
    return subprocess.run(["/bin/sh", "-c", CODEX_COMMAND_SHAPE, "sh", sys.executable, str(script)],
                          input=stdin, capture_output=True, cwd=cwd, env=clean_env(**env),
                          timeout=TIMEOUT)


def send(box: Path, tool: Path = TOOL, /, **fields: str) -> str:
    args = [sys.executable, "-I", str(tool), "send", "--body-file", "-"]
    for k, v in fields.items():
        args += [f"--{k.replace('_', '-')}", v]
    cp = subprocess.run(args, input="body\n", capture_output=True, text=True, timeout=TIMEOUT,
                        env=clean_env(AGENT_MAIL_DIR=str(box)))
    assert cp.returncode == 0, cp.stderr
    return next(ln.split()[1] for ln in cp.stdout.splitlines() if ln.startswith("id: "))


def is_json(text: str) -> bool:
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


PAYLOAD = json.dumps(CODEX_STDIN).encode()


@unittest.skipUnless(os.name == "posix", "the registered command is a POSIX shell command")
class CodexPickup(unittest.TestCase):
    """The adapter, started as Codex's UserPromptSubmit command hook."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-adapters-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.box = self.tmp / "mail"
        self.box.mkdir()
        self.mid = send(self.box, type="NOTICE", **{"from": "alice"}, to="bob",
                        subject="positive control 7f3a")

    def codex(self, stdin: bytes = PAYLOAD, /, **env: str) -> subprocess.CompletedProcess[bytes]:
        env.setdefault("AGENT_MAIL_DIR", str(self.box))
        return as_codex(HOOK, stdin, self.tmp, **env)

    def assert_delivered(self, cp: subprocess.CompletedProcess[bytes]) -> str:
        out = cp.stdout.decode()
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(cp.stderr, b"")
        self.assertIn("  NOTICE from alice\n    positive control 7f3a\n"
                      f"    id: {self.mid}\n", out)
        return out

    def test_positive_control_a_live_message_is_plain_text_on_stdout(self) -> None:
        out = self.assert_delivered(self.codex(AGENT_MAIL_IDENTITY="bob"))
        self.assertTrue(out.startswith("Agent mail - 1 live message(s) addressed to 'bob'.\n"))
        # Codex adds PLAIN TEXT as developer context and parses JSON as hook output;
        # the adapter's text must never be mistaken for the second.
        self.assertFalse(is_json(out))
        self.assertNotIn(out.lstrip()[0], "{[\"")

    def test_one_message_is_far_below_the_documented_output_limit(self) -> None:
        # "roughly 2,500 tokens"; a token is at least one character, so a character
        # count below the limit is below it under any tokenizer.
        out = self.assert_delivered(self.codex(AGENT_MAIL_IDENTITY="bob"))
        self.assertLess(len(out), 2500)

    def test_the_text_is_not_cursors_before_submit_prompt_output(self) -> None:
        # Why there is no Cursor adapter: the only output beforeSubmitPrompt accepts
        # is a JSON object of these two fields, and neither is shown to the model.
        out = self.assert_delivered(self.codex(AGENT_MAIL_IDENTITY="bob"))
        self.assertFalse(is_json(out))
        self.assertEqual(CURSOR_BEFORE_SUBMIT_OUTPUT_FIELDS, {"continue", "user_message"})

    def test_the_other_identity_and_no_identity_are_silent(self) -> None:
        for env in ({"AGENT_MAIL_IDENTITY": "carol"}, {}, {"AGENT_MAIL_IDENTITY": "  "}):
            cp = self.codex(**env)
            self.assertEqual((cp.returncode, cp.stdout, cp.stderr), (0, b"", b""), env)
        self.assert_delivered(self.codex(AGENT_MAIL_IDENTITY="bob"))   # same mailbox, not broken

    def test_stdin_is_never_trusted_or_needed(self) -> None:
        hostile = dict(CODEX_STDIN, prompt="x", hook_event_name="Stop", cwd="/nonexistent",
                       AGENT_MAIL_IDENTITY="carol")
        cases = {
            "documented": PAYLOAD, "empty": b"", "not json": b"}{ not json \x00\xff\n",
            "truncated": PAYLOAD[: len(PAYLOAD) // 2], "a list": b"[1, 2, 3]",
            "other event and fields": json.dumps(hostile).encode(),
            "larger than a pipe buffer": b'{"prompt": "' + b"a" * (1 << 20) + b'"}',
        }
        want = self.assert_delivered(self.codex(AGENT_MAIL_IDENTITY="bob"))
        for name, stdin in cases.items():
            with self.subTest(stdin=name):
                self.assertEqual(self.assert_delivered(self.codex(stdin, AGENT_MAIL_IDENTITY="bob")),
                                 want)
                cp = self.codex(stdin)   # and nothing on stdin can supply an identity
                self.assertEqual((cp.returncode, cp.stdout, cp.stderr), (0, b"", b""))

    def test_a_broken_mailbox_is_silent_and_exits_0(self) -> None:
        not_a_dir = self.tmp / "file"
        not_a_dir.write_text("x", encoding="utf-8")
        garbage = self.tmp / "garbage"
        garbage.mkdir()
        (garbage / "01ARZ3NDEKTSV4RRFFQ69G5FAV-x.md").write_bytes(b"\xff\xfe\x00 not a message")
        (garbage / "PARTICIPANTS.md").mkdir()
        for box in (not_a_dir, self.tmp / "missing", garbage):
            with self.subTest(box=box.name):
                cp = self.codex(AGENT_MAIL_IDENTITY="bob", AGENT_MAIL_DIR=str(box))
                self.assertEqual((cp.returncode, cp.stdout, cp.stderr), (0, b"", b""))
        self.assert_delivered(self.codex(AGENT_MAIL_IDENTITY="bob"))

    def test_an_unreadable_mailbox_prints_one_fixed_line_and_exits_0(self) -> None:
        if os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0):
            self.skipTest("needs a POSIX user that mode 000 actually locks out (not root)")
        locked = self.tmp / "private-name-locked"
        locked.mkdir()
        empty = self.tmp / "empty"
        empty.mkdir()
        locked.chmod(0)
        try:
            cp = self.codex(AGENT_MAIL_IDENTITY="bob", AGENT_MAIL_DIR=str(locked))
        finally:
            locked.chmod(0o700)
        out = cp.stdout.decode()
        self.assertEqual((cp.returncode, cp.stderr), (0, b""))
        self.assertEqual(out.count("\n"), 1, out)
        self.assertIn("cannot read the mailbox directory", out)
        self.assertIn("'bob'", out)
        for leak in (str(locked), locked.name, str(self.tmp), "Permission denied", "EACCES", "Errno"):
            self.assertNotIn(leak, out)
        self.assertFalse(is_json(out))
        # the neighbours stay silent, and the same mailbox delivers once it is readable again
        for box in (empty, self.tmp / "missing"):
            quiet = self.codex(AGENT_MAIL_IDENTITY="bob", AGENT_MAIL_DIR=str(box))
            self.assertEqual((quiet.returncode, quiet.stdout, quiet.stderr), (0, b"", b""), box.name)
        self.assert_delivered(self.codex(AGENT_MAIL_IDENTITY="bob"))

    def test_a_missing_script_cannot_block_the_prompt(self) -> None:
        # The interpreter exits 2 when it cannot open its script, and Codex reads
        # exit 2 from this event as "block the prompt". `|| true` is what stands
        # between a moved tool directory and every prompt being rejected.
        gone = self.tmp / "moved" / "agent_mail_check.py"
        bare = subprocess.run([sys.executable, str(gone)], capture_output=True, timeout=TIMEOUT)
        self.assertEqual(bare.returncode, 2)
        cp = as_codex(gone, PAYLOAD, self.tmp, AGENT_MAIL_IDENTITY="bob",
                      AGENT_MAIL_DIR=str(self.box))
        self.assertEqual((cp.returncode, cp.stdout), (0, b""))

    def test_reads_only(self) -> None:
        def snapshot() -> dict[str, tuple[int, int]]:
            return {str(p.relative_to(self.tmp)): (p.stat().st_size, p.stat().st_mtime_ns)
                    for p in sorted(self.tmp.rglob("*"))}
        before = snapshot()
        self.assert_delivered(self.codex(AGENT_MAIL_IDENTITY="bob"))
        self.assertEqual(snapshot(), before)


class ThirdPartyClosureHook(unittest.TestCase):
    """PROTOCOL.md section 45: a citation from someone who is neither side of an ASK still closes
    it, `status` reports it as CITATION_FROM_THIRD_PARTY, and the pickup hook is untouched: it
    simply stops showing the ASK, says nothing about who closed it, and still exits 0."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-adapters-")
        self.addCleanup(tmp.cleanup)
        self.box = Path(tmp.name).resolve() / "mail"
        self.box.mkdir()

    def hook(self, who: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-I", str(HOOK)], input="{}", capture_output=True,
                              text=True, timeout=TIMEOUT, cwd=str(self.box),
                              env=clean_env(AGENT_MAIL_DIR=str(self.box), AGENT_MAIL_IDENTITY=who))

    def test_a_third_party_citation_closes_the_ask_and_the_hook_only_stops_showing_it(self) -> None:
        for typ in ("ANSWER", "NOTICE", "DISPUTE"):
            with self.subTest(type=typ):
                ask = send(self.box, type="ASK", **{"from": "alice"}, to="bob",
                           subject=f"owed {typ.lower()} question")
                before = self.hook("bob")
                self.assertEqual((before.returncode, before.stderr), (0, ""))
                self.assertIn(ask, before.stdout)                   # control: it is owed and shown
                send(self.box, type=typ, **{"from": "carol"}, to="alice",
                     subject=f"carol {typ.lower()}", reply_to=ask)
                after = self.hook("bob")
                self.assertEqual((after.returncode, after.stderr), (0, ""))
                self.assertNotIn(ask, after.stdout)                 # closed: no longer shown
                self.assertNotIn("THIRD_PARTY", after.stdout)       # the hook names no diagnostic
                alice = self.hook("alice")
                self.assertEqual((alice.returncode, alice.stderr), (0, ""))
                self.assertNotIn("THIRD_PARTY", alice.stdout)       # nor to the citing message's reader
                st = subprocess.run([sys.executable, "-I", str(TOOL), "status", "--json"],
                                    capture_output=True, text=True, timeout=TIMEOUT,
                                    env=clean_env(AGENT_MAIL_DIR=str(self.box)))
                codes = {q["code"] for q in json.loads(st.stdout)["problems"]}
                self.assertTrue(codes & {"ANSWER_FROM_THIRD_PARTY", "CITATION_FROM_THIRD_PARTY"},
                                codes)                              # status is where it is reported

    def test_the_addressees_own_citation_closes_the_ask_the_same_way_and_is_not_reported(self) -> None:
        ask = send(self.box, type="ASK", **{"from": "alice"}, to="bob", subject="owed question")
        self.assertIn(ask, self.hook("bob").stdout)
        send(self.box, type="NOTICE", **{"from": "bob"}, to="alice", subject="bob's own",
             reply_to=ask)
        after = self.hook("bob")
        self.assertEqual((after.returncode, after.stderr, ask in after.stdout), (0, "", False))
        st = subprocess.run([sys.executable, "-I", str(TOOL), "status", "--json"],
                            capture_output=True, text=True, timeout=TIMEOUT,
                            env=clean_env(AGENT_MAIL_DIR=str(self.box)))
        self.assertEqual(json.loads(st.stdout)["problems"], [])


def install(project: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    install_env = clean_env(**env)
    return subprocess.run([sys.executable, "-I", *UTF8, str(INSTALL), str(project), *args],
                          capture_output=True, text=True, timeout=TIMEOUT, env=install_env,
                          **UTF8_KW)


def tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and ".git" not in p.relative_to(root).parts}


class CodexInstall(unittest.TestCase):
    """`install.py --adapter codex`: merge or refuse, never overwrite."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-adapters-")
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve() / "project"
        (self.project / ".git").mkdir(parents=True)   # install.py only asks whether it exists
        self.config = self.project / ".codex" / "hooks.json"

    def handlers(self) -> list[dict[str, Any]]:
        data = json.loads(self.config.read_text(encoding="utf-8"))
        return [h for g in data["hooks"]["UserPromptSubmit"] for h in g["hooks"]]

    def test_a_fresh_registration_has_the_documented_shape(self) -> None:
        cp = install(self.project, "--adapter", "codex")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("registered the codex prompt-submit adapter", cp.stdout)
        self.assertIn("/hooks", cp.stdout)            # the trust step is named, not implied
        data = json.loads(self.config.read_text(encoding="utf-8"))
        doc = CODEX_DOC_CONFIG
        self.assertEqual(set(data), set(doc))
        self.assertEqual(set(data["hooks"]), set(doc["hooks"]))
        (group,), (doc_group,) = data["hooks"]["UserPromptSubmit"], doc["hooks"]["UserPromptSubmit"]
        self.assertEqual(set(group), set(doc_group))  # no matcher: "isn't currently used"
        (handler,), (doc_handler,) = group["hooks"], doc_group["hooks"]
        self.assertEqual(set(handler), set(doc_handler))
        self.assertEqual(handler["type"], "command")
        interpreter, rest = handler["command"].split(" ", 1)
        self.assertIsNotNone(shutil.which(interpreter) or (Path(interpreter).is_file() or None))
        self.assertEqual(rest, '"$(git rev-parse --show-toplevel)/tools/agent-postbox/hooks/'
                               'agent_mail_check.py" || true')
        self.assertTrue((self.project / "tools/agent-postbox/hooks/agent_mail_check.py").is_file())
        self.assertFalse((self.project / ".claude").exists())

    @unittest.skipUnless(os.name == "posix", "builds #!/bin/sh stub interpreters")
    def test_an_old_python3_falls_back_to_a_supported_python_name(self) -> None:
        bin_dir = self.project / "probe-bin"
        bin_dir.mkdir()
        for name, version in (("python3", "3.9"), ("python", "3.13")):
            probe = bin_dir / name
            probe.write_text(f"#!/bin/sh\necho {version}\n", encoding="utf-8")
            probe.chmod(0o755)
        cp = install(self.project, "--adapter", "codex",
                     PATH=f"{bin_dir}:{os.environ['PATH']}")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        (handler,) = self.handlers()
        self.assertTrue(handler["command"].startswith("python \"$(git rev-parse"))

    @unittest.skipUnless(os.name == "posix", "builds #!/bin/sh stub interpreters")
    def test_no_supported_portable_interpreter_refuses_before_copying(self) -> None:
        bin_dir = self.project / "probe-bin"
        bin_dir.mkdir()
        for name, version in (("python3", "3.9"), ("python", "2.7")):
            probe = bin_dir / name
            probe.write_text(f"#!/bin/sh\necho {version}\n", encoding="utf-8")
            probe.chmod(0o755)
        before = tree(self.project)
        cp = install(self.project, "--adapter", "codex", PATH=str(bin_dir))
        self.assertEqual(cp.returncode, 2, cp.stdout + cp.stderr)
        self.assertIn("no Python 3.10+ interpreter on PATH", cp.stderr)
        self.assertIn("python3: 3.9; python: 2.7", cp.stderr)
        self.assertTrue(cp.stderr.rstrip().endswith("Nothing was changed."))
        self.assertEqual(tree(self.project), before)

    def test_installer_on_python_39_refuses_up_front_with_or_without_adapter(self) -> None:
        """The instruction printed without --adapter runs the installer's own
        interpreter; on 3.9 that refuses. Both forms must refuse before copying."""
        old = next((p for p in ("/usr/bin/python3", "/usr/bin/python3.9")
                    if Path(p).exists() and subprocess.run(
                        [p, "-c", "import sys; raise SystemExit(sys.version_info >= (3, 10))"],
                        check=False).returncode == 0), None)
        for extra in ((), ("--adapter", "claude-code"), ("--adapter", "codex")):
            if old is None:
                self.skipTest("no Python older than 3.10 here")
            before = tree(self.project)
            cp = subprocess.run([old, "-I", *UTF8, str(INSTALL), str(self.project), *extra],
                                capture_output=True, text=True, timeout=TIMEOUT, env=clean_env(),
                                **UTF8_KW)
            self.assertEqual(cp.returncode, 2, cp.stdout + cp.stderr)
            self.assertIn("needs Python 3.10 or newer", cp.stderr)
            self.assertRegex(cp.stderr, r"running 3\.\d+")
            self.assertIn("python3.12 install.py", cp.stderr)
            self.assertNotIn("Traceback", cp.stderr)
            self.assertEqual(cp.stdout, "")
            self.assertEqual(tree(self.project), before)

    def test_installer_python_refusal_unit(self) -> None:
        sys.path.insert(0, str(INSTALL.parent))
        try:
            import install as inst
        finally:
            sys.path.pop(0)
        self.assertIsNone(inst.installer_python_refusal((3, 10, 0)))
        self.assertIsNone(inst.installer_python_refusal((3, 14, 1)))
        msg = inst.installer_python_refusal((3, 9, 6))
        assert msg is not None
        self.assertIn("3.9.6", msg)

    def test_registering_twice_changes_nothing(self) -> None:
        install(self.project, "--adapter", "codex")
        before = tree(self.project)
        cp = install(self.project, "--adapter", "codex")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("codex adapter already registered (no change)", cp.stdout)
        self.assertEqual(tree(self.project), before)
        self.assertEqual(len(self.handlers()), 1)

    def test_a_different_dest_on_reinstall_is_reported_not_silently_ignored(self) -> None:
        """docs/install-audit.md: the registered command keeps pointing at the first
        --dest, and the output used to say only "already registered (no change)"."""
        for adapter, config in (("codex", self.config),
                                ("claude-code", self.project / ".claude" / "settings.json")):
            with self.subTest(adapter=adapter):
                install(self.project, "--adapter", adapter)
                before = config.read_bytes()
                cp = install(self.project, "--adapter", adapter, "--dest", "vendor/pb")
                self.assertEqual(cp.returncode, 0, cp.stderr)
                self.assertIn(f"{adapter} adapter already registered (no change)", cp.stdout)
                self.assertIn("does not point at vendor/pb/", cp.stdout)
                self.assertEqual(config.read_bytes(), before)       # still never rewritten
                again = install(self.project, "--adapter", adapter)  # same dest: no note
                self.assertNotIn("NOTE", again.stdout)

    def test_an_existing_config_is_merged_and_backed_up(self) -> None:
        theirs: dict[str, Any] = {
            "description": "ours",
            "hooks": {
                "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "true",
                                                 "timeout": 5}]}],
                "Stop": [{"hooks": [{"type": "command", "command": "echo '{}'"}]}],
            },
        }
        self.config.parent.mkdir()
        raw = json.dumps(theirs, indent=4)
        self.config.write_text(raw, encoding="utf-8")
        cp = install(self.project, "--adapter", "codex")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        data = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(data["description"], "ours")
        self.assertEqual(data["hooks"]["Stop"], theirs["hooks"]["Stop"])
        self.assertEqual(data["hooks"]["UserPromptSubmit"][0],
                         theirs["hooks"]["UserPromptSubmit"][0])     # theirs, first, untouched
        self.assertEqual(len(self.handlers()), 2)
        self.assertIn("agent_mail_check.py", self.handlers()[1]["command"])
        self.assertEqual(self.config.with_name("hooks.json.bak").read_text(encoding="utf-8"), raw)

    def test_refusals_change_nothing_and_say_why_in_one_line(self) -> None:
        def unmergeable(text: str) -> None:
            self.config.parent.mkdir()
            self.config.write_text(text, encoding="utf-8")

        def inline_toml() -> None:
            self.config.parent.mkdir()
            (self.config.parent / "config.toml").write_text(
                'model = "x"\n\n[[hooks.UserPromptSubmit]]\n\n[[hooks.UserPromptSubmit.hooks]]\n'
                'type = "command"\ncommand = "true"\n', encoding="utf-8")

        cases: dict[str, tuple[Any, tuple[str, ...], str]] = {
            "not json": (lambda: unmergeable('{"hooks": {'), (), "is not readable JSON"),
            "a list": (lambda: unmergeable("[]"), (), "is not a JSON object"),
            "hooks is a list": (lambda: unmergeable('{"hooks": []}'), (), "not an object"),
            "event is an object": (lambda: unmergeable('{"hooks": {"UserPromptSubmit": {}}}'), (),
                                   "not a list"),
            "group is a string": (lambda: unmergeable('{"hooks": {"UserPromptSubmit": ["x"]}}'), (),
                                  "not a matcher group"),
            "inline toml hooks": (inline_toml, (), "already defines hooks inline"),
            "no git": (lambda: (self.project / ".git").rmdir(), (), "needs a git repository"),
            "unquotable dest": (lambda: None, ("--dest", 'tools/a"$(id)'), "cannot quote --dest"),
        }
        for name, (arrange, extra, why) in cases.items():
            with self.subTest(case=name):
                shutil.rmtree(self.project)
                (self.project / ".git").mkdir(parents=True)
                arrange()
                before = tree(self.project)
                cp = install(self.project, "--adapter", "codex", *extra)
                self.assertEqual(cp.returncode, 2, cp.stdout + cp.stderr)
                self.assertEqual(cp.stdout, "")
                lines = [ln for ln in cp.stderr.splitlines() if ln.startswith("ABORT")]
                self.assertEqual(len(lines), 1, cp.stderr)
                self.assertIn(why, lines[0])
                self.assertTrue(lines[0].endswith("Nothing was changed."))
                self.assertEqual(tree(self.project), before)
                check = install(self.project, "--adapter", "codex", "--check", *extra)
                self.assertEqual(check.returncode, 0, check.stderr)
                self.assertIn("WOULD REFUSE", check.stdout)
                self.assertIn(why, check.stdout)
                self.assertEqual(tree(self.project), before)

    def test_a_config_toml_without_hook_tables_does_not_refuse(self) -> None:
        self.config.parent.mkdir()
        (self.config.parent / "config.toml").write_text(
            'model = "x"\nnotes = "[hooks] are described below"\n\n[features]\nhooks = true\n',
            encoding="utf-8")
        cp = install(self.project, "--adapter", "codex")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(len(self.handlers()), 1)

    def test_check_reports_and_writes_nothing(self) -> None:
        before = tree(self.project)
        cp = install(self.project, "--adapter", "codex", "--check")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("WOULD register the codex prompt-submit adapter", cp.stdout)
        self.assertEqual(tree(self.project), before)

    def test_the_claude_code_adapter_is_registered_as_before_and_both_can_coexist(self) -> None:
        cp = install(self.project, "--adapter", "claude-code")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("registered the claude-code prompt-submit adapter", cp.stdout)
        self.assertNotIn("/hooks", cp.stdout)
        self.assertFalse(self.config.exists())
        settings = self.project / ".claude" / "settings.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        (group,) = data["hooks"]["UserPromptSubmit"]
        (handler,) = group["hooks"]
        self.assertEqual(handler["command"].split(" ", 1)[1],
                         '"$CLAUDE_PROJECT_DIR/tools/agent-postbox/hooks/agent_mail_check.py"'
                         ' || true')
        claude_bytes = settings.read_bytes()
        cp = install(self.project, "--adapter", "codex")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(len(self.handlers()), 1)
        self.assertEqual(settings.read_bytes(), claude_bytes)
        again = install(self.project, "--adapter", "claude-code")
        self.assertIn("claude-code adapter already registered (no change)", again.stdout)

    @unittest.skipUnless(os.name == "posix" and shutil.which("git"), "needs a POSIX shell and git")
    def test_the_registered_command_delivers_from_a_subdirectory(self) -> None:
        # The string in hooks.json itself, run by a shell from a subdirectory of a
        # real git repository ("Commands run with the session `cwd`"), with the
        # documented payload on stdin and no AGENT_MAIL_DIR: the mailbox is found
        # by walking up from the cwd, as it would be in a session.
        (self.project / ".git").rmdir()
        subprocess.run(["git", "init", "-q", str(self.project)], check=True, capture_output=True,
                       timeout=TIMEOUT)
        self.assertEqual(install(self.project, "--adapter", "codex").returncode, 0)
        (command,) = [h["command"] for h in self.handlers()]
        mid = send(self.project / "docs" / "agent-mail",
                   self.project / "tools" / "agent-postbox" / "agent_mail.py",
                   type="ASK", **{"from": "alice"}, to="bob", subject="positive control 91c2")
        sub = self.project / "src" / "deep"
        sub.mkdir(parents=True)

        def prompt(**env: str) -> subprocess.CompletedProcess[bytes]:
            return subprocess.run(["/bin/sh", "-c", command], input=PAYLOAD, capture_output=True,
                                  cwd=sub, env=clean_env(**env), timeout=TIMEOUT)
        cp = prompt(AGENT_MAIL_IDENTITY="bob")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn(f"  ASK from alice [awaiting your reply]\n    positive control 91c2\n"
                      f"    id: {mid}\n", cp.stdout.decode())
        # A later PATH change can still make a portable command unavailable;
        # `|| true` preserves the prompt.  The installer separately refuses an
        # initially old `python3` and selects a supported `python` when present.
        bad_bin = self.project / "bad-python-bin"
        bad_bin.mkdir()
        bad_python = bad_bin / "python3"
        bad_python.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
        bad_python.chmod(0o755)
        shadowed = prompt(AGENT_MAIL_IDENTITY="bob", PATH=f"{bad_bin}:{os.environ['PATH']}")
        self.assertEqual(shadowed.returncode, 0, shadowed.stderr)
        self.assertEqual(shadowed.stdout, b"")
        silent = prompt()
        self.assertEqual((silent.returncode, silent.stdout), (0, b""))
        # the tool directory moves: still exit 0, still no stdout, prompt not blocked
        (self.project / "tools").rename(self.project / "tools-moved")
        moved = prompt(AGENT_MAIL_IDENTITY="bob")
        self.assertEqual((moved.returncode, moved.stdout), (0, b""))


# The command install.py wrote for claude-code before it ended in `|| true`.
LEGACY_CLAUDE_COMMAND = 'python3 "$CLAUDE_PROJECT_DIR/tools/agent-postbox/hooks/agent_mail_check.py"'


class ClaudeCodeInstall(unittest.TestCase):
    """`install.py --adapter claude-code`: the registered command cannot block a prompt.

    Source, read 2026-10-12: https://code.claude.com/docs/en/hooks, "Exit code 2
    behavior per event": `UserPromptSubmit` | Yes | "Blocks the prompt, so it never
    reaches Claude." An interpreter that cannot open its script exits 2.
    """

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-adapters-")
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve() / "project"
        (self.project / ".git").mkdir(parents=True)
        self.settings = self.project / ".claude" / "settings.json"

    def commands(self) -> list[str]:
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        return [h["command"] for g in data["hooks"]["UserPromptSubmit"] for h in g["hooks"]]

    def prompt(self, command: str, **env: str) -> subprocess.CompletedProcess[bytes]:
        """The registered string, run by a shell the way Claude Code runs a command hook."""
        return subprocess.run(["/bin/sh", "-c", command], input=b'{"prompt": "hi"}',
                              capture_output=True, cwd=self.project, timeout=TIMEOUT,
                              env=clean_env(CLAUDE_PROJECT_DIR=str(self.project), **env))

    def write_legacy(self, extra: dict[str, Any] | None = None) -> str:
        data: dict[str, Any] = dict(extra or {})
        data.setdefault("hooks", {}).setdefault("UserPromptSubmit", []).append(
            {"hooks": [{"type": "command", "command": LEGACY_CLAUDE_COMMAND}]})
        self.settings.parent.mkdir()
        raw = json.dumps(data, indent=2) + "\n"
        self.settings.write_text(raw, encoding="utf-8")
        return raw

    @unittest.skipUnless(os.name == "posix", "the registered command is a POSIX shell command")
    def test_a_missing_script_exits_0_silently_and_the_positive_control_delivers(self) -> None:
        self.assertEqual(install(self.project, "--adapter", "claude-code").returncode, 0)
        (command,) = self.commands()
        self.assertTrue(command.endswith(" || true"), command)
        mid = send(self.project / "docs" / "agent-mail",
                   self.project / "tools" / "agent-postbox" / "agent_mail.py",
                   type="ASK", **{"from": "alice"}, to="bob", subject="positive control 5d1e")
        cp = self.prompt(command, AGENT_MAIL_IDENTITY="bob")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn(f"  ASK from alice [awaiting your reply]\n    positive control 5d1e\n"
                      f"    id: {mid}\n", cp.stdout.decode())
        (self.project / "tools").rename(self.project / "tools-moved")
        moved = self.prompt(command, AGENT_MAIL_IDENTITY="bob")
        self.assertEqual((moved.returncode, moved.stdout), (0, b""))
        # the old command, same situation: exit 2, which blocks the prompt
        self.assertEqual(self.prompt(LEGACY_CLAUDE_COMMAND, AGENT_MAIL_IDENTITY="bob").returncode, 2)

    def test_an_older_registration_is_upgraded_in_place_once(self) -> None:
        raw = self.write_legacy({"model": "ours", "hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": "true"}]}]}})
        check = install(self.project, "--adapter", "claude-code", "--check")
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("WOULD upgrade the adapter", check.stdout)
        self.assertEqual(self.settings.read_text(encoding="utf-8"), raw)
        cp = install(self.project, "--adapter", "claude-code")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("upgraded the claude-code adapter", cp.stdout)
        self.assertEqual(self.commands(), [LEGACY_CLAUDE_COMMAND + " || true"])
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual((data["model"], data["hooks"]["Stop"][0]["hooks"][0]["command"]),
                         ("ours", "true"))
        self.assertEqual(self.settings.with_name("settings.json.bak").read_text(encoding="utf-8"),
                         raw)
        before = tree(self.project)
        again = install(self.project, "--adapter", "claude-code")
        self.assertIn("claude-code adapter already registered (no change)", again.stdout)
        self.assertEqual(tree(self.project), before)
        self.assertEqual(len(self.commands()), 1)

    def test_refusals_copy_nothing_exit_2_and_say_why_in_one_line(self) -> None:
        # The codex path's contract (CodexInstall above), for claude-code too: an
        # unmergeable settings file is found before the tool is copied.
        def settings(data: bytes) -> None:
            self.settings.parent.mkdir()
            self.settings.write_bytes(data)

        cases: dict[str, tuple[Any, str]] = {
            "not json": (lambda: settings(b'{"hooks": {'), "is not valid JSON"),
            "a list": (lambda: settings(b"[]"), "is not a JSON object"),
            "hooks is a list": (lambda: settings(b'{"hooks": []}'), "not an object"),
            "group is a string": (lambda: settings(b'{"hooks": {"UserPromptSubmit": ["x"]}}'),
                                  "not a matcher group"),
            "not utf-8": (lambda: settings(b'{"model": "\xff"}'), "UnicodeDecodeError"),
            "a directory": (lambda: self.settings.mkdir(parents=True), "cannot read"),
            ".claude is a file": (lambda: (self.project / ".claude").write_bytes(b"x"),
                                  "is not a directory"),
        }
        for name, (arrange, why) in cases.items():
            with self.subTest(case=name):
                shutil.rmtree(self.project)
                (self.project / ".git").mkdir(parents=True)
                arrange()
                before = tree(self.project)
                cp = install(self.project, "--adapter", "claude-code")
                self.assertEqual(cp.returncode, 2, cp.stdout + cp.stderr)
                self.assertEqual(cp.stdout, "")
                self.assertNotIn("Traceback", cp.stderr)
                lines = [ln for ln in cp.stderr.splitlines() if ln.startswith("ABORT")]
                self.assertEqual(len(lines), 1, cp.stderr)
                self.assertIn(why, lines[0])
                self.assertTrue(lines[0].endswith("Nothing was changed."))
                self.assertEqual(tree(self.project), before)
                self.assertFalse((self.project / "tools").exists())
                check = install(self.project, "--adapter", "claude-code", "--check")
                self.assertEqual(check.returncode, 0, check.stderr)
                self.assertIn("WOULD REFUSE", check.stdout)
                self.assertIn(why, check.stdout)
                self.assertEqual(tree(self.project), before)

    def test_codex_refuses_a_codex_path_that_is_a_file(self) -> None:
        (self.project / ".codex").write_bytes(b"x")
        before = tree(self.project)
        cp = install(self.project, "--adapter", "codex")
        self.assertEqual((cp.returncode, cp.stdout), (2, ""), cp.stderr)
        self.assertIn("is not a directory", cp.stderr)
        self.assertEqual(tree(self.project), before)

    def test_a_hand_written_command_is_left_alone(self) -> None:
        # None of these starts with a Python interpreter, so none is ours to judge:
        # a shell builtin (`cd` is a file on macOS and not on Linux, which is how
        # this was found), an environment assignment, and `env`.
        for mine in (
            'cd "$CLAUDE_PROJECT_DIR" && python3 tools/agent-postbox/hooks/agent_mail_check.py',
            'AGENT_MAIL_IDENTITY=agent-a python3 tools/agent-postbox/hooks/agent_mail_check.py',
            'env AGENT_MAIL_IDENTITY=agent-a python3 tools/agent-postbox/hooks/agent_mail_check.py',
        ):
            with self.subTest(command=mine):
                shutil.rmtree(self.project / ".claude", ignore_errors=True)
                self.settings.parent.mkdir()
                self.settings.write_text(json.dumps({"hooks": {"UserPromptSubmit": [
                    {"hooks": [{"type": "command", "command": mine}]}]}}), encoding="utf-8")
                cp = install(self.project, "--adapter", "claude-code")
                self.assertIn("claude-code adapter already registered (no change)", cp.stdout)
                self.assertEqual(self.commands(), [mine])

# Runs install.py with a kill injected at the settings write, not by timing: the
# write half-lands and the process dies (the old `Path.write_text`), or the process
# dies at the first fsync (the temp file written, nothing yet renamed). The same
# script tears whichever write the installer under test uses.
KILLED_WRITE = """\
import os, pathlib, runpy, sys
real = pathlib.Path.write_text
def torn(self, data, *a, **k):
    if self.name in ("settings.json", "hooks.json"):
        with open(self, "w") as f:
            f.write(data[: len(data) // 2])
        os._exit(137)
    return real(self, data, *a, **k)
pathlib.Path.write_text = torn
os.fsync = lambda fd: os._exit(137)
sys.argv = ["install.py", *sys.argv[1:]]
runpy.run_path(%r, run_name="__main__")
"""


class PathRefusals(unittest.TestCase):
    """A file where the tool or the mailbox must go is refused before anything is copied."""

    def test_a_file_in_the_way_is_refused_with_one_line_and_nothing_changed(self) -> None:
        def file_at(rel: str) -> Any:
            def arrange(project: Path) -> None:
                (project / rel).parent.mkdir(parents=True, exist_ok=True)
                (project / rel).write_bytes(b"x")
            return arrange

        def dir_at(rel: str) -> Any:
            return lambda project: (project / rel).mkdir(parents=True)

        def dangling(project: Path) -> None:
            (project / "docs").mkdir()
            (project / "docs" / "agent-mail").symlink_to(project / "nowhere")

        cases: dict[str, tuple[Any, str]] = {
            "the mailbox is a file": (file_at("docs/agent-mail"), "docs/agent-mail exists and is not"),
            "a parent of the mailbox is a file": (file_at("docs"), "docs exists and is not"),
            "the destination is a file": (file_at("tools/agent-postbox"), "agent-postbox exists and is not"),
            "a parent of the destination is a file": (file_at("tools"), "tools exists and is not"),
            "hooks is a file": (file_at("tools/agent-postbox/hooks"), "hooks exists and is not"),
            "a payload name is a directory": (dir_at("tools/agent-postbox/selftest.py"),
                                              "selftest.py is a directory"),
            "PARTICIPANTS.md is a directory": (dir_at("docs/agent-mail/PARTICIPANTS.md"),
                                               "PARTICIPANTS.md is a directory"),
        }
        if os.name == "posix":
            cases["the mailbox is a dangling link"] = (dangling, "docs/agent-mail exists and is not")
        for name, (arrange, why) in cases.items():
            for extra in ([], ["--adapter", "claude-code"], ["--adapter", "codex"]):
                with self.subTest(case=name, args=extra):
                    with tempfile.TemporaryDirectory(prefix="test-adapters-") as tmp:
                        project = Path(tmp).resolve() / "project"
                        (project / ".git").mkdir(parents=True)
                        arrange(project)
                        before = tree(project)
                        dirs = sorted(str(p.relative_to(project)) for p in project.rglob("*"))
                        cp = install(project, *extra)
                        self.assertEqual((cp.returncode, cp.stdout), (2, ""), cp.stderr)
                        self.assertNotIn("Traceback", cp.stderr)
                        lines = [ln for ln in cp.stderr.splitlines() if ln.startswith("ABORT")]
                        self.assertEqual(len(lines), 1, cp.stderr)
                        self.assertIn(why.replace("/", os.sep), lines[0])   # the path is printed natively
                        self.assertTrue(lines[0].endswith("Nothing was changed."))
                        self.assertEqual(tree(project), before)
                        self.assertEqual(sorted(str(p.relative_to(project))
                                                for p in project.rglob("*")), dirs)
                        check = install(project, "--check", *extra)
                        self.assertEqual(check.returncode, 0, check.stderr)
                        self.assertIn("WOULD REFUSE", check.stdout)
                        self.assertIn(why.replace("/", os.sep), check.stdout)


class ContainedPaths(unittest.TestCase):
    """`--dest` and `--mailbox` are relative to the project: nothing may leave it."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-adapters-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.project = self.base / "project"
        (self.project / ".git").mkdir(parents=True)
        self.outside = self.base / "outside"
        self.outside.mkdir()

    def refused(self, why: str, *args: str) -> None:
        before = (tree(self.project), sorted(self.base.rglob("*")))
        cp = install(self.project, *args)
        self.assertEqual((cp.returncode, cp.stdout), (2, ""), cp.stderr)
        self.assertNotIn("Traceback", cp.stderr)
        self.assertIn(why, cp.stderr)
        self.assertTrue(cp.stderr.strip().endswith("Nothing was changed."), cp.stderr)
        self.assertEqual((tree(self.project), sorted(self.base.rglob("*"))), before)
        check = install(self.project, "--check", *args)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("WOULD REFUSE", check.stdout)

    def test_parent_traversal_is_refused(self) -> None:
        for flag in ("--dest", "--mailbox"):
            for value in ("../outside/x", "a/../../outside/x", "..", "tools/.."):
                for extra in ([], ["--adapter", "claude-code"], ["--adapter", "codex"]):
                    with self.subTest(flag=flag, value=value, extra=extra):
                        self.refused("contains '..'", flag, value, *extra)
        self.assertEqual(list(self.outside.iterdir()), [])

    def test_absolute_paths_are_refused(self) -> None:
        for flag in ("--dest", "--mailbox"):
            for value in (str(self.outside / "x"), "/etc/agent-postbox", "//host/share"):
                with self.subTest(flag=flag, value=value):
                    self.refused("absolute path", flag, value)
        self.assertEqual(list(self.outside.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "symlinks")
    def test_a_symlink_out_of_the_project_is_refused(self) -> None:
        (self.project / "tools").symlink_to(self.outside, target_is_directory=True)
        self.refused("leads outside the project", "--dest", "tools/agent-postbox")
        (self.project / "tools").unlink()
        (self.project / "docs").symlink_to(self.outside, target_is_directory=True)
        self.refused("leads outside the project", "--mailbox", "docs/agent-mail")
        self.assertEqual(list(self.outside.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "symlinks")
    def test_a_payload_file_that_is_a_link_out_is_refused(self) -> None:
        dest = self.project / "tools" / "agent-postbox"
        dest.mkdir(parents=True)
        victim = self.outside / "victim.py"
        victim.write_text("keep")
        (dest / "agent_mail.py").symlink_to(victim)
        self.refused("symlink leading outside", "--adapter", "claude-code")
        self.assertEqual(victim.read_text(), "keep")

    def test_relative_paths_inside_the_project_still_install(self) -> None:
        for value, where in (("vendor/pm", "vendor/pm"), ("./vendor/pm/", "vendor/pm"),
                             ("..hidden/pm", "..hidden/pm"), ("vendor/a..b", "vendor/a..b")):
            with self.subTest(dest=value):
                project = self.base / ("p" + str(abs(hash(value))))
                (project / ".git").mkdir(parents=True)
                cp = install(project, "--dest", value, "--mailbox", "mail/box",
                             "--adapter", "claude-code")
                self.assertEqual(cp.returncode, 0, cp.stderr)
                self.assertTrue((project / where / "agent_mail.py").exists())
                self.assertTrue((project / "mail" / "box" / "PARTICIPANTS.md").exists())

    @unittest.skipUnless(os.name == "posix", "symlinks")
    def test_a_symlink_that_stays_inside_the_project_is_allowed(self) -> None:
        (self.project / "real").mkdir()
        (self.project / "tools").symlink_to(self.project / "real", target_is_directory=True)
        cp = install(self.project)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertTrue((self.project / "real" / "agent-postbox" / "agent_mail.py").exists())


class SettingsWrite(unittest.TestCase):
    """The user's other settings live in the file the installer rewrites."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-adapters-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "project"
        (self.project / ".git").mkdir(parents=True)
        self.files = {"claude-code": self.project / ".claude" / "settings.json",
                      "codex": self.project / ".codex" / "hooks.json"}
        self.theirs = json.dumps({"model": "mine", "permissions": {"allow": ["Bash(ls)"]}},
                                 indent=4) + "\n"

    def killed(self, adapter: str) -> subprocess.CompletedProcess[str]:
        script = self.root / "killed_write.py"
        script.write_text(KILLED_WRITE % str(INSTALL), encoding="utf-8")
        return subprocess.run([sys.executable, "-I", *UTF8, str(script), str(self.project),
                               "--adapter", adapter], capture_output=True, text=True,
                              timeout=TIMEOUT, env=clean_env(), **UTF8_KW)

    def test_a_write_killed_midway_leaves_the_users_file_whole(self) -> None:
        for adapter, config in self.files.items():
            with self.subTest(adapter=adapter):
                config.parent.mkdir(parents=True, exist_ok=True)
                config.write_text(self.theirs, encoding="utf-8")
                cp = self.killed(adapter)
                self.assertEqual(cp.returncode, 137, cp.stdout + cp.stderr)   # the fault fired
                self.assertEqual(config.read_text(encoding="utf-8"), self.theirs)
                # a re-run after the kill registers exactly once and keeps their keys
                again = install(self.project, "--adapter", adapter)
                self.assertEqual(again.returncode, 0, again.stderr)
                data = json.loads(config.read_text(encoding="utf-8"))
                self.assertEqual(data["model"], "mine")
                self.assertEqual(len(data["hooks"]["UserPromptSubmit"]), 1)

    def test_the_first_backup_is_the_original_and_is_never_overwritten(self) -> None:
        for adapter, config in self.files.items():
            with self.subTest(adapter=adapter):
                config.parent.mkdir(parents=True, exist_ok=True)
                config.write_text(self.theirs, encoding="utf-8")
                first = install(self.project, "--adapter", adapter)
                self.assertIn(f"backup at {config.name}.bak)", first.stdout)
                # a repair: the registered interpreter is no longer on PATH
                data = json.loads(config.read_text(encoding="utf-8"))
                data["edited"] = "after the first run"
                hook = data["hooks"]["UserPromptSubmit"][0]["hooks"][0]
                hook["command"] = "python9.9 " + hook["command"].split(" ", 1)[1]
                config.write_text(json.dumps(data), encoding="utf-8")
                second = install(self.project, "--adapter", adapter)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertIn("repaired", second.stdout)
                self.assertIn(f"backup at {config.name}.bak.1", second.stdout)
                self.assertIn(f"{config.name}.bak still holds your original", second.stdout)
                self.assertEqual(config.with_name(config.name + ".bak").read_text(encoding="utf-8"),
                                 self.theirs)
                self.assertEqual(json.loads(config.with_name(config.name + ".bak.1")
                                            .read_text(encoding="utf-8"))["edited"],
                                 "after the first run")
                # and once more: .bak.2, the first two untouched
                data = json.loads(config.read_text(encoding="utf-8"))
                hook = data["hooks"]["UserPromptSubmit"][0]["hooks"][0]
                hook["command"] = "python9.9 " + hook["command"].split(" ", 1)[1]
                config.write_text(json.dumps(data), encoding="utf-8")
                self.assertEqual(install(self.project, "--adapter", adapter).returncode, 0)
                self.assertTrue(config.with_name(config.name + ".bak.2").is_file())
                self.assertEqual(config.with_name(config.name + ".bak").read_text(encoding="utf-8"),
                                 self.theirs)

    def test_a_settings_file_that_was_not_there_has_no_backup_to_mention(self) -> None:
        config = self.files["claude-code"]
        config.parent.mkdir()
        config.with_name("settings.json.bak").write_text("an unrelated old file", encoding="utf-8")
        cp = install(self.project, "--adapter", "claude-code")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertNotIn("backup", cp.stdout)
        self.assertEqual(config.with_name("settings.json.bak").read_text(encoding="utf-8"),
                         "an unrelated old file")

    @unittest.skipUnless(os.name == "posix", "permission bits")
    def test_the_mode_is_kept_and_no_temp_file_is_left(self) -> None:
        for adapter, config in self.files.items():
            with self.subTest(adapter=adapter):
                config.parent.mkdir(parents=True, exist_ok=True)
                config.write_text(self.theirs, encoding="utf-8")
                config.chmod(0o640)
                self.assertEqual(install(self.project, "--adapter", adapter).returncode, 0)
                self.assertEqual(config.stat().st_mode & 0o777, 0o640)
                self.assertEqual([p.name for p in config.parent.iterdir() if p.name.endswith(".tmp")], [])

    @unittest.skipUnless(os.name == "posix", "symlinks")
    def test_a_symlinked_settings_file_is_written_through(self) -> None:
        config = self.files["claude-code"]
        config.parent.mkdir()
        real = self.root / "dotfiles" / "settings.json"
        real.parent.mkdir()
        real.write_text(self.theirs, encoding="utf-8")
        config.symlink_to(real)
        self.assertEqual(install(self.project, "--adapter", "claude-code").returncode, 0)
        self.assertTrue(config.is_symlink())
        self.assertIn("agent_mail_check.py", real.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(real.read_text(encoding="utf-8"))["model"], "mine")


@unittest.skipUnless(HOSTS_DOC.is_file(), "docs/hosts.md is not here")
class HostsDoc(unittest.TestCase):
    """docs/hosts.md shows the config the installer writes, and claims no more than was done."""

    def setUp(self) -> None:
        self.text = HOSTS_DOC.read_text(encoding="utf-8")

    def test_the_printed_hooks_json_is_what_the_installer_registers(self) -> None:
        blocks = [b.split("```", 1)[0] for b in self.text.split("```json\n")[1:]]
        configs = [json.loads(b) for b in blocks if '"UserPromptSubmit"' in b]
        self.assertEqual(len(configs), 1)
        with tempfile.TemporaryDirectory(prefix="test-adapters-") as tmp:
            project = Path(tmp).resolve() / "project"
            (project / ".git").mkdir(parents=True)
            self.assertEqual(install(project, "--adapter", "codex").returncode, 0)
            written = json.loads((project / ".codex" / "hooks.json").read_text(encoding="utf-8"))
        handler = written["hooks"]["UserPromptSubmit"][0]["hooks"][0]
        handler["command"] = "python3 " + handler["command"].split(" ", 1)[1]
        self.assertEqual(configs[0], written)

    def test_the_matrix_says_what_was_and_was_not_verified(self) -> None:
        for phrase in ("wrapper tested against the documented payload shapes",
                       "**Codex CLI: not run** (issue #21)",
                       "Codex desktop app: one run on 2026-11-07",
                       "https://learn.chatgpt.com/docs/hooks",
                       "https://cursor.com/docs/hooks", "2026-10-12", "/hooks",
                       "positive control"):
            self.assertIn(phrase, self.text)
        rows = [ln for ln in self.text.splitlines() if ln.startswith("| ")]
        for host in ("Claude Code", "Codex", "Cursor", "Any host without hooks"):
            self.assertTrue(any(ln.startswith(f"| {host}") for ln in rows), host)


class InstallNextSteps(unittest.TestCase):
    """The commands the installer prints must work from wherever it was run."""

    def test_verify_command_names_the_project_and_the_identity_step(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test-adapters-") as tmp:
            project = Path(tmp).resolve() / "my project"      # a space: the path must be quoted
            (project / ".git").mkdir(parents=True)
            cp = install(project)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            lines = cp.stdout.splitlines()
            if os.name == "nt":
                # `&&` and single quotes are not portable across PowerShell 5.1 and cmd.exe: the
                # installer prints the cd and the command on separate lines there
                cd = next(i for i, x in enumerate(lines) if x.strip() == f'cd "{project}"')
                self.assertIn("selftest.py", lines[cd + 1])
                self.assertIn("$env:AGENT_MAIL_IDENTITY", cp.stdout)   # PowerShell advice, not `export`
            else:
                line = next(x for x in lines if "selftest.py" in x and "&&" in x)
                self.assertTrue(line.strip().startswith(f"cd '{project}' && "), line)
            self.assertIn("AGENT_MAIL_IDENTITY=<name>", cp.stdout)
            self.assertIn("(run from the project root)", cp.stdout)   # the poll hint is relative too

    def test_claude_code_install_says_to_commit_the_tool_with_the_setting(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test-adapters-") as tmp:
            project = Path(tmp).resolve() / "p"
            (project / ".git").mkdir(parents=True)
            cp = install(project, "--adapter", "claude-code")
            self.assertEqual(cp.returncode, 0, cp.stderr)
            self.assertIn("Commit tools/agent-postbox/ together with .claude/settings.json", cp.stdout)
            self.assertNotIn("Commit tools", install(project).stdout)   # poll: nothing registered


TABLE = ("| Identity | Reachable | Mechanism | Verified | can | cannot | uid |\n"
         "|---|---|---|---|---|---|---|\n"
         "| `alice` | **no** | poll | not observed | | | |\n"
         "| `bob` | **no** | poll | not observed | | | |\n")


@unittest.skipUnless(os.name == "posix", "POSIX permissions and shell")
class ReliabilityProbes(unittest.TestCase):
    """Defects a probe of the real CLI reproduced (each has its positive control)."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-adapters-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.box = self.tmp / "mail"
        self.box.mkdir()

    def cli(self, *argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-I", str(TOOL), *argv], capture_output=True,
                              text=True, timeout=TIMEOUT, cwd=self.tmp,
                              env=clean_env(AGENT_MAIL_DIR=str(self.box)))

    def test_the_hook_spells_out_the_newest_20_live_messages_not_all_of_them(self) -> None:
        for i in range(25):
            send(self.box, type="NOTICE", **{"from": "alice"}, to="bob", subject=f"note{i:02d}")
        cp = as_codex(HOOK, PAYLOAD, self.tmp, AGENT_MAIL_DIR=str(self.box),
                      AGENT_MAIL_IDENTITY="bob")
        out = cp.stdout.decode()
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("Agent mail - 25 live message(s) addressed to 'bob'.", out)
        self.assertEqual(out.count("    id: "), 20)
        self.assertIn("(5 older live message(s) not listed;", out)
        self.assertIn("note24", out)       # the newest is kept
        self.assertNotIn("note04", out)    # the oldest are counted, not printed
        send(self.box, type="NOTICE", **{"from": "alice"}, to="carol", subject="one")
        few = as_codex(HOOK, PAYLOAD, self.tmp, AGENT_MAIL_DIR=str(self.box),
                       AGENT_MAIL_IDENTITY="carol").stdout.decode()
        self.assertNotIn("not listed", few)   # control: a small inbox is unchanged

    def test_the_cap_never_hides_an_ask_that_awaits_your_reply(self) -> None:
        send(self.box, type="ASK", **{"from": "alice"}, to="bob", subject="owed-ask")
        for i in range(25):
            send(self.box, type="NOTICE", **{"from": "alice"}, to="bob", subject=f"note{i:02d}")
        out = as_codex(HOOK, PAYLOAD, self.tmp, AGENT_MAIL_DIR=str(self.box),
                       AGENT_MAIL_IDENTITY="bob").stdout.decode()
        self.assertIn("owed-ask", out)                       # the oldest message, still listed
        self.assertIn("[awaiting your reply]", out)
        self.assertEqual(out.count("    id: "), 21)         # the newest 20 plus the owed ASK
        self.assertIn("(5 older live message(s) not listed;", out)
        self.assertNotIn("note00", out)

    def test_a_padded_to_is_not_called_an_unknown_recipient(self) -> None:
        (self.box / "PARTICIPANTS.md").write_text(TABLE, encoding="utf-8")
        base = ["send", "--from", "alice", "--type", "NOTICE", "--subject", "s", "--body", "b"]
        control = self.cli(*base, "--to", "nobody")
        self.assertIn("is not a row in PARTICIPANTS.md", control.stderr)
        padded = self.cli(*base, "--to", " bob ")
        self.assertEqual(padded.returncode, 0, padded.stderr)
        self.assertEqual(padded.stderr, "")

    def test_doctor_does_not_call_an_unlistable_mailbox_healthy(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root can list anything")
        self.assertIn("store: OK", self.cli("doctor").stdout)   # control
        self.box.chmod(0)
        try:
            cp = self.cli("doctor")
            sent = self.cli("send", "--from", "alice", "--to", "bob", "--type", "NOTICE",
                            "--subject", "s", "--body", "b")
        finally:
            self.box.chmod(0o755)
        self.assertEqual(cp.returncode, 2, cp.stdout)
        self.assertIn("store: UNREADABLE", cp.stdout)
        self.assertIn("FAIL: mailbox unreadable", cp.stdout)
        self.assertNotIn("Traceback", sent.stderr)
        self.assertEqual(sent.returncode, 1)
        self.assertIn("nothing written", sent.stderr)

    def test_install_into_a_read_only_directory_is_one_line_not_a_traceback(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root can write anywhere")
        project = self.tmp / "ro"
        (project / ".git").mkdir(parents=True)
        (project / ".claude").mkdir()
        (project / ".claude" / "settings.json").write_text("{}\n", encoding="utf-8")
        (project / ".claude").chmod(0o555)
        try:
            cp = install(project, "--adapter", "claude-code")
        finally:
            (project / ".claude").chmod(0o755)
        # Refused up front (exit 2, nothing copied) rather than stopping partway with exit 1.
        self.assertEqual(cp.returncode, 2)
        self.assertNotIn("Traceback", cp.stderr)
        self.assertIn("is not writable", cp.stderr)
        self.assertFalse((project / "tools").exists())
        self.assertEqual(install(project, "--adapter", "claude-code").returncode, 0)  # re-run heals



@unittest.skipUnless(os.name == "posix", "POSIX permissions and shell")
class DeliveryTimeline(unittest.TestCase):
    """What each party can and cannot tell, in time order, with the real CLI and the real
    hook. Deterministic and scripted (no model): these pin the seams that
    docs/reliability-evidence.md describes, including the limits."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-adapters-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.box = self.tmp / "mail"
        self.box.mkdir()
        (self.box / "PARTICIPANTS.md").write_text(TABLE, encoding="utf-8")

    def cli(self, *argv: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-I", str(TOOL), *argv], capture_output=True,
                              text=True, timeout=TIMEOUT, cwd=self.tmp,
                              env=clean_env(AGENT_MAIL_DIR=str(self.box), **env))

    def hook(self, who: str) -> str:
        cp = as_codex(HOOK, PAYLOAD, self.tmp, AGENT_MAIL_DIR=str(self.box),
                      AGENT_MAIL_IDENTITY=who)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return cp.stdout.decode()

    def snapshot(self) -> dict[str, tuple[int, int]]:
        return {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in self.box.iterdir()}

    def test_mail_filed_after_the_hook_ran_is_seen_by_a_poll_now_and_by_the_hook_next_time(self) -> None:
        # Scenario 3. The host runs the hook once per prompt; a long turn has no second run.
        before = self.hook("bob")
        self.assertEqual(before, "")                       # the hook ran at the prompt: nothing yet
        send(self.box, type="ASK", **{"from": "alice"}, to="bob", subject="mid-turn-question")
        # The agent is still inside the same turn. Nothing re-runs the hook, so `before` (what
        # the model was given) cannot change. What it can do is look:
        polled = self.cli("inbox", "--to", "bob")
        self.assertEqual(polled.returncode, 0, polled.stderr)
        self.assertIn("mid-turn-question", polled.stdout)  # a poll sees it at once
        live = self.cli("list", "--to", "bob", "--live")
        self.assertIn("mid-turn-question", live.stdout)
        # The next prompt runs the hook again and the ASK is in front of the model.
        after = self.hook("bob")
        self.assertIn("mid-turn-question", after)
        self.assertIn("[awaiting your reply]", after)

    def test_delivered_seen_acknowledged_done_are_not_all_visible_to_the_sender(self) -> None:
        # Scenario 11. Delivered = a file exists. Seen = recorded nowhere. Answered, and the
        # result the answerer claims, are durable.
        asked = send(self.box, type="ASK", **{"from": "alice"}, to="bob", subject="please-do-x")
        mine = self.cli("list", "--from", "alice", "--type", "ASK", "--status", "open")
        self.assertIn(asked, mine.stdout)                  # delivered, and still owed
        before = self.snapshot()
        status_before = self.cli("status", "--json", "--now", "2099-01-01T00:00:00Z").stdout
        seen_once = self.hook("bob")
        seen_twice = self.hook("bob")
        self.assertIn("please-do-x", seen_once)
        self.assertEqual(seen_once, seen_twice)
        self.assertEqual(self.snapshot(), before)          # the hook wrote nothing: no read receipt
        self.assertEqual(self.cli("status", "--json", "--now", "2099-01-01T00:00:00Z").stdout,
                         status_before)                    # so the sender's view cannot differ
        send(self.box, type="ANSWER", **{"from": "bob"}, to="alice", subject="did-x",
             reply_to=asked, result="partial")
        listed = json.loads(self.cli("list", "--json", "--type", "ASK").stdout)
        row = next(r for r in listed["messages"] if r["id"] == asked)
        self.assertEqual(row["status"], "answered")
        self.assertEqual(row["result"], "PARTIAL")         # claimed, not proven (section 39)
        self.assertNotIn(asked, self.hook("bob"))          # no longer owed
        self.assertIn("did-x", self.hook("alice"))         # the sender's pickup shows the outcome

    def test_an_ask_nobody_has_read_is_visible_as_open_and_old_but_not_as_unread(self) -> None:
        # Scenarios 4 and 12. The recipient's session is gone for good.
        asked = send(self.box, type="ASK", **{"from": "alice"}, to="bob", subject="anyone-there")
        now = "2099-01-01T00:00:00Z"
        cp = self.cli("status", "--now", now)
        self.assertEqual(cp.returncode, 0, cp.stderr)      # status never fails on this
        self.assertIn("asks: open=1", cp.stdout)
        self.assertIn(f"({asked})", cp.stdout)
        # Documented limit, pinned so a change is noticed: a recipient that has never written
        # is not in the agents table, so nothing names bob as silent.
        self.assertNotIn("  bob ", cp.stdout)

    def test_a_lapsed_claim_frees_the_scope_for_a_second_agent_and_the_status_shows_the_handover(self) -> None:
        # Scenario 6, with the real clock.
        import datetime as dt
        import time
        now = dt.datetime.now(dt.timezone.utc)
        soon = (now + dt.timedelta(seconds=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        later = (now + dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        base = ["send", "--type", "CLAIM", "--to", "alice", "--scope", "src/x", "--body", "b"]
        first = self.cli(*base, "--from", "alice", "--subject", "mine", "--expires", soon)
        self.assertEqual(first.returncode, 0, first.stderr)
        rival = self.cli(*base, "--from", "bob", "--subject", "rival", "--expires", later)
        self.assertEqual(rival.returncode, 3, rival.stderr)    # a live holder: refused, told who
        self.assertIn("already held by alice", rival.stderr)
        self.assertIn(soon, rival.stderr)
        time.sleep(4)                                           # the holder never renews or releases
        self.assertIn("NOT live (EXPIRED)", self.hook("alice"))  # and its own pickup says so
        takeover = self.cli(*base, "--from", "bob", "--subject", "rival", "--expires", later)
        self.assertEqual(takeover.returncode, 0, takeover.stderr)
        held = json.loads(self.cli("status", "--json").stdout)["claims_held"]
        self.assertEqual([(r["scope"], r["sender"]) for r in held], [("src/x", "bob")])

    def test_an_ask_to_a_name_nobody_has_stays_listed_for_its_sender(self) -> None:
        # Scenario 7: the warning is printed once at send time; afterwards the sender's own
        # open list is where the typo remains discoverable.
        cp = self.cli("send", "--type", "ASK", "--from", "alice", "--to", "bobb", "--subject",
                      "typo", "--body", "b")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("Did you mean 'bob'", cp.stderr)
        listing = self.cli("list", "--from", "alice", "--type", "ASK", "--status", "open").stdout
        self.assertIn("alice -> bobb", listing)
        self.assertEqual(self.hook("bob"), "")             # nobody by that name reads it
        self.assertEqual(self.hook("bobb").count("ASK from alice"), 1)   # only the typo'd name does


@unittest.skipUnless(os.name == "posix", "the printed commands are POSIX shell commands")
class PrintedCommandQuoting(unittest.TestCase):
    """The `read:` and `Reply:` lines are commands a model runs verbatim, so they must survive a
    project path with spaces, quotes and shell metacharacters (found 2026-10-16 in a real
    Claude Code project named `it's a "q" dir`: the path sat inside double quotes unescaped)."""

    def check(self, dirname: str) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-adapters-")
        self.addCleanup(tmp.cleanup)
        tool_dir = Path(tmp.name).resolve() / dirname
        (tool_dir / "hooks").mkdir(parents=True)
        for name in ("agent_mail.py",):
            shutil.copy(TOOL, tool_dir / name)
        shutil.copy(HOOK, tool_dir / "hooks" / HOOK.name)
        box = Path(tmp.name).resolve() / "mail"
        box.mkdir()
        send(box, tool_dir / "agent_mail.py", type="ASK", **{"from": "alice"}, to="bob", subject="q?")
        cp = subprocess.run([sys.executable, "-I", str(tool_dir / "hooks" / HOOK.name)],
                            capture_output=True, text=True, timeout=TIMEOUT, cwd=tmp.name,
                            env=clean_env(AGENT_MAIL_DIR=str(box), AGENT_MAIL_IDENTITY="bob"))
        self.assertEqual(cp.returncode, 0, cp.stderr)
        lines = [ln for ln in cp.stdout.splitlines() if ln.startswith(("Full text of one: ", "Reply: "))]
        self.assertEqual(len(lines), 2, cp.stdout)
        for ln in lines:
            cmd = ln.split(": ", 1)[1]
            # What the shell makes of the line: the script path must be ONE word, the real file.
            prefix = cmd.split(" send ")[0].split(" show ")[0]
            words = subprocess.run(["/bin/sh", "-c", f'set -- {prefix}; printf "%s\\n" "$@"'],
                                   capture_output=True, text=True, timeout=TIMEOUT).stdout.splitlines()
            self.assertEqual(Path(words[1]), tool_dir / "agent_mail.py", ln)

    def test_plain_path_keeps_the_double_quoted_spelling(self) -> None:
        self.check("plain dir")      # a space alone must stay `python3 "<path>"` (doctor's rule form)

    def test_quote_dollar_and_backtick_in_the_path(self) -> None:
        self.check("it's a \"q\" $HOME `x` dir")


class PrintedInterpreter(unittest.TestCase):
    """The interpreter in the printed `read:`/`Reply:` lines must be one that runs. Stock
    Windows has a `python3.exe` App Execution Alias that opens the Store and exits 49, and
    `shutil.which` finds it (seen 2027-01-01 on Windows 11: every printed command failed)."""

    STUB = r"D:\apps\Microsoft\WindowsApps\python3.EXE"   # the rule reads only the folder name
    REAL = r"D:\apps\Programs\Python\Python312\python.EXE"

    def pick(self, platform: str, found: dict[str, str], exe: str = sys.executable) -> str:
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location("agent_mail_pick", TOOL)
        assert spec is not None and spec.loader is not None
        am = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(am)
        with mock.patch.object(am.shutil, "which", lambda name: found.get(name)), \
                mock.patch.object(am.sys, "platform", platform), \
                mock.patch.object(am.sys, "executable", exe):
            return str(am.python_cmd())

    def test_windows_skips_the_store_alias_for_the_real_python(self) -> None:
        self.assertEqual(self.pick("win32", {"python3": self.STUB, "python": self.REAL}), "python")

    def test_windows_with_only_aliases_prints_this_interpreter_quoted(self) -> None:
        both = {"python3": self.STUB, "python": self.STUB.replace("python3", "python")}
        self.assertEqual(self.pick("win32", both, r"C:\Program Files\Python312\python.exe"),
                         r'"C:\Program Files\Python312\python.exe"')
        self.assertEqual(self.pick("win32", both, r"C:\Python312\python.exe"), r"C:\Python312\python.exe")

    def test_posix_keeps_python3(self) -> None:
        # positive control: the Windows rule touches nothing elsewhere
        self.assertEqual(self.pick("linux", {"python3": "/usr/bin/python3", "python": "/usr/bin/python"}),
                         "python3")
        self.assertEqual(self.pick("darwin", {"python": "/usr/local/bin/python"}), "python")

    @unittest.skipUnless(sys.platform == "win32", "the Store alias exists on Windows only")
    def test_the_printed_interpreter_runs_here(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-adapters-")
        self.addCleanup(tmp.cleanup)
        box = Path(tmp.name).resolve() / "mail"
        box.mkdir()
        send(box, type="ASK", **{"from": "alice"}, to="bob", subject="q?")
        cp = subprocess.run([sys.executable, "-I", str(HOOK)], capture_output=True, text=True,
                            timeout=TIMEOUT, cwd=tmp.name,
                            env=clean_env(AGENT_MAIL_DIR=str(box), AGENT_MAIL_IDENTITY="bob"))
        reply = [ln for ln in cp.stdout.splitlines() if ln.startswith("Reply: ")]
        self.assertEqual(len(reply), 1, cp.stdout + cp.stderr)
        cmd = reply[0].removeprefix("Reply: ")
        py = cmd[1:cmd.index('"', 1)] if cmd.startswith('"') else cmd.split(" ", 1)[0]
        run = subprocess.run([py, "-c", "print('interpreter ok')"], capture_output=True, text=True,
                             timeout=TIMEOUT, env=clean_env())
        self.assertEqual((run.returncode, run.stdout.strip()), (0, "interpreter ok"), f"{py}: {run.stderr}")


class PickupOutputShape(unittest.TestCase):
    """What the pickup hook puts in front of a model before every prompt (docs/context-cost.md).
    The text is repeated on every prompt, so it carries each fact once; nothing may go missing."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-adapters-")
        self.addCleanup(tmp.cleanup)
        self.box = Path(tmp.name).resolve() / "mail"
        self.box.mkdir()

    def hook(self, who: str = "bob") -> str:
        cp = subprocess.run([sys.executable, "-I", str(HOOK)], capture_output=True, text=True,
                            timeout=TIMEOUT, cwd=str(self.box),
                            env=clean_env(AGENT_MAIL_DIR=str(self.box), AGENT_MAIL_IDENTITY=who))
        self.assertEqual(cp.returncode, 0, cp.stderr)
        return cp.stdout

    def test_one_show_command_for_any_number_of_messages(self) -> None:
        ids = [send(self.box, type="NOTICE", **{"from": "alice"}, to="bob", subject=f"finding {i}")
               for i in range(6)]
        out = self.hook()
        self.assertEqual(out.count("Full text of one: "), 1, out)
        self.assertNotIn("    read: ", out)
        for i, mid in enumerate(ids):                       # every message is still named, once
            self.assertEqual(out.count(f"id: {mid}"), 1, out)
            self.assertIn(f"finding {i}", out)

    def test_reply_template_only_when_a_reply_is_owed(self) -> None:
        send(self.box, type="NOTICE", **{"from": "alice"}, to="bob", subject="fyi")
        self.assertNotIn("Reply: ", self.hook())            # nothing to answer, no template
        ask = send(self.box, type="ASK", **{"from": "alice"}, to="bob", subject="q?")
        out = self.hook()
        self.assertEqual(out.count("Reply: "), 1, out)
        self.assertIn("[awaiting your reply]", out)
        self.assertIn(f"{ask} from alice", out)             # the owed-reply block still lists it

    @unittest.skipUnless(os.name == "posix", "runs the shown command with /bin/sh")
    def test_the_full_original_is_one_command_away(self) -> None:
        mid = send(self.box, type="NOTICE", **{"from": "alice"}, to="bob", subject="needs the body")
        line = next(ln for ln in self.hook().splitlines() if ln.startswith("Full text of one: "))
        cmd = line.split(": ", 1)[1].replace("<id>", mid)
        shown = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, text=True, timeout=TIMEOUT,
                               env=clean_env(AGENT_MAIL_DIR=str(self.box)))
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("needs the body", shown.stdout)
        self.assertIn("body", shown.stdout.split("---")[-1])   # the body, not only the headers

    def test_an_owed_ask_survives_the_live_cap(self) -> None:
        ask = send(self.box, type="ASK", **{"from": "alice"}, to="bob", subject="old but owed")
        for i in range(25):
            send(self.box, type="NOTICE", **{"from": "carol"}, to="bob", subject=f"noise {i}")
        out = self.hook()
        self.assertIn(f"id: {ask}", out)
        self.assertIn("older live message(s) not listed", out)   # the cap is counted, not silent


if __name__ == "__main__":
    unittest.main()

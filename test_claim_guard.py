#!/usr/bin/env python3
"""Tests for hooks/claim_guard.py, end to end through the real CLI and hook.

Silence is both "no claim" and "the guard is broken", so every silent case
below is paired with a positive control that must speak."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "agent_mail.py"
GUARD = HERE / "hooks" / "claim_guard.py"


def _load_guard():
    spec = importlib.util.spec_from_file_location("claim_guard", GUARD)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ClaimGuard(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "proj"
        (self.root / ".git").mkdir(parents=True)
        (self.root / "src").mkdir()
        (self.root / "src" / "billing.py").write_text("x = 1\n", encoding="utf-8")
        self.box = self.root / "docs" / "agent-mail"
        self.box.mkdir(parents=True)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("AGENT_MAIL_", "CLAUDE_", "GIT_"))}
        self.env.update(AGENT_MAIL_DIR=str(self.box), CLAUDE_PROJECT_DIR=str(self.root),
                        PYTHONUTF8="1")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def claim(self, sender: str, scope: str, hours: float = 2) -> None:
        expires = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        subprocess.run([sys.executable, str(TOOL), "send", "--type", "CLAIM", "--from", sender,
                        "--to", "alice", "--subject", f"editing {scope}", "--scope", scope,
                        "--expires", expires, "--body", "working on it"],
                       env=self.env, cwd=self.root, check=True, capture_output=True)

    def guard(self, me: str = "alice", mode: str | None = None, tool: str = "Edit",
              target: str | None = None) -> tuple[int, dict | None]:
        env = dict(self.env, AGENT_MAIL_IDENTITY=me)
        if mode is not None:
            env["AGENT_MAIL_GUARD"] = mode
        event = {"tool_name": tool, "cwd": str(self.root),
                 "tool_input": {"file_path": target or str(self.root / "src" / "billing.py")}}
        out = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(event), env=env,
                             cwd=self.root, capture_output=True, text=True, encoding="utf-8")
        text = out.stdout.strip()
        return out.returncode, (json.loads(text)["hookSpecificOutput"] if text else None)

    def test_another_agents_claim_makes_the_host_ask_and_names_the_holder(self) -> None:
        self.claim("bob", "src/billing.py")
        code, out = self.guard()
        self.assertEqual(code, 0)
        assert out is not None, "the guard said nothing about a file bob holds"
        self.assertEqual(out["hookEventName"], "PreToolUse")
        self.assertEqual(out["permissionDecision"], "ask")
        self.assertIn("'bob' holds src/billing.py", out["permissionDecisionReason"])
        self.assertIn("AGENT_MAIL_GUARD=off", out["permissionDecisionReason"])

    def test_block_mode_refuses_while_the_holder_is_active(self) -> None:
        self.claim("bob", "file:src/billing.py")
        _, out = self.guard(mode="block")
        assert out is not None
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("file:src/billing.py", out["permissionDecisionReason"])

    def test_a_relative_path_is_resolved_against_the_event_cwd(self) -> None:
        self.claim("bob", "src/billing.py")
        _, out = self.guard(target="src/billing.py")
        assert out is not None
        self.assertEqual(out["permissionDecision"], "ask")

    def test_silent_cases_each_against_a_control_that_speaks(self) -> None:
        self.claim("bob", "src/billing.py")
        self.claim("alice", "src/own.py")
        self.assertIsNotNone(self.guard()[1], "positive control: bob's claim must be reported")
        cases = {
            "own claim": self.guard(target=str(self.root / "src" / "own.py")),
            "unclaimed file": self.guard(target=str(self.root / "src" / "other.py")),
            "off": self.guard(mode="off"),
            "unknown mode": self.guard(mode="nonsense"),
            "not an edit tool": self.guard(tool="Read"),
            "outside the project": self.guard(target=str(Path(self.tmp.name) / "elsewhere.py")),
            "no identity": self.guard(me=""),
        }
        for name, (code, out) in cases.items():
            with self.subTest(name):
                self.assertEqual(code, 0)
                self.assertIsNone(out)

    def test_an_edit_in_a_linked_worktree_of_the_same_repo_is_guarded(self) -> None:
        # Every agent works in its own worktree (CONTRIBUTING), while CLAUDE_PROJECT_DIR may
        # name the main checkout: the claim names a repository path, not a checkout path.
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        main = Path(self.tmp.name) / "repo"
        main.mkdir()
        def run(*args: str) -> None:
            subprocess.run([*git, *args], env=self.env, capture_output=True, check=True)
        run("init", "-q", str(main))
        (main / "README.md").write_text("x\n", encoding="utf-8")
        run("-C", str(main), "add", "README.md")
        run("-C", str(main), "commit", "-q", "-m", "init")
        wt = Path(self.tmp.name) / "wt-b"
        run("-C", str(main), "worktree", "add", "-q", str(wt))
        other = Path(self.tmp.name) / "unrelated"
        run("init", "-q", str(other))
        self.env["CLAUDE_PROJECT_DIR"] = str(main)
        self.claim("bob", "README.md")
        self.assertIsNotNone(self.guard(target=str(main / "README.md"))[1], "positive control")
        _, out = self.guard(target=str(wt / "README.md"))
        assert out is not None, "an edit in a linked worktree of the same repository went unguarded"
        self.assertIn("'bob' holds README.md", out["permissionDecisionReason"])
        self.assertIsNone(self.guard(target=str(other / "README.md"))[1],
                          "a different repository's README.md is not the claimed file")

    def test_a_broken_mailbox_never_blocks_an_edit(self) -> None:
        self.claim("bob", "src/billing.py")
        self.assertIsNotNone(self.guard()[1], "positive control")
        self.env["AGENT_MAIL_DIR"] = str(self.root / "no-such-mailbox")
        self.assertEqual(self.guard(mode="block"), (0, None))

    def test_a_stalled_holder_only_asks_and_a_fan_out_is_one_row(self) -> None:
        g = _load_guard()
        row = {"sender": "bob", "scope": "a.py", "expires": "x", "id": "1"}
        self.assertEqual(g.decide([dict(row, holder_state="stalled")], "block")[0], "ask")
        self.assertEqual(g.decide([dict(row, holder_state="active")], "block")[0], "deny")
        self.assertIsNone(g.decide([dict(row, holder_state="active")], "off"))
        self.claim("bob", "src/billing.py")
        self.claim("bob", "src/billing.py")   # refused or renewed: either way one holder
        _, out = self.guard()
        assert out is not None
        self.assertEqual(out["permissionDecisionReason"].count("'bob' holds"), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)

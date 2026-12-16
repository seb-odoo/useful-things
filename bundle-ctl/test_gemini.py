#!/usr/bin/env python3
"""Unit tests for Gemini (Antigravity CLI) support in bundle-ctl."""

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "client"))

import agents  # noqa: E402
import daemon  # noqa: E402


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GEMINI_RUNNER = _load("test_agent_gemini", HERE / "client" / "agent-gemini.py")
GEMINI_HOOK = _load("test_agent_gemini_hook", HERE / "client" / "agent-gemini-hook.py")
WINDOW_TITLE = _load("test_window_title", HERE / "client" / "window-title.py")


class ProviderInferenceTests(unittest.TestCase):
    def test_defaults_and_inference(self):
        self.assertEqual(agents.infer_provider(None, None), ("claude", None))
        self.assertEqual(agents.infer_provider("claude", "sonnet"), ("claude", "sonnet"))
        self.assertEqual(agents.infer_provider("gemini", None), ("gemini", "gemini-4-neon"))
        self.assertEqual(agents.infer_provider(None, "gemini-4-carbon"), ("gemini", "gemini-4-carbon"))
        self.assertEqual(
            agents.infer_provider("gemini", "gemini-4-hydrogen"),
            ("gemini", "gemini-4-hydrogen"),
        )

    def test_rejects_mismatch_and_unknown(self):
        with self.assertRaises(ValueError):
            agents.infer_provider("gemini", "opus")
        with self.assertRaises(ValueError):
            agents.infer_provider("claude", "gemini-4-neon")
        with self.assertRaises(ValueError):
            agents.infer_provider("codex", None)
        with self.assertRaises(ValueError):
            agents.infer_provider(None, "gemini-9-ultra")

    def test_host_provider_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            providers_dir = pathlib.Path(tmp) / "providers"
            with mock.patch.object(agents, "PROVIDERS_DIR", providers_dir):
                self.assertEqual(agents.read_provider("b1"), "claude")
                agents.write_provider("b1", "gemini")
                self.assertEqual(agents.read_provider("b1"), "gemini")
                agents.write_provider("b1", "claude")
                self.assertEqual(agents.read_provider("b1"), "claude")
                self.assertFalse((providers_dir / "b1").exists())

                # Symlink refusal
                providers_dir.mkdir(parents=True, exist_ok=True)
                target = pathlib.Path(tmp) / "secret"
                target.write_text("gemini\n")
                (providers_dir / "b2").symlink_to(target)
                self.assertEqual(agents.read_provider("b2"), "claude")


class DaemonGeminiRoutingTests(unittest.TestCase):
    def test_worker_refused_and_auto_stays_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp)
            with mock.patch.object(daemon, "get_task_where", return_value="auto"):
                self.assertEqual(
                    daemon.get_agent_worker(
                        {"bundle": "b1", "provider": "gemini", "model": "gemini-4-neon"},
                        folder,
                        is_running=False,
                    ),
                    (None, None),
                )
            with mock.patch.object(daemon, "read_state", return_value={"queue": []}):
                with self.assertRaises(ValueError):
                    daemon.check_task(
                        "b1",
                        {"task": "do it", "provider": "gemini", "where": "worker"},
                    )
                with self.assertRaises(ValueError):
                    daemon.check_task(
                        "b1",
                        {"task": "do it", "model": "gemini-4-neon", "where": "worker"},
                    )

    def test_check_task_provider_and_model(self):
        with (
            mock.patch.object(daemon, "read_state", return_value={"queue": []}),
            mock.patch.object(daemon, "get_bundle_container", return_value=None),
        ):
            # Valid Gemini task
            daemon.check_task("b1", {"task": "fix it", "provider": "gemini"})
            daemon.check_task("b1", {"task": "fix it", "model": "gemini-4-carbon"})
            # Provider without task rejected
            with self.assertRaises(ValueError):
                daemon.check_task("b1", {"provider": "gemini"})
            # Mismatched provider/model rejected
            with self.assertRaises(ValueError):
                daemon.check_task("b1", {"task": "fix it", "provider": "gemini", "model": "opus"})
            # Unknown provider rejected
            with self.assertRaises(ValueError):
                daemon.check_task("b1", {"task": "fix it", "provider": "bogus"})

    def test_provider_switch_refuses_mismatched_resume_and_vscode_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            providers_dir = root / "providers"
            agent = root / "b1" / ".agent"
            agent.mkdir(parents=True)
            (agent / "session").write_text("11111111-2222-3333-4444-555555555555\n")
            with (
                mock.patch.object(agents, "PROVIDERS_DIR", providers_dir),
                mock.patch.object(daemon, "get_agent_folder", return_value=agent),
                mock.patch.object(daemon, "read_state", return_value={"queue": []}),
                mock.patch.object(daemon, "get_bundle_container", return_value=None),
            ):
                # Cannot --resume a Claude bundle on Gemini
                with self.assertRaises(ValueError):
                    daemon.check_task("b1", {"task": "go on", "resume": True, "provider": "gemini"})
                # Cannot --resume a Gemini bundle on Claude
                agents.write_provider("b1", "gemini")
                with self.assertRaises(ValueError):
                    daemon.check_task("b1", {"task": "go on", "resume": True, "provider": "claude"})

            # Cannot start a Gemini task while a VS Code window owns the container
            with (
                mock.patch.object(agents, "PROVIDERS_DIR", providers_dir),
                mock.patch.object(daemon, "read_state", return_value={"queue": []}),
                mock.patch.object(daemon, "get_bundle_container", return_value="cid1"),
                mock.patch.object(daemon, "has_window", return_value=True),
            ):
                with self.assertRaises(daemon.Refused):
                    daemon.check_task("b1", {"task": "fix it", "provider": "gemini"})

            # type_remote never types a Gemini task into a remote Claude session
            with (
                mock.patch.object(daemon, "get_agent_folder", return_value=agent),
                mock.patch.object(daemon.remote_agent, "read_remote", return_value={"worker": "w1"}),
            ):
                self.assertEqual(
                    daemon.type_remote({"bundle": "b1", "provider": "gemini", "task": "fix"}),
                    "the end of its agent on its worker",
                )

            # Switching provider on an idle terminal closes it instead of handing to the wrong CLI
            (agent / "done").write_text("0\n")
            (agent / "terminal").write_text("123\n")
            item = {
                "bundle": "b1",
                "parent": "host",
                "provider": "gemini",
                "model": "gemini-4-carbon",
                "resume": False,
                "task": "new gemini task",
                "queued": time.time(),
            }
            state = {"launches": {}, "queue": [item]}
            with (
                mock.patch.object(agents, "PROVIDERS_DIR", providers_dir),
                mock.patch.multiple(
                    daemon,
                    get_agent_folder=lambda b: agent,
                    get_worktree_bundle_folder=lambda b: str(root / "b1"),
                    get_worktree_container_folder=lambda: str(root / "empty"),
                    get_open_windows=lambda: {str(root / "b1")},
                    read_state=lambda: state,
                    write_state=lambda s: None,
                    session_env=lambda: {"DISPLAY": ":0"},
                    read_disk_free=lambda: 100.0,
                    describe_memory=lambda w: {"short": False, "busy": False},
                    count_agents=lambda w: 0,
                    get_terminals=lambda: {"b1"},
                    get_bundle_container=lambda b: "cid1",
                    has_window=lambda c: False,
                    get_terminal_wait=lambda i, n: None,
                    get_large_context=lambda i, f: 0,
                    is_deleting=lambda b: False,
                    is_busy=lambda b, r: False,
                    goes_to_terminal=lambda i, f, n: False,
                ),
                mock.patch.object(daemon, "hand_to_terminal") as hand,
                mock.patch.object(daemon, "leave_switched_terminal") as leave,
            ):
                agents.write_provider("b1", "claude")
                daemon.launch_queued()
                hand.assert_not_called()
                leave.assert_called_once()
                self.assertEqual(len(state["queue"]), 1)
                self.assertIn("previous agent", state["queue"][0].get("waits_for", ""))

    def test_tampered_agent_model_cannot_escalate_or_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            agent = root / "b1" / ".agent"
            agent.mkdir(parents=True)
            (agent / "model").write_text("gemini-4-neon\n")
            providers_dir = root / "providers"
            with (
                mock.patch.object(agents, "PROVIDERS_DIR", providers_dir),
                mock.patch.object(daemon, "get_agent_folder", return_value=agent),
            ):
                # Host says claude; container-written gemini model is stripped, never escalates.
                body = daemon.get_resume_body("b1", "Continue")
                self.assertEqual(body.get("provider", "claude"), "claude")
                self.assertNotIn("model", body)
                self.assertEqual(agents.infer_provider(body.get("provider"), body.get("model")), ("claude", None))

                # Host says gemini; container-written opus model is stripped, never crashes.
                agents.write_provider("b1", "gemini")
                (agent / "model").write_text("opus\n")
                body2 = daemon.get_resume_body("b1", "Continue")
                self.assertEqual(body2["provider"], "gemini")
                self.assertNotIn("model", body2)

    def test_resume_preserves_gemini_provider_and_agy_conversation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            agent = root / "b1" / ".agent"
            agent.mkdir(parents=True)
            conv_id = "11111111-2222-3333-4444-555555555555"
            (agent / "session").write_text("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee\n")
            (agent / "agy-conversation").write_text(f"{conv_id}\n")
            (agent / "model").write_text("gemini-4-carbon\n")
            providers_dir = root / "providers"
            state = {"launches": {}, "queue": []}
            with (
                mock.patch.object(agents, "PROVIDERS_DIR", providers_dir),
                mock.patch.object(daemon, "get_agent_folder", return_value=agent),
                mock.patch.object(daemon, "read_state", return_value=state),
                mock.patch.object(daemon, "write_state", lambda s: None),
                mock.patch.object(daemon, "launch_queued", lambda: None),
                mock.patch.object(daemon, "check_native_owner", lambda b: None),
                mock.patch.object(daemon, "note_task_start", lambda b: None),
                mock.patch.object(daemon, "note_review_task_start", lambda i: i["task"]),
            ):
                agents.write_provider("b1", "gemini")
                daemon.enqueue("host", "b1", {"task": "Continue", "resume": True})
                queued = state["queue"][0]
                self.assertEqual(queued.get("provider"), "gemini")
                self.assertEqual(queued.get("model"), "gemini-4-carbon")
                daemon.write_task(queued)
                self.assertEqual(agents.read_provider("b1"), "gemini")
                self.assertEqual((agent / "agy-conversation").read_text().strip(), conv_id)

            # place_agent refuses moving Gemini bundle to a worker
            with (
                mock.patch.object(agents, "PROVIDERS_DIR", providers_dir),
                mock.patch.object(daemon, "get_worktree_bundle_folder", return_value=str(root / "b1")),
                mock.patch.object(daemon.WORKERS, "names", ("worker1",)),
            ):
                with self.assertRaises(ValueError):
                    daemon.place_agent(daemon.HOST, {}, {"bundle": "b1", "where": "worker1"})


class GeminiHookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.agent = self.root / ".agent"
        self.agent.mkdir()
        (self.agent / "terminal").write_text("123\n")
        (self.agent / "run.lock").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_pre_tool_cheap_and_heavy(self):
        sock = self.root / "ctl.sock"
        sock.write_text("")
        with (
            mock.patch.object(GEMINI_HOOK, "AGENT", self.agent),
            mock.patch.object(GEMINI_HOOK.RUN_HOOK, "PAUSE", self.agent / "pause"),
            mock.patch.object(GEMINI_HOOK.RUN_HOOK, "SOCKET", str(sock)),
        ):
            self.assertEqual(
                GEMINI_HOOK.handle_pre_tool(
                    {"toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}}, "cwd": "/workspace"}
                ),
                {},
            )
            res = GEMINI_HOOK.handle_pre_tool(
                {
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "./odoo-bin -d testdb --test-tags /mail --stop-after-init"},
                    },
                    "cwd": "/workspace",
                }
            )
            self.assertEqual(res.get("decision"), "allow")
            rewritten = res["overwrite"]["CommandLine"]
            self.assertIn("bctl.py", rewritten)
            self.assertIn("--require-slot", rewritten)

            # Missing socket denies heavy command
            sock.unlink()
            denied = GEMINI_HOOK.handle_pre_tool(
                {
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "./odoo-bin -d testdb --test-tags /mail --stop-after-init"},
                    },
                    "cwd": "/workspace",
                }
            )
            self.assertEqual(denied.get("decision"), "deny")

    def test_pre_tool_denies_when_paused(self):
        pause = self.agent / "pause"
        pause.write_text(str(time.time() + 60))
        with mock.patch.object(GEMINI_HOOK.RUN_HOOK, "PAUSE", pause):
            res = GEMINI_HOOK.handle_pre_tool(
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}}}
            )
            self.assertEqual(res.get("decision"), "deny")
            self.assertIn("queue", res.get("reason", ""))

    def test_pre_invocation_records_conv_and_prwatch(self):
        conv_id = "11111111-2222-3333-4444-555555555555"
        other_conv = "99999999-8888-7777-6666-555555555555"
        session = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        (self.agent / "session").write_text(f"{session}\n")
        with (
            mock.patch.object(GEMINI_HOOK, "AGENT", self.agent),
            mock.patch.dict(os.environ, {"BUNDLE_AGY_SESSION": session}),
            mock.patch.object(GEMINI_HOOK.prwatch, "take", return_value=["PR event: odoo#1"]) as take,
        ):
            res = GEMINI_HOOK.handle_pre_invocation({"conversationId": conv_id})
            self.assertEqual((self.agent / "agy-conversation").read_text().strip(), conv_id)
            self.assertEqual((self.agent / "agy-status").read_text().strip(), "busy")
            self.assertEqual(
                res["injectSteps"][0]["systemMessage"]["systemMessage"],
                "PR event: odoo#1",
            )
            # A subagent with a different conversationId cannot overwrite agy-conversation or steal PR events
            take.reset_mock()
            res2 = GEMINI_HOOK.handle_pre_invocation({"conversationId": other_conv})
            self.assertEqual(res2, {})
            self.assertEqual((self.agent / "agy-conversation").read_text().strip(), conv_id)
            take.assert_not_called()

            # A subagent Stop cannot mark the main bundle idle or done
            logs = self.root / "sublogs"
            logs.mkdir()
            sub_t = logs / "transcript_full.jsonl"
            sub_t.write_text(
                json.dumps({"type": "USER_INPUT", "content": "sub"}) + "\n"
                + json.dumps({"type": "PLANNER_RESPONSE", "content": "pushed: sub\nNothing left."}) + "\n"
            )
            GEMINI_HOOK.handle_stop(
                {"conversationId": other_conv, "transcriptPath": str(sub_t), "terminationReason": "NO_TOOL_CALL"}
            )
            self.assertEqual((self.agent / "agy-status").read_text().strip(), "busy")
            self.assertFalse((self.agent / "done").exists())

        # A separate agy process without matching BUNDLE_AGY_SESSION is ignored too
        with (
            mock.patch.object(GEMINI_HOOK, "AGENT", self.agent),
            mock.patch.dict(os.environ, {"BUNDLE_AGY_SESSION": "other-session"}),
            mock.patch.object(GEMINI_HOOK.prwatch, "take", return_value=["PR event: odoo#9"]) as take,
        ):
            self.assertEqual(GEMINI_HOOK.handle_pre_invocation({"conversationId": conv_id}), {})
            take.assert_not_called()

    def test_stop_verdict_waiting_and_continue(self):
        conv_id = "11111111-2222-3333-4444-555555555555"
        logs = self.root / "logs"
        logs.mkdir()
        compact = logs / "transcript.jsonl"
        full = logs / "transcript_full.jsonl"
        compact.write_text(
            json.dumps({"type": "USER_INPUT", "content": "fix it"}) + "\n"
            + json.dumps({"type": "PLANNER_RESPONSE", "content": "truncated..."}) + "\n"
        )
        full.write_text(
            json.dumps({"type": "USER_INPUT", "content": "fix it"}) + "\n"
            + json.dumps({"type": "PLANNER_RESPONSE", "content": "pushed: fixed test\n\nNothing left."}) + "\n"
        )

        # Waiting PR event forces continue
        with (
            mock.patch.object(GEMINI_HOOK, "AGENT", self.agent),
            mock.patch.object(GEMINI_HOOK.prwatch, "take", return_value=["PR event: odoo#2"]),
        ):
            res = GEMINI_HOOK.handle_stop({"conversationId": conv_id, "transcriptPath": str(compact)})
            self.assertEqual(res, {"decision": "continue", "reason": "PR event: odoo#2"})
            self.assertFalse((self.agent / "done").exists())

        # Verdict marks done using transcript_full.jsonl
        with (
            mock.patch.object(GEMINI_HOOK, "AGENT", self.agent),
            mock.patch.object(GEMINI_HOOK.prwatch, "take", return_value=[]),
        ):
            res = GEMINI_HOOK.handle_stop(
                {"conversationId": conv_id, "transcriptPath": str(compact), "terminationReason": "NO_TOOL_CALL"}
            )
            self.assertEqual(res, {"decision": "stop"})
            self.assertEqual((self.agent / "agy-status").read_text().strip(), "idle")
            self.assertEqual((self.agent / "done").read_text().strip(), "0")
            self.assertIn("Nothing left.", (self.agent / "result.md").read_text())

        # Non-verdict without existing done marks waiting
        (self.agent / "done").unlink()
        full.write_text(
            json.dumps({"type": "USER_INPUT", "content": "check"}) + "\n"
            + json.dumps({"type": "PLANNER_RESPONSE", "content": "Waiting for you: hok g1"}) + "\n"
        )
        with (
            mock.patch.object(GEMINI_HOOK, "AGENT", self.agent),
            mock.patch.object(GEMINI_HOOK.prwatch, "take", return_value=[]),
        ):
            GEMINI_HOOK.handle_stop(
                {"conversationId": conv_id, "transcriptPath": str(compact), "terminationReason": "NO_TOOL_CALL"}
            )
            self.assertFalse((self.agent / "done").exists())
            self.assertTrue((self.agent / "waiting").exists())

        # Stale verdict before a new USER_INPUT does not mark done
        (self.agent / "waiting").unlink()
        full.write_text(
            json.dumps({"type": "PLANNER_RESPONSE", "content": "pushed: old\nNothing left."}) + "\n"
            + json.dumps({"type": "USER_INPUT", "content": "new prompt"}) + "\n"
        )
        with (
            mock.patch.object(GEMINI_HOOK, "AGENT", self.agent),
            mock.patch.object(GEMINI_HOOK.prwatch, "take", return_value=[]),
        ):
            GEMINI_HOOK.handle_stop(
                {"conversationId": conv_id, "transcriptPath": str(compact), "terminationReason": "NO_TOOL_CALL"}
            )
            self.assertFalse((self.agent / "done").exists())


class GeminiRunnerAndMirrorTests(unittest.TestCase):
    def test_model_arg_and_command_building(self):
        self.assertEqual(GEMINI_RUNNER.resolve_model_arg("gemini-4-neon", "medium"), "gemini-4-neon-medium")
        self.assertEqual(GEMINI_RUNNER.resolve_model_arg("gemini-4-carbon", "xhigh"), "gemini-4-carbon-high")
        self.assertEqual(GEMINI_RUNNER.resolve_model_arg("invalid", "bogus"), "gemini-4-neon-medium")

        cmd = GEMINI_RUNNER.build_command(
            "/opt/google-switch/bin/agy",
            "gemini-4-neon-medium",
            conv_id="11111111-2222-3333-4444-555555555555",
            prompt="- leading dash task",
            terminal=True,
        )
        self.assertIn("--dangerously-skip-permissions", cmd)
        self.assertIn("--conversation", cmd)
        self.assertIn("--prompt-interactive=- leading dash task", cmd)

    def test_transcript_mirror_and_window_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            agent_dir = root / "agent"
            claude_dir = root / "claude"
            brain_dir = root / "brain"
            conv_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            session = "12345678-1234-1234-1234-1234567890ab"
            agent_dir.mkdir()
            logs = brain_dir / conv_id / ".system_generated" / "logs"
            logs.mkdir(parents=True)
            src = logs / "transcript_full.jsonl"
            (agent_dir / "agy-conversation").write_text(f"{conv_id}\n")

            mirror = GEMINI_RUNNER.TranscriptMirror(
                session=session,
                bundle="master-demo--seb",
                pid=9999,
                started_ms=int(time.time() * 1000),
                agent_dir=agent_dir,
                claude_dir=claude_dir,
                brain_dir=brain_dir,
            )

            # Turn 1: user prompt + running hok-answer command
            src.write_text(
                json.dumps({
                    "step_index": 0,
                    "type": "USER_INPUT",
                    "created_at": "2026-12-16T10:00:00Z",
                    "content": "<USER_REQUEST>\nFix test\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nnow\n</ADDITIONAL_METADATA>",
                }) + "\n"
                + json.dumps({
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": "2026-12-16T10:00:05Z",
                    "tool_calls": [
                        {
                            "name": "run_command",
                            "args": {"CommandLine": '"hok-answer g1"', "toolSummary": '"Wait for push"'},
                        }
                    ],
                }) + "\n"
            )
            mirror.sync()

            with (
                mock.patch.object(WINDOW_TITLE, "PROJECTS", claude_dir / "projects"),
                mock.patch.object(WINDOW_TITLE, "TRANSCRIPTS", root / "none"),
            ):
                self.assertEqual(WINDOW_TITLE.get_first_prompt(session, "master-demo--seb"), "Fix test")
                self.assertIsNotNone(WINDOW_TITLE.get_hok_wait(session, "master-demo--seb"))
                record = json.loads((claude_dir / "sessions" / "9999.json").read_text())
                self.assertEqual(record["status"], "busy")

                # Background command still RUNNING must NOT close hok-wait
                with src.open("a") as f:
                    f.write(
                        json.dumps({
                            "step_index": 2,
                            "type": "GENERIC",
                            "status": "RUNNING",
                            "created_at": "2026-12-16T10:00:10Z",
                        }) + "\n"
                    )
                mirror.sync()
                self.assertIsNotNone(WINDOW_TITLE.get_hok_wait(session, "master-demo--seb"))

                # Tool finishes + final verdict reply
                with src.open("a") as f:
                    f.write(
                        json.dumps({
                            "step_index": 2,
                            "type": "GENERIC",
                            "status": "DONE",
                            "created_at": "2026-12-16T10:01:00Z",
                        }) + "\n"
                        + json.dumps({
                            "step_index": 3,
                            "type": "PLANNER_RESPONSE",
                            "status": "DONE",
                            "created_at": "2026-12-16T10:01:05Z",
                            "content": "pushed: fixed test\n\nNothing left.",
                        }) + "\n"
                    )
                mirror.sync()
                self.assertIsNone(WINDOW_TITLE.get_hok_wait(session, "master-demo--seb"))
                answer = WINDOW_TITLE.get_last_answer(session, "master-demo--seb")
                self.assertIn("Nothing left.", answer)
                self.assertTrue(WINDOW_TITLE.is_closed(answer, WINDOW_TITLE.is_finished))
                record = json.loads((claude_dir / "sessions" / "9999.json").read_text())
                self.assertEqual(record["status"], "idle")
                self.assertIn("statusUpdatedAt", record)

                # Stale agy-status ("idle") older than reopened mirror start must NOT flip busy -> idle
                stale = agent_dir / "agy-status"
                stale.write_text("idle\n")
                old_t = time.time() - 60
                os.utime(stale, (old_t, old_t))
                os.utime(src, (old_t - 5, old_t - 5))

                # Reopening a second TranscriptMirror does not duplicate lines and stays busy
                before_lines = (claude_dir / "projects" / "-workspace" / f"{session}.jsonl").read_text().splitlines()
                mirror2 = GEMINI_RUNNER.TranscriptMirror(
                    session=session,
                    bundle="master-demo--seb",
                    pid=10000,
                    started_ms=int(time.time() * 1000),
                    initial_status="busy",
                    agent_dir=agent_dir,
                    claude_dir=claude_dir,
                    brain_dir=brain_dir,
                )
                mirror2.sync()
                after_lines = (claude_dir / "projects" / "-workspace" / f"{session}.jsonl").read_text().splitlines()
                self.assertEqual(len(after_lines), len(before_lines))
                record2 = json.loads((claude_dir / "sessions" / "10000.json").read_text())
                self.assertEqual(record2["status"], "busy")

    def test_config_files_and_shell_syntax(self):
        cfg = HERE / "client" / "gemini-config"
        hooks = json.loads((cfg / "hooks.json").read_text())
        self.assertIn("PreToolUse", hooks["bundle-ctl"])
        self.assertIn("PreInvocation", hooks["bundle-ctl"])
        self.assertIn("Stop", hooks["bundle-ctl"])
        skills = json.loads((cfg / "skills.json").read_text())
        self.assertEqual(skills["entries"][0]["path"], "~/.claude/skills")
        self.assertEqual(json.loads((cfg / "mcp_config.json").read_text()), {})
        res = subprocess.run(["bash", "-n", str(HERE / "client" / "agent-run.sh")], check=False)
        self.assertEqual(res.returncode, 0)


if __name__ == "__main__":
    unittest.main()

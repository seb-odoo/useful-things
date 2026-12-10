"""Exercise provider handoff across the two controllers without a real agent."""
import copy
import tempfile
import pathlib
import unittest
import uuid
from unittest.mock import patch

import daemon


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.bundle = "master-example"
        self.session = str(uuid.uuid4())
        self.body = {"bundle": self.bundle, "session": self.session, "provider": "codex"}
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = pathlib.Path(temp.name)
        self.marker = self.folder / ".agent" / "run.lock"
        self.marker.mkdir(parents=True)
        self.state = {"queue": [], "launches": {}}
        self.receipt = {"id": "native", "session": str(uuid.uuid4()), "request_id": str(uuid.uuid4()),
                        "phase": "queued", "queue_paused": True}
        self.calls = []
        self.running = False
        self.live = set()

        def fake_ask(route, data):
            self.calls.append((route, data))
            if route == "control":
                self.assertFalse(self.marker.exists(), "Deck refuses schedule while run.lock exists")
                self.assertEqual(data["id"], self.receipt["id"])
                self.assertEqual(data["session"], self.receipt["session"])
                self.receipt["queue_paused"] = False
            return dict(self.receipt)

        for owner, name, mock in [
            (daemon, "read_state", lambda: copy.deepcopy(self.state)),
            (daemon, "write_state", lambda state: self.state.update(state)),
            (daemon, "get_worktree_bundle_folder", lambda b: str(self.folder)),
            (daemon, "get_agent_folder", lambda b: self.marker.parent),
            (daemon, "get_own_transcript", lambda s, b: pathlib.Path("/transcripts", b, s)),
            (daemon, "read_text", lambda p: self.session),
            (daemon, "get_window_pids", lambda b: [17]),
            (daemon, "is_agent_running", lambda b: self.running),
            (daemon, "close_agent_window", lambda caller, query, body: self.calls.append(("close", body))),
            (daemon.remote_agent, "is_remote", lambda folder: False),
            (daemon.cut, "get_live_sessions", lambda paths: self.live),
            (daemon.native_handoff, "ask", fake_ask),
        ]:
            p = patch.object(owner, name, mock)
            p.start()
            self.addCleanup(p.stop)

    def switch(self):
        return daemon.switch_provider(daemon.HOST, {}, self.body)[1]

    def test_failed_window_retires_before_exact_successor_can_run(self):
        answer = self.switch()
        self.assertFalse(answer["queue_paused"])
        self.assertEqual([route for route, data in self.calls], ["handoff", "close", "control"])
        self.assertEqual(self.calls[1][1]["session"], self.session)
        self.assertEqual(self.switch(), answer)
        self.assertEqual(self.calls[-1][0], "handoff")
        with self.assertRaises(daemon.Refused):
            daemon.check_native_owner(self.bundle)
        self.receipt["phase"] = "closed"
        daemon.check_native_owner(self.bundle)
        self.assertNotIn(self.bundle, self.state["native_handoffs"])

    def test_return_during_reservation_is_checked_again_before_start(self):
        self.body["return_to_local"] = True
        with patch.object(daemon.remote_agent, "is_remote", return_value=True), \
                patch.object(daemon.remote_agent, "read_remote", return_value=None), \
                patch.object(daemon.TITLE, "get_limit_reset", return_value=1):
            self.assertEqual(self.switch()["delivery"], "returning_worktree")
        self.assertEqual([route for route, data in self.calls], ["handoff"])
        self.assertFalse(self.switch()["queue_paused"])

    def test_native_workspace_stays_in_use_while_deck_is_unreachable(self):
        self.state["native_handoffs"] = {self.bundle: self.receipt["request_id"]}
        with patch.object(daemon.native_handoff, "ask", side_effect=ValueError("unavailable")):
            self.assertTrue(daemon.has_native_owner(self.bundle))
        self.assertIn(self.bundle, self.state["native_handoffs"])

    def test_native_owner_blocks_deletion_request_and_earlier_approval(self):
        item = {"client": daemon.HOST, "send": {"bundle": self.bundle}}
        with patch.object(daemon, "HELD", object()), patch.object(daemon, "check_deletion") as check:
            self.switch()
            with self.assertRaisesRegex(daemon.Refused, "native Deck session"):
                daemon.delete(daemon.HOST, {}, item["send"])
            with self.assertRaisesRegex(ValueError, "native Deck session"):
                daemon.send_deletion(item)
            check.assert_not_called()
        self.assertNotIn("deletions", self.state)

    def test_native_owner_blocks_an_approved_deletion_job(self):
        self.switch()
        self.state["deletions"] = [self.bundle]
        with tempfile.NamedTemporaryFile(mode="w") as log, \
                patch.object(daemon, "get_open_windows", return_value=[]), \
                patch.object(daemon, "start_job") as start, \
                patch.object(daemon, "tell_failed_deletion", side_effect=lambda *args: str(args[3])), \
                patch.object(daemon, "run_script") as script:
            with self.assertRaisesRegex(daemon.Refused, "native Deck session"):
                start.side_effect = lambda caller, verb, work, **kwargs: work(log)
                daemon.delete_stopped()
            script.assert_not_called()

    def test_bad_session_or_worker_cannot_close_a_window(self):
        with patch.object(daemon.remote_agent, "is_remote", return_value=True), self.assertRaises(daemon.Refused):
            self.switch()
        self.body["session"] = str(uuid.uuid4())
        with self.assertRaises(daemon.Refused):
            self.switch()
        self.assertEqual(self.calls, [])

    def test_a_surviving_claude_process_keeps_codex_paused(self):
        self.live.add(self.session)
        with self.assertRaises(daemon.Refused):
            self.switch()
        self.assertTrue(self.receipt["queue_paused"])
        self.assertTrue(self.marker.is_dir())
        self.assertNotIn("control", [route for route, data in self.calls])

    def test_a_failed_native_reservation_leaves_the_original_alone(self):
        with patch.object(daemon.native_handoff, "ask", side_effect=ValueError("not mapped")):
            with self.assertRaisesRegex(ValueError, "not mapped"):
                self.switch()
        self.assertEqual(self.calls, [])
        self.assertNotIn("native_handoffs", self.state)


if __name__ == "__main__":
    unittest.main()

"""Start a review through the normal bundle handlers with a fake queue and gate ledger."""
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import daemon
from client import bctl


class ReadyReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.folder = root / "git-gate/odoo-reviews"
        self.folder.mkdir(parents=True)
        self.enterContext(patch.object(daemon, "STATE", root / "bundle-ctl"))
        self.author = "18.0-chatter--seb"
        token = "1" * 32
        self.record = {"author": self.author, "id": token, "base": "18.0", "name": "odoo-review-" + "2" * 32,
                       "revisions": {"dev/odoo": {"base": "a" * 40, "head": "b" * 40, "target": "18.0", "target_head": "f" * 40},
                                     "dev/enterprise": {"base": "c" * 40, "head": "d" * 40, "target": "18.0", "target_head": "f" * 40}}}
        self.record["reviewer"] = daemon.get_bundle_name_from_base_and_name("18.0", self.record["name"])
        self.save()
        self.state = {"queue": []}
        self.enterContext(patch.object(daemon, "read_state", return_value=self.state))
        self.enterContext(patch.object(daemon, "write_state"))
        self.create = self.enterContext(patch.object(daemon, "create", return_value=(202, {
            "bundle": self.record["reviewer"], "queued": 1})))
        self.inherit = self.enterContext(patch.object(daemon.outside, "inherit", return_value=False))
        self.delivery = self.enterContext(patch.object(daemon, "hold_task", return_value=(200, {"held": "b42"})))

    def save(self):
        (self.folder / (self.author + ".json")).write_text(json.dumps(self.record))

    def submit(self):
        return daemon.review_request(self.author, {}, {"action": "ready", "id": self.record["id"]})[1]

    def verdict(self, caller, decision="agree", ticket=None):
        return daemon.review_request(caller, {}, {"action": "verdict", "author": self.author,
                                    "id": ticket or self.record["id"], "decision": decision,
                                    "report": "Checked both pinned revisions."})[1]

    def test_client_collects_only_commits_on_the_author_branch(self):
        workspace = self.folder.parent / "workspace"
        workspace.mkdir()
        expected = {}
        for name in ("odoo", "enterprise", "dependency"):
            repo = workspace / name
            subprocess.run(["git", "init", "-q", "-b", self.author, str(repo)], check=True)
            git = ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.com"]
            subprocess.run([*git, "commit", "-qm", name, "--allow-empty"], check=True)
            if name == "dependency":
                subprocess.run([*git, "checkout", "-q", "--detach"], check=True)
            else:
                expected[name] = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
        self.assertEqual(bctl.ready_heads(workspace, self.author), expected)

    def test_submit_once_and_route_a_verdict(self):
        dispatch = self.submit()
        self.assertEqual(self.submit(), dispatch)
        self.create.assert_called_once()
        self.inherit.assert_called_once_with(self.record["reviewer"], self.author)
        caller, _, body = self.create.call_args.args
        self.assertEqual(caller, daemon.HOST)
        self.assertEqual(set(body["branch_repos"]), {"odoo", "enterprise"})
        for item in self.record["revisions"].values():
            self.assertIn(item["base"] + ".." + item["head"], body["task"])
        reviewer = self.record["reviewer"]
        with self.assertRaises(ValueError):
            self.verdict(self.author)
        with self.assertRaises(ValueError):
            self.verdict(reviewer, ticket="0" * 32)
        posted = self.verdict(reviewer, "challenge")
        self.assertEqual(self.verdict(reviewer, "challenge"), posted)
        self.delivery.assert_called_once()
        self.assertEqual(self.delivery.call_args.args[:2], (reviewer, self.author))
        self.assertEqual(self.verdict(reviewer)["delivery"], {"held": "b42"})
        status = daemon.review_request(self.author, {}, {"action":"status"})[1]
        self.assertEqual(status["verdict"]["decision"], "agree")

    def test_no_self_approval_or_claim_of_a_failed_dispatch(self):
        with self.assertRaises(ValueError):
            self.verdict(self.record["reviewer"])
        self.create.return_value = (202, {"held":"b42"})
        with self.assertRaises(ValueError):
            self.submit()
        with self.assertRaises(ValueError):
            self.verdict(self.record["reviewer"])
        self.assertEqual(self.delivery.call_count, 0)
        with self.assertRaises(daemon.Refused):
            daemon.review_request(daemon.HOST, {}, {"action":"ready"})

    def test_recovers_queue_receipt_after_lost_acknowledgment(self):
        task = daemon.ready_review.brief(self.record)
        self.state["review_dispatches"] = {self.record["reviewer"]: hashlib.sha256(task.encode()).hexdigest()}
        receipt = self.submit()
        self.assertTrue(receipt["receipt"]["dispatched"])
        self.assertEqual(self.state["review_dispatches"], {})
        self.create.assert_not_called()
        self.assertEqual(self.submit(), receipt)

    def silent(self):
        """The reviewer bundle bare with a session, its author there, nothing running."""
        src = self.folder.parent / "src"
        reviewer = self.record["reviewer"]
        (src / self.author).mkdir(parents=True)
        (src / reviewer / ".agent").mkdir(parents=True)
        (src / reviewer / ".agent" / "session").write_text("e3dedfa0\n")
        self.enterContext(patch.object(daemon, "get_worktree_bundle_folder", lambda bundle: str(src / bundle)))
        self.enterContext(patch.object(daemon, "get_agent_folder", lambda bundle: src / bundle / ".agent"))
        self.running = self.enterContext(patch.object(daemon, "get_terminals", return_value={}))
        self.enterContext(patch.object(daemon, "get_open_windows", return_value=set()))
        self.enterContext(patch.object(daemon, "is_deleting", return_value=False))
        self.used = self.enterContext(patch.object(daemon, "get_last_use", return_value=0))
        self.enqueue = self.enterContext(patch.object(daemon, "enqueue"))
        return src / reviewer

    def test_silent_reviewer_goes_on_in_its_session(self):
        self.submit()
        self.silent()
        self.running.return_value = {self.record["reviewer"]: 42}
        daemon.requeue_silent_reviewers()
        self.used.return_value = daemon.time.time()
        self.running.return_value = {}
        daemon.requeue_silent_reviewers()
        self.enqueue.assert_not_called()
        self.used.return_value = 0
        daemon.requeue_silent_reviewers()
        caller, bundle, body = self.enqueue.call_args.args
        self.assertEqual((caller, bundle), (daemon.HOST, self.record["reviewer"]))
        self.assertTrue(body["resume"])
        self.assertIn(f"bctl review-verdict {self.author} {self.record['id']}", body["task"])
        self.assertEqual(self.enqueue.call_args.kwargs, {"session": "e3dedfa0"})
        self.state["queue"].append({"bundle": self.record["reviewer"]})
        daemon.requeue_silent_reviewers()
        self.assertEqual(self.enqueue.call_count, 1)
        self.state["queue"].clear()
        self.verdict(self.record["reviewer"])
        daemon.requeue_silent_reviewers()
        self.assertEqual(self.enqueue.call_count, 1)

    def test_deleted_reviewer_is_made_again_then_author_told(self):
        self.submit()
        shutil.rmtree(self.silent())
        daemon.requeue_silent_reviewers()
        self.assertEqual(self.create.call_count, 2)
        self.assertEqual(self.create.call_args.args[2]["task"], daemon.ready_review.brief(self.record))
        self.assertIn(self.record["reviewer"], daemon.get_waiting_reviews())
        for _ in range(daemon.REVIEW_TRIES):
            daemon.requeue_silent_reviewers()
        self.assertEqual(self.create.call_count, 1 + daemon.REVIEW_TRIES)
        caller, bundle, body = self.enqueue.call_args.args
        self.assertEqual((caller, bundle), (daemon.HOST, self.author))
        self.assertIn("bctl review-ready", body["task"])
        self.assertEqual(daemon.get_waiting_reviews(), {})
        daemon.requeue_silent_reviewers()
        self.assertEqual(self.enqueue.call_count, 1)

    def test_status_tells_where_the_reviewer_stands(self):
        self.submit()
        self.silent()

        def reviewer():
            return daemon.review_request(self.author, {}, {"action": "status"})[1].get("reviewer")

        self.assertEqual(reviewer(), "stopped with no verdict. bundle-ctl queues it again once it was"
                                     " not used for 5 minutes, restart 1 of 3.")
        self.state["queue"].extend([{"bundle": "18.0-other--seb"}, {
            "bundle": self.record["reviewer"], "waits_for": "disk space (28 GB left, 30 needed)"}])
        self.assertEqual(reviewer(), "queued, place 2 of 2, waits for disk space (28 GB left, 30 needed)."
                                     " It starts by itself.")
        self.state["queue"].clear()
        self.running.return_value = {self.record["reviewer"]: 42}
        self.assertEqual(reviewer(), "at work.")
        self.running.return_value = {}
        self.state["review_tries"] = {self.record["id"]: daemon.REVIEW_TRIES}
        self.assertIn("Run `bctl review-ready` again", reviewer())
        self.verdict(self.record["reviewer"])
        self.assertIsNone(reviewer())

    def test_back_to_queue_keeps_a_waiting_reviewer_ahead(self):
        self.submit()
        self.silent()
        self.state["queue"].append({"bundle": "18.0-other--seb", "priority": -15})
        self.assertEqual(daemon.get_last_priority("18.0-other--seb"), -15)
        self.assertEqual(daemon.get_last_priority(self.record["reviewer"]), 0)
        self.state["queue"][0]["priority"] = 5
        self.assertEqual(daemon.get_last_priority(self.record["reviewer"]), 5)
        self.verdict(self.record["reviewer"])
        self.state["queue"][0]["priority"] = -15
        self.assertEqual(daemon.get_last_priority(self.record["reviewer"]), -15)

    def test_superseded_reviewer_cannot_post(self):
        self.submit()
        old_id = self.record["id"]
        self.record["id"] = "9" * 32
        self.save()
        with self.assertRaisesRegex(ValueError, f"Review {old_id} is replaced: "):
            self.verdict(self.record["reviewer"], ticket=old_id)
        with self.assertRaisesRegex(ValueError, "Only the assigned reviewer"):
            self.verdict("18.0-other--seb", ticket=old_id)


if __name__ == "__main__":
    unittest.main()

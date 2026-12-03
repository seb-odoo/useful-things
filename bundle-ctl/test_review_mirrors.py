"""A fresh worker inherits the local branch while the previous job remains recoverable."""
import json
import runpy
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import remote_agent


class WorkerMirrors(unittest.TestCase):
    def test_prepare_and_recover(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = root / "odoo"
            repo.mkdir()
            bundle = "18.0-review-fix"
            run = subprocess.run

            def git(*args):
                return run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                            "-C", str(repo), *args], capture_output=True, check=True, text=True).stdout.strip()

            git("init", "-q", "-b", bundle)
            git("commit", "-qm", "prior worker", "--allow-empty")
            old = git("rev-parse", "HEAD")
            git("commit", "-qm", "current checkout", "--allow-empty")
            head = git("rev-parse", "HEAD")
            ref = f"refs/remote-runs/{bundle}/odoo/{bundle}"
            git("update-ref", ref, old)
            missing = "without-local"
            absent = f"refs/remote-runs/{missing}/odoo/{missing}"
            git("update-ref", absent, old)
            git("pack-refs", "--all")
            git_dir = repo / ".git"
            runpy.run_path(str(remote_agent.HERE.parent / "devcontainer" / "worktree-admin.py"))["ready"](git_dir)
            git_dir.chmod(0o555)

            repos = {"odoo": {"branch": bundle, "head": head}}

            def standin(args, **kwargs):
                self.assertEqual(args[:3], ["podman", "exec", "-i"])
                self.assertIn(args[3], [remote_agent.standin_name(name) for name in (bundle, missing)])
                try:
                    return run(args[4:], **kwargs)
                except subprocess.CalledProcessError as error:
                    self.fail(error.stderr)

            with patch.object(remote_agent, "get_values", return_value={"REPO_ROOT": str(root)}), \
                    patch.object(subprocess, "run", side_effect=standin):
                try:
                    self.assertEqual(remote_agent.prepare_review_mirrors(bundle, repos, True), "recovery")
                    mode = remote_agent.prepare_review_mirrors(bundle, repos, False)
                    self.assertEqual(remote_agent.prepare_review_mirrors(bundle, repos, False), mode)
                    self.assertEqual(remote_agent.prepare_review_mirrors(missing, repos, False), {"odoo": None})
                finally:
                    git_dir.chmod(0o755)
            self.assertEqual(git("for-each-ref", "--format=%(refname)", absent), "")
            self.assertEqual(git("rev-parse", f"refs/remote-runs-recovery/{missing}/odoo/{old}"), old)
            self.assertEqual(mode, {"odoo": head})
            self.assertEqual(git("for-each-ref", "--format=%(refname)", ref), "")
            self.assertEqual(git("rev-parse", f"refs/remote-runs-recovery/{bundle}/odoo/{old}"), old)
            record = {"worker": "worker", "job": "43", "review_starts": mode}
            path = root / "remote.json"
            path.write_text(json.dumps(record))
            self.assertEqual(remote_agent.load_remote(path), record)


if __name__ == "__main__":
    unittest.main()

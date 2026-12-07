"""Various utility methods."""

from collections import defaultdict
from collections.abc import Iterable
import fcntl
import json
import os
import re
import subprocess
import sys

import cargo_crates
import spreadsheet_modules
import upstream
from agents import mark_handled, read_bytes
from command_runner import Runner, ignore_error
from commands import (
    BUNDLE_SUFFIX,
    GIT,
    MADE,
    drop_stale_containers,
    get_devcontainer_config,
    get_remote_dev_branch_name,
    get_remote_dev_repo,
    get_remote_dev_ref,
    get_remote_ref,
    get_remote_repo,
    get_repo_folder,
    get_worktree_base_folder,
    get_worktree_bundle_folder,
    get_worktree_bundle_repo_folder,
    get_worktree_container_folder,
    is_bundle_worktree,
)
from config import BUNDLE_DB_CONTAINER, DELETING, HOST_BOX, WORKTREE_CONTAINER, node_modules_key

COMMIT = re.compile(r"[0-9a-f]{7,64}")
MAX_GITDIR = 4096
MAX_PACKAGE = 1 << 20
WORKSPACE_FOLDER = "/workspace"

_USEFUL_THINGS_FOLDER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Worktrees are locked so `git worktree prune`/`git gc` can't delete them. Inside a dev
# container the base repo's .git is mounted but the worktree paths (WORKTREE_ROOT/...) are not,
# so an in-container prune/gc would otherwise see every worktree as missing and wipe the shared
# admin data. delete_bundle unlocks before removing.
WORKTREE_LOCK_REASON = "managed bundle: do not prune (paths are unmounted inside dev containers)"

FORK_REMOTE_MARK = "bundleFork"


class RemoteRefManager:
    gone_repos_by_ref = defaultdict(set)
    valid_repos_by_ref = defaultdict(set)

    def add_gone(self, repo, ref):
        self.gone_repos_by_ref[ref].add(repo)

    def add_valid(self, repo, ref):
        self.valid_repos_by_ref[ref].add(repo)

    @property
    def safe_to_delete_refs(self):
        return {ref for ref in self._fully_gone_refs if not ref.endswith(BUNDLE_SUFFIX)}

    @property
    def refs_to_prompt_for_deletion(self):
        return {ref for ref in self._fully_gone_refs if ref.endswith(BUNDLE_SUFFIX)}

    @property
    def repo_ref_to_clean(self):
        return {
            (repo, ref)
            for ref, repos in self.gone_repos_by_ref.items()
            for repo in repos
            if ref in self.valid_repos_by_ref and repo not in self.valid_repos_by_ref[ref]
        }

    @property
    def _fully_gone_refs(self):
        return {
            ref for ref in self.gone_repos_by_ref.keys() if not self.valid_repos_by_ref.get(ref)
        }


class UtilsRunner(Runner):
    """Class containing various utility methods."""

    def add_worktree(
        self,
        *,
        repo,
        bundle_name,
        make_branch,
        target_ref,
        track=False,
        on_existing=None,
    ):
        target_folder = get_worktree_bundle_repo_folder(bundle_name, repo)
        repo_folder = get_repo_folder(repo)
        self._drop_cut_checkout(repo_folder=repo_folder, target_folder=target_folder)
        cmd = (
            ["git", "worktree", "add"]
            + (["-B", bundle_name, "--track" if track else "--no-track"] if make_branch else [])
            + [target_folder, target_ref]
        )
        self.run(
            cmd,
            cwd=repo_folder,
            handle_exceptions=self._handle_branch_holder(
                branch=bundle_name,
                cwd=repo_folder,
                retry=cmd,
                target_folder=target_folder,
                on_existing=on_existing,
            ),
        )
        self.run(
            ["git", "worktree", "lock", "--reason", WORKTREE_LOCK_REASON, target_folder],
            cwd=repo_folder,
            handle_exceptions={f"'{target_folder}' is already locked": ignore_error},
        )
        admin = f"{_USEFUL_THINGS_FOLDER}/devcontainer/worktree-admin.py"
        self.run([sys.executable, admin, os.path.dirname(target_folder), repo, repo_folder])
        if repo == "o-sfu":
            cargo_crates.fill_bundle(bundle_name)
        if repo == "o-spreadsheet":
            spreadsheet_modules.fill_bundle(bundle_name)
            self._exclude_at_root(repo, ["node_modules"])

    def _drop_cut_checkout(self, *, repo_folder, target_folder):
        """Remove a worktree whose checkout a kill cut, which a build asked again cannot reuse: its
        `.git` names no gitdir, or one with no index, so git sees its files as untracked."""
        if os.path.islink(target_folder):
            return
        found = read_bytes(f"{target_folder}/.git", MAX_GITDIR)
        if found is None:
            return
        gitdir = found.decode(errors="replace").removeprefix("gitdir:").strip()
        if not gitdir or "\0" in gitdir:
            return
        gitdir = os.path.join(target_folder, gitdir)
        if os.path.isfile(f"{gitdir}/index"):
            return
        if os.path.isdir(gitdir):
            remove = ["git", "worktree", "remove", "--force", "--force", target_folder]
            self.run(remove, cwd=repo_folder)
        else:
            self.run(["rm", "-rf", target_folder])

    def _handle_branch_holder(self, *, branch, cwd, retry, target_folder=None, on_existing=None):
        """Build a `handle_exceptions` handler for a command another worktree on `branch` blocks.

        The holder is either the bundle's own folder, which the caller knows how to reuse through
        `on_existing`, or a worktree created inside a dev container and never removed: its path only
        exists in the container, so on the host the registration reads `prunable` while it still
        keeps the branch checked out. Such an entry goes and the command runs again.
        """
        reuse_messages = (
            [
                f"fatal: '{target_folder}' already exists",
                f"fatal: '{branch}' is already used by worktree at '{target_folder}'",
                f"fatal: '{branch}' is already checked out at '{target_folder}'",
            ]
            if target_folder and on_existing
            else []
        )

        def handle(runner, e):
            for message in reuse_messages:
                if message in e.stderr:
                    on_existing(runner)
                    return message
            match = re.search(r"is already (?:checked out|used by worktree) at '([^']+)'", e.stderr)
            if not match or not self._release_branch_from_worktrees(
                runner.with_params(cwd=cwd),
                branch,
                prunable_only=True,
            ):
                # A live worktree holds the branch: git's own error names it, so let it through.
                return None
            # Same handler on the retry: the branch was the first thing git looked at, the bundle
            # folder it finds next is the caller's to reuse.
            runner.run(retry, cwd=cwd, handle_exceptions=handle)
            return match.group(0)

        return handle

    def add_fork_remote(self, *, repo, remote, url):
        runner = self.with_params(cwd=get_repo_folder(repo))
        if runner.run(
            ["git", "remote", "add", remote, url],
            handle_exceptions={f"error: remote {remote} already exists.": ignore_error},
        ):
            runner.run(["git", "config", f"remote.{remote}.{FORK_REMOTE_MARK}", "true"])

    def delete_branch_and_remote_ref(self, *, repo, bundle_name, handle_exceptions=None):
        runner = self.with_params(cwd=get_repo_folder(repo))
        runner.run(["git", "update-ref", "-d", get_remote_ref(bundle_name, repo)])
        runner.run(["git", "update-ref", "-d", get_remote_dev_ref(bundle_name, repo)])
        self._release_branch_from_worktrees(runner, bundle_name)
        upstream_format = "--format=%(upstream:remotename)"
        res = runner.run(["git", "for-each-ref", upstream_format, f"refs/heads/{bundle_name}"])
        upstream_remote = res.stdout.strip()
        runner.run(["git", "branch", "-D", bundle_name], handle_exceptions=handle_exceptions)
        if upstream_remote:
            self._remove_unused_fork_remote(runner, upstream_remote)

    def _remove_unused_fork_remote(self, runner, remote):
        mark = f"remote.{remote}.{FORK_REMOTE_MARK}"
        res = runner.run(["git", "config", "--bool", "--default", "false", mark])
        if res.stdout.strip() != "true":
            return
        res = runner.run(["git", "for-each-ref", "--format=%(upstream:remotename)", "refs/heads/"])
        if remote not in res.stdout.split():
            runner.run(["git", "remote", "remove", remote])

    def _release_branch_from_worktrees(self, runner, branch, prunable_only=False):
        """Take `branch` out of the worktrees holding it, which otherwise block `git branch -D`.

        A bundle still active in another repo keeps a worktree on the branch, and a worktree created
        inside a dev container leaves a registration behind once the container is gone, under /tmp
        for a Claude worktree and under /workspace for a test-warden server one. `prunable_only`
        keeps the live worktrees on their branch, for a caller that only needs the leftovers gone.

        Returns the paths released, so a caller can tell "nothing to release" from "recovered".
        """
        released = []
        res = runner.run(["git", "worktree", "list", "--porcelain"])
        for block in res.stdout.strip().split("\n\n"):
            fields = {}
            for line in block.splitlines():
                key, _, value = line.partition(" ")
                fields[key] = value
            if fields.get("branch") != f"refs/heads/{branch}":
                continue
            path = fields.get("worktree", "")
            if os.path.lexists(path) and not is_bundle_worktree(path):
                # The entry of a bundle names any folder: git runs nothing there.
                continue
            if "prunable" in fields:
                # Only this branch's registrations go: `git worktree prune` would also drop those of
                # dev container worktrees still in use, whose path never exists on the host.
                runner.run([*GIT, "worktree", "remove", "--force", path])
            elif prunable_only:
                continue
            else:
                # Detached at the same commit, so the repos building against it see the same code.
                runner.run([*GIT, "-C", path, "switch", "--detach"])
            released.append(path)
        return released

    def _devcontainer_folder_uri(self, bundle_folder):
        """Build the VS Code folder-URI that opens `bundle_folder` attached to its dev container.

        Reproduces the `dev-container+<hex>` authority VS Code writes itself, so opening it reuses a
        running container (matched by the `devcontainer.local_folder` label) or builds+starts one.
        """
        config_file = get_devcontainer_config(bundle_folder)
        authority = {
            "hostPath": bundle_folder,
            "localDocker": False,
            "settings": {"host": f"unix:///run/user/{os.getuid()}/podman/podman.sock"},
            "configFile": {
                "$mid": 1,
                "fsPath": config_file,
                "external": f"file://{config_file}",
                "path": config_file,
                "scheme": "file",
            },
        }
        hex_authority = json.dumps(authority, separators=(",", ":")).encode().hex()
        try:
            with open(config_file) as file:
                declared = re.search(r'"workspaceFolder"\s*:\s*"(/[^"$]*)"', file.read())
        except OSError:
            declared = None
        workspace_folder = declared[1] if declared else WORKSPACE_FOLDER
        return f"vscode-remote://dev-container+{hex_authority}/{workspace_folder}"

    @staticmethod
    def _node_modules_ready(node_modules):
        """A node_modules is usable once npm install has created its `.bin` directory."""
        return os.path.isdir(os.path.join(node_modules, ".bin"))

    def _install_js_tooling(self, runner, *, bundle_name):
        """Give the bundle's repos their web/tooling config files. Their node_modules is a link to
        the tree built from the package.json of odoo, in the store the container mounts read-only
        at /opt/node_modules. It is made here for a container that started before its worktrees
        (bare start), and again by devcontainer/initialize.py at each start."""
        odoo_wt = get_worktree_bundle_repo_folder(bundle_name, "odoo")
        enterprise_wt = get_worktree_bundle_repo_folder(bundle_name, "enterprise")
        if not os.path.isdir(odoo_wt):
            # A repo left out of a runbot batch still in preparation has no worktree yet, and both
            # enable.sh and npm live in odoo.
            return
        has_enterprise = os.path.isdir(enterprise_wt)
        repo_wts = [odoo_wt, enterprise_wt] if has_enterprise else [odoo_wt]
        if not all(map(is_bundle_worktree, repo_wts)):
            print(f"{bundle_name}: a repo folder is a link, no tooling there")
            return
        for repo_wt in repo_wts:
            runner.run(["rm", "-rf", f"{repo_wt}/node_modules"])
        # npm installs nothing, and offline it gives up at once on a registry the box cannot reach:
        # the node_modules of a base is built by `bctl node-modules`, never from a fetched branch.
        npm = [
            f"npm_config_{key}"
            for key in ("dry_run=true", "offline=true", "audit=false", "fund=false")
        ]
        if not HOST_BOX:
            raise RuntimeError(
                "no HOST_BOX in config.env: enable.sh and npm of the branch would run unboxed"
            )
        # enable.sh comes from the fetched branch and runs `git config`: no network, and the box
        # holds the bundle folder alone, not the .git/config of the base (security check 11-03, B4).
        folder = os.path.realpath(get_worktree_bundle_folder(bundle_name))
        enable = [HOST_BOX, "--only", folder, "--dir", folder, "--", "env", *npm]
        enable += ["bash", "./odoo/addons/web/tooling/enable.sh"]
        runner.run(enable, input="y\n" if has_enterprise else "n\n")
        package = read_bytes(f"{odoo_wt}/addons/web/tooling/_package.json", MAX_PACKAGE)
        if package is None:
            return
        key = node_modules_key(package)
        for repo_wt in repo_wts:
            runner.run(
                ["ln", "-sfn", f"/opt/node_modules/{key}/node_modules", f"{repo_wt}/node_modules"]
            )
        if not self._node_modules_ready(f"{WORKTREE_CONTAINER}/.node_modules/{key}/node_modules"):
            print("No node_modules yet for this package.json: `bctl node-modules` builds it.")

    @staticmethod
    def _root_entries(folder):
        """The names at the root of `folder`, each with the time it was last written."""
        with os.scandir(folder) as entries:
            return {entry.name: entry.stat(follow_symlinks=False).st_mtime_ns for entry in entries}

    @staticmethod
    def _exclude_at_root(repo, names):
        """Make git leave out `names` at the root of every worktree of `repo`, as they all read the
        `info/exclude` of its `.git`."""
        path = f"{get_repo_folder(repo)}/.git/info/exclude"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a+") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            file.seek(0)
            text = file.read()
            new = [f"/{name}\n" for name in sorted(names) if f"/{name}" not in text.splitlines()]
            if new:
                file.write("".join(["\n" if text and not text.endswith("\n") else "", *new]))

    def finish_worktree_bundle_folder(self, *, bundle_name, open_window=True):
        """Give the bundle its web tooling, then mark it made.

        What the tooling writes at the root of odoo and enterprise is no work, and the `.gitignore`
        of an older branch may miss it. A tracked folder is written too when a file appears in it,
        so only the names git does not track go to `info/exclude`.
        """
        bundle_folder = get_worktree_bundle_folder(bundle_name)
        runner = self.with_params(cwd=bundle_folder)
        before = {
            repo: self._root_entries(folder)
            for repo in ("odoo", "enterprise")
            if os.path.isdir(folder := get_worktree_bundle_repo_folder(bundle_name, repo))
        }
        self._install_js_tooling(runner, bundle_name=bundle_name)
        for repo, entries in before.items():
            folder = get_worktree_bundle_repo_folder(bundle_name, repo)
            written = [
                name
                for name, mtime in self._root_entries(folder).items()
                # A name like `*` is a pattern to git, and would hide Seb's files.
                if entries.get(name) != mtime and re.fullmatch(r"[A-Za-z0-9._-]+", name)
            ]
            if not written or not is_bundle_worktree(folder):
                continue
            res = runner.run([*GIT, "ls-files", "-o", "--directory", "--", *written], cwd=folder)
            untracked = set(res.stdout.splitlines())
            if names := [name for name in written if {name, f"{name}/"} & untracked]:
                self._exclude_at_root(repo, names)
        runner.run(["rm", "-f", f"{DELETING}/{bundle_name}"])
        runner.run(["touch", f"{bundle_folder}/{MADE}"])
        if open_window:
            runner.open_devcontainer_folder(folder=bundle_folder)

    def git_fetch(
        self,
        *,
        repo,
        dev,
        ref=None,
        remote=None,
        remote_ref_manager: RemoteRefManager = None,
    ):
        if ref is not None and not ref:
            return
        if ref is None:
            ref = []
        fetch_remote = remote or (get_remote_dev_repo(repo) if dev else get_remote_repo(repo))
        ref = ref if isinstance(ref, Iterable) and not isinstance(ref, str) else [ref]
        refspecs = ref
        if not dev and not remote:
            # A bare name writes no ref until gfa puts a new release in the remote's fetch list.
            refspecs = [
                r if COMMIT.fullmatch(r) else f"+refs/heads/{r}:{get_remote_ref(r, repo)}"
                for r in ref
            ]

        def handle_fetch_exception(runner: Runner, e):
            print(e.stderr)
            if re.search(r"cannot lock ref '[^']+': is at \w+ but expected", e.stderr):
                runner.git_fetch(
                    repo=repo, dev=dev, ref=ref, remote=remote, remote_ref_manager=remote_ref_manager
                )
                return "ref moved by another fetch"
            match = re.search(r"fatal: couldn't find remote ref\s+([^\s]+)", e.stderr)
            if match:
                gone_ref = match.group(1).removeprefix("refs/heads/")
                if gone_ref not in ref:
                    return
                if remote_ref_manager:
                    remote_ref_manager.add_gone(repo, gone_ref)
                runner.git_fetch(
                    repo=repo,
                    dev=dev,
                    ref=[r for r in ref if r != gone_ref],
                    remote=remote,
                    remote_ref_manager=remote_ref_manager,
                )
                return gone_ref

        def on_success():
            if not dev:
                upstream.keep_heads(repo)
            for r in ref if remote_ref_manager else ():
                remote_ref_manager.add_valid(repo, r)

        self.run(
            ["git", "fetch", fetch_remote, *refspecs, "-p"],
            cwd=get_repo_folder(repo),
            handle_exceptions=handle_fetch_exception,
            on_success=on_success,
        )

    def open_devcontainer(self, *, bundle_name):
        """Open VS Code attached to an existing bundle's dev container (no worktree/npm setup), or
        the terminal of its agent when that agent runs on a worker: a Claude tab would start a
        second claude on its session."""
        folder = get_worktree_bundle_folder(bundle_name)
        if any(
            os.path.exists(os.path.join(folder, ".agent", name))
            for name in ("remote.json", "remote-starting")
        ):
            print(f"{bundle_name}: its agent runs on a worker, its terminal opens instead")
            self.open_agent_terminal(bundle_name=bundle_name)
            return
        mark_handled(bundle_name)
        self.open_devcontainer_folder(folder=folder)

    def open_agent_terminal(self, *, bundle_name, deck=False):
        """Open a terminal on the agent of a bundle, or with `deck` the deck window on its chat,
        started through bctl when it has none, a new agent when it has no session. False when bctl
        or the deck window refused it."""
        picker = f"{_USEFUL_THINGS_FOLDER}/bundle-ctl/window-picker.py"
        command = [sys.executable, picker, "--deck" if deck else "--terminal", bundle_name]
        if subprocess.run(command, check=False).returncode:
            return False
        mark_handled(bundle_name)
        return True

    def open_devcontainer_folder(self, *, folder):
        """Same, for any folder holding a .devcontainer, bundle or not."""
        drop_stale_containers(folder)
        self.run(["code", "--folder-uri", self._devcontainer_folder_uri(folder)])

    def prepare_worktree_bundle_folder(self, *, bundle_name, base=None):
        """Make the folder of the bundle, under `base` when given and the bundle has none yet: a
        bare one keeps its folder, under the base its name gives."""
        worktree_bundle_folder = get_worktree_bundle_folder(bundle_name)
        if base and not os.path.isdir(worktree_bundle_folder):
            worktree_bundle_folder = f"{get_worktree_base_folder(base)}/{bundle_name}"
        db_folder = f"{BUNDLE_DB_CONTAINER}/{bundle_name}"
        # A bundle made before its own postgres server keeps the host's (devcontainer/bundle-db.py).
        if not os.path.exists(worktree_bundle_folder) and not os.path.exists(db_folder):
            self.run(["mkdir", "-p", f"{db_folder}/pg/16", f"{db_folder}/run", f"{db_folder}/odoo"])
        self.run(["mkdir", "-p", worktree_bundle_folder])
        self.run(
            [
                "ln",
                "-sfn",
                f"{_USEFUL_THINGS_FOLDER}/odools.toml",
                f"{worktree_bundle_folder}/odools.toml",
            ],
        )
        self.run(
            [
                "ln",
                "-sfn",
                f"{get_worktree_container_folder()}/.vscode",
                f"{worktree_bundle_folder}/.vscode",
            ],
        )
        self.run(
            [
                "ln",
                "-sfn",
                f"{get_worktree_container_folder()}/.claude",
                f"{worktree_bundle_folder}/.claude",
            ],
        )

    def remote_has_branch(self, *, repo, branch):
        """Say whether the dev remote of `repo` carries `branch`."""
        res = self.run(
            ["git", "ls-remote", "--heads", get_remote_dev_repo(repo), f"refs/heads/{branch}"],
            cwd=get_repo_folder(repo),
        )
        return bool(res.stdout.strip())

    def set_push_remote(self, *, repo, branch):
        """Make a plain `git push` create `branch` on the dev remote and set the upstream there."""
        cwd = get_repo_folder(repo)
        self.run(
            ["git", "config", f"branch.{branch}.pushRemote", get_remote_dev_repo(repo)],
            cwd=cwd,
        )
        self.run(["git", "config", "push.autoSetupRemote", "true"], cwd=cwd)

    def switch_to_branch(self, *, repo, branch, target_ref: str = None):
        cwd = get_worktree_bundle_repo_folder(branch, repo)
        if not is_bundle_worktree(cwd):
            raise RuntimeError(f"{cwd}: not the worktree of a bundle, or a link")
        if not target_ref:
            target_ref = get_remote_dev_branch_name(branch, repo)
        self.run([*GIT, "switch", "--no-track", "-C", branch, target_ref], cwd=cwd)

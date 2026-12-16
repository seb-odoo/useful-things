"""Fully delete a bundle locally.

Examples:
 $ python ~/repo/useful-things/scripts/delete_bundle.py master-bundle-name-ngram
 $ python ~/repo/useful-things/scripts/delete_bundle.py master-bundle-name-ngram --also-remote
 $ python ~/repo/useful-things/scripts/delete_bundle.py master-first-ngram master-second-ngram
 $ python ~/repo/useful-things/scripts/delete_bundle.py 'saas-19.*'
"""

import argparse
import fnmatch
import glob
import hashlib
import os
import pathlib
import re
import subprocess
import threading
from contextlib import nullcontext

import argcomplete
import tab_groups
from command_runner import ignore_error
from commands import (
    BUNDLE_NAME,
    GIT,
    MADE,
    clean_bundle_name,
    get_database_bundle_prefixes,
    get_remote_dev_repo,
    get_repo_folder,
    get_repos,
    get_worktree_bundle_folder,
    get_worktree_bundle_repo_folder,
    is_bundle_worktree,
)
from config import (
    BUNDLE_DB_CONTAINER,
    CLAUDE_CONFIG_CONTAINER,
    DELETING as DELETING_FOLDER,
    EXTENSIONS_CONTAINER,
    FILESTORE_CONTAINER,
    WORKTREE_CONTAINER,
)
from rich import print
from rich.tree import Tree
from utils import UtilsRunner

DELETING = pathlib.Path(DELETING_FOLDER)


def get_uncommitted(status: str, cut: bool):
    """The lines of `git status --porcelain` that are work. After a cut removal, a file deleted
    in the worktree only is none: git has it in HEAD."""
    return [line for line in status.splitlines() if not (cut and line.startswith(" D "))]


def _existing_bundles():
    """List the names of the bundles having a worktree folder."""
    repos = list(get_repos())
    bundles = []
    for path in glob.glob(f"{WORKTREE_CONTAINER}/*/*"):
        if any(os.path.isdir(os.path.join(path, repo)) for repo in repos):
            bundles.append(os.path.basename(path))
    return sorted(bundles)


def _bundle_name_completer(prefix, parsed_args, **kwargs):
    already_given = set(getattr(parsed_args, "name", None) or [])
    return [bundle for bundle in _existing_bundles() if bundle not in already_given]


def get_unsaved_work(runner: UtilsRunner, bundle_name: str, cut: bool = False):
    """Map the repos of a bundle to the work its deletion would lose, by kind.

    A worktree is read the way `git worktree remove` reads it, so the tooling files and the
    node_modules of a bundle don't count as uncommitted: `finish_worktree_bundle_folder` puts each
    one in the `info/exclude` of its repo. A commit counts as saved as soon as a remote ref holds
    it, the dev remote included. `cut` says a run of this script was killed while it removed the
    worktrees (see get_uncommitted).
    """
    unsaved = {}
    lock = threading.Lock()

    def handle_repo(runner: UtilsRunner, repo: str):
        found = {}
        folder = get_worktree_bundle_repo_folder(bundle_name, repo)
        if is_bundle_worktree(folder):
            res = runner.run(
                [*GIT, "status", "--porcelain"],
                cwd=folder,
                handle_exceptions={"fatal: not a git repository": ignore_error},
            )
            if res and (lines := get_uncommitted(res.stdout, cut)):
                found["uncommitted files"] = lines
        res = runner.run(
            [
                "git",
                "log",
                "--format=%h %s",
                "--ignore-missing",
                f"refs/heads/{bundle_name}",
                "--not",
                "--remotes",
            ],
            cwd=get_repo_folder(repo),
        )
        if res and res.stdout.strip():
            found["unpushed commits"] = res.stdout.strip().splitlines()
        if found:
            with lock:
                unsaved[repo] = found

    runner.parallel_run(Tree("Unsaved work"), get_repos(), handle_repo)
    return unsaved


def _bundle_databases(runner: UtilsRunner, bundle_name: str):
    """The names a bundle leaves in postgres and in the filestore, as one list.

    Both are asked because neither holds all of them: a run that died before writing an attachment
    leaves a database with no filestore, and a filestore whose database was dropped by hand stays
    on disk. The names are the bundle's own, minus the suffix a database name never carries.

    `master-foo--seb` and `master-foo-bar--seb` both match `master-foo-bar--seb-claude`: a name
    goes to the existing bundle whose name or prefix covers the most of it, and a tie stays.
    """
    prefixes = get_database_bundle_prefixes(bundle_name)

    def claim(bundle, name):
        return max(
            (
                len(prefix)
                for prefix in (bundle, *get_database_bundle_prefixes(bundle))
                if name == prefix or name.startswith(f"{prefix}-")
            ),
            default=0,
        )

    found = {
        os.path.basename(path)
        for prefix in prefixes
        for path in glob.glob(f"{FILESTORE_CONTAINER}/{prefix}*")
    }
    res = runner.run(
        ["psql", "-d", "postgres", "-tAc", "select datname from pg_database"],
        handle_exceptions={"could not connect to server": ignore_error},
    )
    found |= {line.strip() for line in (res.stdout if res else "").splitlines() if line.strip()}
    others = [other for other in _existing_bundles() if other != bundle_name]
    return sorted(
        one
        for one in found
        if (own := claim(bundle_name, one)) and all(claim(other, one) < own for other in others)
    )


def bundle_images(bundle_name: str, repositories: list[str]):
    """The images VS Code built for a bundle, among the repositories `podman images` lists.

    The name is matched whole: as a prefix, `vsc-master-foo-` also takes the images of
    `master-foo-bar`.
    """
    pattern = re.compile(rf"localhost/vsc-{re.escape(bundle_name)}-[0-9a-f]{{64}}(-uid)?")
    return sorted({repo for repo in repositories if pattern.fullmatch(repo)})


def _server_still_on_it(name: str):
    """Say a database outlived its bundle because something is connected to it.

    An odoo-bin left running on one of the bundle's databases is that session's to stop: the
    bundle is deleted either way, and killing it here would take down whatever it is doing.
    """

    def handler(runner: UtilsRunner):
        print(f"[yellow]{name}: kept, a server is still connected to it[/yellow]")

    return handler


def expand_bundle_names(names: list[str]):
    """Expand the `fnmatch` patterns (e.g. `saas-19.*`) against the existing bundles.

    Names without any wildcard are kept as is, so that a bundle can still be cleaned up
    when its worktree folder is already gone.
    """
    expanded = []
    for name in names:
        if not any(char in name for char in "*?["):
            expanded.append(name)
            continue
        expanded.extend(fnmatch.filter(_existing_bundles(), name))
    return list(dict.fromkeys(expanded))


def delete_bundle(
    runner: UtilsRunner,
    *,
    bundle_name: str,
    force: bool = False,
    also_remote: bool = False,
    repo_locks: dict[str, threading.Lock] | None = None,
):
    """Delete a bundle, unless one of its repos holds work the deletion would lose.

    Returns that work by repo and by kind, empty once the bundle is deleted. Nothing is touched
    when there is some: the bundle folder goes as a whole below, and the branch with it.
    Nothing is touched either while the dev container of the bundle runs: VS Code stops it when
    its window closes, but only while the bundle folder is still there. Nor while its agent runs
    on a worker: bundle-ctl finds it by its `.agent/remote.json`, which goes with the folder.
    Nor a name that is no bundle name: the folders below are named after it, and the branch
    names gbs deletes come from refs every bundle writes (security check 11-03, C8).

    `DELETING/<bundle>` lives while the worktrees are removed. A run killed there (a restart of
    bundle-ctl kills its jobs) leaves it, and the next run takes the files that run deleted for
    none of Seb's work. On 2026-10-30 a restart cut such a run 17 s in: the bundle kept about
    74,000 deleted files, which every later run took for uncommitted work. No bundle writes that
    folder.
    """
    if not BUNDLE_NAME.fullmatch(bundle_name):
        return {"name": {"no bundle name": [repr(bundle_name)]}}
    deleting = DELETING / bundle_name
    cut = deleting.exists()
    agent = os.path.join(get_worktree_bundle_folder(bundle_name), ".agent")
    if any(
        os.path.exists(os.path.join(agent, name)) for name in ("remote.json", "remote-starting")
    ):
        print(
            f"[yellow]{bundle_name}: not deleted, its agent runs on a worker, bring it back with "
            "bctl bring-back or wait for its end, and delete the bundle again[/yellow]",
        )
        return {}
    if not force and (unsaved := get_unsaved_work(runner, bundle_name, cut)):
        return unsaved
    containers = runner.run(
        [
            "podman",
            "ps",
            "--all",
            "--format",
            "{{.ID}} {{.State}}",
            "--filter",
            f"label=devcontainer.local_folder={get_worktree_bundle_folder(bundle_name)}",
        ],
    ).stdout.split("\n")
    states = dict(line.split() for line in containers if line.strip())
    if any(state == "running" for state in states.values()):
        print(
            f"[yellow]{bundle_name}: not deleted, its dev container still runs, close its VS Code "
            "window and delete the bundle again[/yellow]",
        )
        return {}
    # Before the worktrees: a container started since the check above makes this fail first.
    if states:
        runner.run(["podman", "rm", *states])
    repositories = runner.run(["podman", "images", "--format", "{{.Repository}}"]).stdout.split()
    if images := bundle_images(bundle_name, repositories):
        runner.run(["podman", "rmi", "--ignore", *images])
    DELETING.mkdir(parents=True, exist_ok=True)
    deleting.touch()
    pathlib.Path(get_worktree_bundle_folder(bundle_name), MADE).unlink(missing_ok=True)

    def handle_repo(runner: UtilsRunner, repo: str):
        # Every step below writes into the shared repository (worktree metadata, refs):
        # when several bundles are deleted at once, they must not touch the same one
        # concurrently, git would fail to lock `packed-refs`. Repositories are still
        # handled in parallel.
        with repo_locks[repo] if repo_locks else nullcontext():
            runner = runner.with_params(cwd=get_repo_folder(repo))
            wt_bundle_repo_folder = get_worktree_bundle_repo_folder(bundle_name, repo)
            # A link left there by the bundle names a worktree of its choice, which git would
            # remove: the bundle folder then goes with the link alone.
            if not os.path.lexists(wt_bundle_repo_folder) or is_bundle_worktree(
                wt_bundle_repo_folder
            ):
                runner.run(
                    [*GIT, "worktree", "unlock", wt_bundle_repo_folder],
                    handle_exceptions={
                        f"'{wt_bundle_repo_folder}' is not locked": ignore_error,
                        f"'{wt_bundle_repo_folder}' is not a working tree": ignore_error,
                    },
                )
                runner.run(
                    [
                        *GIT,
                        "worktree",
                        "remove",
                        wt_bundle_repo_folder,
                        *(["--force"] if force or cut else []),
                    ],
                    handle_exceptions={
                        f"fatal: '{wt_bundle_repo_folder}' is not a working tree": ignore_error,
                    },
                )
            runner.run(["rm", "-rf", f"{get_repo_folder(repo)}/.git/worktrees/{bundle_name}"])
            runner.delete_branch_and_remote_ref(
                repo=repo,
                bundle_name=bundle_name,
                handle_exceptions={
                    f"error: branch '{bundle_name}' not found": ignore_error,
                },
            )
            if also_remote:
                runner.run(
                    ["git", "push", get_remote_dev_repo(repo), "--delete", bundle_name],
                    handle_exceptions={
                        f"error: unable to delete '{bundle_name}': remote ref does not exist": ignore_error,
                    },
                )

    runner.parallel_run(Tree("Repositories"), get_repos(), handle_repo)
    deleting.unlink(missing_ok=True)
    runner.run(["rm", "-rf", get_worktree_bundle_folder(bundle_name)])
    tab_groups.ask({"op": "close", "bundle": bundle_name})
    claude_config = f"{CLAUDE_CONFIG_CONTAINER}/{bundle_name}"
    state_root = pathlib.Path(os.environ.get("XDG_STATE_HOME") or pathlib.Path.home() / ".local" / "state")
    (state_root / "bundle-ctl" / "providers" / bundle_name).unlink(missing_ok=True)
    dummy_file = pathlib.Path(claude_config) / "google-dummy-login"
    try:
        old_dummy = dummy_file.read_text().strip()
    except OSError:
        old_dummy = ""
    if old_dummy:
        digest = hashlib.sha256(old_dummy.encode()).hexdigest()
        (state_root / "google-switch" / "dummies" / digest).unlink(missing_ok=True)
    # The mount points podman makes under home/projects belong to a sub-uid of keep-id.
    runner.run(
        ["rm", "-rf", claude_config],
        handle_exceptions={
            "Permission denied": lambda runner: runner.run(
                ["podman", "unshare", "rm", "-rf", claude_config]
            ),
        },
    )
    runner.run(["rm", "-rf", f"{BUNDLE_DB_CONTAINER}/{bundle_name}"])
    runner.run(["rm", "-rf", f"{EXTENSIONS_CONTAINER}/{bundle_name}"])

    def handle_database(runner: UtilsRunner, name: str):
        folder = f"{FILESTORE_CONTAINER}/{name}"
        if not any(
            folder.startswith(f"{FILESTORE_CONTAINER}/{prefix}")
            for prefix in get_database_bundle_prefixes(bundle_name)
        ):
            print(f"[red]Skipping {name} as it doesn't match the expected pattern[/red]")
            return
        runner.run(["rm", "-rf", folder])
        runner.run(
            ["dropdb", "--if-exists", name],
            handle_exceptions={"is being accessed by other users": _server_still_on_it(name)},
        )

    runner.parallel_run(
        Tree("Databases"),
        _bundle_databases(runner, bundle_name),
        handle_database,
    )
    print("[green]Done[/green]")
    return {}


def delete_bundles(
    runner: UtilsRunner,
    *,
    bundle_names: list[str],
    force: bool = False,
    also_remote: bool = False,
):
    """Delete several bundles at once, one thread per bundle.

    Returns the unsaved work of the bundles left alone, by bundle name. It is reported by the
    caller: a `parallel_run` holds the live display until it is over.
    """
    repo_locks = {repo: threading.Lock() for repo in get_repos()}
    skipped = {}
    lock = threading.Lock()

    def handle_bundle(runner: UtilsRunner, bundle_name: str):
        unsaved = delete_bundle(
            runner,
            bundle_name=bundle_name,
            force=force,
            also_remote=also_remote,
            repo_locks=repo_locks,
        )
        if unsaved:
            with lock:
                skipped[bundle_name] = unsaved

    runner.parallel_run(Tree("Bundles"), bundle_names, handle_bundle)
    return skipped


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "name",
        help="Name or pattern of the bundle(s) to delete",
        type=str,
        nargs="+",
    ).completer = _bundle_name_completer
    parser.add_argument(
        "--force",
        help="Whether to delete a bundle holding unsaved work",
        action="store_true",
    )
    parser.add_argument(
        "--also-remote",
        help="Whether to also delete the remote bundle",
        action="store_true",
    )
    argcomplete.autocomplete(parser)
    args = parser.parse_args()
    bundle_names = expand_bundle_names([clean_bundle_name(name) for name in args.name])
    if not bundle_names:
        parser.error("no bundle to delete")
    try:
        skipped = delete_bundles(
            UtilsRunner(),
            bundle_names=bundle_names,
            force=args.force,
            also_remote=args.also_remote,
        )
    except subprocess.CalledProcessError as e:
        # The tree above already shows the failing command with its stderr.
        print(f"[red]{' '.join(e.cmd)} failed[/red]")
        raise SystemExit(1) from None
    if skipped:
        print()
    for bundle_name, unsaved in skipped.items():
        print(f"[red]{bundle_name}: not deleted, the work below would be lost (use --force):[/red]")
        for repo, found in unsaved.items():
            print(f"  [yellow]{repo}[/yellow]")
            for kind, lines in found.items():
                print(f"    {kind}")
                for line in lines[:10]:
                    print(f"      {line}")
                if len(lines) > 10:
                    print(f"      ... and {len(lines) - 10} more")
    if skipped:
        raise SystemExit(1)

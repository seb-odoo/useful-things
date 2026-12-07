#!/usr/bin/env python3
"""The node_modules spreadsheet_modules.py builds for o-spreadsheet and the link it makes, with
GitHub and the box faked: python3 test_spreadsheet_modules.py
"""

import os
import pathlib
import subprocess
import sys
import tempfile

import commands
import spreadsheet_modules
from config import node_modules_key
from rich.console import Console
from rich.live import Live
from utils import UtilsRunner

BASE = b'{"name": "@odoo/o-spreadsheet", "devDependencies": {"jest": "^30.2.0"}}'
OTHER = b'{"name": "@odoo/o-spreadsheet", "devDependencies": {"jest": "^31.0.0"}}'
# Stands for host-box: runs what follows `--` in the folder of `--dir`, npm faked.
BOX = """#!/usr/bin/env python3
import os, pathlib, sys
args = sys.argv[1:]
folder = pathlib.Path(args[args.index("--dir") + 1])
command = args[args.index("--") + 1:]
with open(os.environ["BOX_LOG"], "a") as log:
    log.write(" ".join(args[:args.index("--")]).replace(str(folder), "FOLDER") + " -- "
              + " ".join(command) + "\\n")
if " ".join(command[:2]) in os.environ.get("BOX_FAIL", "-"):
    sys.exit(1)
if command[:2] == ["npm", "install"]:
    (folder / "node_modules" / ".bin").mkdir(parents=True)
"""

results = []


def check(label, found, expected):
    ok = found == expected
    results.append(ok)
    print(f"{'ok' if ok else 'FAIL'}: {label}" + ("" if ok else f": {found!r} != {expected!r}"))


def main():
    with tempfile.TemporaryDirectory() as name:
        root = pathlib.Path(name)
        store, worktree = root / ".node_modules", root / "master" / "bundle" / "o-spreadsheet"
        worktree.mkdir(parents=True)
        box, log = root / "box", root / "box.log"
        box.write_text(BOX)
        box.chmod(0o755)
        os.environ["BOX_LOG"] = str(log)
        bases = []

        def read(base):
            bases.append(base)
            return BASE

        spreadsheet_modules.get_worktree_bundle_repo_folder = lambda bundle, repo: str(worktree)
        spreadsheet_modules.get_base_from_bundle_name = lambda bundle: "saas-19.2"
        spreadsheet_modules.is_bundle_worktree = lambda path: True

        def fill(box=str(box), package_read=read):
            return spreadsheet_modules.fill_bundle("bundle", store, box, package_read)

        tree = f"/opt/node_modules/{node_modules_key(BASE)}/node_modules"
        (worktree / "package.json").write_bytes(BASE)
        os.environ["BOX_FAIL"] = "npm rebuild"
        check("a failed canvas install builds nothing", fill(), 1)
        check(
            "and leaves no folder",
            sorted(p.name for p in root.iterdir() if p.name.startswith(".")),
            [".node_modules"],
        )
        check("and no link", os.path.lexists(worktree / "node_modules"), False)
        os.environ["BOX_FAIL"] = "-"
        log.write_text("")
        check("the base package.json is built", fill(), 0)
        check("from GitHub on the base of the bundle", bases[-1], "saas-19.2")
        check(
            "npm with no script, then canvas alone, in a box with the network",
            log.read_text().splitlines(),
            [
                "--net --only FOLDER --dir FOLDER -- npm install --ignore-scripts --no-audit --no-fund",
                "--net --only FOLDER --dir FOLDER -- npm rebuild canvas",
            ],
        )
        check(
            "in the store under its key",
            (store / node_modules_key(BASE) / "node_modules" / ".bin").is_dir(),
            True,
        )
        check("the worktree links to it", os.readlink(worktree / "node_modules"), tree)
        log.write_text("")
        check("a tree in the store is not built again", (fill(), log.read_text()), (0, ""))
        (worktree / "package.json").write_bytes(OTHER)
        check("a branch with another package.json gets no tree", fill(), 1)
        check(
            "and a link to its own key",
            os.readlink(worktree / "node_modules"),
            f"/opt/node_modules/{node_modules_key(OTHER)}/node_modules",
        )
        (worktree / "node_modules").unlink()
        (worktree / "node_modules").mkdir()
        (worktree / "package.json").write_bytes(BASE)
        check(
            "a node_modules folder of the bundle is left",
            (fill(), (worktree / "node_modules").is_dir()),
            (0, True),
        )
        (worktree / "node_modules").rmdir()
        check(
            "GitHub with no package.json, the store still links",
            fill(package_read=lambda base: None),
            0,
        )
        try:
            spreadsheet_modules.build(OTHER, store, None)
            check("no box, no npm", "ran", "refused")
        except RuntimeError:
            check("no box, no npm", "refused", "refused")
    check_excluded()
    print(f"{sum(results)}/{len(results)} cases as expected")
    return all(results)


def check_excluded():
    """The link is a file to git, which the `node_modules/` of the .gitignore does not match."""
    git = ["git", "-c", "user.name=me", "-c", "user.email=me@localhost", "-c", "commit.gpgsign=false"]
    bundle = "master-node-modules--me"
    runner = UtilsRunner(live=Live("", auto_refresh=False, console=Console(quiet=True)))
    fill = spreadsheet_modules.fill_bundle
    with tempfile.TemporaryDirectory() as root:
        repo = f"{root}/repo"
        commands.folder_by_repo["o-spreadsheet"] = repo
        commands.WORKTREE_CONTAINER = f"{root}/src"
        subprocess.run([*git, "init", "-q", repo], check=True)
        pathlib.Path(repo, ".gitignore").write_text("node_modules/\n")
        subprocess.run([*git, "add", ".gitignore"], check=True, cwd=repo)
        subprocess.run([*git, "commit", "-qm", "base"], check=True, cwd=repo)
        os.makedirs(commands.get_worktree_bundle_folder(bundle))
        folder = commands.get_worktree_bundle_repo_folder(bundle, "o-spreadsheet")
        spreadsheet_modules.fill_bundle = lambda name: os.symlink(
            "/opt/node_modules/key/node_modules", f"{folder}/node_modules"
        )
        try:
            runner.add_worktree(
                repo="o-spreadsheet", bundle_name=bundle, make_branch=True, target_ref="HEAD"
            )
        finally:
            spreadsheet_modules.fill_bundle = fill
        status = subprocess.run(
            ["git", "status", "--porcelain"], capture_output=True, check=True, cwd=folder, text=True
        )
        check("the node_modules link is no uncommitted file", status.stdout, "")


if __name__ == "__main__":
    sys.exit(0 if main() else 1)

"""Build the node_modules of o-spreadsheet in the store, and link the worktree of a bundle to it.

    python3 spreadsheet_modules.py <bundle>

A bundle has no network, so the jest of its o-spreadsheet reads a node_modules from the store of
node_modules only the host writes, mounted read-only at /opt/node_modules (scripts/README.md,
"node_modules of o-spreadsheet"). The tree is built from the package.json GitHub has on the base
branch, never from the bundle's own: every bundle writes the objects and refs of the shared .git.
npm installs it in a box that holds the new folder alone, with the network and no package script,
then runs the install script of canvas alone, as jsdom fails to load a canvas with no binary. The
node_modules of the worktree links to the tree of its own package.json, so a branch that changes
it gets none. `add_worktree` (utils.py) runs it after each o-spreadsheet worktree it adds or moves.
"""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

from agents import read_bytes
from commands import (
    get_base_for_repo,
    get_base_from_bundle_name,
    get_worktree_bundle_repo_folder,
    is_bundle_worktree,
)
from config import HOST_BOX, WORKTREE_CONTAINER, node_modules_key

INSIDE = "/opt/node_modules"
INSTALL = (
    ["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund"],
    ["npm", "rebuild", "canvas"],
)
MAX_PACKAGE = 256 * 1024
RAW = "https://raw.githubusercontent.com/odoo/o-spreadsheet/{base}/package.json"
STORE = pathlib.Path(WORKTREE_CONTAINER) / ".node_modules"


def read_github_package(base):
    """The package.json of o-spreadsheet on the base branch, None when GitHub has none."""
    try:
        url = RAW.format(base=urllib.parse.quote(base))
        with urllib.request.urlopen(url, timeout=10) as answer:
            data = answer.read(MAX_PACKAGE + 1)
    except OSError:
        return None
    return data if len(data) <= MAX_PACKAGE else None


def build(package, store=STORE, box=HOST_BOX):
    """Build the tree of `package` in the store when it has none. False when npm failed."""
    tree = store / node_modules_key(package)
    if (tree / "node_modules" / ".bin").is_dir():
        return True
    if not box:
        raise RuntimeError("no HOST_BOX in config.env: npm would run unboxed")
    store.mkdir(exist_ok=True)
    fresh = pathlib.Path(tempfile.mkdtemp(prefix=".node_modules.", dir=store.parent))
    try:
        (fresh / "package.json").write_bytes(package)
        # The box holds the fresh folder alone, by its resolved path as host-box asks.
        folder = os.path.realpath(fresh)
        for command in INSTALL:
            boxed = [box, "--net", "--only", folder, "--dir", folder, "--", *command]
            if subprocess.run(boxed, stdin=subprocess.DEVNULL, check=False).returncode:
                print(f"o-spreadsheet: {' '.join(command)} failed, no node_modules built")
                return False
        if not (fresh / "node_modules" / ".bin").is_dir():
            print("o-spreadsheet: npm made no node_modules/.bin, no node_modules built")
            return False
        if not tree.is_dir():
            fresh.rename(tree)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
    return True


def link(folder, package):
    """Make the node_modules of the worktree a link to the tree of `package` in the store."""
    target = f"{INSIDE}/{node_modules_key(package)}/node_modules"
    path = os.path.join(folder, "node_modules")
    if os.path.islink(path) and os.readlink(path) == target:
        return
    if os.path.lexists(path) and not os.path.islink(path):
        print("o-spreadsheet: its node_modules is a folder of the bundle, left as it is")
        return
    new = f"{path}.new"
    if os.path.lexists(new):
        os.unlink(new)
    os.symlink(target, new)
    os.replace(new, path)


def fill_bundle(bundle_name, store=STORE, box=HOST_BOX, read=read_github_package):
    """Build the node_modules of the base of the bundle and link its o-spreadsheet worktree to the
    tree of its own package.json, when it has such a worktree. 1 when it gets no usable tree."""
    folder = get_worktree_bundle_repo_folder(bundle_name, "o-spreadsheet")
    if not os.path.isdir(folder):
        return 0
    if not is_bundle_worktree(folder):
        print(f"o-spreadsheet: {folder} is no worktree of a bundle, no node_modules")
        return 1
    base = get_base_for_repo(get_base_from_bundle_name(bundle_name), "o-spreadsheet")
    package = read(base)
    if package is None:
        print(f"o-spreadsheet: GitHub has no package.json on {base}, no node_modules built")
    elif not build(package, store, box):
        return 1
    own = read_bytes(f"{folder}/package.json", MAX_PACKAGE)
    if own is None:
        print("o-spreadsheet: the worktree has no package.json, no node_modules")
        return 1
    link(folder, own)
    if not (store / node_modules_key(own) / "node_modules" / ".bin").is_dir():
        print("o-spreadsheet: no node_modules for the package.json of this branch")
        return 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__.strip())
    sys.exit(fill_bundle(sys.argv[1]))

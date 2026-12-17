Collection of scripts that are useful in day-to-day.
Slow operations are batched and/or threaded.
Console tracks progress in real time.
All scripts are re-entrant.

Not fully re-usable yet, as the config has to be changed in-place, and not everything is configurable.

## Shell completion

`autocomplete/enable.sh`/`disable.sh` let you quickly turn tab completion on or off: they add or
remove a marked block in `~/.bashrc` that sets up `create_bundle`, `delete_bundle` and
`fetch_bundle` as aliases and wires up completion for `create_bundle`/`delete_bundle`.

## Bundle management

Bundles are named `<base>-<name><suffix>`, where the suffix is `BUNDLE_SUFFIX` (default `--$USER`).
Worktrees land in `WORKTREE_ROOT/<base>/<bundle_name>/<repo>/`. Both come from
`~/.config/odoo-dev/config.env`, see
[`../devcontainer/config.env.example`](../devcontainer/config.env.example); the examples below are
from a machine where they are `--seb` and `/home/seb/src/odoo`.

A PR fetched by `fetch_bundle.py` keeps its branch name. When that name starts with another version
than the PR target (or with none), its folder sits under the target, which is then its base. A
bundle whose agent started bare keeps the folder its name gave (`c/c-33` for the o-sfu branch
`c-33`): its container is open on it. Its worktrees still come on the target of the PR: on
2026-11-09 the build of c-33 asked odoo and enterprise for `odoo/c`, a base read from the name.

### The repos of a bundle

A bundle gets a worktree of each repo of `folder_by_repo` in `config.py` (`design-themes`,
`documentation`, `runbot`, `o-sfu` and `o-spreadsheet` only when they have the branch), its folder in the base
`.git/worktrees` named after the bundle (`devcontainer/worktree-admin.py`, devcontainer/README.md,
"What stays open").

The scripts run git in each repo of `folder_by_repo`, a bundle having a worktree there or not. So
a new repo goes there only once its clone has both remotes and host-ctl knows it (`BUNDLE_REPOS`,
then its `install.sh`, so that host-box binds it): on 2026-11-06 every `fetch_bundle.py` and
`delete_bundle.py` failed for an hour at `~/repo/runbot`, which had no `odoo-dev` remote and was
not in host-box yet.

owl and sfu differ from the Odoo repos:

- owl's dev remote is a fork, `OWL_DEV_REMOTE` in `config.env`. Its worktrees start with no
  `node_modules` on purpose. The clone's own install predates the monorepo (npm workspaces,
  vitest), so sharing it the way odoo and enterprise share theirs would seed a tree that does
  not match `package-lock.json`. A build in a worktree pays for its own `npm ci`, and it writes
  `packages/owl/dist/owl.iife.js`, which is what odoo vendors as
  `addons/web/static/lib/owl/owl.js`.
- sfu has one remote for both roles. `remote_by_repo["sfu"]` and `remote_dev_by_repo["sfu"]` are
  both `origin` (`odoo/sfu`): the team pushes dev branches to the upstream repo itself, and there
  is no fork. o-sfu is shaped the same, which is why `fetch_all.handle_repo`
  deduplicates its remote loop with `dict.fromkeys`; without it the same namespace is fetched and
  pruned twice.
- A bundle named after a colleague's sfu branch is his branch: `pfb <his branch>` puts the
  worktree on it, tracking `origin`, so a commit pushed from it lands on his open PR. owl cannot
  do this, its dev remote being a personal fork. `delete_bundle --also-remote` likewise deletes
  that branch on `odoo/sfu`, and that stays unguarded on purpose: the flag is only for when the
  remote branch should go, so a check on who owns it would only be in the way.
- No `node_modules` for sfu either: `_install_js_tooling` covers only odoo and enterprise.
  mediasoup builds or downloads a native worker binary, and `npm ci` in a worktree leaves its
  postinstall blocked by npm's allow-scripts policy, so the worker needs
  `npm approve-scripts mediasoup` before the server will start. Tests run without it
  (`tests/rtc.test.ts` asserts a CPU-count-dependent `NUM_WORKERS` and fails on some machines,
  upstream, not a local breakage).
- runbot has no branch per Odoo version: its worktree is on `19.0`, its default branch, whatever
  the base of the bundle (`fixed_base_by_repo`, which also puts owl, sfu, upgrade and upgrade-util
  on `master`). Change the value there when runbot moves its default branch. Its PR targets
  `odoo/runbot` from a personal fork, as for owl: the remote `odoo-dev` of the clone points at that
  fork (`seb-odoo/runbot` here, the `PUSH` of git-gate), since the odoo-dev org has no runbot fork
  and the API token cannot make one.
- o-sfu, the Rust SFU, is shaped as sfu: one remote, `origin` (`odoo/o-sfu`), for both roles, as
  its team pushes its branches there, on `master`. Its branch names give no base (`c-33`), so the
  bundle of its PR sits under `c/` when its agent started bare. Cargo builds it offline from the
  store of crates below.
- o-spreadsheet is shaped as o-sfu: one remote, `origin` (`odoo/o-spreadsheet`), as its team
  pushes its branches there. Its branches follow the Odoo versions (`master`, `20.0`,
  `saas-19.2`), so its worktree is on the base of the bundle, as for odoo. Its jest reads a
  node_modules of the store, see "node_modules of o-spreadsheet" below.

A build killed in `git worktree add` (a restart of bundle-ctl, see its README) leaves a worktree
whose checkout never ended: its `.git` names no gitdir, or one with no index, so git sees its
files as untracked. `add_worktree` removes such a worktree before it adds it again, so the same
build sent again finishes. On 2026-10-29 a restart at 09:38 cut the odoo and enterprise worktrees
of a fw bundle, its build asked again failed twice, and its agent repaired them by hand: the bundle
never got `.made`. `test_cut_checkout.py` has the cases.

### Shared node_modules

The bundles share a store of `node_modules`, one tree per `package.json` of the web tooling
(`WORKTREE_ROOT/.node_modules/<key>/`, with that `package.json` and its `package-lock.json` beside
the tree), which only the host writes. The key is the start of the sha256 of the file
(`node_modules_key` in `devcontainer/config.py`), so the bases with the same file share one tree:
on 2026-10-27, 17.0 to saas-18.4 had one, and 20.0, saas-19.4 and master before its ESLint 10 had
another. Each container mounts the store read-only at `/opt/node_modules`, and the `node_modules`
of its `odoo/` and `enterprise/` is a link to `/opt/node_modules/<key>/node_modules`, the key of
its own `odoo/addons/web/tooling/_package.json`: a bundle not rebased yet keeps the tree of its
branch when its base moves to another one (2026-10-26, master went to ESLint 10, whose config the
ESLint 8 of the master bundles not rebased cannot read). `_install_js_tooling` makes the link after
`enable.sh`, and `devcontainer/initialize.py` makes it again before each start: a container that
started bare got its worktrees from `bctl build` after its start, so only the first one links them.
A folder of their own there goes at that start: the hard links of the base a bundle had before
2026-10-21 let it write the files that the ESLint of every other bundle of the base loads.

A rebase onto a branch with another `package.json` changes the key in a container that runs. Odoo's
pre-commit hook then reloads the tooling: `disable.sh` deletes the link and `enable.sh` runs
`npm install`, which reaches no registry from a bundle (403). The `npm` function of
`container-rw/devcontainer.bashrc` (`BASH_ENV`, so the hook's bash has it) takes that
`npm install` in an odoo worktree and makes the link to the new key instead; `enable.sh` copies it
to enterprise with `cp -a`. When the store has no tree for the key, the link waits for it and the
commit fails with a line that names `bctl node-modules`.

### Crates of o-sfu

A bundle has no network, so the cargo of its o-sfu reads the crates of crates.io from a store only
the host writes, `WORKTREE_ROOT/.cargo-crates/<name>-<version>/`, which every container mounts
read-only at `/opt/cargo-crates`: a directory source, as `cargo vendor` makes, that
`~/.cargo/config.toml` of the image puts in place of crates.io, with `net.offline`. Each time
`add_worktree` adds or moves an o-sfu worktree (a create, a fetch, a build, an add-repo),
`cargo_crates.py` reads its `Cargo.lock` and downloads from static.crates.io each crate the store
misses, checks it against the sha256 of the lock, and unpacks it with the `.cargo-checksum.json`
cargo asks there, which holds that sha256: cargo refuses a crate whose sum differs from its lock.
The lock is the bundle's, so it is only data: no cargo and no build script run on the host, a name
or a version out of form is left out, as is any source other than crates.io (a git dependency
fails offline in the bundle), and an archive is unpacked file by file, regular files and folders
under its own folder only. The lock of o-sfu on 2026-11-09 took 395 crates, 522 MB, in 15 s.
A crate stays once there; one that no lock names any more can go by hand.

A `Cargo.lock` that changes after the build (a rebase, the A/B on the parent of a PR that moves
crates) needs crates the store may miss: cargo then names the one it cannot find. A made bundle
asks no build again, so the host adds them: `python3 scripts/cargo_crates.py <bundle>` (from the
ops container, a `hctl run` request). `test_cargo_crates.py` has the cases, crates.io faked.

`_install_js_tooling` in `utils.py` runs `enable.sh` for its config files and its hooks, in a
box that holds the bundle folder alone (`HOST_BOX --only`): `enable.sh` comes from the fetched
branch and runs `git config`, which would write the `.git/config` every bundle and the host read
(security check 11-03, B4). npm runs in dry run: `npm install` would replace the link with a tree of its own, built from the branch. npm
is also offline: in the box, with no network, it retried the registry for 14 minutes before it gave
up (2026-10-21), and offline it gives up at once; `enable.sh` goes on after npm fails. Do not
patch `enable.sh` instead: it is tracked upstream (`odoo/addons/web/tooling/enable.sh`), so a hand
patch is gone in the next worktree. The fix of a tooling file of Odoo belongs in these scripts.

What `enable.sh` and the `node_modules` link write at the root of odoo and enterprise is no work:
`finish_worktree_bundle_folder` adds each name written there, new or written again, that git does
not track, to the `info/exclude` of the repo's `.git`, which every worktree of the repo reads. A
tracked folder is written too when a file appears in it (the `__pycache__` of `odoo`, a module in
`addons`), so it stays out of that file. So `git status`, delete_bundle, `gbs`, `bctl delete` and
`git worktree remove` leave these files out, with no rule of their own. The `.gitignore` of a
branch is not enough: odoo writes `eslint.config.cjs` in enterprise since ESLint 10 (2026-10-26),
and enterprise ignores it only from that day, so a bundle whose enterprise branch is older has it
as an untracked file. On 2026-10-29 19 master bundles had it, and none of them could be deleted.
The names are seen, not listed: a file renamed upstream is left out from the first bundle made or
fetched with the rename, and the bundles made before are covered by the same line. A file of Seb
at the same place stays work, as the tooling did not write it, and so does a name with other
characters than letters, digits, `.`, `_` and `-`: git reads it as a pattern, and `/*` would hide
every file of Seb at the root of every worktree (`test_tooling_files.py`).

`bctl node-modules` builds the tree of the `package.json` of the web tooling of a base's branch,
when the store has none: npm installs that file in a box with the network (`HOST_BOX`, refused
without it), which holds only a folder of its own that then goes in the store under its key
(`--only`), with `--ignore-scripts`: no install script of a package runs, and npm reaches no
bundle nor base repo (security check 11-03, B4). A tree never
changes once there, and a bundle linked to its key loads it at once, even in a container that runs. A bundle asks it for its
own base and waits for Seb's yes, which `hok` shows with the change from the `package.json` of the
tree it links; the host asks it at once. The daemon also asks it itself, every minute, for each
base whose odoo head moved since it last looked and whose `package.json` has no tree: the bundles
fetch the bases in the shared `.git`, so the tree is there before their first commit on it (Seb,
2026-10-27). That head is only a sign: the daemon reads the `package.json` from GitHub
(raw.githubusercontent.com), as every bundle moves the refs of the shared `.git` and writes its
objects (security check 11-03, B4). Nothing deletes a tree yet: one that no bundle links can go by hand.

Before 2026-10-27 each base had its own tree, `WORKTREE_ROOT/<base>/node_modules` (and
`.node_modules.old`). A container started before then still mounts it, and it can go once none
runs.

A bundle can arrive with only some of its repos. A runbot batch still in preparation lists a
commit only for the repos pushed so far, so `fetch_bundle` falls back to each missing repo's base
branch, and the node_modules step skips a repo that has no worktree at all.

### node_modules of o-spreadsheet

The jest of o-spreadsheet needs its own node_modules, which a bundle cannot install with no
network. Each time `add_worktree` adds or moves an o-spreadsheet worktree (a create, a fetch, a
build, an add-repo), `spreadsheet_modules.py` builds in the same store the tree of the
`package.json` of o-spreadsheet on the base branch, read from GitHub as for odoo, and links
`o-spreadsheet/node_modules` to the tree of the worktree's own `package.json`, then puts
`/node_modules` in the `info/exclude` of o-spreadsheet: git sees a link as a file, which the
`node_modules/` of its `.gitignore` does not match. Until 2026-12-07 every bundle with an
o-spreadsheet showed `?? node_modules`, and the reviewer cleanup of bundle-ctl kept them all. A
branch that changes that file gets a link to a tree that does not exist, as for odoo, and says
so. npm runs in the box with the network and the new folder alone, with `--ignore-scripts`, then `npm rebuild
canvas` runs the install script of canvas alone: jsdom loads canvas once the package is there, and
fails on one with no binary (Seb's pick in hok, 2026-12-03, "Store first, then queue"). The tree
is built at the first worktree of a base, which then takes minutes. A worker drops
`/opt/node_modules`, so a task that runs these tests is queued with `--where local`. A made bundle
whose `package.json` moved asks the host to run `python3 scripts/spreadsheet_modules.py <bundle>`
(from the ops container, a `hctl run` request). `test_spreadsheet_modules.py` has the cases,
GitHub and the box faked.

### create_bundle.py

Creates a new bundle locally for a given base branch across all configured repos, but
`design-themes`, `documentation`, `runbot`, `o-sfu` and `o-spreadsheet` (`OPTIONAL_REPOS` in
`config.py`) only when they get
the branch (`--branch-repo`): 0.7 GB less per bundle. `add_repo.py` adds one later.
Fetches the base branch, creates worktrees, and (if run from inside a repo dir) pushes a local branch to the dev remote.
The base is never the upstream of the new branch. With `--no-push` the branch has no upstream until
its container starts: `upstream.py`, run by `devcontainer/initialize.py` before each start, sets it
on the dev remote, as a container reads the config of the repo read-only. `git status` there says
the upstream is gone until the first plain `git push`, which creates the branch on the dev remote.
On the host, that push sets the upstream itself (`branch.<name>.pushRemote`, and
`push.autoSetupRemote` in the config of the repo; `test_upstream.py`).
Runs web tooling setup, writes `.made`, and opens the bundle in VS Code. `.made` comes last: a
bundle cut before it (a restart of bundle-ctl kills its jobs) is half-made, and the same command
again finishes it.
The setup script (`enable.sh`) comes from the branch: it runs in `HOST_BOX` of `config.env`, with
no network, and a create or a fetch stops before it when `HOST_BOX` is not set
(`test_optional_repos.py`).

```bash
$ python scripts/create_bundle.py master test
[0.00-0.01] current folder ✅️ mkdir -p /home/seb/src/odoo/master/master-test--seb
[0.01-0.01] current folder ✅️ ln -sfn /home/seb/repo/useful-things/odools.toml /home/seb/src/odoo/master/master-test--seb/odools.toml
[0.01-0.01] current folder ✅️ ln -sfn /home/seb/src/odoo/.vscode /home/seb/src/odoo/master/master-test--seb/.vscode
Repositories
├── enterprise
│   ├── [0.01-1.55] /home/seb/repo/enterprise ✅️ git fetch odoo master -p
│   └── [1.55-3.42] /home/seb/repo/enterprise ✅️ git worktree add /home/seb/src/odoo/master/master-test--seb/enterprise odoo/master
├── odoo
│   ├── [0.02-3.61] /home/seb/repo/odoo ✅️ git fetch odoo master -p
│   ├── [3.61-5.95] /home/seb/repo/odoo ✅️ git worktree add -B master-test--seb --no-track /home/seb/src/odoo/master/master-test--seb/odoo odoo/master
│   └── [5.96-12.05] /home/seb/src/odoo/master/master-test--seb/odoo ✅️ git push -u odoo-dev master-test--seb
├── upgrade-util
│   ├── [0.02-1.36] /home/seb/repo/upgrade-util ✅️ git fetch odoo master -p
│   └── [1.36-1.38] /home/seb/repo/upgrade-util ✅️ git worktree add /home/seb/src/odoo/master/master-test--seb/upgrade-util odoo/master
└── upgrade
    ├── [0.02-2.38] /home/seb/repo/upgrade ✅️ git fetch odoo master -p
    └── [2.39-3.28] /home/seb/repo/upgrade ✅️ git worktree add /home/seb/src/odoo/master/master-test--seb/upgrade odoo/master
[12.78-19.58] /home/seb/src/odoo/master/master-test--seb ✅️ bash ./odoo/addons/web/tooling/enable.sh
y
[19.58-19.58] /home/seb/src/odoo/master/master-test--seb ✅️ touch /home/seb/src/odoo/master/master-test--seb/.made
[19.61-19.76] /home/seb/src/odoo/master/master-test--seb ✅️ code --folder-uri vscode-remote://dev-container+<hex>/workspace
Done
```

### fetch_bundle.py

Fetches bundle metadata from runbot and creates/updates local worktrees.

Queries the runbot API, checks out each repo at the matching commit, runs web tooling setup, and opens the bundle in VS Code. `design-themes`, `documentation`, `runbot`, `o-sfu` and `o-spreadsheet` get a worktree only when the bundle has a branch there.

`pfb -t BUNDLE` opens a terminal on its agent instead, as `ocode -t` does, for a bundle
that is not local yet or was deleted: a deleted bundle lost its `.agent`, so its agent is a new one
with no prompt.

Also takes a PR link (`fetch_bundle.py https://github.com/odoo/odoo/pull/292267`), or the `owner:branch` label runbot shows for a fork PR: the bundle is the PR head. A head that is no bundle name (`BUNDLE_NAME` in `commands.py`: letters, digits, dots, dashes and underscores, 100 at most) is refused before anything is made, as the author of the PR chooses it and it goes unquoted into the mount options of the container and the config of the proxy (`test_bundle_names.py`). When the head is on a fork, the fork is added as a remote named after its owner and the branch tracks it, so pull and push go to the PR. Deleting the last bundle tracking that remote removes it.

Runbot names the bundle of a fork PR with the full label `<owner>:<head>`, while an odoo-dev
bundle has no prefix. Asked without the prefix, the API answers `"id": false` and pfb falls back
to the base tip for the other repos.

Runbot watches neither owl, sfu nor o-sfu, so a bundle's API answer never names them. For any repo runbot
said nothing about, it asks the dev remote for a branch of the bundle's name. A bundle named after
a base branch is excluded: the base clone has that branch checked out, so `worktree add -B` would
fail against it. A branch pushed only to the owl fork, to `origin/sfu` or to `origin/o-sfu` has no runbot bundle at
all: an answer with no id is read as an empty bundle, and the run only stops when neither runbot,
a dev remote nor a local branch has the name, or when runbot does not answer.

`pfb`, `ocode`, `delete_bundle`, `goto` and `opencode` take a bundle name under any dev remote
prefix, not just `odoo-dev:` (owl's is the remote of the fork, `OWL_DEV_REMOTE`): an unstripped
prefix in the runbot query made `get_base_from_bundle_name` read the fork owner as the base.

```bash
$ python scripts/fetch_bundle.py master-test--seb
Fetching https://runbot.odoo.com/api/bundle?name=master-test--seb
{
    'id': 451581,
    'name': 'master-test--seb',
    'commits': [
        {'repo': 'odoo', 'name': '293f65e02d0fce7c56fa097c9ee2d4357609c8a3'},
        {'repo': 'enterprise', 'name': '2fef66a9a74e6a248ea356d87337e6e1635cac85'},
        {'repo': 'design-themes', 'name': 'f820b108e739e482a525166ad13e57da10bebf42'},
        {'repo': 'upgrade', 'name': '25e433d7fc8653a22834f9b24b7bde44f76a5063'},
        {'repo': 'documentation', 'name': 'e825ada98833d382edab4686ae47ce933576b79d'},
        {'repo': 'upgrade-util', 'name': '8a61e891df29e0cc0fc7c4159f2139506471a8d8'}
    ],
    'unstable_commits': [
        {'repo': 'odoo', 'name': '293f65e02d0fce7c56fa097c9ee2d4357609c8a3'},
        {'repo': 'enterprise', 'name': '2fef66a9a74e6a248ea356d87337e6e1635cac85'},
        {'repo': 'design-themes', 'name': 'f820b108e739e482a525166ad13e57da10bebf42'},
        {'repo': 'upgrade', 'name': '25e433d7fc8653a22834f9b24b7bde44f76a5063'},
        {'repo': 'documentation', 'name': 'e825ada98833d382edab4686ae47ce933576b79d'},
        {'repo': 'upgrade-util', 'name': '8a61e891df29e0cc0fc7c4159f2139506471a8d8'}
    ],
    'branches': [{'remote': 'git@github.com:odoo-dev/odoo', 'repo': 'odoo', 'name': 'master-test--seb', 'is_pr': False, 'draft': False}],
    'last_batch': 2447576,
    'last_done_batch': 2447576,
    'null': None
}
[0.17-0.17] current folder ✅️ mkdir -p /home/seb/src/odoo/master/master-test--seb
[0.17-0.17] current folder ✅️ ln -sfn /home/seb/repo/useful-things/odools.toml /home/seb/src/odoo/master/master-test--seb/odools.toml
[0.17-0.17] current folder ✅️ ln -sfn /home/seb/src/odoo/.vscode /home/seb/src/odoo/master/master-test--seb/.vscode
Commits
├── odoo
│   ├── [0.17-2.51] /home/seb/repo/odoo ✅️ git fetch odoo-dev master-test--seb -p
│   └── [2.52-5.26] /home/seb/repo/odoo ✅️ git worktree add -B master-test--seb --track /home/seb/src/odoo/master/master-test--seb/odoo odoo-dev/master-test--seb
├── enterprise
│   ├── [0.18-1.73] /home/seb/repo/enterprise ✅️ git fetch odoo 2fef66a9a74e6a248ea356d87337e6e1635cac85 -p
│   └── [1.73-3.54] /home/seb/repo/enterprise ✅️ git worktree add /home/seb/src/odoo/master/master-test--seb/enterprise 2fef66a9a74e6a248ea356d87337e6e1635cac85
├── design-themes
│   ├── [0.18-1.66] /home/seb/repo/design-themes ✅️ git fetch odoo f820b108e739e482a525166ad13e57da10bebf42 -p
│   └── [1.66-1.96] /home/seb/repo/design-themes ✅️ git worktree add /home/seb/src/odoo/master/master-test--seb/design-themes f820b108e739e482a525166ad13e57da10bebf42
├── upgrade
│   ├── [0.18-1.89] /home/seb/repo/upgrade ✅️ git fetch odoo 25e433d7fc8653a22834f9b24b7bde44f76a5063 -p
│   └── [1.90-2.32] /home/seb/repo/upgrade ✅️ git worktree add /home/seb/src/odoo/master/master-test--seb/upgrade 25e433d7fc8653a22834f9b24b7bde44f76a5063
├── documentation
│   ├── [0.18-1.60] /home/seb/repo/documentation ✅️ git fetch odoo e825ada98833d382edab4686ae47ce933576b79d -p
│   └── [1.61-3.18] /home/seb/repo/documentation ✅️ git worktree add /home/seb/src/odoo/master/master-test--seb/documentation e825ada98833d382edab4686ae47ce933576b79d
└── upgrade-util
    ├── [0.19-1.59] /home/seb/repo/upgrade-util ✅️ git fetch odoo 8a61e891df29e0cc0fc7c4159f2139506471a8d8 -p
    └── [1.59-1.61] /home/seb/repo/upgrade-util ✅️ git worktree add /home/seb/src/odoo/master/master-test--seb/upgrade-util 8a61e891df29e0cc0fc7c4159f2139506471a8d8
[5.27-5.28] /home/seb/src/odoo/master/master-test--seb ✅️ rm -rf /home/seb/src/odoo/master/master-test--seb/odoo/node_modules
[5.28-5.29] /home/seb/src/odoo/master/master-test--seb ✅️ rm -rf /home/seb/src/odoo/master/master-test--seb/enterprise/node_modules
[5.29-5.62] /home/seb/src/odoo/master/master-test--seb ✅️ env npm_config_dry_run=true npm_config_offline=true npm_config_audit=false npm_config_fund=false bash ./odoo/addons/web/tooling/enable.sh
y

[5.62-5.63] /home/seb/src/odoo/master/master-test--seb ✅️ ln -sfn /opt/node_modules/d0ab58a5b38e43e2/node_modules /home/seb/src/odoo/master/master-test--seb/odoo/node_modules
[5.63-5.64] /home/seb/src/odoo/master/master-test--seb ✅️ ln -sfn /opt/node_modules/d0ab58a5b38e43e2/node_modules /home/seb/src/odoo/master/master-test--seb/enterprise/node_modules
[5.64-5.64] /home/seb/src/odoo/master/master-test--seb ✅️ touch /home/seb/src/odoo/master/master-test--seb/.made
[5.64-5.80] /home/seb/src/odoo/master/master-test--seb ✅️ code --folder-uri vscode-remote://dev-container+<hex>/workspace
Done
```

### add_repo.py

Adds to a bundle the worktree of a repo it was made without, `design-themes`, `documentation`,
`runbot`, `o-sfu` or `o-spreadsheet`: on the bundle branch when the repo has one, here or on the dev remote, else on the base branch. The
folder shows at once in the container of the bundle, which mounts the bundle folder; the terminal
of the repo comes at the next window reload. From a container: `bctl add-repo documentation`.
`test_optional_repos.py` runs it, and `create_bundle.py`, on scratch repos.

```bash
$ python scripts/add_repo.py master-test--seb documentation
```

### repack_repos.py

Writes the objects of each base repo in one pack, once a week through
[`repos-repack.timer`](repos-repack.timer) (install steps in
[`repos-repack.service`](repos-repack.service)). git maintenance merges only the small packs, so
an object fetched twice stays in two big ones: on 2026-10-12 the 30 GB of packs of the odoo repo
held 15.5 million objects, 10.3 million of them distinct, and one repack brought them to 12.9 GB
in 28 minutes. A day later, its packs held 18.3 GB again. `git repack -a -d -k` keeps every
object, reachable or not, and prunes no worktree. A repo is skipped when the disk has less free
than its packs plus 10 GB, as the new pack is written before the old ones go.
`test_repack_repos.py` runs it on a scratch repo.

### delete_bundle.py

Removes a bundle from the local system (worktrees, branches, filestore, databases, images).

- Refuses a name that is no bundle name (`BUNDLE_NAME`, no `/`), and so does `gbs` with the
  branches it reads: every bundle writes the refs of the shared `.git`, and a branch `x/link`
  made the deletion of a merged bundle follow a link it put in its folder (security check 11-03,
  C8, `test_merged_bundles.py`).
- Deletes git worktrees and local branches for each repo, and its `.git/worktrees/<bundle>`.
  git runs only in a folder whose real path is `WORKTREE_ROOT/<base>/<bundle>/<repo>`, with no
  link on the way (`commands.is_bundle_worktree`), and with the `-c` options that turn off the
  fsmonitor, the hooks and the pager. A bundle writes its folder and its entry in
  `.git/worktrees`: through a link there, or an entry that names another repo, a branch deletion
  ran git, and its hooks, in a repo of the bundle's choice (security check 11-03, C4,
  `test_worktree_paths.py`). The same check comes before the `git switch`, `ls-files`, `rm` and
  `ln` of `utils.py` in a bundle's repo folder
- Removes `~/.local/share/bundle-db/<bundle>`: the postgres server and the filestore of the
  bundle (devcontainer/README.md, "How it runs Odoo")
- Removes `~/.cache/devcontainer/claude-config/<bundle>`, under `podman unshare` when `rm` is
  refused: the mount points podman makes in its `home/projects` belong to a sub-uid of keep-id.
  From 2026-10-28 to 10-30, every bundle started since the change stopped there with exit 1
- For a bundle made before its own server: drops the matching databases of the host's server and
  removes their filestore entries under `~/.local/share/Odoo/filestore/`. A name that also
  matches a longer existing bundle is left to it (`test_testdb_names.py`): until 2026-10-29,
  deleting `master-foo--seb` dropped the databases of `master-foo-bar--seb` too
- Removes the podman images VS Code built for the bundle once its container is gone:
  `localhost/vsc-<bundle>-<sha256 of the bundle folder>`, and the same with `-uid`. The name is
  matched whole (`test_bundle_images.py`): as a prefix, `vsc-master-foo-` also takes the images of
  `master-foo-bar`. Before 2026-10-27 nothing removed them: 672 tags of deleted bundles held about
  24 GB, which `podman system df` did not show
- Completes the bundle names having a worktree folder (needs `argcomplete`'s global completion,
  see `activate-global-python-argcomplete`)
- Accepts several bundles at once, deleted in parallel (one thread per bundle, 8 at a time)
- Accepts `fnmatch` patterns, expanded against the existing worktree folders: `'saas-19.*'`
- Leaves a bundle untouched, and exits 1, when one of its worktrees holds uncommitted files or its
  branch holds commits no remote has: they are listed, and the other bundles of the run are still
  deleted. The files of the web tooling are none (Shared node_modules)
- Leaves `~/.local/state/bundle-ctl/deleting/<bundle>` while it removes the worktrees, and takes
  it away once the worktrees and branches are gone. A run that finds it knows a run before it was
  killed there (a restart of bundle-ctl kills its jobs): the tracked files that run deleted are no
  uncommitted work, and `git worktree remove` gets `--force`; a changed, new or staged file still
  keeps the bundle. On 2026-10-30 a restart cut the first idle delete of a bundle 17 s in, and 58
  runs then refused that bundle on about 74,000 deleted files (`test_cut_delete.py`). No bundle
  mounts that folder. `.made` goes with the mark, before the worktrees: a run that stops halfway
  leaves a half-made bundle, which `bctl fetch` builds again (the build drops the mark), never a
  made one with no worktree. On 2026-11-12 such a bundle, its delete of 11-09 failed, got a review
  task: its agent had no checkout, and `bctl build` answered it was made
- Matches git's errors in English whatever the locale (`LANG` and `LC_ALL` set to `C.UTF-8`,
  `LANGUAGE` dropped): on 2026-11-09 the git of the daemon's jobs spoke French for four hours, and
  its 12 deletes failed on "n'est pas une copie de travail" after removing the worktrees. `LANG`
  is for the git of the host, which runs a bundle's git in host-box with `LANG` alone of the
  locale: from the restart of the daemon on 2026-12-07 at 10:28, every delete failed on "n'est
  pas un arbre de travail" for the repos a bundle has no worktree of
- Leaves a bundle whose dev container still runs, with a yellow line: delete it again once its
  window is closed
- Leaves a bundle whose agent runs on a worker (`.agent/remote.json`, or `remote-starting` while
  it starts), with a yellow line, `--force` too: its work tree is on the worker, and bundle-ctl
  finds the job by that file only. On 2026-11-02 a job ran on sebpc for a day after its bundle
  was deleted (`test_merged_bundles.py`, for gbs)
- `--force`: delete such a bundle anyway, unsaved work included
- `--also-remote`: also deletes the remote dev branch. ⚠️ Do not use on branches of others!

```bash
$ python scripts/delete_bundle.py master-test--seb
Repositories
├── design-themes
│   ├── [0.00-0.73] /home/seb/repo/design-themes ✅️ git worktree remove /home/seb/src/odoo/master/master-test--seb/design-themes
│   ├── [0.73-0.74] /home/seb/repo/design-themes ✅️ git update-ref -d refs/remotes/odoo/master-test--seb
│   ├── [0.74-0.75] /home/seb/repo/design-themes ✅️ git update-ref -d refs/remotes/odoo-dev/master-test--seb
│   └── [0.75-0.78] /home/seb/repo/design-themes ❎️ git branch -D master-test--seb
│       error: branch 'master-test--seb' not found
├── documentation
│   ├── [0.00-1.06] /home/seb/repo/documentation ✅️ git worktree remove /home/seb/src/odoo/master/master-test--seb/documentation
│   ├── [1.06-1.07] /home/seb/repo/documentation ✅️ git update-ref -d refs/remotes/odoo/master-test--seb
│   ├── [1.07-1.08] /home/seb/repo/documentation ✅️ git update-ref -d refs/remotes/odoo-dev/master-test--seb
│   └── [1.09-1.10] /home/seb/repo/documentation ❎️ git branch -D master-test--seb
│       error: branch 'master-test--seb' not found
├── enterprise
│   ├── [0.01-2.07] /home/seb/repo/enterprise ✅️ git worktree remove /home/seb/src/odoo/master/master-test--seb/enterprise
│   ├── [2.08-2.09] /home/seb/repo/enterprise ✅️ git update-ref -d refs/remotes/odoo/master-test--seb
│   ├── [2.10-2.11] /home/seb/repo/enterprise ✅️ git update-ref -d refs/remotes/odoo-dev/master-test--seb
│   └── [2.11-2.13] /home/seb/repo/enterprise ❎️ git branch -D master-test--seb
│       error: branch 'master-test--seb' not found
├── odoo
│   ├── [0.01-3.21] /home/seb/repo/odoo ✅️ git worktree remove /home/seb/src/odoo/master/master-test--seb/odoo
│   ├── [3.21-3.22] /home/seb/repo/odoo ✅️ git update-ref -d refs/remotes/odoo/master-test--seb
│   ├── [3.23-3.24] /home/seb/repo/odoo ✅️ git update-ref -d refs/remotes/odoo-dev/master-test--seb
│   └── [3.24-3.26] /home/seb/repo/odoo ✅️ git branch -D master-test--seb
├── upgrade-util
│   ├── [0.01-0.06] /home/seb/repo/upgrade-util ✅️ git worktree remove /home/seb/src/odoo/master/master-test--seb/upgrade-util
│   ├── [0.06-0.07] /home/seb/repo/upgrade-util ✅️ git update-ref -d refs/remotes/odoo/master-test--seb
│   ├── [0.08-0.08] /home/seb/repo/upgrade-util ✅️ git update-ref -d refs/remotes/odoo-dev/master-test--seb
│   └── [0.09-0.09] /home/seb/repo/upgrade-util ❎️ git branch -D master-test--seb
│       error: branch 'master-test--seb' not found
└── upgrade
    ├── [0.02-0.76] /home/seb/repo/upgrade ✅️ git worktree remove /home/seb/src/odoo/master/master-test--seb/upgrade
    ├── [0.77-0.78] /home/seb/repo/upgrade ✅️ git update-ref -d refs/remotes/odoo/master-test--seb
    ├── [0.78-0.79] /home/seb/repo/upgrade ✅️ git update-ref -d refs/remotes/odoo-dev/master-test--seb
    └── [0.79-0.80] /home/seb/repo/upgrade ❎️ git branch -D master-test--seb
        error: branch 'master-test--seb' not found
[3.27-3.28] current folder ✅️ rm -rf /home/seb/src/odoo/master/master-test--seb
Files
└── /home/seb/.local/share/Odoo/filestore/master-test--seb-e-t
    ├── [3.28-3.29] current folder ✅️ rm -rf /home/seb/.local/share/Odoo/filestore/master-test--seb-e-t
    └── [3.29-3.43] current folder ✅️ dropdb master-test--seb-e-t
Done
```

### fetch_all.py

Syncs git remotes: fetches locally checked-out branches + sticky bundles; prunes everything else.

- Dev remote: fetches the local branches pushed there at least once, except those tracking a fork, fetched from that fork
- Standard remote: fetches only sticky bundles (`STICKY_BUNDLES` in `config.py`), and sets them
  as its fetch list (`git remote set-branches`), so a plain `git fetch odoo` in a bundle takes
  them only. Taking every branch, it downloaded the history of the old ones again each time,
  since gfa deletes their refs: 1.58M objects, 5.3 GB and up to an hour for odoo (2026-10-19)
- Deletes the handled remote's own refs outside those two sets
- Fetches again when another fetch moved a ref meanwhile (`cannot lock ref ... but expected`):
  the bundle agents share the `.git` of each repo
- Keeps the commit each fetch of the standard remote gave each branch, read in the `FETCH_HEAD`
  of the repo, in `~/.local/state/bundle-ctl/upstream/<repo>.json` (`upstream.keep_heads`): no
  container writes it, where every bundle writes the refs of the shared `.git`. The start of a
  remote agent and `admin seed` of remote-runs send a base at that commit only (security check
  11-05, G102), so a seed after a fetch made by a bundle alone needs a gfa first
- Copies the `.md` files of the skills named in `SKILLS` (`odoo_skills.py`) from `odoo/master`
  into `<WORKTREE_ROOT>/.claude/skills/`, which bundles see as `/workspace/.claude/skills/`;
  `create_bundle.py` does the same. Read at the commit the last fetch of the host gave master
  (`upstream.read_heads`), never at the ref, and each object read is hashed again against its
  name, with no replace object: every bundle writes the `objects/` and `refs/` of the shared
  `.git`, and every bundle agent loads these skills (security check 11-26, B201). An object that
  is missing or does not match prints its name and keeps the copy as it was. Swapped in by
  rename, skipped when `.odoo-master-checked` holds that commit. A new skill at master prints its name
  until it is added to the list; other files are skipped with a line (`test_odoo_skills.py`)
- Asks before deleting a gone bundle of mine (`--seb`); `--keep-gone` keeps them all without
  asking, for a run with no keyboard (`hctl`) and for `gbs`
- Creates the local branch of each open PR of mine and of each forward-port waiting on me
- Deletes a never-pushed branch that the other repos of its bundle left out

A branch is gone when it has a ref of the dev remote (`refs/remotes/<dev>/<branch>`, which any
push writes, with or without `-u`) and the fetch no longer finds it there. Without the
`BUNDLE_SUFFIX` it goes through `delete_bundle(force=True)` with no prompt (worktree, branch and
uncommitted work, all lost); with the suffix it gets a "Gone ref ... Delete it? (Y/n)" prompt
that defaults to yes. A never-pushed branch (`create_bundle --no-push`, tracking `odoo/<base>`; a
hand-made `git fetch odoo pull/N/head:<x>`) is not fetched, so never gone. Limit: a branch whose
tracking ref was pruned by hand (`git fetch -p odoo-dev`) is skipped too, so it is never
deleted, never fetched, until the next push. The branch of a fork PR is gone the same way, so its
bundle goes once the contributor deletes the branch. So a bundle branch lives on the dev remote of
its repo: the fork of `OWL_DEV_REMOTE` for owl, `origin` itself for sfu.

Before fetching, one GitHub search lists the open PRs of mine and the forward-ports fw-bot opened
for me: `is:pr is:open author:fw-bot mentions:<login> repo:odoo/odoo repo:odoo/enterprise ...`.
`org:odoo` returns 0 results for fw-bot, the `repo:` qualifiers are needed. A forward-port is kept
when its head holds `<BUNDLE_SUFFIX>-` and ends with `-fw` (fw-bot pings reviewers too), and:

- label `conflict`, or
- head `statusCheckRollup.state` FAILURE/ERROR (pending is ignored), or
- a fw-bot comment that asks for an r+ (`FW_ASKS`: the last hop of the chain, the next hop in
  conflict or out of the chain, its own head moved, its cherry-pick conflict to resolve) without a
  later `@robodoo ... r+`, in a comment or a review. The ask itself writes `@robodoo r+`, so the
  search starts after it.

gfa then fetches it from the dev remote and runs `git branch --track` (no worktree; `pfb <head>`
for a bundle). Cleanup: gbs deletes a merged hop it sees locally, dev branch included. Otherwise
fw-bot deletes the dev branch 7 days after the merge, the fetch sees it gone, and a name without
the suffix goes through `delete_bundle(force=True)` with no prompt.

At the end, a bundle branch with no dev ref and commits over its base, while another repo of the
bundle has an open PR of mine, is deleted with no prompt: pushing the other repos alone means it
was left out. Skipped while the bundle's agent is queued, running or waiting, or its dev container
runs; 0 commits over base is left alone (the empty checkout of a repo the bundle does not change).
It goes through `delete_branch_and_remote_ref`, so the worktree stays detached on the commit, and
gfa prints `Dropped <repo>/<branch> at <sha>`: `git branch <branch> <sha>` brings it back.

To try a change of `handle_repo_remote`, exec `fetch_all.py` up to `runner.parallel_run(` with a
fake runner (real `for-each-ref`/`branch -r`, recorded `git_fetch`), never by running gfa itself:
it force-deletes.

```bash
$ python scripts/fetch_all.py
Repositories
├── design-themes
│   ├── [0.00-0.01] /home/seb/repo/design-themes ✅️ git branch -r
│   ├── [0.01-1.55] /home/seb/repo/design-themes ✅️ git fetch odoo master 20.0
│   │   saas-19.4 saas-19.3 saas-19.2 saas-19.1 19.0 saas-18.4 saas-18.3
│   │   saas-18.2 18.0 17.0 16.0 -p
│   └── [1.55-1.56] /home/seb/repo/design-themes ✅️ git for-each-ref
│       --format=%(refname:short) refs/heads/
├── documentation
│   ├── [0.00-0.01] /home/seb/repo/documentation ✅️ git branch -r
│   ├── [0.01-2.13] /home/seb/repo/documentation ✅️ git fetch odoo master 20.0
│   │   saas-19.4 saas-19.3 saas-19.2 saas-19.1 19.0 saas-18.4 saas-18.3
│   │   saas-18.2 18.0 17.0 16.0 -p
│   ├── [2.13-2.13] /home/seb/repo/documentation ✅️ git for-each-ref
│   │   --format=%(refname:short) refs/heads/
│   └── [2.13-3.79] /home/seb/repo/documentation ✅️ git fetch odoo-dev
│       master-store-doc--seb -p
├── enterprise
│   ├── [0.00-0.01] /home/seb/repo/enterprise ✅️ git branch -r
│   ├── [0.01-1.64] /home/seb/repo/enterprise ✅️ git fetch odoo master 20.0
│   │   saas-19.4 saas-19.3 saas-19.2 saas-19.1 19.0 saas-18.4 saas-18.3
│   │   saas-18.2 18.0 17.0 16.0 -p
│   ├── [1.64-1.64] /home/seb/repo/enterprise ✅️ git for-each-ref
│   │   --format=%(refname:short) refs/heads/
│   └── [1.64-3.13] /home/seb/repo/enterprise ✅️ git fetch odoo-dev
│       master-onrelationchange--seb master-recipient-uids--seb
│       master-record-signal--seb master-signal-props--seb
│       master-split-channel-thread--seb -p
├── odoo
│   ├── [0.00-0.02] /home/seb/repo/odoo ✅️ git branch -r
│   ├── [0.02-1.65] /home/seb/repo/odoo ✅️ git fetch odoo master 20.0 saas-19.4
│   │   saas-19.3 saas-19.2 saas-19.1 19.0 saas-18.4 saas-18.3 saas-18.2 18.0
│   │   17.0 16.0 -p
│   ├── [1.65-1.65] /home/seb/repo/odoo ✅️ git for-each-ref
│   │   --format=%(refname:short) refs/heads/
│   └── [1.65-3.15] /home/seb/repo/odoo ✅️ git fetch odoo-dev
│       19.0-convert-inline-946970--seb
│       20.0-light-user-notification-preferences-disabled-aku
│       master-lazy-field-map--seb master-record-signal--seb
│       master-split-channel-thread--seb -p
├── owl
│   ├── [0.00-0.01] /home/seb/repo/owl ✅️ git branch -r
│   ├── [0.01-0.62] /home/seb/repo/owl ✅️ git fetch origin master -p
│   ├── [0.62-0.62] /home/seb/repo/owl ✅️ git for-each-ref
│   │   --format=%(refname:short) refs/heads/
│   └── [0.62-2.02] /home/seb/repo/owl ✅️ git fetch seb-odoo
│       master-signal-props--seb master-string-types--seb -p
├── sfu
│   ├── [0.00-0.01] /home/seb/repo/sfu ✅️ git branch -r
│   ├── [0.01-0.01] /home/seb/repo/sfu ✅️ git for-each-ref
│   │   --format=%(refname:short) refs/heads/
│   └── [0.01-1.50] /home/seb/repo/sfu ✅️ git fetch origin master
│       master-recording2-tso -p
├── upgrade-util
│   ├── [0.00-0.01] /home/seb/repo/upgrade-util ✅️ git branch -r
│   ├── [0.01-1.58] /home/seb/repo/upgrade-util ✅️ git fetch odoo master -p
│   └── [1.58-1.58] /home/seb/repo/upgrade-util ✅️ git for-each-ref
│       --format=%(refname:short) refs/heads/
└── upgrade
    ├── [0.00-0.01] /home/seb/repo/upgrade ✅️ git branch -r
    ├── [0.01-2.11] /home/seb/repo/upgrade ✅️ git fetch odoo master -p
    ├── [2.11-2.11] /home/seb/repo/upgrade ✅️ git for-each-ref
    │   --format=%(refname:short) refs/heads/
    └── [2.11-3.54] /home/seb/repo/upgrade ✅️ git fetch odoo-dev
        master-split-channel-thread--seb -p
Done
```

#### A new release

`STICKY_BUNDLES` in `config.py` is the list of releases the tooling tracks, newest first. A new
release needs it there, plus a `grNN` alias in `container-rw/devcontainer.bashrc` (the host
sources that file too). Its first bundle can come before the next gfa: `create_bundle.py`,
`fetch_bundle.py` and `add_repo.py` fetch the base with its whole refspec, so
`odoo/<version>` is written even while the fetch list of the remote lacks it (2026-12-02, the
first saas-20.1 bundle failed on `invalid reference: odoo/saas-20.1`). Two things that bite:

- gfa fetches exactly this list from the upstream remote and deletes every upstream-tracking ref
  outside it. A release missing from the list is pruned at every run, so it looks absent locally
  while it exists upstream.
- A name in the list that no repo has on the remote is gone, and gfa then calls
  `delete_bundle(force=True)` on it with no prompt, dropping every database and filestore whose
  name starts with it and no longer bundle's. Check with `git ls-remote --heads odoo
  refs/heads/<version>` in odoo, enterprise, design-themes and documentation before adding it.

### branch_status.py (`gbs`)

Lists the local branches of every repo like `git branch`, newest first, but a version branch
(`master`, `19.0`, `saas-19.2`): Seb's own clone of runbot has `master` checked out, and listed as
a bundle it was a delete candidate (2026-11-09). For each one: what is not pushed, how far
behind their base they are, whether a rebase conflicts, and their PR with its mergebot, review and
CI state. Reads local refs only, so the host alias `gbs` runs `gfa --keep-gone` first: a gone
bundle stays, deleted next by gbs when its PRs are merged, listed when they are closed.

The icon left of each branch is an `odoo-bundle://terminal/` link, see `bundle_open.py`: it brings
up the VS Code window of the bundle when one is open, else the terminal of its agent (Seb,
2026-10-23: "gbs button should open in terminal (unless vs code is already open for that
agent)").

A bundle that would be in Waits on me goes to Waits on agents while a bundle-ctl agent works on it
or its task is queued, until the agent ends on a verdict. An agent whose window closed before its
verdict shows `agent stopped`: nothing runs it any more.

Opening a bundle (its icon, `ocode`, `ocode -t`) is handling it: from that click, a bundle
that would be in Waits on me goes to the group its PRs give without what waits on me (CI, drafts,
reviewer; drafts with no PR), and stays there until the task of a new agent is written, something
new waits on me, or a day passed since the click and since gbs last saw its window open
(`.agent/handled.open`): a bundle I opened and left goes back to Waits on me and to the automatic
triage (Seb, 2026-10-27, after odoo#296017 sat 8 days with its conflict). The click touches
`.agent/handled` and keeps in `.agent/handled.json` what waits on me then: each review thread to answer, each failing check of
a head, a conflict of a head, changes requested, a staging error of a head, a delegation, and each
comment or review text of someone else since my last comment or review, as the automatic triage
reads them for its `review` job (sweep-open-branches): from someone whose robodoo commands count
or a collaborator, more than robodoo commands, and not closed by an approval of the same author
more than 10 minutes later (odoo#301623, 2026-11-18: a comment of its reviewer came after my
click, and the bundle stayed handled). An item
missing from that list is something new, and puts the bundle back in Waits on me; an item that
goes away (a thread I answered) is not. `test_handled.py` runs each case.

A pushed branch without PR shows `create PR`, a link to the GitHub compare page that opens one. A
branch with no commit on its base and no PR shows `no commit` and does not count for the group of
its bundle: it is the worktree's checkout of the base in a repo the bundle does not change.

A bundle left with merged PRs and such checkouts only is deleted, worktrees and databases with it,
and named under the table: `Deleted <bundle>, merged: odoo#N`. Merged is what mergebot says, or
GitHub for a repo mergebot does not merge. The bundle stays, its PR in magenta, while its dev
container runs, an agent works on it, a worktree holds uncommitted files, or its branch holds a
commit the PR head does not. Its branch on the dev remote goes with it when the PR is mine (or a
forward-port of mine) and the branch is still at the PR head: fw-bot deletes it only 7 days after
the merge, and a branch pushed again since, for a new PR, stays. `test_merged_bundles.py` runs
each case on scratch repos.

`--json` prints the same data for a script: per bundle its group, issue, handled, open state and agent, per
repo its head, the subject of that commit, its `commits` over the base with their subject and
`git patch-id` (none past 50), push, behind, conflict and PR, and under `deleted` the PRs of each
bundle it deleted. The subject and the commits are for triage, so that it runs no git in the ops
container (its restack compares the patch-ids). They are read with plumbing only: `git show` and
`git log -p` run the textconv a bundle names in the `.git/config` of a base repo
(`test_commits.py`). A dev container cannot run it (no `scripts/`, no
podman, and its `git` refuses the repos of `REPO_ROOT`, a mount point owned by root: dubious
ownership): there `gbs` is `bctl branches`, and `bctl --json branches` gives the JSON, both run on
the host. The daemon runs this script as a new process at each call, so a change here needs no
restart of the daemon (a change of `daemon.py` does).

#### Groups

Each bundle sits in one group, the most urgent among its repos. On screen, in this order:

| Group | A bundle is there when |
| --- | --- |
| Open in VS Code | its dev container runs, so a window is open on it |
| Waits on me | no PR, a branch that is not pushed, a conflict, a failing check other than security, review threads someone else wrote last, a comment or review text of someone else since my last word (the ones "handled" reads), changes requested, a staging error, a delegation with no r+ |
| Drafts | a draft of mine with nothing to do and no CI running |
| Waits on a reviewer | the PR is ready and nobody answered yet |
| Waits on CI | checks are running, or an r+ waits for them |
| Waits on agents | it would wait on me, but a bundle-ctl agent is being built, queued, running or between two turns |
| Waits on mergebot | ready or staged, merged or closed |
| Not mine | the branch of a colleague: no `BUNDLE_SUFFIX`, the fw-bot heads of my PRs count as mine |

A red check stops failing once a `@robodoo override=` of it, in a comment or a review, sets it
aside for mergebot: GitHub still shows it red. The override stays for as long as the PR exists,
over the pushes that follow it, as mergebot keeps it on the PR, not on a commit.

A robodoo command (`override=`, `delegate+`) is a line that starts with `robodoo`, `@robodoo` or
`robodoo:`, as mergebot reads it: odoo#301623 got a `robodoo delegate+` with no `@`
(2026-11-18). It counts from me, my team (the logins of
`~/agent-config/tools/settings/deck/all-providers/mail-agent/logins.json` whose trigram is in its `team.json`), a reviewer asked
on the PR, or on a fw-bot hop a login a bot pings at the start of its comments (robodoo posts the
forward-port messages of fw-bot since 2026-11-16, odoo#303799), never a bot, and from a member
of the odoo org (GitHub `authorAssociation`) but fw-bot and robodoo: the rule of triage. A team
request asks no reviewer by name, so the member rule is what counts the reviewer it brings, and
the texts of the bots quote `@robodoo r+`. Robodoo refuses the command of anyone else, but its
text stays, and gbs gives triage the failing checks: a stranger's override would hide a red check
from it (`test_handled.py`).

When the repos of a bundle disagree, the bundle takes the first of: me, CI, drafts, reviewer,
mergebot, not mine.

Inside a group, a bundle delegated to me that still waits for my r+ comes first. Then:

- Waits on me goes by closeness to a merge: review feedback only, then red (conflict, failing
  check, staging error), then work in progress (no PR, not pushed, failing style).
- Waits on a reviewer goes by the colour of its ask tag, red first, the oldest wait first.
- Every other group shows the oldest first.

The ask tag of Waits on a reviewer says who asked, and how long ago:

| Tag | Meaning | Colour |
| --- | --- | --- |
| `not asked since push 2h` | the last ask is older than the last push, so it no longer counts | yellow |
| `auto-requested 3d` | only a bot or the opening of the PR asked for a review | dim under a day, yellow from a day, red from a week |
| `asked 3d` | a comment or a review request of mine | dim under 2 days, yellow from 2 days, red from a week |

#### Columns

Age, link, branch, repo with the PR as `repo/number`, push, behind, conflict, state.

- Age is dim past a week. The branch is cyan when a worktree has it checked out.
- Push is `+N` / `-N` against `odoo-dev/<branch>`, or `no remote`.
- Behind counts the commits of `odoo/<base>` the branch lacks: yellow from 150, red above 500.
- Conflict says whether a rebase on the base would conflict (`git merge-tree`).
- A merged PR leaves push, behind and conflict empty: the local copy is stale by then. A closed
  one keeps them, the local work may still matter.

One meaning per colour, in every column: red is act now, yellow is act soon, green is nothing
left to do, dim is background, cyan is a worktree, magenta is merged.

#### State

- The agent tag comes first: `building`, `queued N`, `running`, `waiting`, and a yellow
  `agent stopped` in Waits on me.
- CI counts as running while the main check of the repo is not posted on the head commit
  (`ci/runbot`, or `ci/runbot (light)` on a draft, `ci/documentation`, `ci/design-theme`,
  `ci/sfu`). Right after a push only the quick checks are there, all green, and the PR would read
  as done.
- A failure posted by an older runbot batch than the newest one on the commit is dropped while a
  check is still pending. `codeowner` is never shown, `security` is dim as it gets overridden,
  `style` is yellow.
- The mergebot state is read from `mergebot.odoo.com/<owner>/<repo>/pull/<n>.json`: green for
  `ready` and `staged`, a green `r+` for approved, red for an error. It also tells a PR the bot
  merged from one that was closed, which GitHub shows the same way.
- `delegated`, in green, is a review or a comment holding `robodoo delegate+`, from someone whose
  robodoo commands count.
- Review threads count apart: a yellow `N threads` when someone else wrote last, a dim
  `N replied` when I did.
- A yellow `N comments` counts the comments and review texts of someone else since my last
  comment or review, as "handled" reads them (Seb, 2026-11-19: a reviewer who waits on me puts
  the bundle in Waits on me, as the triage gives it a `review` job).
- The state of a colleague's PR is dim as a whole.

All the PRs come from GraphQL queries of 5 branches each, one alias per repo and branch, sent
together while git works (the owner and the name of a repo go in as JSON strings, and only when
the URL of its remote names them in `[\w.-]+`: the bundles write that config, C8): GitHub takes about 0.1 s per PR of a query, so one query for every
branch made the table wait 5 s or more. A `gh` call that fails or a mergebot that does not answer
prints `PR state incomplete, <source>: <reason>` under the table, and `create PR` only shows when
the PR queries worked.

#### Before changing it

- The conflict check is `git merge-tree --write-tree`, which needs git 2.38; on an older git it
  is the legacy 3-argument `merge-tree` and a grep of the markers.
- `gh pr list --search involves:@me` took 4 s per repo and missed the branches of colleagues;
  `--author @me` misses the fw-bot hops. Hence GraphQL with one alias per branch. GitHub takes
  about 0.1 s per PR of a query, by number as much as by branch name, so the wait follows the
  largest query, not their number.
- Not statusCheckRollup: `ci/codeowner` fails on most drafts, and an old enterprise codeowner
  error kept a PR "running" forever, so that check is dropped first.
- legal/cla is posted once by an old batch and never again: only the FAILURES of an older batch
  are dropped, and only while a check is pending.
- Wrapping inside a cell made rich drop words: only the last column wraps, every other one has
  its longest cell as `min_width`.
- The mergebot JSON has no field for a delegation: gbs reads the last 30 comments and reviews.
- GitHub prices a GraphQL query by the `first`/`last` of its connections, not by the fields of a
  node: the authors of the reviews, their `authorAssociation` and the reviewers asked cost no
  point.
- `state["building"]` of the bundle-ctl daemon covers the 2 minutes create_bundle.py takes before
  an agent is queued. `agents.py` holds the agent reading, shared with the daemon, which imports
  branch_status: gbs cannot import daemon.py.
- `main()` deletes for real, `--json` too: to look at its data without that, call
  `get_bundles()` then `get_merged_bundles()`.
- The status, the push and the commits of each branch are kept in
  `~/.local/state/bundle-ctl/branch-status.json` by the commits of the branch, of its base and of
  its dev branch, and git reads them again only once one of those moved. On the host each git call
  of a bundle repo starts a host-box, 20 to 40 ms of CPU, and the automatic triage runs gbs every
  10 minutes: a run took hundreds of them, 30 to 70 s of CPU (2026-10-30). `python3
  test_git_cache.py` has the cases.
- A PR branch that only exists on the remote is made local by gfa, not listed by gbs. A
  `no remote` row with commits next to an open PR in another repo of its bundle is deleted by the
  next gfa.

### open_bundle.py (`ocode`)

Opens a local bundle in VS Code, in its dev container, and marks it handled (gbs above).
`ocode -t BUNDLE` opens a terminal on its agent instead, and marks it handled too:
`window-picker.py --terminal BUNDLE`, which attaches a terminator window to the tmux that holds its
session (the agent runs with no window, `bundle-ctl/agent-tmux.py`), else starts it on its last
session with `bctl open BUNDLE --terminal` and attaches once it runs, which starts a new agent with
no prompt on a bundle that has none. A bundle that is not local is fetched first with
`pfb --no-open`, then opened the same way; a pfb that fails stops it.
`ocode -d BUNDLE` does the same with the deck window in place of the terminal:
`window-picker.py --deck BUNDLE`, which brings up the deck window on the chat of its agent once it
runs (Seb, 2026-12-02, Deck task 6a0a8510: `-t` keeps the terminal, `-d` opens deck).
A bundle whose agent runs on a worker opens that terminal too, with `ocode` or a bundle link
(`open_devcontainer`): its VS Code window would start a second claude on the session (Seb,
2026-11-05, a window opened twice on the same agent).

### bundle_open.py

Opens an `odoo-bundle://<bundle>` link: in its dev container when the worktree exists, like
`ocode`, otherwise through `pfb` in a terminal, which opens the dev container at the end. A name
that is no bundle name (`commands.BUNDLE_NAME`) opens nothing, and `get_worktree_bundle_folder`
refuses a folder out of the worktree root: an agent prints the link, and a name with `../` named
any folder whose dev container config VS Code then ran (security check 11-03, C5).
`odoo-bundle://terminal/<bundle>`, the icon of gbs, runs `window-picker.py --agent` (bundle-ctl
README): the terminal of its agent, else its VS Code window, which then holds the session (a VS
Code window that opens closes the terminal), else a terminal on its last session or a new agent.
It marks the bundle handled, as `ocode -t` does. A bundle that is not local goes through `pfb -t`
in a terminal.
`odoo-bundle://ops` opens the ops container, like `orepo`. `odoo-bundle://ops-SESSION`, which a
shell of an ops agent window prints, also moves that session to a tab there (`bctl open
ops-SESSION`). `odoo-bundle://agent/NAME` brings up the agent of a bundle, or of an ops session
when NAME is `ops-SESSION`, as `window-picker.py --agent NAME` does (bundle-ctl README): `hok`
puts it on the name of the caller of a request, and `odoo-bundle://ops` when an ops request
carries no session.

The band of an agent terminal (`bundle-ctl/agentbar`) has three more (Seb,
2026-10-21: "a way to easily see which pending hok requests are related to this agent", "link to
open firefox group tab for all relevant bundle pages", "a button to focus the current agent in the
agent list"):

- `odoo-bundle://hok/NAME` brings up the agent list on the request NAME of hok, and
  `odoo-bundle://list/NAME` on the row of the agent NAME, a bundle or `ops-SESSION`:
  `agent-list.py --select` of bundle-ctl, which hands it to the window of hok.
- `odoo-bundle://tabs/BUNDLE` brings up the Firefox tab group of the bundle with the pages it lacks,
  or makes it: the thread and the diff of each PR `https://runbot.odoo.com/api/bundle` lists for
  it, then its page on runbot. The group is named as `firefox-tabs` names it, the icon and the name
  of the window title, and `open_group.py` of firefox-gateway opens it: the click is the yes, so no
  card waits in hok.

One-time setup, so that a click on a `gbs` icon reaches it:

```bash
$ ln -s ~/repo/useful-things/scripts/odoo-bundle.desktop ~/.local/share/applications/
$ xdg-mime default odoo-bundle.desktop x-scheme-handler/odoo-bundle
```

and add `odoo-bundle` to `terminal.integrated.allowedLinkSchemes` in the VS Code settings, next to
its default values.

## A broken worktree

**Never `git worktree prune` or `git gc`, on the host or in a container.** The base `.git` of each
repo is shared with the containers at the same path, but a container does not see the bundle
paths and the host does not see a container's `/tmp`: each side judges the other's worktrees
missing and deletes their admin entry. Bundle worktrees are locked against it
(`WORKTREE_LOCK_REASON` in `utils.py`); Claude's own worktrees are not. Remove one
registration at a time: `git worktree remove --force <listed path>` works even when the directory
is gone.

| Symptom | Cause | Recipe, on the host |
| --- | --- | --- |
| `fatal: not a git repository: REPO_ROOT/<repo>/.git/worktrees/<id>` in every bundle of one repo | a prune or gc ran where the worktree paths do not exist, the admin dirs are gone, the files are intact | recreate `.git/worktrees/<id>/` like a healthy one: `commondir` = `../..`, `gitdir` = absolute path of the worktree's `.git` file, `HEAD` = `ref: refs/heads/<bundle>`; then `git -C <worktree> reset -q`, `git -C REPO_ROOT/<repo> worktree repair`, lock again. `cat <bundle>/<repo>/.git` gives the id. `worktree repair` alone is not enough |
| pfb loops on `'<branch>' is already checked out at '<bundle path>'`, then `Unable to create ... index.lock` | a killed `git worktree add`: `locked` still says `initializing`, a 0-byte `index.lock`, NO `index` | `rm .git/worktrees/<id>/index.lock`, `git worktree unlock <path>`, `git worktree remove --force <path>`, run pfb again. Do not repair in place, do not retry first |
| pfb dies on `already checked out at '/workspace/wsf-<repo><n>'` | a test-warden scratch worktree left registered; its files are in the bundle folder (`find WORKTREE_ROOT -maxdepth 4 -name 'wsf-*'`, 1.1 GB each) | write `<host path>/.git` into `.git/worktrees/<name>/gitdir`, then `git worktree remove <path>`. pfb drops such an entry itself, the files stay |
| `git branch -D` or `delete_bundle` fails on a branch nobody uses; `git worktree list` shows `prunable` under `/tmp/claude-*` | a Claude worktree made in a container registered itself in the shared `.git` | `git worktree remove --force <listed path>`, one entry at a time: a live in-container worktree looks just as prunable |
| a bundle is gone from one repo and alive in another (refs deleted, folder, filestore and DB still there) | a `delete_bundle` cut after the first repos (one from before 2026-09-02 crashed on a dirty worktree) | `delete_bundle <name> --force` (`--also-remote` for the dev branch), then check `git -C REPO_ROOT/odoo worktree list --porcelain` and `branch --list <name>` |
| a `--no-push` bundle was deleted and no ref is left | nothing keeps it | the `create_bundle.py` command is in `STATE_ROOT/bundle-ctl/jobs/*.log`; the tip sha is in the agent transcripts (`~/.claude/projects/-workspace/*.jsonl`, any `git worktree list` or `bctl status` output, times in UTC); the scratchpad is in the old container: `podman exec -u vscode <name> tar -C <scratchpad> -cf - . \| tar -C <dest> -xf -` |

Checks that mislead:
- `podman exec` runs as root and prints `detected dubious ownership` for every repo: check as the
  vscode user (`-u vscode`).
- A recovered worktree prints the fsmonitor warning `Empty last update token` once. Harmless.
- A bundle whose branch exists in no ref, reflog or remote cannot be restored.

For a script that reads or deletes branches (both bugs aborted a whole `gfa` run):
- List branches with `git for-each-ref --format='%(refname:short)' refs/heads/`. `git branch`
  adds a pseudo-entry for a detached HEAD, `(no branch)` when the HEAD reflog is empty, and a
  mangled name without the suffix reaches `delete_bundle(force=True)`: `rm -rf` and `dropdb`.
- Before `git branch -D`, free the branch from every worktree of `git worktree list --porcelain`:
  remove a `prunable` registration, `git -C <worktree> switch --detach` a live one.

## Support modules

- **agents.py**: the bundle-ctl queue and the `.agent/` files of each bundle, read by the daemon and `branch_status.py`
- **config.py** — central configuration (repo paths, remotes, bundle suffix, sticky bundles); **edit this file to match your own setup**
- **commands.py** — pure helpers: name/path derivation for bundles, worktrees, and remotes
- **utils.py** — `Runner` subclass with Odoo-specific git operations (add/delete worktrees, fetch, branch switch)
- **command_runner.py** — subprocess execution infrastructure with live progress display and parallel runner

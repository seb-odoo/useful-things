"""The agent of a bundle on a remote worker (remote-runs README, "Agents"; README.md, "Remote
agents"): its start from the queue, its tunnel kept up, its end, and its move back here.

What the agent's container reaches here goes through a stand-in container of the bundle,
`rrs-BUNDLE`, which runs `standin.py` of remote-runs: the gateways and the daemon name it as the
bundle, by its label `remote-runs.folder`. The worker gets no credential: a dummy login, which
claude-switch serves with the main one while the agent lives.
"""

import hashlib
import importlib.util
import io
import json
import math
import os
import pathlib
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "devconfig", HERE.parent / "devcontainer" / "config.py"
)
devconfig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(devconfig)
sys.path.insert(0, str(HERE.parent / "scripts"))

import outside
import upstream
from agents import read_bytes, read_text, touch, write_text
from commands import get_base_for_repo

HOME = pathlib.Path.home()
STATE = pathlib.Path("~/.local/state/bundle-ctl").expanduser()
REMOTE_RUNS = pathlib.Path(os.environ.get("REMOTE_RUNS") or HOME / "repo" / "remote-runs")
STANDIN_IMAGE = os.environ.get("BUNDLE_CTL_STANDIN_IMAGE", "localhost/remote-runs-runner:current")
DUMMIES = pathlib.Path("~/.local/state/claude-switch/dummies").expanduser()
HANDOFF_BASE = STATE / "handoff-base"
# The log goes to the run folder: the bundle writes its .agent/, and could leave a link there.
WATCH = (
    "while :; do python3 -I /opt/bundle-ctl/prwatch.py >>/run/standin/prwatch.log 2>&1;"
    " sleep 60; done"
)
# Where the job unpacks home/bundle-ctl/client of the config part: remote-runs sets HOME=/job/home.
JOB_CLIENT = "/job/home/bundle-ctl/client"
REPOS = ("odoo", "enterprise", "design-themes", "upgrade", "upgrade-util")
PAIR_RETRY = 30
STOP_WAIT = 660
STARTING = 1800
STOP_AGAIN = 300
MAX_CLAUDE_JSON = 16 << 20
MAX_CONFIG_FILE = 64 << 20
# A bundle writes these files of its config part (security check 11-03, B22).
MAX_CONFIG_ENTRIES = 5000
MAX_CONFIG_WRITTEN = 64 << 20
MAX_WRITTEN_FILE = 4 << 20
MAX_ENDED = 64 * 1024
MAX_LOSSES = 3
MAX_PART = 2 << 30
REMOTE_FORMS = {
    "worker": re.compile(r"[a-z][a-z0-9-]{0,39}"),
    "job": re.compile(r"[0-9]{1,12}"),
    "dummy": re.compile(r"[0-9a-f]{64}"),
    "session": re.compile(r"(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?"),
}
REPOS = (
    "odoo",
    "enterprise",
    "design-themes",
    "documentation",
    "upgrade",
    "upgrade-util",
    "owl",
    "sfu",
    "runbot",
    "o-sfu",
    "o-spreadsheet",
)
# The folders of a base .git a bundle writes (devcontainer/base.jsonc).
GIT_WRITABLE = ("objects", "refs", "logs", "rr-cache", "packed")
# The roots a proposal writes in (ROOTS of host-ctl handoff.py), by their folder in the config.
PROPOSED = {
    **{
        f"home/.claude/{name}": f"claude/{name}"
        for name in ("CLAUDE.md", "agents", "bin", "commands", "output-styles", "skills")
    },
    "home/.claude/projects/-workspace/memory": "dev-memory",
    "home/runbot-fix-agents": "runbot-fix-agents",
    "workspace/.claude": "project",
}
MAX_READ = 64 * 1024
MAX_REMOTE = 4096
finishing = {}
# Each mount of a bundle (devcontainer/base.jsonc) for a remote agent, its way there: a mount
# added to the bundles without a line here fails test_remote_agent.py.
MOUNTS = {
    "/workspace/.agent": ("job", "its own, the laptop's stays with the laptop"),
    **{
        f"@REPO_ROOT@/{repo}/.git": ("standin", "read-only, the folders below writable over it")
        for repo in REPOS
    },
    **{
        f"@REPO_ROOT@/{repo}/.git/{name}": (
            "standin",
            "the agent's commits come back here, git-gate reads them",
        )
        for repo in REPOS
        for name in GIT_WRITABLE
    },
    **{
        f"@REPO_ROOT@/{repo}/.git/worktrees/${{localWorkspaceFolderBasename}}": (
            "standin",
            "the bundle's own worktree, writable",
        )
        for repo in REPOS
    },
    "@WORKTREE_ROOT@/.claude": ("send", "the project settings of the bundles"),
    "/home/vscode/.claude-project": ("send", "the shared project config"),
    "@WORKTREE_ROOT@/.vscode": ("drop", "VS Code only"),
    "@USEFUL_THINGS@/odools.toml": ("drop", "the Odoo language server, off"),
    "/opt/node_modules": ("drop", "lint tooling: a remote agent runs no lint of the web tooling"),
    "/opt/cargo-crates": ("drop", "the crates of o-sfu: its builds run on the laptop alone"),
    "/home/vscode/agent-config": ("send", "the agent-config repo, read-only"),
    "@HOME@/agent-config": ("drop", "same repo as /home/vscode/agent-config, for absolute host links"),
    "/home/vscode/.claude": ("job", "its own claude folder, with what is sent"),
    "/home/vscode/.claude/CLAUDE.md": ("send", "rules"),
    "/home/vscode/.claude/agents": ("send", "agent types"),
    "/home/vscode/.claude/bin": ("send", "the tools of the skills"),
    "/home/vscode/.claude/commands": ("send", "commands"),
    "/home/vscode/.claude/handoff": ("drop", "the proposals of the other bundles"),
    "/home/vscode/handoff": ("drop", "same"),
    "/home/vscode/handoff/${localWorkspaceFolderBasename}": ("job", "mirrored back"),
    "/home/vscode/.claude/output-styles": ("send", "output styles"),
    "/home/vscode/.claude/plugins": ("send", "plugins"),
    "/home/vscode/.claude/projects/@HOST_PROJECT@/memory": ("send", "the host memory, read-only"),
    "/home/vscode/.claude/projects/-workspace": ("send", "the transcripts of the bundle, the session"),
    "/home/vscode/bundle-transcripts": ("drop", "the transcripts of the other bundles: read here"),
    "/home/vscode/bundle-transcripts-before": ("drop", "the transcripts of before 11-03: read here"),
    "/home/vscode/.claude/projects/-workspace/memory": (
        "send",
        "the memory of the bundles, a copy of its own on an outside PR",
    ),
    "/home/vscode/.claude/plans": ("job", "its own: no plan of the laptop goes to a worker"),
    "/home/vscode/.claude/agent-start.lock": ("drop", "the lock of the agent starts of the laptop"),
    "/home/vscode/.claude/routines": ("send", "routines"),
    "/home/vscode/.claude/rules": ("send", "rules"),
    "/home/vscode/.claude/skills": ("send", "skills"),
    "/home/vscode/.claude/workflows": ("send", "workflows"),
    "/home/vscode/.claude/settings.json": ("send", "the bundle's settings"),
    "/home/vscode/.claude/.claude.json": (
        "send",
        "by an allow list of keys: MCP entries hold headers",
    ),
    "/home/vscode/.claude/daemon.json": ("drop", "claude's own daemon, made again"),
    "/home/vscode/.claude/policy-limits.json": ("send", "the limits of the account"),
    "/home/vscode/.claude/remote-settings-helper-consent": ("drop", "made again"),
    "/home/vscode/.claude/remote-settings.json": ("drop", "made again"),
    "/home/vscode/.claude/session-env": ("job", "made by claude"),
    "/home/vscode/.claude/sessions": ("job", "mirrored back"),
    "/home/vscode/.claude/shell-snapshots": ("job", "made by claude"),
    "/home/vscode/.claude/backups": ("job", "made by claude"),
    "/home/vscode/.claude/cache": ("job", "made by claude"),
    "/home/vscode/.claude/feedback": ("job", "made by claude"),
    "/home/vscode/.claude/file-history": ("job", "mirrored back"),
    "/home/vscode/.claude/ide": ("drop", "VS Code only"),
    "/home/vscode/.claude/dev-mods": ("drop", "mods of the Claude tab"),
    "/home/vscode/.vscode-server/data/User/globalStorage/anthropic.claude-code": (
        "drop",
        "VS Code",
    ),
    "/home/vscode/.config/Code/User": ("drop", "VS Code"),
    "/home/vscode/.config/gh": ("send", "the fake GitHub token of the bundle"),
    "/home/vscode/.ssh": ("send", "the fake SSH key of the bundle"),
    "@VENV_ROOT@": ("image", "the venvs, in the runner image"),
    "/home/vscode/.local/share/postgresql": ("job", "its own postgres"),
    "/var/run/postgresql": ("job", "its own postgres"),
    "/home/vscode/.local/share/Odoo": ("job", "its filestores"),
    "@REPO_ROOT@/TestWarden": ("image", "the engine, in the runner image"),
    "@REPO_ROOT@/TestWarden/engine/.cache": ("job", "a cache"),
    "/home/vscode/.cache/warden": ("image", "chrome-headless-shell, in the runner image"),
    "@REPO_ROOT@/DiscussModelParser": ("drop", "models.d.ts, for the editor"),
    "@REPO_ROOT@/runbot-fix-agents": ("send", "the skills of the runbot fixes"),
    "/usr/local/bin/gh": ("send", "gh, to the GitHub gateway"),
    "/home/vscode/.gitconfig.local": ("send", "the git identity"),
    "/home/vscode/.vscode-server/extensions": ("drop", "claude and ruff go as parts of their own"),
    "@USEFUL_THINGS@/container-rw": ("image", "the shell helpers, in the runner image"),
    "/home/vscode/.claude-autoopen": ("drop", "VS Code"),
    "/home/vscode/.install-claude-autoopen.sh": ("drop", "VS Code"),
    "/run/bundle-ctl": ("standin", "bctl, through the tunnel"),
    "@USEFUL_THINGS@/bundle-ctl/client": ("send", "bctl and the run hook"),
    "@USEFUL_THINGS@/bundle-ctl/agentbar": ("send", "the band of the agent terminal"),
}
CLAUDE_JSON_KEYS = ("hasCompletedOnboarding", "projects", "theme", "lastOnboardingVersion")
PROJECT_KEYS = (
    "allowedTools",
    "hasTrustDialogAccepted",
    "hasClaudeMdExternalIncludesApproved",
    "hasClaudeMdExternalIncludesWarningShown",
    "hasCompletedProjectOnboarding",
    "projectOnboardingSeenCount",
)


AGENT_CONFIG_INSIDE = "/home/vscode/agent-config/"
PROJECT_RULES_LINK = "/home/vscode/agent-config/odoo/rules/deck/all-providers/main.md"
PROJECT_RULES_HOST = pathlib.Path("odoo/rules/deck/all-providers/main.md")


def get_values():
    return devconfig.load()


def get_paths(bundle_folder):
    """The host paths of a bundle's mounts, its placeholders filled."""
    values = get_values()
    claude_config = pathlib.Path(values["CACHE_ROOT"]) / "devcontainer" / "claude-config"
    return values, claude_config / bundle_folder.name


def get_memory(own):
    """The memory a bundle reads: a copy of its own on an outside PR (scripts/outside.py)."""
    if (own / "outside").is_file():
        return own / "memory"
    return HOME / "agent-config" / "odoo" / "memory" / "all-harnesses" / "all-providers"


def get_transcripts(bundle):
    """The folder of the transcripts of the bundle, its ~/.claude/projects/-workspace (B7)."""
    return pathlib.Path(get_values()["SHARE_ROOT"]) / "claude-transcripts" / bundle


def get_agent(bundle_folder):
    return bundle_folder / ".agent"


def forget_records(bundle_folder, session):
    """Drop the records of the session that its earlier jobs mirrored back: until its claude runs
    on the worker, they would say it is idle, and the daemon would type in a pty nobody reads."""
    for path in (get_paths(bundle_folder)[1] / "sessions").glob("*.json"):
        try:
            if json.loads(read_text(path, MAX_READ) or "").get("sessionId") == session:
                path.unlink()
        except (OSError, ValueError, AttributeError):
            continue


def read_remote(bundle_folder):
    """The worker and the job of the bundle's agent while it is remote, else None: the record of
    the daemon, when the `.agent/remote.json` of the bundle names the same job. The bundle writes
    that file, which alone made the daemon write host files with the bundle's text (security
    check 11-03, G1). The daemon names files, units and ssh words after it, so each value must
    have its form, and a record with any other value counts as no remote agent.
    """
    record = load_remote(record_path(bundle_folder.name))
    written = load_remote(get_agent(bundle_folder) / "remote.json")
    if not record or not written:
        return None
    return record if (written["worker"], written["job"]) == (record["worker"], record["job"]) else None


def load_remote(path):
    try:
        remote = json.loads(read_text(pathlib.Path(path), MAX_REMOTE) or "")
    except ValueError:
        return None
    if type(remote) is not dict or not {"worker", "job"} <= remote.keys():
        return None
    for key, value in remote.items():
        if key == "review_starts":
            if value == "recovery":
                continue
            if type(value) is not dict or any(
                repo not in REPOS or (head is not None and
                    (not isinstance(head, str) or not re.fullmatch(r"[a-f0-9]{40}", head)))
                for repo, head in value.items()
            ):
                return None
            continue
        form = REMOTE_FORMS.get(key)
        if form is None and key in ("started", "tunnel"):
            if type(value) not in (int, float) or not math.isfinite(value):
                return None
        elif form is None or type(value) is not str or not form.fullmatch(value):
            return None
    return remote


def record_path(bundle):
    """The copy of the remote.json of the bundle's agent, in a folder no container mounts: the
    daemon still finds its job once the bundle folder is gone (README.md, "Remote agents")."""
    return STATE / "remote" / f"{bundle}.json"


def get_recorded():
    """The bundles whose agent this daemon started on a worker, from their records."""
    return sorted(path.stem for path in (STATE / "remote").glob("*.json"))


def keep_record(bundle, remote):
    record_path(bundle).parent.mkdir(parents=True, exist_ok=True)
    write(record_path(bundle), json.dumps(remote) + "\n")


def drop_orphan(bundle, record):
    """What the agent of a bundle left here once its job is cancelled with no remote.json to
    finish it from: its tunnel, its stand-in, its dummy login and its record."""
    subprocess.run(
        ["systemctl", "--user", "stop", tunnel_unit(bundle)], capture_output=True, check=False
    )
    subprocess.run(["podman", "rm", "-f", standin_name(bundle)], capture_output=True, check=False)
    if record.get("dummy"):
        (DUMMIES / record["dummy"]).unlink(missing_ok=True)
    record_path(bundle).unlink(missing_ok=True)


def is_remote(bundle_folder):
    """Whether the bundle's agent runs on a worker, or is starting there."""
    starting = get_mtime(get_agent(bundle_folder) / "remote-starting")
    return read_remote(bundle_folder) is not None or time.time() - starting < STARTING


def get_mtime(path):
    try:
        return pathlib.Path(path).stat().st_mtime
    except OSError:
        return 0


def run_folder(bundle):
    """The stand-in's /run/standin, a folder here: its sockets, and how the job ended."""
    return STATE / "standin" / bundle


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        while chunk := file.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def build_config(bundle_folder):
    """The config part: what MOUNTS sends, at the paths the job unpacks (home/, workspace/). What
    the bundle writes there (the memory, its settings, gh, ssh, its project files) takes
    MAX_WRITTEN_FILE a file, MAX_CONFIG_WRITTEN in all, headers counted, and MAX_CONFIG_ENTRIES
    entries at most: past it RuntimeError, and the agent starts here."""
    values, own = get_paths(bundle_folder)
    claude = HOME / ".claude"
    agent_config = HOME / "agent-config"
    repo_root = pathlib.Path(values["REPO_ROOT"])
    sent = {
        str(repo_root / "runbot-fix-agents"): "home/runbot-fix-agents",
        str(agent_config.resolve()): "home/agent-config",
    }
    out = io.BytesIO()
    left = [MAX_CONFIG_WRITTEN, MAX_CONFIG_ENTRIES]

    def count(name, size):
        """Count an entry the bundle writes as the part holds it, its header and the blocks of a
        long name with it: RuntimeError past a cap."""
        long_name = -(-len(name) // 512) + 1 if len(name) > 100 else 0
        left[0] -= 512 * (1 + long_name) + -(-size // 512) * 512
        left[1] -= 1
        if size > MAX_WRITTEN_FILE or min(left) < 0:
            raise RuntimeError(
                f"the config part: {name} is {size >> 20} MB, over {MAX_WRITTEN_FILE >> 20} MB a"
                f" file, {MAX_CONFIG_WRITTEN >> 20} MB or {MAX_CONFIG_ENTRIES} entries in all of"
                " what the bundle writes"
            )

    def keep(info, written, source, target):
        if written:
            count(info.name, info.size if info.isfile() else 0)
        return keep_regular(info, sent, source, target)

    with tarfile.open(fileobj=out, mode="w") as tar:

        def add(source, target, written=False):
            source = pathlib.Path(source).resolve()
            if source.exists():
                tar.add(
                    source,
                    arcname=target,
                    filter=lambda info: keep(info, written, source, target),
                )

        add(agent_config, "home/agent-config")
        for name in (
            "CLAUDE.md",
            "agents",
            "bin",
            "commands",
            "output-styles",
            "plugins",
            "routines",
            "rules",
            "skills",
            "workflows",
        ):
            add(claude / name, f"home/.claude/{name}")
        host_project = values.get("HOST_PROJECT") or "-home-seb-repo"
        add(
            claude / "projects" / host_project / "memory",
            f"home/.claude/projects/{host_project}/memory",
        )
        add(get_memory(own), "home/.claude/projects/-workspace/memory", written=True)
        add(own / "settings.json", "home/.claude/settings.json", written=True)
        add(own / "policy-limits.json", "home/.claude/policy-limits.json", written=True)
        project = own / "project"
        shared = pathlib.Path(values["SHARED_CLAUDE"])
        for path in sorted(project.iterdir()) if project.is_dir() else ():
            if path.is_symlink():
                link = os.readlink(path)
                if link == PROJECT_RULES_LINK:
                    source = agent_config / PROJECT_RULES_HOST
                elif link.startswith(AGENT_CONFIG_INSIDE):
                    source = agent_config / link.removeprefix(AGENT_CONFIG_INSIDE)
                else:
                    source = shared / path.name
            else:
                source = path
            limit = MAX_CONFIG_FILE if path.is_symlink() else MAX_WRITTEN_FILE
            data = read_bytes(source, limit + 1)
            if data is not None and not path.is_symlink():
                count(f"workspace/.claude/{path.name}", len(data))
            if data is None or len(data) > MAX_CONFIG_FILE:
                continue
            if path.name == "settings.json":
                data = data.replace(str(HERE / "client").encode(), JOB_CLIENT.encode())
            info = tarfile.TarInfo(f"workspace/.claude/{path.name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        add(own / "gh", "home/.config/gh", written=True)
        add(own / "ssh", "home/.ssh", written=True)
        # install.sh makes ~/.gitconfig a link into useful-things, which keep_regular drops.
        add((HOME / ".gitconfig").resolve(), "home/.gitconfig")
        add(HOME / ".gitconfig.local", "home/.gitconfig.local")
        add(HOME / ".local" / "bin" / "gh", "home/.local/bin/gh")
        git_gate_ssh = repo_root / "deck" / "git-gate" / "client" / "git-gate-ssh"
        if not git_gate_ssh.exists():
            git_gate_ssh = repo_root / "git-gate" / "client" / "git-gate-ssh"
        add(git_gate_ssh, "home/.git-gate/git-gate-ssh")
        add(repo_root / "runbot-fix-agents", "home/runbot-fix-agents")
        add(HERE / "client", "home/bundle-ctl/client")
        add(HERE / "agentbar", "home/bundle-ctl/agentbar")
        try:
            whole = json.loads(read_bytes(own / ".claude.json", MAX_CLAUDE_JSON) or b"")
        except ValueError:
            whole = {}
        whole = whole if isinstance(whole, dict) else {}
        kept = {key: whole[key] for key in CLAUDE_JSON_KEYS if key in whole}
        if isinstance(kept.get("projects"), dict):
            kept["projects"] = {
                path: {key: entry[key] for key in PROJECT_KEYS if key in entry}
                for path, entry in kept["projects"].items()
                if isinstance(entry, dict)
            }
        kept = json.dumps(kept).encode()
        info = tarfile.TarInfo("home/.claude/.claude.json")
        info.size = len(kept)
        tar.addfile(info, io.BytesIO(kept))
    return out.getvalue()


def keep_regular(info, sent, source=None, target=None):
    """Regular files of MAX_CONFIG_FILE at most, folders and links inside the tree only: no
    device, no link out, and no sparse file of any size a bundle wrote in its own config (security
    check 11-03, B13). A link to a folder the part sends too (`sent`, its path here and its name
    in the part) goes, made to point at that copy: the skills and agent types linked into
    runbot-fix-agents or agent-config.
    """
    if info.isfile():
        return info if info.size <= MAX_CONFIG_FILE else None
    if info.isdir():
        return info
    if not info.issym():
        return None
    if not info.linkname.startswith("/") and ".." not in info.linkname:
        return info
    if info.linkname.startswith("/"):
        dest = os.path.normpath(info.linkname)
    elif source is not None and target is not None:
        rel = os.path.relpath(info.name, target)
        host_parent = os.path.dirname(os.path.join(str(source), rel))
        dest = os.path.normpath(os.path.join(host_parent, info.linkname))
    else:
        return None
    for path, name in sent.items():
        if f"{dest}/".startswith(f"{path}/"):
            info.linkname = os.path.relpath(name + dest[len(path) :], os.path.dirname(info.name))
            return info
    return None


def keep_base(bundle, bundle_folder, config, taken):
    """Keep the files of the config part a proposal can write, as the agent gets them, in a folder
    no container mounts: hok merges a proposal of the agent with them (host-ctl README,
    "Handoff"). Replaced at each start, its time the time of the copy. The copy of a bundle that
    is gone goes."""
    fresh, old = HANDOFF_BASE / f".{bundle}.new", HANDOFF_BASE / f".{bundle}.old"
    for path in (fresh, old):
        shutil.rmtree(path, ignore_errors=True)
    fresh.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(config)) as tar:
        for member in tar:
            name = get_proposed(member.name)
            if name is None or not (member.isfile() or member.isdir()):
                continue
            path = fresh / name
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(tar.extractfile(member).read())
    os.utime(fresh, (taken, taken))
    kept = HANDOFF_BASE / bundle
    if kept.exists():
        kept.rename(old)
    fresh.rename(kept)
    shutil.rmtree(old, ignore_errors=True)
    for path in HANDOFF_BASE.iterdir():
        name = path.name.removesuffix(outside.SUFFIX)
        gone = not (bundle_folder.parent / name).is_dir()
        if name != bundle and not name.startswith(".") and gone:
            shutil.rmtree(path, ignore_errors=True)


def get_proposed(name):
    """The path a proposal gives a file of the config part, None when no proposal writes it."""
    if ".git" in name.split("/"):
        return None
    for prefix, root in PROPOSED.items():
        if name == prefix or name.startswith(f"{prefix}/"):
            return f"{root}{name[len(prefix) :]}"
    return None


def take_notes(bundle, bundle_folder):
    """Hand Seb the memory notes the job sent, which the stand-in leaves in its run folder, as
    one proposal `BUNDLE@memory` in hok: a note of a remote agent reaches the other bundles only
    after his yes, as one of a bundle on an outside PR (Seb, 2026-11-05, security check 11-03,
    G5). The proposal keeps as its base the copy the job got (keep_base), so that a yes merges
    each note with what changed here since; the copy then becomes the job's note, which its next
    change starts from. While a proposal waits, the notes wait for the next call. On an outside
    PR they go to the copy of the bundle, which outside.py proposes (take_note). Never raises.
    Prints and returns the lines for the journal."""
    lines = []
    own = get_paths(bundle_folder)[1]
    proposes = not (own / outside.MARK).is_file()
    if proposes and os.path.lexists(get_inbox(bundle) / outside.WHY):
        return lines
    try:
        sent_fd = outside.open_folder(run_folder(bundle) / "memory")
    except OSError:
        return lines
    fds = [sent_fd]
    try:
        names = get_sent_notes(sent_fd)
        if names:
            fds.append(outside.open_folder(get_memory(own)))
            try:
                fds.append(outside.open_folder(HANDOFF_BASE / bundle / "dev-memory"))
            except OSError:
                fds.append(None)
        if names and proposes:
            lines += propose_notes(bundle, names, *fds)
        for name in names if not proposes else ():
            if line := take_note(bundle, name, *fds):
                lines.append(line)
    except OSError as error:
        lines.append(f"{bundle}: the memory notes of its job wait: {error}")
    finally:
        for fd in fds:
            if fd is not None:
                os.close(fd)
    for line in lines:
        print(line, flush=True)
    return lines


def get_inbox(bundle):
    """The proposal of the memory notes of a bundle: a folder of the host no container writes."""
    return HOME / ".claude" / "handoff" / f"{bundle}{outside.SUFFIX}"


def propose_notes(bundle, names, sent_fd, memory_fd, copy_fd):
    """Write the notes of the job that change the memory in the proposal of the bundle, with
    their copies as its base, WHY last: hok lists a proposal once it has its reason. The lines
    for the journal."""
    inbox, base = get_inbox(bundle), HANDOFF_BASE / f"{bundle}{outside.SUFFIX}"
    for folder in (inbox, base):
        shutil.rmtree(folder, ignore_errors=True)
        (folder / outside.ROOT).mkdir(parents=True)
    proposed, taken, lines = [], [], []
    inbox_fd = outside.open_folder(inbox / outside.ROOT)
    base_fd = outside.open_folder(base / outside.ROOT)
    try:
        for name in names:
            mine = read_note(sent_fd, f".{name}.taking")
            taken.append((name, mine))
            if mine is None:
                lines.append(
                    f"{bundle}: the memory note {name} of its job is no plain file of 1 MB at most"
                )
                continue
            copy = read_note(copy_fd, name) if copy_fd is not None else None
            if mine not in (copy, read_note(memory_fd, name)):
                outside.write_note(inbox_fd, name, mine)
                if copy is not None:
                    outside.write_note(base_fd, name, copy)
                proposed.append(name)
    finally:
        os.close(inbox_fd)
        os.close(base_fd)
    if copy_fd is None:
        shutil.rmtree(base, ignore_errors=True)
    else:
        made = (HANDOFF_BASE / bundle).stat().st_mtime
        os.utime(base, (made, made))
    if proposed:
        (inbox / outside.WHY).write_text(
            f"memory notes of {bundle}, written by its agent on a worker: no other bundle reads"
            " them before your yes\n"
        )
        names = ", ".join(proposed)
        lines.append(f"{bundle}: the memory notes {names} of its job wait for Seb's yes")
    for name, mine in taken:
        if mine is not None and copy_fd is not None:
            outside.write_note(copy_fd, name, mine)
        os.unlink(f".{name}.taking", dir_fd=sent_fd)
    return lines


def take_left_notes(get_folder):
    """take_notes for each bundle whose job left notes in its run folder and that keep() no
    longer takes: its job ended while a proposal of its notes waited. A bundle whose agent runs or
    starts on a worker is keep()'s."""
    for sent in sorted((STATE / "standin").glob("*/memory")):
        bundle = sent.parent.name
        try:
            left = any(
                outside.NOTE.fullmatch(name.removeprefix(".").removesuffix(".taking"))
                for name in os.listdir(sent)
            )
            folder = get_folder(bundle) if left and not sent.is_symlink() else None
        except (OSError, ValueError):
            continue
        if folder is not None and not is_remote(folder):
            take_notes(bundle, folder)


def get_sent_notes(sent_fd):
    """The notes the stand-in left, each taken by a rename that a newer one of the same name does
    not overwrite. One taken by a call that stopped is taken again, unless a newer one came."""
    names = set(os.listdir(sent_fd))
    for name in sorted(names):
        note = name[1:].removesuffix(".taking")
        if name == f".{note}.taking" and outside.NOTE.fullmatch(note):
            if note in names:
                os.unlink(name, dir_fd=sent_fd)
            else:
                os.rename(name, note, src_dir_fd=sent_fd, dst_dir_fd=sent_fd)
                names.add(note)
    taken = sorted(name for name in names if outside.NOTE.fullmatch(name))
    for name in taken:
        os.rename(name, f".{name}.taking", src_dir_fd=sent_fd, dst_dir_fd=sent_fd)
    return taken


def take_note(bundle, name, sent_fd, memory_fd, copy_fd):
    """Write one note of the job, then drop it: a line for the journal or None."""
    taking = f".{name}.taking"
    mine = read_note(sent_fd, taking)
    if mine is None:
        os.unlink(taking, dir_fd=sent_fd)
        return f"{bundle}: the memory note {name} of its job is no plain file of 1 MB at most"
    here = read_note(memory_fd, name)
    data, line = mine, None
    if copy_fd is not None:
        data, line = merge_note(bundle, name, here, read_note(copy_fd, name), mine)
    if data not in (None, here):
        outside.write_note(memory_fd, name, data)
    if copy_fd is not None:
        outside.write_note(copy_fd, name, mine)
    os.unlink(taking, dir_fd=sent_fd)
    return line


def merge_note(bundle, name, here, base, mine):
    """What to write for a note of the job, None for nothing, and a line for the journal or
    None."""
    if mine == base:
        return None, None
    if here in (base, mine):
        return mine, None
    if here is None:
        return mine, f"{bundle}: the memory note {name}, removed here after its job got it, is back"
    merged, conflicts = merge_file(here, base or b"", mine)
    line = f"{bundle}: the memory note {name} of its job is merged with what changed here"
    if conflicts > 127:
        return mine, f"{line}: not text, written as its job sent it"
    if conflicts:
        merged, _ = merge_file(here, base or b"", mine, "--union")
        line += ", both kept where both changed the same lines"
    return merged, line


def merge_file(here, base, mine, *options):
    """git merge-file of the note here, the copy and the job's note: (its bytes, the number of
    conflicts, over 127 when one is not text)."""
    with tempfile.TemporaryDirectory(prefix="bctl-note-") as folder:
        paths = []
        for label, data in (("here", here), ("copy", base), ("job", mine)):
            paths.append(os.path.join(folder, label))
            with open(paths[-1], "wb") as file:
                file.write(data)
        done = subprocess.run(
            ["git", "merge-file", "-p", "-q", *options, *paths],
            capture_output=True,
            check=False,
            cwd=folder,
        )
    return done.stdout, done.returncode % 256


def read_note(fd, name):
    """A note of an open folder, None when it is missing, or no plain file of 1 MB at most: no
    link followed, as a bundle writes the memory."""
    try:
        child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except OSError:
        return None
    try:
        info = os.fstat(child)
        if not stat.S_ISREG(info.st_mode) or info.st_size > outside.MAX_SIZE:
            return None
        return os.read(child, outside.MAX_SIZE + 1)
    finally:
        os.close(child)


def find_binary(bundle_folder, pattern):
    """The newest PATTERN of the bundle's extension store, else of the store of the ops container,
    else None: never of the store of another bundle, as its binary runs in this bundle's job
    (security check 11-05, G101)."""
    values, _own = get_paths(bundle_folder)
    store = pathlib.Path(values["CACHE_ROOT"]) / "devcontainer" / "vscode-extensions"
    ops = pathlib.Path(values["CACHE_ROOT"]) / "host-ctl" / "vscode-server-extensions"
    for found in (store.glob(f"{bundle_folder.name}/{pattern}"), ops.glob(pattern)):
        found = sorted(found, key=lambda path: path.stat().st_mtime)
        if found:
            return found[-1]
    return None


def read_part(path):
    """The bytes of a binary a job gets, a regular file of MAX_PART at most, with no link
    followed: the remote start never reads what a path names without a bound (security check
    11-03, B13)."""
    data = read_bytes(path, MAX_PART + 1)
    if data is None or len(data) > MAX_PART:
        raise RuntimeError(f"{path}: no regular file of {MAX_PART >> 30} GB at most")
    return data


def find_claude(bundle_folder):
    """The claude of the bundle's extension store, the newest version."""
    found = find_binary(bundle_folder, "anthropic.claude-code-*/resources/native-binary/claude")
    if found is None:
        raise RuntimeError("no claude in the extension stores")
    return found


def ssh(workers, worker, verb, bundle, *args, data=b"", timeout=600):
    """One verb of the worker, the answer line as JSON."""
    done = subprocess.run(
        workers.ssh(worker, verb, bundle, *args),
        input=data,
        capture_output=True,
        check=False,
        timeout=timeout,
    )
    try:
        answer = json.loads(done.stdout.splitlines()[0]) if done.stdout else {}
    except ValueError:
        answer = {}
    if not answer or "error" in answer:
        raise RuntimeError(f"{verb}: {answer.get('error') or done.stderr.decode()[-300:]}")
    return answer


def standin_name(bundle):
    return f"rrs-{bundle}"


def start_standin(bundle, bundle_folder, worker, session):
    """The stand-in: the bundle's mounts the tunnel serves, on devnet, as the bundle. Started in
    a scope of its own, as podman leaves its conmon in the cgroup of the caller, where a stop of
    bundle-ctl waited 90 s for it. The bundle's Claude folder is made first, as at the start of
    its container: a bundle built for a worker never started one. It runs client/prwatch.py for
    the PRs of the bundle, started again a minute after it ends, as no container of the bundle
    runs it.
    """
    values, own = get_paths(bundle_folder)
    repo_root = pathlib.Path(values["REPO_ROOT"])
    state_root = pathlib.Path(values.get("STATE_ROOT") or HOME / ".local" / "state")
    mounts = [
        (bundle_folder, "/workspace", "rw"),
        (get_transcripts(bundle), "/mirror/projects", "rw"),
        (own / "sessions", "/mirror/sessions", "rw"),
        (own / "file-history", "/mirror/file-history", "rw"),
        (HOME / ".claude" / "handoff" / bundle, "/mirror/handoff", "rw"),
        (state_root / "bundle-ctl" / "sock", "/run/bundle-ctl", "ro"),
        (state_root / "git-gate" / "sock", "/run/git-gate", "ro"),
        (REMOTE_RUNS, "/opt/remote-runs", "ro"),
        (run_folder(bundle), "/run/standin", "rw"),
        (HERE / "client", "/opt/bundle-ctl", "ro"),
    ]
    admin = HERE.parent / "devcontainer" / "worktree-admin.py"
    subprocess.run([sys.executable, str(admin), str(bundle_folder)], check=True)
    config = HERE.parent / "devcontainer" / "claude-config.py"
    subprocess.run([sys.executable, str(config), bundle_folder.name, "--bundle"], check=True)
    transcripts = HERE.parent / "devcontainer" / "transcripts.py"
    subprocess.run([sys.executable, str(transcripts), bundle, str(bundle_folder)], check=True)
    for repo in REPOS:
        git_dir = repo_root / repo / ".git"
        if git_dir.is_dir():
            mounts.append((git_dir, str(git_dir), "ro"))
            mounts += [(git_dir / name, str(git_dir / name), "rw") for name in GIT_WRITABLE]
            own = git_dir / "worktrees" / bundle_folder.name
            mounts.append((own, str(own), "rw"))
    argv = [
        "podman",
        "run",
        "-d",
        "--rm",
        f"--name={standin_name(bundle)}",
        "--userns=keep-id",
        "--network=devnet",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory=512m",
        "--pids-limit=512",
        "--workdir=/",
        f"--label=remote-runs.folder={bundle_folder}",
        f"--label=remote-runs.worker={worker}",
        "-e",
        f"STANDIN_BUNDLE={bundle}",
        "-e",
        f"STANDIN_REPO_ROOT={repo_root}",
        "-e",
        f"STANDIN_SESSION={session}",
        "-e",
        f"ODOO_PROXY_HOST={bundle}",
        "-e",
        "SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt",
        "--add-host=gmail.googleapis.com:10.89.255.13",
        "--add-host=api.github.com:10.89.255.10",
        "-v",
        f"{HOME / '.config' / 'gateway-ca' / 'ca-certificates.crt'}:/etc/ssl/certs/ca-certificates.crt:ro",
    ]
    for source, target, mode in mounts:
        if not pathlib.Path(source).exists():
            pathlib.Path(source).mkdir(parents=True)
        argv += ["-v", f"{source}:{target}:{mode}"]
    subprocess.run(["podman", "rm", "-f", standin_name(bundle)], capture_output=True, check=False)
    scope = ["systemd-run", "--user", "--scope", "--collect", "--quiet"]
    subprocess.run(
        [*scope, *argv, STANDIN_IMAGE, "sh", "-c", WATCH], capture_output=True, check=True
    )


def in_standin(bundle, verb, data=b"", check=True):
    command = [
        "podman",
        "exec",
        "-i",
        standin_name(bundle),
        "python3",
        "-I",
        "/opt/remote-runs/standin/standin.py",
        verb,
    ]
    return subprocess.run(command, input=data, capture_output=True, check=check)


def type_keys(bundle, keys):
    """Keys typed in the claude of the bundle's job, as those of an attached window: why the
    stand-in did not take them, None once it did."""
    order = json.dumps({"op": "type", "text": keys}).encode() + b"\n"
    done = in_standin(bundle, "order", order, check=False)
    if done.returncode == 0:
        return None
    lines = done.stderr.decode(errors="replace").strip().splitlines()
    return (lines or [f"exit {done.returncode}"])[-1][:200]


def prepare_review_mirrors(bundle, repos, recovering):
    """Preserve any previous job's recovery commits before a fresh job can publish refs."""
    if recovering:
        return "recovery"
    if not upstream.BUNDLE_NAME.fullmatch(bundle) or any(repo not in REPOS for repo in repos):
        raise ValueError("Invalid bundle or repository for worker mirrors")
    repo_root = get_values()["REPO_ROOT"]
    starts = {}
    for repo in repos:
        prefix = ["podman", "exec", "-i", standin_name(bundle), *upstream.GIT,
                  "--git-dir", f"{repo_root}/{repo}/.git"]
        ref = f"refs/remote-runs/{bundle}/{repo}/{bundle}"
        spec = repos[repo]
        head = spec["head"] if spec["branch"] == bundle else None
        if head is not None and not re.fullmatch(r"[a-f0-9]{40}", head):
            raise ValueError(f"Invalid starting head for {repo}")
        found = subprocess.run([*prefix, "for-each-ref", "--format=%(objectname) %(refname)", ref],
                               capture_output=True, check=True, text=True)
        old = None
        for line in found.stdout.splitlines():
            sha, name = line.split()
            if name == ref:
                if not re.fullmatch(r"[a-f0-9]{40}", sha):
                    raise ValueError(f"Cannot read the previous worker mirror for {repo}")
                old = sha
        starts[repo] = head
        if old:
            recovery = f"refs/remote-runs-recovery/{bundle}/{repo}/{old}"
            subprocess.run([*prefix, "update-ref", "--no-deref", "--stdin"], check=True,
                           input=f"update {recovery} {old}\ndelete {ref} {old}\n",
                           text=True, capture_output=True)
    return starts


def start(log, bundle, bundle_folder, worker, workers, base, session, resume, env=None):
    """Start the agent of the bundle on WORKER, its task in `.agent/task.md`. Raise on a failure
    before the job started: the queue then starts it here. After a job that was lost, the agent
    goes on from the worker's tree (`.agent/remote-lost`), which the laptop never got back. ENV
    is that of the fetch of its base here, with the SSH agent of the session, None for no fetch
    (GitHub out of reach: each fetch would wait on git-gate a minute).
    """
    agent = get_agent(bundle_folder)
    log.write(f"starting the agent of {bundle} on {worker}\n")
    touch(agent / "remote-starting")
    dummy = f"sk-ant-oat01-rr-{secrets.token_urlsafe(36)}"
    named = DUMMIES / hashlib.sha256(dummy.encode()).hexdigest()
    answer = {}
    forget_records(bundle_folder, session)
    try:
        start_standin(bundle, bundle_folder, worker, session)
        haves = {
            repo: ssh(workers, worker, "have", bundle, repo)
            for repo in REPOS
            if (bundle_folder / repo / ".git").exists()
        }
        for repo in haves if env is not None else ():
            if get_base_for_repo(base, repo) == base and (
                error := upstream.fetch_base(repo, base, env)
            ):
                log.write(f"{repo}: no fetch of {base} here, the worker may refuse it: {error}\n")
        heads = {repo: upstream.read_heads(repo).get(base) for repo in haves}
        task = read(agent / "task.md")[:65536]
        order = {
            "repos": haves,
            "base": base,
            "session": session,
            "resume": resume,
            "heads": heads,
            "task": task,
        }
        packed = in_standin(bundle, "pack", json.dumps(order).encode(), check=False)
        if packed.returncode:
            raise RuntimeError(packed.stderr.decode().strip()[-500:])
        files = {}
        with tarfile.open(fileobj=io.BytesIO(packed.stdout)) as tar:
            for member in tar:
                files[member.name] = tar.extractfile(member).read()
        repos = json.loads(files.pop("spec.json"))
        for name, data in files.items():
            ssh(workers, worker, "agent-put", bundle, name, data=data)
        take_notes(bundle, bundle_folder)
        taken = time.time()
        parts = {
            "config": build_config(bundle_folder),
            "claude": find_claude(bundle_folder),
            "ca": HOME / ".config" / "gateway-ca" / "ca-certificates.crt",
        }
        keep_base(bundle, bundle_folder, parts["config"], taken)
        ruff = find_binary(bundle_folder, "charliermarsh.ruff-*/bundled/libs/bin/ruff")
        if ruff:
            parts["ruff"] = ruff
        shas = {}
        for name, value in parts.items():
            data = value if isinstance(value, bytes) else read_part(value)
            shas[name] = (hashlib.sha256(data).hexdigest(), data)
        spec = {
            "session": session,
            "resume": resume,
            "keep": (agent / "remote-lost").exists(),
            "task": task,
            "model": read(agent / "model") or "opus",
            "effort": read(agent / "effort") or "medium",
            "mode": read(agent / "mode") or "auto",
            "config": shas["config"][0],
            "claude": shas["claude"][0],
            "ca": shas["ca"][0],
            "dummy": dummy,
            "name": bundle,
            "repos": repos,
            "in": sorted(files),
            "env": get_env(bundle),
        }
        if ruff:
            spec["ruff"] = shas["ruff"][0]
        DUMMIES.mkdir(parents=True, exist_ok=True)
        named.write_text(f"{bundle}\n")
        answer = ssh(workers, worker, "agent", bundle, data=json.dumps(spec).encode())
        for sha in answer.get("missing", []):
            name = next(name for name, (each, _) in shas.items() if each == sha)
            log.write(f"sending the {name} part to {worker}\n")
            ssh(workers, worker, "part", bundle, sha, data=shas[name][1], timeout=3600)
        if "missing" in answer:
            answer = ssh(workers, worker, "agent", bundle, data=json.dumps(spec).encode())
        if "job" not in answer:
            raise RuntimeError(answer.get("refused") or answer)
        remote = {
            "worker": worker,
            "job": answer["job"],
            "review_starts": prepare_review_mirrors(bundle, repos, spec["keep"]),
            "started": time.time(),
            "dummy": named.name,
            "session": session,
        }
        (run_folder(bundle) / "ended").unlink(missing_ok=True)
        write(agent / "remote.json", json.dumps(remote) + "\n")
        keep_record(bundle, remote)
    except Exception:
        if "job" in answer:
            subprocess.run(
                workers.ssh(worker, "cancel", bundle, answer["job"]),
                capture_output=True,
                check=False,
                timeout=60,
            )
        named.unlink(missing_ok=True)
        subprocess.run(
            ["podman", "rm", "-f", standin_name(bundle)], capture_output=True, check=False
        )
        raise
    finally:
        (agent / "remote-starting").unlink(missing_ok=True)
    write(agent / "where", f"worker:{worker}\n")
    (agent / "run.lock").mkdir(exist_ok=True)
    open_tunnel(bundle, remote, workers)
    log.write(f"the agent of {bundle} runs on {worker}, job {answer['job']}\n")


def drop_start(bundle):
    """What a start that died before it wrote remote.json left: its stand-in, and its dummy
    login, which only that start knew (2026-11-02 and 11-03: restarts of the daemon left
    stand-ins for 25 hours)."""
    subprocess.run(["podman", "rm", "-f", standin_name(bundle)], capture_output=True, check=False)
    for named in DUMMIES.glob("*"):
        if read(named) == bundle:
            named.unlink(missing_ok=True)


def get_env(bundle):
    """The environment of a bundle the job takes: the containerEnv of the generated config, but
    what the worker sets, and the bundle in ODOO_PROXY_HOST, as firefox-tabs and serve-for-seb
    read it.
    """
    # ODOO_PROXY_HOST is ${localWorkspaceFolderBasename} in the config, for Dev Containers to fill.
    kept = {"ODOO_PROXY_HOST": bundle}
    try:
        root = pathlib.Path(get_values()["WORKTREE_ROOT"])
        lines = (root / ".devcontainer" / "devcontainer.json").read_text().splitlines()
        config = json.loads("\n".join(line for line in lines if line[:2] != "//"))
    except (OSError, ValueError, KeyError):
        return kept
    for name, value in (config.get("containerEnv") or {}).items():
        fixed = (
            "PROXY",
            "CLAUDE_CONFIG_DIR",
            "HOME",
            "PG",
            "SSL_CERT",
            "REQUESTS_CA",
            "EGRESS",
            "GIT_SSH",
            "AGENT_",
            "LD_",
            "PYTHONPYCACHE",
        )
        if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name) and not any(part in name for part in fixed):
            kept[name] = str(value)[:4096]
    if "BUNDLE_CTL_CLIENT" in kept:
        kept["BUNDLE_CTL_CLIENT"] = JOB_CLIENT
    return dict(list(kept.items())[:64])


def tunnel_unit(bundle):
    return f"rr-tunnel-{bundle}.scope"


def open_tunnel(bundle, remote, workers):
    """`ssh ... tunnel` and the stand-in's end, joined by pair.py in a scope of their own: a
    restart of bundle-ctl cuts no tunnel.
    """
    ssh_argv = workers.ssh(remote["worker"], "tunnel", bundle, remote["job"])
    standin = [
        "podman",
        "exec",
        "-i",
        standin_name(bundle),
        "python3",
        "-I",
        "/opt/remote-runs/standin/standin.py",
        "tunnel",
    ]
    subprocess.run(
        ["systemctl", "--user", "reset-failed", tunnel_unit(bundle)],
        capture_output=True,
        check=False,
    )
    subprocess.Popen(
        [
            "systemd-run",
            "--user",
            "--scope",
            "--quiet",
            f"--unit={tunnel_unit(bundle)}",
            sys.executable,
            str(REMOTE_RUNS / "standin" / "pair.py"),
            *ssh_argv,
            "--",
            *standin,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def is_tunnel_up(bundle):
    done = subprocess.run(
        ["systemctl", "--user", "is-active", tunnel_unit(bundle)],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip() in ("active", "activating")


def read_ended(bundle):
    """How the job ended, as the stand-in wrote it. An exec in the stand-in writes that folder
    too: a link, a FIFO or a file over MAX_ENDED gives None."""
    text = read_text(run_folder(bundle) / "ended", MAX_ENDED)
    try:
        ended = json.loads(text) if text is not None else None
    except ValueError:
        return None
    return ended if type(ended) is dict else None


def is_standin_up(bundle):
    done = subprocess.run(
        ["podman", "container", "exists", standin_name(bundle)], capture_output=True, check=False
    )
    return done.returncode == 0


def keep(bundle, bundle_folder, workers):
    """One pass of the daemon on a remote agent: its tunnel (and its stand-in) up, or its end
    once its job ended. Returns (a line for the journal or None, whether its job was lost).
    """
    remote = read_remote(bundle_folder)
    if remote is None:
        return None, False
    take_notes(bundle, bundle_folder)
    agent = get_agent(bundle_folder)
    ended = read_ended(bundle)
    if ended is not None:
        return finish(bundle, bundle_folder, ended)
    up = is_tunnel_up(bundle)
    if up and (agent / "remote-ending").exists() and end(bundle, bundle_folder):
        return f"{bundle}: its stop goes again to {remote['worker']}", False
    if up or time.time() - remote.get("tunnel", 0) < PAIR_RETRY:
        return None, False
    if not workers.is_up(remote["worker"]):
        workers.ask(remote["worker"])
        if not (agent / "remote-down").exists():
            write(agent / "remote-down", time.strftime("%H:%M") + "\n")
        return None, False
    remote["tunnel"] = time.time()
    write(agent / "remote.json", json.dumps(remote) + "\n")
    keep_record(bundle, remote)
    if not is_standin_up(bundle):
        start_standin(bundle, bundle_folder, remote["worker"], remote.get("session", ""))
    open_tunnel(bundle, remote, workers)
    (agent / "remote-down").unlink(missing_ok=True)
    return f"{bundle}: its tunnel to {remote['worker']} opened again", False


def finish(bundle, bundle_folder, end):
    """The job ended. When it sent its end (`remote-ended`), its work tree is written here; when
    it was lost, its tree stays on the worker, where its next start goes on from it. Once per
    bundle, whoever calls first. Returns (a line for the journal, whether the job was lost).
    """
    with finishing.setdefault(bundle, threading.Lock()):
        remote = read_remote(bundle_folder)
        if remote is None:
            return None, False
        take_notes(bundle, bundle_folder)
        agent = get_agent(bundle_folder)
        sent_end = (agent / "remote-ended").exists()
        line = f"{bundle}: its agent on {remote['worker']} ended ({end.get('reason') or end.get('exit')})"
        lost = not sent_end
        if sent_end:
            back = in_standin(bundle, "back", check=False)
            if back.returncode == 0:
                line += ", its work tree is back"
                (agent / "remote-lost").unlink(missing_ok=True)
                shutil.rmtree(agent / "remote-back", ignore_errors=True)
            else:
                # One line of printable characters: the stand-in prints names of the bundle.
                why = "".join(char for char in " ".join(back.stderr.decode().split()) if char.isprintable())[-300:]
                line += f", its work tree stays in .agent/remote-back: {why}"
                write(agent / "remote-conflict", why + "\n")
                write(agent / "where", "local\n")
        else:
            losses = int(read(agent / "remote-lost") or 0) + 1
            transcript = get_transcripts(bundle) / f"{remote.get('session')}.jsonl"
            if transcript.is_file() and losses < MAX_LOSSES:
                line += ", lost: its next start goes on from its tree on the worker"
                write(agent / "remote-lost", f"{losses}\n")
            else:
                line += ", lost again or before claude started: its next start is here"
                (agent / "remote-lost").unlink(missing_ok=True)
                write(agent / "where", "local\n")
        subprocess.run(
            ["systemctl", "--user", "stop", tunnel_unit(bundle)], capture_output=True, check=False
        )
        subprocess.run(
            ["podman", "rm", "-f", standin_name(bundle)], capture_output=True, check=False
        )
        if remote.get("dummy"):
            (DUMMIES / remote["dummy"]).unlink(missing_ok=True)
        record_path(bundle).unlink(missing_ok=True)
        moved = (agent / "remote-moving").exists()
        for name in (
            "remote.json",
            "remote-ended",
            "remote-moving",
            "remote-sent.json",
            "remote-down",
            "remote-ending",
            "remote-typed",
        ):
            (agent / name).unlink(missing_ok=True)
        for path in run_folder(bundle).glob("*"):
            try:
                regular = stat.S_ISREG(path.lstat().st_mode)
            except OSError:
                continue
            if regular and not path.name.endswith((".sock", ".log")):
                path.unlink(missing_ok=True)
        if moved and sent_end:
            write(agent / "where", "local\n")
        return line, lost


def end(bundle, bundle_folder):
    """An agent that gave its verdict: claude stops and its work tree comes back, as for a move
    back, but its next task goes to the same worker. keep() asks again every STOP_AGAIN while the
    tunnel is up, until the job ends: an order sent while it was down is lost.
    """
    agent = get_agent(bundle_folder)
    if time.time() - get_mtime(agent / "remote-ending") < STOP_AGAIN:
        return None
    touch(agent / "remote-ending")
    in_standin(bundle, "order", json.dumps({"op": "stop"}).encode() + b"\n", check=False)
    return f"{bundle}: its agent gave its verdict, it stops on its worker"


def move_back(log, bundle, bundle_folder, workers):
    """Bring the agent here: claude stops once idle or in a tool call, its work tree comes back,
    then the caller starts its terminal on the same session. Whatever the job does, it is
    cancelled after STOP_WAIT.
    """
    remote = read_remote(bundle_folder)
    if remote is None:
        raise RuntimeError(f"the agent of {bundle} is not remote")
    log.write(f"bringing the agent of {bundle} back from {remote['worker']}\n")
    touch(get_agent(bundle_folder) / "remote-moving")
    in_standin(bundle, "order", json.dumps({"op": "stop"}).encode() + b"\n", check=False)
    deadline = time.time() + STOP_WAIT
    cancelled = False
    while True:
        ended = read_ended(bundle)
        if ended is not None:
            line, _lost = finish(bundle, bundle_folder, ended)
            return line or f"{bundle}: its agent ended meanwhile"
        if time.time() > deadline and not cancelled:
            cancelled = True
            try:
                ssh(workers, remote["worker"], "cancel", bundle, remote["job"], timeout=60)
            except (RuntimeError, subprocess.TimeoutExpired) as error:
                log.write(f"cancel on {remote['worker']}: {error}\n")
        if time.time() > deadline + 120:
            line, _lost = finish(bundle, bundle_folder, {"reason": "cancelled"})
            return line or f"{bundle}: its agent ended meanwhile"
        time.sleep(2)


def read(path):
    """A file of an `.agent/` folder, or of the state of the daemon, "" when it is no regular file
    of MAX_READ at most: the bundle writes the first (security check 11-03, G1)."""
    return read_text(pathlib.Path(path), MAX_READ) or ""


def write(path, text):
    """Write a file whole, through a temporary file that replaces a link a bundle left there."""
    temporary = pathlib.Path(f"{path}.tmp")
    write_text(temporary, text)
    os.replace(temporary, path)

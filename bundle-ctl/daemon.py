#!/usr/bin/env python3
"""Answer the bundle requests of the dev containers, on a unix socket every bundle container mounts.

    systemctl --user start bundle-ctl
    curl --unix-socket ~/.local/state/bundle-ctl/sock/ctl.sock http://bundle-ctl/whoami

A container reaches neither the host network nor podman, so this is its one way to the host, with
fixed verbs. The caller is the bundle whose container runs the connecting process, read from the
kernel and never from the request.
"""

from concurrent.futures import ThreadPoolExecutor
import contextlib
import datetime
import difflib
import glob
import hashlib
import http.server
import importlib.util
import json
import math
import os
import pathlib
import re
import secrets
import select
import shutil
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import urllib.request
import uuid

import ready_review
import native_handoff

HERE = pathlib.Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from agents import (  # noqa: E402
    DEFAULT_GEMINI_MODEL,
    EFFORTS,
    GEMINI_MODELS,
    LAUNCH_GRACE,
    MODELS,
    OPS,
    PROJECTS,
    PROVIDERS,
    SESSION_ID,
    STATE,
    STATE_FILE,
    TRANSCRIPTS,
    format_time,
    get_agent,
    get_agent_folder,
    get_boot,
    get_bundle_container,
    get_context,
    get_last_text,
    get_mtime,
    get_own_transcript,
    get_projects,
    get_resume,
    get_session_records,
    get_session_status,
    get_transcript,
    get_holders,
    get_window_notes,
    get_window_pids,
    has_window,
    infer_provider,
    is_agent_running,
    is_host_process,
    is_watched,
    model_for_provider,
    open_unlinked,
    WINDOW_SCRIPTS,
    read_provider,
    read_stat,
    read_state,
    read_text,
    reads_told,
    touch,
    write_provider,
    write_text,
    write_window_note,
)
from branch_status import (  # noqa: E402
    GIT,
    PR_URL,
    get_github_repo,
    get_local_branches,
    get_open_bundle_folders,
    get_pr,
    get_status,
    git,
    has_write_tree,
)
from commands import (  # noqa: E402
    BUNDLE_NAME,
    MADE,
    drop_stale_containers,
    get_base_for_repo,
    get_base_from_bundle_name,
    get_bundle_name_from_base_and_name,
    get_remote_dev_ref,
    get_remote_dev_repo,
    get_remote_ref,
    get_repo_folder,
    get_repos,
    get_sticky_bundles,
    get_worktree_bundle_folder,
    get_worktree_bundle_repo_folder,
    get_worktree_container_folder,
    is_bundle_worktree,
)
from config import (  # noqa: E402
    BUNDLE_DB_CONTAINER,
    BUNDLE_SUFFIX,
    CLAUDE_CONFIG_CONTAINER,
    EXTENSIONS_CONTAINER,
    HOST_BOX,
    STICKY_BUNDLES,
    WORKTREE_CONTAINER,
    node_modules_key,
)
from delete_bundle import DELETING, get_uncommitted  # noqa: E402
from utils import UtilsRunner  # noqa: E402

import cpulog  # noqa: E402
import cut  # noqa: E402
import outside  # noqa: E402
import remote_agent  # noqa: E402
import runs  # noqa: E402
import tab_groups  # noqa: E402
import workers  # noqa: E402


def load_config():
    """devcontainer/config.py, under another name than the scripts' own config module."""
    path = HERE.parent / "devcontainer" / "config.py"
    spec = importlib.util.spec_from_file_location("odoo_dev_config", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.load()


def deck_tool_path(tool, *parts):
    """Path to a Deck tool file under REPO_ROOT/deck/<tool>, falling back to REPO_ROOT/<tool>."""
    root = pathlib.Path(CONFIG["REPO_ROOT"])
    merged = root / "deck" / tool / pathlib.Path(*parts)
    return merged if merged.exists() else root / tool / pathlib.Path(*parts)


def load_held():
    """gateway-core/held.py, the requests hok lists for Seb's yes; None without gateway-core."""
    path = deck_tool_path("gateway-core", "held.py")
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("held", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_client(name, file):
    """A script of client/, whose file name may be no module name."""
    spec = importlib.util.spec_from_file_location(name, HERE / "client" / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CONFIG = load_config()
AFTER = re.compile(r"([01]?[0-9]|2[0-3]):[0-5][0-9]")
AGENT_CPU_STALL = 20
AGENT_GIGABYTES = 2
AGENT_RAMP = 10 * 60
AGENT_RAMP_GIGABYTES = 1
BARE_FOLDER = frozenset({".agent", ".claude", ".devcontainer", ".vscode", "odools.toml", "tasks"})
BRANCHES_TIMEOUT = 120
CARD_NAME = re.compile(r"[befgprt]?[0-9]{1,6}")
CONTAINER_ID = re.compile(r"/libpod-(?:payload-)?([0-9a-f]{64})")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
CPU_LOG = cpulog.CpuLog(get_worktree_container_folder())
DEFAULT_EFFORT = "medium"
DEFAULT_MODEL = "opus"
DELETE_WAIT = 100
DISK_STOP = float(
    os.environ.get("BUNDLE_CTL_DISK_STOP_GB") or CONFIG.get("BUNDLE_CTL_DISK_STOP_GB") or 30,
)
DISK_WARN = float(
    os.environ.get("BUNDLE_CTL_DISK_WARN_GB") or CONFIG.get("BUNDLE_CTL_DISK_WARN_GB") or 60,
)
DISK_WARNED = STATE / "disk-warned"
DONE_WORD = re.compile(r"[a-z0-9-]{1,20}")
FETCH_TIMEOUT = 60
FOLDERS_KEPT = 60
FOLDERS_RETRY = 15
FREE_AFTER = 5 * 60
FRESH_OVER = 150_000
FRESH_REPORT = 8 * 1024
FRESH_START = (
    "The last session of this bundle gave its verdict with {tokens}k tokens of context, so this"
    " task starts a new session. Its last report:\n\n{report}\n\nIts whole conversation is"
    " ~/.claude/projects/-workspace/{session}.jsonl: grep it when you need why something was done"
    " or what was tried, never read it whole.\n\nThe task:\n\n{task}"
)
GITHUB_ASK = 600
GITHUB_MUX = pathlib.Path.home() / ".local" / "state" / "ssh-github-mux"
GITHUB_OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
GO_ON = "Continue from where you left off."
HELD = load_held()
HELD_DIR = STATE / "held"
FREE_DISK_HELD = STATE / "free-disk-held"
DECK_DIR = STATE / "deck"
DIALOGS_DIR = STATE / "dialogs"
DIALOG_ESCAPE_AGAIN = 60
DIALOG_EVERY = 5
DIALOG_SIZES = {"header": 60, "question": 2000, "label": 200, "description": 600}
DIALOG_CODE = {"lines": 80, "width": 300}
OPS_HOME = "/home/vscode"
DIALOG_READ = {
    "around": 5,
    "lines": 40,
    "references": 3,
    "size": 2 * 1024 * 1024,
    "paths": 16,
    "seconds": 8,
    "rest": 60,
}
CODE_REFERENCE = re.compile(
    r"(?<![\w./~-])((?:~/|/)?[\w+-][\w.+-]*(?:/[\w.+-]+)*\.[A-Za-z][A-Za-z0-9]*)"
    r":([0-9]{1,6})(?:-([0-9]{1,6}))?"
)
FENCE = re.compile(r"\s*(`{3,}|~{3,})\s*([\w.+#-]*)[^`]*")
PULL_LINK = re.compile(
    r"https://github\.com/([\w.-]+/[\w.-]+)/pull/([0-9]{1,7})(?![0-9])(?:/files|/commits)?"
    r"(?:#(?:issuecomment-|discussion_r|pullrequestreview-|r)([0-9]{1,15})(?![0-9]))?",
    re.ASCII,
)
COMMENT_ID = re.compile(r"#(?:issuecomment-|discussion_r|pullrequestreview-)([0-9]{1,20})$")
DIALOG_COMMENTS = {
    "pulls": 2,
    "asked": 10,
    "seconds": 10,
    "rest": 60,
    "reads": 6,
    "kept": 120,
    "comments": 200,
    "replies": 50,
    "body": 4000,
    "lines": 300,
    "width": 1000,
    "hunk": 20,
    "total": 60000,
    "size": 256 * 1024,
}
PULL_COMMENTS = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    title
    comments(last: 100) { totalCount nodes { url createdAt body author { login } } }
    reviews(last: 100) { totalCount nodes { url submittedAt state body author { login } } }
    reviewThreads(last: 100) { totalCount nodes {
      isResolved isOutdated path line originalLine startLine originalStartLine
      comments(first: 50) { totalCount nodes {
        url createdAt body diffHunk author { login } pullRequestReview { url state }
      } }
    } }
  } }
}
"""
DIALOG_TAIL = 256 * 1024
PROMPT_CHUNK = 1024 * 1024
ESCAPE = "\x1b"
LAPTOP = "the laptop"
MAX_DIALOG_OPTIONS = 4
MAX_DIALOG_QUESTIONS = 4
MAX_PICK = 1000
PICK = re.compile(r"([0-9]+(?:\s*,\s*[0-9]+)*)(?:\s+(.*))?", re.DOTALL)
TOLD_DIR = STATE / "told"
PARENTS_DIR = STATE / "parents"
WATCH_DIR = STATE / "watch"
HELD_LETTER = "b"
TOOK_YOURS = "another container (took yours)"
HANDOFF = pathlib.Path.home() / ".claude" / "handoff"
HOK_KEPT = 5
HOK_TIME = 30
HOK_WAITING = deck_tool_path("host-ctl", "approve.py")
HOK_WORKER = HERE / "hok-waiting.py"
HOST = "host"
HOST_FOLDER = CONFIG.get("BUNDLE_CTL_HOST_FOLDER")
HOST_ONLY = {
    ("POST", "/switch-provider"),
    ("POST", "/answered"),
    ("POST", "/close"),
    ("POST", "/force-queue"),
    ("POST", "/prompt"),
    ("POST", "/reach"),
    ("POST", "/stop"),
    ("POST", "/tell"),
}
JOB_WAIT = 50
LIMIT_SOON = 10 * 60
LIVE_ELSEWHERE = (
    "its claude runs in a VS Code tab or a terminal of its own, which hok cannot type into"
)
LOGIN_BACK = (
    f"{GO_ON}\n\nThe main login is renewed: this session waited for it in the queue since"
    " {time}, as claude-switch held its requests meanwhile. Go on with what it stopped, and first"
    " check what changed meanwhile where your work depends on it (a PR: its threads, its head,"
    " its CI; its base)."
)
LOST_AFTER = 120
LOST_WAIT = 600
LOST_WHY = "as the laptop shut down or its desktop session ended"
MAX_AGENTS = int(
    os.environ.get("BUNDLE_CTL_MAX_AGENTS") or CONFIG.get("BUNDLE_CTL_MAX_AGENTS") or 8,
)
MAX_BODY = 64 * 1024
MAX_PRIORITY = 100
MAX_RELAUNCHES = 3
MAX_TASK = 32 * 1024
GITHUB_RAW = "https://raw.githubusercontent.com"
MAX_PACKAGE = 256 * 1024
MAX_TOLD = 2000
MAX_WIDTH = 400
NAME = re.compile(r"[a-z0-9](?:[a-z0-9.]|-(?!-)){0,79}")
NOT_BUILT = (
    "Nothing of this bundle is checked out yet: /workspace holds no worktree. The base repos are"
    f" read with `git --git-dir={os.path.dirname(get_repo_folder('odoo'))}/<repo>/.git` (show, log"
    " or grep at any ref), and a PR through gh. First see whether the task still needs doing, and"
    " whether reading is enough to do it: then do it and end here with your verdict. When it needs"
    " the code checked out or tests run, `bctl build` (Bash timeout 600000) builds the bundle in"
    " /workspace, and you go on."
)
OPS_OPEN = "ops-window-open"
OPS_TASK = "The agent of the bundle {bundle} sends this task, and Seb said yes to it in hok:\n\n"
HELD_TASK = "This task waited for Seb's yes in hok, which he gave:\n\n"
OUTSIDE_TASK = (
    "The agent of the bundle {bundle}, on a PR of an author outside odoo, sends this task: this"
    " bundle is marked outside too.\n\n"
)
PARENT_KEPT = 86400
PASTE_END = "\x1b[201~"
PASTE_START = "\x1b[200~"
PAUSE_WAIT = 120
PROC = pathlib.Path("/proc")
RECONNECTED = (
    f"{GO_ON}\n\nThe GitHub connection of the host is back: this session waited for it in the"
    " queue since {time}. Go on with what its outage stopped, and first check what changed"
    " meanwhile where your work depends on it (a PR: its threads, its head, its CI; its base)."
)
REMOTE_ENTER_AFTER = 2
REMOTE_GONE_AFTER = 120
RUN_MEMORY_WAIT = 600
GONE_UNUSED = 3600
GONE_EVERY = 900
REMOTE_LIST_EVERY = 10
REMOTE_STOP_GAP = 5
REMOTE_TOLD_EVERY = 1
REPORT_HEAD = 4096
REQUEUE_AFTER = (15, 30, 60, 120, 240)
RESTART_RETRY = 3600
RESTORE_KEY = "resume the agents a shutdown or a crash closed"
RESUMED = (
    f"{GO_ON}\n\nSeb closed your window and queued this session again at {{time}}: what you left"
    " running in the background (a PR watch, a server, a test) stopped with it. Before anything"
    " else, read again the skill files your task named, as they may have changed, and check what"
    " changed since your last turn where your work depends on it (a PR: its threads, its head, its"
    " CI; its base), as they say for a resume."
)
RESUMED_BUILD = (
    f"{GO_ON}\n\nYour `bctl build` of {{time}} found the disk of the host short, and this session"
    " waited in the queue for space since. The space is back: run `bctl build` again."
)
REVIEW_CHECK = 60
REVIEW_TRIES = 3
REVIEW_QUIET = 5 * 60
REVIEW_GO_ON = (
    "Your claude stopped before it sent the verdict of the independent review {id} of {author}."
    " Go on with the review, and end it with `bctl review-verdict {author} {id} agree --file FILE`"
    " or `challenge`."
)
REVIEW_LOST = (
    "The reviewer {reviewer} of your ready review {id} stopped {tries} times with no verdict."
    " Run `bctl review-ready` again for a new reviewer."
)
REVIEW_UNCHANGED = "Nothing changed: these revisions are those of review {id}, which {reviewer} has already."
REVIEW_CARRIED = "No reviewer: {line}. `bctl review-status` shows the verdict; push as after any agree."
REVIEW_ONCE = (
    "Run `bctl review-ready` again only once the commits are final: each new one replaces this review"
    " and stops its reviewer, which then starts over from scratch."
)
REVIEW_CLOSED = 60 * float(
    os.environ.get("BUNDLE_CTL_REVIEW_CLOSED_MINUTES")
    or CONFIG.get("BUNDLE_CTL_REVIEW_CLOSED_MINUTES")
    or 10,
)
REVIEW_IDLE = 86400 * float(
    os.environ.get("BUNDLE_CTL_REVIEW_IDLE_DAYS") or CONFIG.get("BUNDLE_CTL_REVIEW_IDLE_DAYS") or 2,
)
OWN_IDLE = 86400 * float(
    os.environ.get("BUNDLE_CTL_OWN_IDLE_DAYS") or CONFIG.get("BUNDLE_CTL_OWN_IDLE_DAYS") or 7,
)
RUN_CPUS = os.environ.get("BUNDLE_CTL_RUN_CPUS") or CONFIG.get("BUNDLE_CTL_RUN_CPUS")
RUN_MIN_FREE = float(
    os.environ.get("BUNDLE_CTL_RUN_MIN_FREE_GB") or CONFIG.get("BUNDLE_CTL_RUN_MIN_FREE_GB") or 4,
)
RUNS = runs.RunQueue(
    runs.get_pool(runs.read_cores(), RUN_CPUS),
    RUN_MIN_FREE,
    STATE / "runs.json",
)
WORKERS = workers.Workers(
    filter(None, (os.environ.get("BUNDLE_CTL_WORKERS") or CONFIG.get("BUNDLE_CTL_WORKERS") or "")
           .split(",")),
)
# `auto` keeps agents here until set: a first agent must run whole on a worker before.
REMOTE_AUTO = (
    os.environ.get("BUNDLE_CTL_REMOTE_AGENTS") or CONFIG.get("BUNDLE_CTL_REMOTE_AGENTS")
) == "auto"
SCRIPT_END = 500
UNCOMMITTED_SHOWN = 3
SESSION_VARIABLES = (
    "DBUS_SESSION_BUS_ADDRESS",
    "DISPLAY",
    "SSH_AUTH_SOCK",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
)
SOCKET = STATE / "sock" / "ctl.sock"
START_CHECK = 10
STATUS_FRESH = 30
SWITCH_STATUS = remote_agent.DUMMIES.parent / "status.json"
SWITCH_LOGIN = SWITCH_STATUS.parent.with_name("claude-switch-login") / ".credentials.json"
# A task that waits for the main login starts once it lives longer than this: claude-switch-renew
# renews it 4 minutes before it expires (CLAUDE_SWITCH_RENEW_BEFORE, 1 to 5 minutes).
LOGIN_BEFORE = 240
TERMINAL_CODE = [
    HERE / "agent-terminal.py",
    HERE / "agent-tmux.py",
    HERE / "tmux.conf",
    *(SCRIPTS / f"{name}.py" for name in ("agents", "commands", "config", "tab_groups")),
]
TERMINAL_FILES = (
    "agy-conversation",
    "agy-status",
    "container",
    "mode",
    "pr-events",
    "prwatch.json",
    "prwatch.lock",
    "prwatch.log",
    "terminal",
)
PRWATCH = load_client("prwatch", "prwatch.py")
TITLE = load_client("title", "window-title.py")
VERDICT = re.compile(
    r"(pushed:|ready to push|needs seb:|stays a draft:|blocked:|nothing to do:)[\s`*_]*"
    r"([0-9a-f]{7,40}\b)?",
    re.IGNORECASE,
)
VERDICTS = {
    "blocked": "blocked",
    "needs seb": "needs Seb",
    "nothing to do": "nothing to do",
    "pushed": "pushed",
    "ready to push": "ready to push",
    "stays a draft": "stays a draft",
}
WAIT_LIMITS = (
    ("a manual resume", None),
    ("its time, ", None),
    ("the task queued before it", None),
    ("a desktop session", None),
    ("the GitHub connection of the host", 4 * 3600),
    ("the previous agent of the bundle to end", 4 * 3600),
    ("the end of its agent on its worker", 2 * 3600),
    ("the verdict of its agent on ", 2 * 3600),
    ("a place for an agent", 2 * 3600),
    ("its container here to stop", 2 * 3600),
    ("disk space", 2 * 3600),
    ("a slot", 2 * 3600),
    ("memory on the host", 2 * 3600),
    ("the CPU of the host", 2 * 3600),
    ("its window to close", 3600),
    ("the previous agent of the bundle to be idle", 3600),
    ("its agent on ", 3600),
    ("the answer to the question of ", None),
    ("the main login", 1800),
    ("the agent of ", 1800),
    ("the link to ", 1800),
    ("the terminal of the previous agent of the bundle to close", 900),
    ("the deletion of its checkout", 900),
    ("its build here, then a worker", 900),
    ("the build of ", 900),
)
WAIT_LIMIT = 3600
WATCH_EXPIRY = 8 * 86400
WATCH_KEPT = 3600
WINDOW_CLOSE_WAIT = 30

bundle_locks = {}
moving_back = set()
building_for_worker = set()
dialogs_missing = {}
workers_late = {}
pulls_read = {}
pulls_reads = []
github_late = [-math.inf]
remote_stops = {}
missing_agents = {}
orphans = {}
brought_back = set()
kept_gone = set()
stopping_reviewers = set()
stale_starts = set()
bundle_rows = {"read": float("-inf"), "rows": []}
folder_by_container = {}
FOLDER_LABELS = (
    '{{index .Config.Labels "devcontainer.local_folder"}}\t'
    '{{index .Config.Labels "remote-runs.folder"}}'
)
git_statuses = {}
jobs = {}
limit_requeues = {"switch": None, "agents": set()}
package_heads = {}
restarted = {}
ops_lock = threading.Lock()
parents_lock = threading.Lock()
watch_lock = threading.Lock()
state_lock = threading.Lock()
status_lock = threading.Lock()
work_lock = threading.Lock()


class Refused(Exception):
    """A request that is valid but cannot run now, answered with a 409."""


def get_container_folder(container_id):
    """The bundle folder of a container, and whether it is the stand-in of a remote agent
    (remote-runs README, "Agents"), which carries the folder in a label of its own.
    """
    if container_id not in folder_by_container:
        res = subprocess.run(
            [
                "podman",
                "inspect",
                "--format",
                FOLDER_LABELS,
                container_id,
            ],
            capture_output=True,
            check=False,
            text=True,
        )
        if res.returncode:
            return "", False
        folder, _, remote = res.stdout.strip("\n").partition("\t")
        folder_by_container[container_id] = (folder or remote, bool(remote and not folder))
    return folder_by_container[container_id]


def is_standin(connection):
    """Whether the peer process runs in the stand-in of a remote agent."""
    match = CONTAINER_ID.search(read_cgroup(connection) or "")
    return bool(match) and get_container_folder(match[1])[1]


def read_cgroup(connection):
    """The cgroup of the peer process, None when that process is gone."""
    pid, _uid, _gid = struct.unpack(
        "3i",
        connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")),
    )
    try:
        return pathlib.Path(f"/proc/{pid}/cgroup").read_text()
    except OSError:
        return None


def is_in_container(connection):
    """Whether the peer process runs in a container, the one of HOST_FOLDER included."""
    return "libpod" in (read_cgroup(connection) or "libpod")


def identify(connection):
    """The bundle of the container running the peer process, HOST, or None when refused."""
    cgroup = read_cgroup(connection)
    if cgroup is None:
        return None
    if "libpod" not in cgroup:
        return HOST
    match = CONTAINER_ID.search(cgroup)
    folder = match and get_container_folder(match[1])[0]
    if folder and folder == HOST_FOLDER:
        return HOST
    bundle = os.path.basename(folder or "")
    if not bundle or folder != get_worktree_bundle_folder(bundle):
        return None
    return bundle


def whoami(caller, query, body):
    if caller == HOST:
        return 200, {"caller": HOST}
    return 200, {
        "base": get_base_from_bundle_name(caller),
        "bundle": caller,
        "caller": caller,
        "parent": read_text(get_agent_folder(caller) / "parent"),
    }


def branches(caller, query, body):
    command = [sys.executable, str(SCRIPTS / "branch_status.py")]
    env = dict(os.environ)
    table = query.get("format") == ["table"]
    if table:
        width = min(max(int(query.get("width", [MAX_WIDTH])[0]), 40), MAX_WIDTH)
        env.pop("NO_COLOR", None)
        env.update(COLUMNS=str(width), FORCE_COLOR="1", TTY_INTERACTIVE="0")
    else:
        command.append("--json")
    try:
        res = subprocess.run(
            command,
            capture_output=True,
            check=False,
            cwd=SCRIPTS,
            env=env,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=BRANCHES_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise Refused(f"branch_status.py took over {BRANCHES_TIMEOUT}s") from None
    if res.returncode:
        raise Refused(f"branch_status.py exited with {res.returncode}: {res.stderr[-500:].strip()}")
    if table:
        return 200, {"table": res.stdout}
    answer = json.loads(res.stdout)
    answer["bundles"] = [hide_row(caller, row) for row in answer.get("bundles", [])]
    return 200, answer


def status(caller, query, body):
    """The bundles as read in the last STATUS_FRESH seconds: agents and the helper of
    firefox-gateway poll this, and each read lists the branches of every repo.
    """
    with status_lock:
        if time.monotonic() - bundle_rows["read"] > STATUS_FRESH:
            bundle_rows.update(rows=list_bundles(), read=time.monotonic())
        rows = bundle_rows["rows"]
    with state_lock:
        state = read_state()
    return 200, {
        "agents": count_agents(get_open_windows()),
        "bundles": [hide_row(caller, row) for row in rows],
        "max_agents": MAX_AGENTS,
        "queue": hide_queue(caller, describe_queue(state)),
        "runs": RUNS.describe(),
    }


def may_read(caller, bundle, parent=None):
    """Whether the caller reads the texts of a bundle's agent, its task and its report: the host,
    that bundle, or the one that queued its task (security check 11-03, B18). `parent` is the
    one a queued task names, else the note of the host (read_parent): a bundle writes its own
    .agent/parent."""
    if caller in (HOST, bundle):
        return True
    return caller == (parent if parent is not None else read_parent(bundle).get("parent"))


def hide_row(caller, row):
    """A row of GET /status as the caller may read it: no task, no report and no parent of another
    bundle (security check 11-05, B102)."""
    agent = row.get("agent")
    if not agent or may_read(caller, row["bundle"]):
        return row
    agent = {key: value for key, value in agent.items() if key != "task"}
    return {**row, "agent": {**agent, "result": "", "parent": None}}


def hide_queue(caller, queue):
    """The queue as the caller may read it: no task text, session or parent of another bundle."""
    return [
        item
        if may_read(caller, item["bundle"], item["parent"])
        else {**item, "task": None, "session": None, "parent": None}
        for item in queue
    ]


def read_base_heads(repo, refs):
    """{ref: its commit} of these refs of repo, from one git call: a missing ref is left out."""
    out = git(repo, "for-each-ref", "--format=%(refname) %(objectname)", *refs) or ""
    return dict(line.split(" ") for line in out.splitlines())


def read_statuses(executor, heads, write_tree):
    """The status of each (repo, bundle) of heads, which maps them to their branch commit. On the
    host each git call starts a host-box, so git reads a status again only when the branch or its
    base moved."""
    base_refs = {
        (repo, bundle): get_remote_ref(
            get_base_for_repo(get_base_from_bundle_name(bundle), repo),
            repo,
        )
        for repo, bundle in heads
    }
    repos = sorted({repo for repo, _bundle in heads})
    refs = [{ref for (other, _bundle), ref in base_refs.items() if other == repo} for repo in repos]
    base_heads = dict(zip(repos, executor.map(read_base_heads, repos, refs)))
    keys = {pair: (head, base_heads[pair[0]].get(base_refs[pair])) for pair, head in heads.items()}
    moved = [pair for pair in heads if git_statuses.get(pair, (None,))[0] != keys[pair]]
    for pair, said in zip(moved, executor.map(lambda pair: get_status(*pair, write_tree), moved)):
        git_statuses[pair] = (keys[pair], said)
    for pair in set(git_statuses) - set(heads):
        del git_statuses[pair]
    return {pair: git_statuses[pair][1] for pair in heads}


def list_bundles():
    repos = [repo for repo in get_repos() if os.path.isdir(get_repo_folder(repo))]
    write_tree = has_write_tree()
    repos_by_bundle = {}
    dates = {}
    heads = {}
    with ThreadPoolExecutor() as executor:
        for repo, branches in zip(repos, executor.map(get_local_branches, repos)):
            for branch, date, head, _in_worktree in branches:
                if branch not in get_sticky_bundles(repo):
                    repos_by_bundle.setdefault(branch, []).append(repo)
                    heads[repo, branch] = head
                    reflog = f"{get_repo_folder(repo)}/.git/logs/{get_remote_dev_ref(branch, repo)}"
                    pushed = get_mtime(pathlib.Path(reflog)) or 0
                    dates[branch] = max(dates.get(branch, 0), date, pushed)
        open_future = executor.submit(read_open_folders)
        statuses = read_statuses(executor, heads, write_tree)
        open_folders = open_future.result()
    with state_lock:
        state = read_state()
    now = time.time()
    rows = []
    for bundle, names in sorted(repos_by_bundle.items()):
        folder = get_worktree_bundle_folder(bundle)
        is_open = folder in open_folders
        opening = now - state["launches"].get(bundle, 0) < LAUNCH_GRACE
        remote = remote_agent.is_remote(pathlib.Path(folder))
        agent = get_agent(bundle, dates[bundle], is_open or opening or remote)
        if agent and agent["state"] in ("done", "stopped"):
            agent["task"] = read_text(get_agent_folder(bundle) / "task.md")
        if agent and (remote := remote_agent.read_remote(pathlib.Path(folder))):
            agent["where"] = remote["worker"]
        rows.append(
            {
                "agent": agent,
                "base": get_base_from_bundle_name(bundle),
                "bundle": bundle,
                "folder": os.path.isdir(folder),
                "open": is_open,
                "opening": opening,
                "repos": {repo: statuses[repo, bundle] for repo in names},
            },
        )
    for bundle in sorted(set(state.get("builds", {})) - set(repos_by_bundle)):
        folder = get_worktree_bundle_folder(bundle)
        if not os.path.isdir(folder):
            continue
        is_open = folder in open_folders
        rows.append(
            {
                "agent": get_agent(bundle, 0, is_open),
                "base": get_base_from_bundle_name(bundle),
                "bundle": bundle,
                "folder": True,
                "open": is_open,
                "opening": False,
                "repos": {},
            },
        )
    return rows


def describe_queue(state):
    now = time.time()
    return [
        dict(
            after=item.get("after") and format_time(item["after"]),
            bundle=item["bundle"],
            effort=item.get("effort"),
            forced=item.get("forced", False),
            model=item.get("model"),
            parent=item["parent"],
            paused=item.get("paused", False),
            priority=item.get("priority", 0),
            provider=item.get("provider"),
            built=not item.get("build"),
            queued=item.get("queued") and format_time(item["queued"]),
            resume=item.get("resume", False),
            session=item.get("session"),
            stuck=get_stuck(item, now),
            task=item["task"],
            waits_for=item.get("waits_for"),
            where=get_task_where(item, get_agent_folder(item["bundle"])),
        )
        for item in state["queue"]
    ]


def get_wait_limit(waits_for):
    """(the kind of a wait, how long a task waits on it before it shows stuck, None for no
    limit): the start of the reason in WAIT_LIMITS, which the queue history of 2026-10-28 to
    11-02 sized (README.md, "Stuck tasks"). A reason it does not name is a kind of its own."""
    if not waits_for:
        return None, None
    for start, limit in WAIT_LIMITS:
        if waits_for.startswith(start):
            return start, limit
    return waits_for, WAIT_LIMIT


def get_stuck(item, now):
    """When a task began to wait on its reason, once it waits on it past its limit, else None."""
    limit = get_wait_limit(item.get("waits_for"))[1]
    since = item.get("waits_since")
    if limit is None or not since or now - since < limit:
        return None
    return format_time(since)


def describe_memory(open_windows):
    """What the host and the containers have left, and whether it is short for one more agent:
    the agents that began in the last AGENT_RAMP seconds count at AGENT_RAMP_GIGABYTES each, what
    their session and container take, as their tests pass the memory check of the run queue, and
    tasks that stalled on memory in the last minute hold every start back.
    `busy` when tasks waited on the CPU AGENT_CPU_STALL percent of the last minute.
    """
    available, _stall, room = runs.read_memory()
    stall = runs.read_stall(60)
    cpu = runs.read_stall(60, pathlib.Path("/proc/pressure/cpu"))
    ramping = count_ramping(open_windows)
    left = min(available - RUN_MIN_FREE, room) - ramping * AGENT_RAMP_GIGABYTES
    return {
        "available": round(available, 1),
        "busy": cpu >= AGENT_CPU_STALL,
        "cpu": cpu,
        "ramping": ramping,
        "room": None if room == math.inf else round(room, 1),
        "short": left < AGENT_GIGABYTES or stall >= runs.MAX_STALL,
        "stall": stall,
        "swap": round(runs.read_swap(), 1),
    }


def log_memory():
    memory = describe_memory(get_open_windows())
    print(
        "memory "
        + " ".join(
            f"{key}={value}" for key, value in memory.items() if key not in ("busy", "short")
        )
        + " short" * memory["short"]
        + " busy" * memory["busy"],
        flush=True,
    )


def log_cpu():
    folders = get_open_windows()
    kinds = {}
    with RUNS.changed:
        for run in RUNS.running:
            kinds.setdefault(run["bundle"], set()).add(run["kind"])
    line = CPU_LOG.line(
        [os.path.basename(folder) for folder in folders if count_agents([folder])],
        {bundle: "+".join(sorted(kind)) for bundle, kind in kinds.items()},
    )
    if line:
        print(line, flush=True)


def read_disk_free():
    """The GB left on the disk of the bundles."""
    return shutil.disk_usage(get_worktree_container_folder()).free / 2**30


def check_disk():
    free = read_disk_free()
    if free < DISK_STOP:
        raise Refused(
            f"{free:.0f} GB left on the disk, under {DISK_STOP:.0f}: no new bundle until Seb frees"
            " space, his desktop says so. bctl free-disk asks his yes to free it",
        )


def notify(summary, body):
    subprocess.run(
        ["notify-send", "--urgency=critical", "--app-name=bundle-ctl", "--", summary, body],
        capture_output=True,
        check=False,
        env=session_env(),
        stdin=subprocess.DEVNULL,
        timeout=10,
    )


def warn_disk():
    """Tell Seb on his desktop when the disk goes under DISK_WARN, then at each 10 GB less, until
    it is 10 GB over DISK_WARN again. The level warned is kept in DISK_WARNED, so a restart of the
    daemon does not warn again.
    """
    try:
        free = read_disk_free()
        if free >= DISK_WARN + 10:
            DISK_WARNED.unlink(missing_ok=True)
            return
        level = int(free // 10)
        warned = read_text(DISK_WARNED)
        if free >= DISK_WARN or (warned and level >= int(warned)):
            return
        DISK_WARNED.write_text(f"{level}\n")
        print(f"disk {free:.0f} GB left", flush=True)
        held = (
            f"New bundles and agent starts wait until {DISK_STOP:.0f} GB are free."
            if free < DISK_STOP
            else f"Under {DISK_STOP:.0f} GB, new bundles and agent starts will wait."
        )
        notify(
            f"{free:.0f} GB left on the disk",
            f"{held} gbs lists the bundles whose PR is merged or closed: each one deleted frees"
            " about 3 GB.",
        )
    except (OSError, subprocess.SubprocessError):
        traceback.print_exc()


def get_queue(caller, query, body):
    with state_lock:
        state = read_state()
    open_windows = get_open_windows()
    return 200, {
        "agents": count_agents(open_windows),
        "max_agents": MAX_AGENTS,
        "memory": describe_memory(open_windows),
        "queue": hide_queue(caller, describe_queue(state)),
        "remote": get_remote_agents(),
        "workers": WORKERS.names,
        "worker_states": {
            name: wait[0] for name in WORKERS.names if (wait := WORKERS.get_agent_wait(name))
        },
    }


def get_bundle_path(bundle):
    """The folder of a bundle by its name, ValueError for a name that is none."""
    if not BUNDLE_NAME.fullmatch(bundle):
        raise ValueError(f"{bundle!r} is no bundle name")
    return pathlib.Path(get_worktree_bundle_folder(bundle))


def get_remote_agents():
    """The worker of each bundle whose agent runs on one, as the daemon started it."""
    agents = {}
    for folder in get_remote_folders():
        if remote := remote_agent.read_remote(folder):
            agents[folder.name] = remote["worker"]
    return agents


def get_remote_folders():
    """The bundle folder of each agent this daemon started on a worker, from its records: the
    bundle writes its `.agent/remote.json` (security check 11-03, G1)."""
    folders = []
    for bundle in remote_agent.get_recorded():
        try:
            folder = BUNDLE_NAME.fullmatch(bundle) and pathlib.Path(get_worktree_bundle_folder(bundle))
        except ValueError:
            continue
        if folder and folder.is_dir():
            folders.append(folder)
    return folders


def force_queue(caller, query, body):
    """Let the tasks queued now start over the cap, those that wait for their time, for a manual
    resume or for GitHub aside, or the one of a bundle, its time, its pause and its wait for GitHub
    too. The ones queued later wait for a slot."""
    bundle = body.get("bundle")
    with state_lock:
        state = read_state()
        now = time.time()
        items = [
            item
            for item in state["queue"]
            if item["bundle"] == bundle
            or (
                bundle is None
                and (item.get("after") or 0) <= now
                and not item.get("paused")
                and not item.get("github")
                and not item.get("login")
            )
        ]
        if bundle is not None and not items:
            raise ValueError(f"{bundle} is not queued")
        for item in items:
            item["forced"] = True
            item.pop("after", None)
            item.pop("github", None)
            item.pop("login", None)
            item.pop("paused", None)
        write_state(state)
    forced = [item["bundle"] for item in items]
    launch_queued()
    code, answer = get_queue(caller, query, body)
    left = {item["bundle"] for item in answer["queue"]}
    return code, dict(answer, forced=forced, started=[name for name in forced if name not in left])


def get_queued_task(queue, caller, bundle, verb):
    """The first task queued for a bundle that the caller may change: the host, that bundle or the
    one that queued it asks."""
    items = [item for item in queue if item["bundle"] == bundle]
    if not items:
        raise ValueError(f"{bundle} is not queued")
    item = next((item for item in items if caller in (HOST, bundle, item["parent"])), None)
    if item is None:
        raise Refused(f"a bundle {verb} its own task or a task it queued only")
    return item


def unqueue(caller, query, body):
    """Drop the queued task of a bundle. The host, the bundle or the one that queued it asks."""
    bundle = body.get("bundle") or ""
    with state_lock:
        state = read_state()
        item = get_queued_task(state["queue"], caller, bundle, "drops")
        state["queue"].remove(item)
        state.setdefault("relaunches", {})[bundle] = MAX_RELAUNCHES
        write_state(state)
    return 200, {"bundle": bundle, "parent": item["parent"], "queued": format_time(item["queued"])}


def move_task(caller, query, body):
    """Move the queued task of a bundle to a place of the queue, from 1. It keeps its priority when
    that priority fits between the tasks around its new place, else takes the nearest of theirs, so
    that the queue stays in the order of priority. The host, that bundle or the one that queued
    the task asks."""
    bundle, place = body.get("bundle") or "", body.get("place")
    with state_lock:
        state = read_state()
        queue = state["queue"]
        if type(place) is not int or not 1 <= place <= len(queue):
            raise ValueError(f"place: an integer from 1 to {len(queue)}")
        item = get_queued_task(queue, caller, bundle, "moves")
        queue.remove(item)
        queue.insert(place - 1, item)
        priority = item.get("priority", 0)
        if place > 1:
            priority = min(priority, queue[place - 2].get("priority", 0))
        if place < len(queue):
            priority = max(priority, queue[place].get("priority", 0))
        item["priority"] = priority
        write_state(state)
    launch_queued()
    return get_queue(caller, query, body)


def schedule_task(caller, query, body):
    """Set when the queued task of a bundle may leave the queue: `spot`, once a slot and the
    memory let it, `manual`, once it is scheduled again, or `HH:MM`, once that time of the host
    came. It no longer goes over the cap nor waits for GitHub or the main login. The host, that
    bundle or the one that queued the task asks."""
    bundle, when = body.get("bundle") or "", body.get("when")
    if when not in ("manual", "spot") and not (isinstance(when, str) and AFTER.fullmatch(when)):
        raise ValueError("when: spot, manual or a time of the day, HH:MM")
    with state_lock:
        state = read_state()
        item = get_queued_task(state["queue"], caller, bundle, "schedules")
        item["after"] = None if when in ("manual", "spot") else get_next_time(when)
        item["paused"] = when == "manual"
        item.pop("forced", None)
        item.pop("github", None)
        item.pop("login", None)
        write_state(state)
    launch_queued()
    return get_queue(caller, query, body)


def requeue_agent(caller, query, body, after=None, login=False):
    """Queue the session of a bundle's agent, or of an ops agent window (ops-SESSION), again,
    last, paused with `paused`, and close its window once its turn ended, PAUSE_WAIT seconds at
    most. Meanwhile the Bash calls of a bundle's agent are refused on a reason that tells it to
    end its turn (client/run-hook.py). The host asks, or with `github` the agent of a bundle
    itself: its session then waits for the GitHub connection of the host. The daemon alone
    passes `after`, the HH:MM it waits for, or `login`: it waits for the main login."""
    bundle = body.get("bundle") or ""
    if caller != HOST and not (caller == bundle and body.get("github") is True):
        raise Refused(
            "requeue: only the host and the ops container stop an agent, and an agent itself"
            " with github",
        )
    if set(body) - {"bundle", "github", "paused", "session"} or any(
        type(body.get(key, False)) is not bool for key in ("github", "paused")
    ):
        raise ValueError("requeue: a bundle, and github or paused true or false")
    paused, github = body.get("paused", False), body.get("github", False)
    if bundle.startswith(OPS) and not github:
        check_ops_session(bundle, {"bundle": bundle})
        session = bundle.removeprefix(OPS)
    elif not BUNDLE_NAME.fullmatch(bundle) or not os.path.isdir(get_worktree_bundle_folder(bundle)):
        raise ValueError(f"no bundle folder for {bundle}")
    else:
        session = read_text(get_agent_folder(bundle) / "session")
    check_expected_session(body, session)
    if not session or not get_window_pids(bundle):
        raise ValueError(f"{bundle} has no agent window")
    priority = get_last_priority(bundle)
    provider = "claude" if bundle.startswith(OPS) else read_provider(bundle)
    model = None if bundle.startswith(OPS) else model_for_provider(provider, read_text(get_agent_folder(bundle) / "model"))
    task = {
        "github": github,
        "paused": paused,
        "priority": priority,
        **({"provider": provider} if provider != "claude" else {}),
        **({"model": model} if model else {}),
        "resume": True,
        "task": GO_ON,
    }
    if after:
        task["after"] = after
    if login:
        task["login"] = True
    if bundle.startswith(OPS):
        with state_lock:
            if any(item["bundle"] == bundle for item in read_state()["queue"]):
                raise Refused(f"{bundle} is already queued")
        answer = enqueue(caller, bundle, task, session=session)
    else:
        check_task(bundle, task)
        pause = get_agent_folder(bundle) / "pause"
        write_text(pause, f"{time.time() + PAUSE_WAIT}\n")
        try:
            answer = enqueue(caller, bundle, task)
        except Exception:
            pause.unlink(missing_ok=True)
            raise
    why = "when Seb put it back in the queue"
    if paused:
        why = "when Seb paused it"
    elif github:
        why = "when it went back to the queue to wait for the GitHub connection of the host"
    elif login:
        why = "when it went back to the queue to wait for the main login"
    elif after:
        why = f"when it went back to the queue until {after}, its turns ending on API errors"
    threading.Thread(target=stop_after_turn, args=(bundle, session, why), daemon=True).start()
    return 202, {**answer, "wait": PAUSE_WAIT}


def check_expected_session(body, current):
    if "session" in body:
        expected = body["session"]
        if not isinstance(expected, str) or not SESSION_ID.fullmatch(expected):
            raise ValueError("invalid agent session")
        if expected != current:
            raise Refused("the bundle is no longer running that session")


def switch_provider(caller, query, body):
    """Reserve the native session before retiring the legacy owner of this worktree."""
    if caller != HOST:
        raise Refused("switch-provider belongs to the host")
    if (set(body) - {"return_to_local"} != {"bundle", "session", "provider"} or body["provider"] != "codex"
            or type(body.get("return_to_local", False)) is not bool
            or not isinstance(body["bundle"], str) or not BUNDLE_NAME.fullmatch(body["bundle"])
            or body["bundle"] == "ops" or body["bundle"].startswith(OPS)):
        raise ValueError("switch-provider takes an Odoo bundle, its exact session and codex")
    bundle, session = body["bundle"], body["session"]
    folder = pathlib.Path(get_worktree_bundle_folder(bundle))
    with bundle_locks.setdefault(bundle, threading.Lock()):
        check_expected_session(body, read_text(get_agent_folder(bundle) / "session"))
        remote = remote_agent.is_remote(folder)
        if remote and not body.get("return_to_local"):
            raise Refused("the worker owns this worktree; wait for its return before a local handoff")
        if not remote and any((get_agent_folder(bundle) / marker).exists()
                              for marker in ("remote-lost", "remote-back")):
            raise Refused("the returned worktree needs reconciliation before Codex can start")
        if not get_own_transcript(session, bundle):
            raise Refused("the original session has no transcript in this bundle")
        with state_lock:
            state = read_state()
            if bundle in state.get("deletions", []):
                raise Refused("the bundle is queued for deletion")
            if any(item["bundle"] == bundle for item in state["queue"]):
                raise Refused("a legacy task is already queued for this bundle")
        if (remote or (get_window_pids(bundle) and is_agent_running(bundle))) and not TITLE.get_limit_reset(session, bundle):
            raise Refused("the Claude session is active")
        reserved = native_handoff.ask("handoff", {"bundle": bundle, "session": session, "folder": str(folder)})
        if reserved.get("phase") != "queued" or not reserved.get("queue_paused"):
            return 200, reserved
        with state_lock:
            state = read_state()
            if any(item["bundle"] == bundle for item in state["queue"]) or bundle in state.get("building", []):
                raise Refused("a legacy task now owns this bundle; its Codex successor is paused")
            owners = state.setdefault("native_handoffs", {})
            if owners.get(bundle, reserved["request_id"]) != reserved["request_id"]:
                raise Refused("another Deck session owns this bundle")
            owners[bundle] = reserved["request_id"]
            write_state(state)
        check_expected_session(body, read_text(get_agent_folder(bundle) / "session"))
        if remote:
            placement = remote_agent.read_remote(folder)
            if not placement:
                # The worker can finish its return while Deck reserves the successor.
                # Poll again to check the local tree and the original session together.
                return 202, {**reserved, "delivery": "returning_worktree"}
            if placement.get("session") != session:
                raise Refused("the worker placement changed; the Codex successor is paused")
            close_remote_agent(bundle, folder, force=True)
            return 202, {**reserved, "delivery": "returning_worktree"}
        if get_window_pids(bundle):
            if is_agent_running(bundle) and not TITLE.get_limit_reset(session, bundle):
                raise Refused("the Claude session is active; its Codex successor is paused")
            close_agent_window(caller, {}, {"bundle": bundle, "session": session, "force": True})
        live = cut.get_live_sessions([pathlib.Path(CLAUDE_CONFIG_CONTAINER, bundle, "sessions")])
        if session in live or is_agent_running(bundle):
            raise Refused("Claude still owns the session; its Codex successor is paused")
        check_expected_session(body, read_text(get_agent_folder(bundle) / "session"))
        try:
            (get_agent_folder(bundle) / "run.lock").rmdir()
        except FileNotFoundError:
            pass
        released = native_handoff.ask("control", {"bundle": bundle, "action": "schedule",
                                     "id": reserved["id"], "session": reserved["session"], "paused": False})
        return 200, {**reserved, **released}


def has_native_owner(bundle):
    with state_lock:
        owner = read_state().get("native_handoffs", {}).get(bundle)
    if not owner:
        return False
    try:
        status = native_handoff.ask("status", {"bundle": bundle, "request_id": owner})
    except (OSError, ValueError):
        # If Deck is unavailable, its queued or running session still needs this tree.
        return True
    if status.get("phase") not in ("failed", "closed"):
        return True
    with state_lock:
        state = read_state()
        owners = state.get("native_handoffs", {})
        if owners.get(bundle) != owner:
            return bundle in owners
        del owners[bundle]
        write_state(state)
    return False


def check_native_owner(bundle):
    if has_native_owner(bundle):
        raise Refused(f"{bundle} has a native Deck session; use its Deck conversation")


def close_agent_window(caller, query, body):
    """Close the agent window of a bundle as close_freed does, once its claude is idle: refused
    while a claude of the bundle is in a turn or waits for an answer, as for a deletion, and while
    its agent starts, before its claude runs. With force (deck's Close, a replaced reviewer), the
    agent stops in a turn too: here its window closes, on a worker its claude stops at its next
    tool call. Only the host asks (HOST_ONLY)."""
    bundle = body.get("bundle") or ""
    force = body.get("force", False)
    if set(body) - {"force", "session"} != {"bundle"} or not BUNDLE_NAME.fullmatch(bundle):
        raise ValueError("close: a bundle name alone, and force")
    if not isinstance(force, bool):
        raise ValueError("close: force is true or false")
    folder = get_worktree_bundle_folder(bundle)
    if not os.path.isdir(folder):
        raise ValueError(f"no bundle folder for {bundle}")
    if "session" in body:
        check_expected_session(body, read_text(get_agent_folder(bundle) / "session"))
    if remote_agent.is_remote(pathlib.Path(folder)):
        return close_remote_agent(bundle, pathlib.Path(folder), force)
    if not get_window_pids(bundle):
        raise ValueError(f"{bundle} has no agent window")
    if not force and is_in_turn(bundle):
        raise Refused(f"{bundle}: its claude is in a turn or waits for an answer")
    live = cut.get_live_sessions([pathlib.Path(CLAUDE_CONFIG_CONTAINER, bundle, "sessions")])
    if not force and is_agent_running(bundle) and read_text(get_agent_folder(bundle) / "session") not in live:
        raise Refused(f"{bundle}: its agent is starting, its claude does not run yet")
    get_agent_folder(bundle).mkdir(exist_ok=True)
    close_freed(bundle)
    if get_window_pids(bundle):
        raise Refused(f"{bundle}: its agent window is still open {WINDOW_CLOSE_WAIT} s later")
    return 200, {"bundle": bundle}


def close_remote_agent(bundle, folder, force=False):
    """Stop the claude of a bundle's agent on its worker as after its verdict: its work tree comes
    back and its session stays. Refused as close_agent_window is, from the session record the
    worker mirrors back, and while the agent moves; with force, a turn waits for its next tool call
    or for its end, and a dialog is closed."""
    agent = get_agent_folder(bundle)
    status = get_session_status(bundle, read_text(agent / "session"))
    if status is None:
        raise Refused(f"{bundle}: its agent is starting on its worker, its claude does not run yet")
    if status not in ("idle", "shell") and not force:
        raise Refused(f"{bundle}: its claude is in a turn or waits for an answer")
    if bundle in moving_back or (agent / "remote-moving").exists():
        raise Refused(f"{bundle}: its agent is moving")
    remote = remote_agent.read_remote(folder)
    if remote is None:
        raise Refused(f"{bundle}: its agent is starting on its worker, its claude does not run yet")
    worker = remote["worker"]
    if remote_agent.end(bundle, folder):
        print(f"{bundle}: its agent stops on {worker}, closed by the host", flush=True)
    return 200, {"bundle": bundle, "worker": worker}


def stop_after_turn(bundle, session, why, drop_done=False):
    """Close the agent window of a bundle once the turn of its session ended, or at PAUSE_WAIT.
    When that cut the turn, the queued task tells the session so and why, as for a session a crash
    cut. With drop_done, a turn that ended on the first verdict of the agent drops the queued task
    that goes on."""
    pause = get_agent_folder(bundle) / "pause"
    container = bundle
    if bundle.startswith(OPS):
        container = os.path.basename(HOST_FOLDER)
        pause.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + PAUSE_WAIT
    write_text(pause, f"{deadline}\n")
    try:
        busy = get_session_status(container, session) == "busy"
        while busy and get_window_pids(bundle) and time.time() < deadline:
            time.sleep(1)
            busy = get_session_status(container, session) == "busy"
        try:
            transcript = get_transcript(session, bundle)
            row = transcript and cut.read_session(transcript)
        except OSError:
            row = None
        if row and (busy or cut.get_cut(row)):
            prompt = cut.get_prompt({"call": row["call"], "stopped": time.time()}, why)
            with state_lock:
                state = read_state()
                for item in state["queue"]:
                    if item["bundle"] == bundle and item.get("resume") and item["task"] == GO_ON:
                        item["task"] = prompt
                write_state(state)
        elif drop_done and (pause.parent / "done").exists():
            with state_lock:
                state = read_state()
                state["queue"] = [
                    item
                    for item in state["queue"]
                    if not (
                        item["bundle"] == bundle and item.get("resume") and item["task"] == GO_ON
                    )
                ]
                write_state(state)
        close_window(bundle)
        deadline = time.monotonic() + WINDOW_CLOSE_WAIT
        while get_window_pids(bundle) and time.monotonic() < deadline:
            time.sleep(0.5)
    finally:
        pause.unlink(missing_ok=True)


def list_runs(caller, query, body):
    remote, silent = WORKERS.list_jobs()
    return 200, RUNS.describe() | {"remote": remote, "silent": silent}


def look_worker(caller, query, body):
    """`GET /worker?worker=NAME&what=WHAT&lines=N[&since=@EPOCH][&until=@EPOCH]`: a read of a
    worker, for any caller."""
    lines = (query.get("lines") or ["100"])[0]
    if not lines.isdigit():
        raise ValueError("lines: a number")
    name, what = (query.get("worker") or [""])[0], (query.get("what") or [""])[0]
    window = {key: query[key][0] for key in workers.LOG_WINDOW if key in query}
    try:
        return 200, WORKERS.look(name, what, int(lines), window)
    except workers.Refused as error:
        return 409, {"error": str(error)}


def session_env():
    """The daemon's environment plus the graphical session and SSH agent of the logged-in user.

    A unit started at boot has neither: they reach the user manager only once the desktop session
    imports them, so they are read again for each job.
    """
    env = dict(os.environ, COLUMNS="160", NO_COLOR="1", TERM="dumb")
    out = subprocess.run(
        ["systemctl", "--user", "show-environment"],
        capture_output=True,
        check=False,
        text=True,
    ).stdout
    for line in out.splitlines():
        key, _, value = line.partition("=")
        if key in SESSION_VARIABLES:
            env[key] = value
    return env


def run_script(log, script, *args):
    log.write(f"$ {script} {' '.join(args)}\n")
    log.flush()
    start = os.path.getsize(log.name)
    res = subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        cwd=SCRIPTS,
        env=session_env(),
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if res.returncode:
        end = get_script_end(log.name, start)
        raise Refused(f"{script} exited with {res.returncode}" + (f": {end}" if end else ""))


def get_script_end(path, start):
    """What a script printed below its tree of commands, which says why it stopped: the window
    that asked cannot read the log of the job (2026-12-07, 9 failed deletions)."""
    with open(path, "rb") as file:
        file.seek(start)
        lines = file.read().decode(errors="replace").splitlines()
    end = []
    for line in reversed(lines):
        if not line.strip() or line.lstrip()[:1] in "│├└┌":
            break
        end.insert(0, line.strip())
    return " ".join(end)[-SCRIPT_END:]


def run_in_session(log, *command, scope=True, setenv=None):
    """Run a command of the graphical session in a unit of its own, with the variables of setenv.

    Started here, it would die with the daemon's cgroup. A scope waits for the command to end, a
    service does not.
    """
    setenv = setenv or {}
    env = session_env() | setenv
    if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
        raise Refused("no graphical session to open a window in")
    keys = [*SESSION_VARIABLES, *setenv]
    session = [f"--setenv={key}={env[key]}" for key in keys if key in env]
    unit = ["--scope"] if scope else session
    res = subprocess.run(
        ["systemd-run", "--user", "--collect", "--quiet", *unit, *command],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        check=False,
        timeout=60,
    )
    if res.returncode:
        raise Refused(f"{command[0]} exited with {res.returncode}")


def open_window(log, bundle):
    log.write(f"opening {bundle}\n")
    log.flush()
    folder = HOST_FOLDER if bundle == "ops" else get_worktree_bundle_folder(bundle)
    drop_stale_containers(folder, log)
    run_in_session(log, "code", "--folder-uri", UtilsRunner()._devcontainer_folder_uri(folder))


def open_terminal(log, bundle, takeover=None):
    """Start the agent of a bundle in a tmux server of its own, with no window (agent-tmux.py).
    takeover: the line the new terminal shows when it takes the session from an old one."""
    log.write(f"starting the agent of {bundle} in its tmux\n")
    log.flush()
    holder = [sys.executable, str(HERE / "agent-tmux.py"), bundle]
    agent = [sys.executable, str(HERE / "agent-terminal.py"), bundle]
    setenv = {"BUNDLE_CTL_TAKEOVER": takeover} if takeover else None
    run_in_session(log, *holder, *agent, scope=False, setenv=setenv)


def run_job(job, work, locks):
    with contextlib.ExitStack() as held:
        for lock in locks:
            held.enter_context(lock)
        log = held.enter_context(open(job["log"], "a", buffering=1))
        job["state"] = "running"
        try:
            job["result"] = work(log) or {}
            job["state"] = "done"
        except Refused as error:
            log.write(f"{error}\n")
            job["result"] = {"error": str(error)}
            job["state"] = "failed"
        except Exception as error:
            log.write(traceback.format_exc())
            job["result"] = {"error": repr(error)}
            job["state"] = "failed"
    print(f"{job['caller']} job {job['id']} {job['verb']} {job['state']}", flush=True)


def start_job(caller, verb, work, lock=work_lock, bundle=None):
    """The job runs under lock, None for none, and after the jobs of its bundle that came first."""
    (STATE / "jobs").mkdir(parents=True, exist_ok=True)
    job_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    job = {
        "caller": caller,
        "id": job_id,
        "log": str(STATE / "jobs" / f"{job_id}.log"),
        "result": None,
        "state": "waiting",
        "verb": verb,
    }
    jobs[job_id] = job
    locks = [bundle and bundle_locks.setdefault(bundle, threading.Lock()), lock]
    threading.Thread(target=run_job, args=(job, work, filter(None, locks)), daemon=True).start()
    return 202, {"job": job_id}


def get_job(caller, query, body):
    job = jobs.get(query.get("id", [""])[0])
    if not job:
        raise ValueError("no such job")
    offset = int(query.get("offset", ["0"])[0])
    deadline = time.monotonic() + min(int(query.get("wait", ["0"])[0]), JOB_WAIT)
    log = pathlib.Path(job["log"])
    while job["state"] in ("waiting", "running") and time.monotonic() < deadline:
        if log.exists() and log.stat().st_size > offset:
            break
        time.sleep(0.5)
    data = log.read_bytes()[offset:] if log.exists() else b""
    return 200, dict(job, log=data.decode(errors="replace"), offset=offset + len(data))


def write_state(state):
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE_FILE)


def get_open_windows():
    root = f"{get_worktree_container_folder()}/"
    return {
        folder
        for folder in read_open_folders()
        if folder.startswith(root) and os.path.isdir(folder)
    }


def read_open_folders():
    """The folders of the running containers, read again with `podman ps` (0.3 s of CPU) once a
    container started or died since, as the events of keep_launching say, else after FOLDERS_KEPT:
    each pass of the queue, GET /queue and GET /status ask, up to 20 times a minute. Only one
    refresh runs at a time; concurrent callers and a timed-out podman keep the cached set so
    GET /queue and state_lock never stall."""
    now = time.monotonic()
    with open_lock:
        kept = dict(open_folders)
        fresh = kept["read"] == kept["events"] and now - kept["at"] < FOLDERS_KEPT
        if fresh or kept.get("reading") or now < kept.get("retry_at", 0.0):
            return kept["folders"]
        open_folders["reading"] = True
    try:
        folders = get_open_bundle_folders()
    except (OSError, subprocess.TimeoutExpired) as error:
        with open_lock:
            open_folders["reading"] = False
            open_folders["retry_at"] = time.monotonic() + FOLDERS_RETRY
            fallback = open_folders["folders"]
        print(f"podman ps failed, keeping cached open folders: {error}", flush=True)
        return fallback
    except BaseException:
        with open_lock:
            open_folders["reading"] = False
        raise
    with open_lock:
        open_folders["reading"] = False
        open_folders["retry_at"] = 0.0
        if open_folders["events"] == kept["events"]:
            open_folders.update(at=time.monotonic(), folders=folders, read=kept["events"])
        else:
            open_folders["folders"] = folders
    return folders


def note_container_event():
    with open_lock:
        open_folders["events"] += 1


def count_agents(folders):
    """The agents at work in a terminal: one that gave its verdict leaves its slot."""
    return sum(
        os.path.exists(f"{folder}/.agent/terminal") and not os.path.exists(f"{folder}/.agent/done")
        for folder in folders
    )


def count_ramping(folders):
    """The agents that began their run in the last AGENT_RAMP seconds and gave no verdict yet."""
    now = time.time()
    return sum(
        now - (get_mtime(pathlib.Path(folder, ".agent/run.lock")) or 0) < AGENT_RAMP
        and not os.path.exists(f"{folder}/.agent/done")
        for folder in folders
    )


def is_held(agent):
    """Whether a live terminal holds the session of this `.agent` folder."""
    try:
        cmdline = pathlib.Path(f"/proc/{read_text(agent / 'terminal')}/cmdline").read_bytes()
    except OSError:
        return False
    return agent.parent.name.encode() in cmdline.split(b"\0")


def check_terminal(caller, bundle, body):
    """Why the agent terminal of a bundle cannot open on its last session, with no prompt, or for
    the host on a new session with no task when the bundle has no agent.

    Only the host, the bundle or its parent may ask (may_open): the terminal also types the lines
    left for it.
    """
    if not may_open(caller, bundle):
        raise Refused(f"{bundle}: only the host, the bundle or its parent opens its terminal")
    if "task" in body or body.get("resume"):
        raise ValueError("terminal: only without a task")
    agent = get_agent_folder(bundle)
    started = (agent / "task.md").is_file() and (agent / "session").exists()
    new = caller == HOST and not (agent / "task.md").exists() and not (agent / "session").exists()
    if not started and not new:
        raise Refused(f"{bundle} has no agent session to open in a terminal")
    if is_held(agent):
        raise Refused(f"{bundle}: a terminal holds its session, a new one would cut its turn")
    container = get_bundle_container(bundle)
    if caller not in (HOST, bundle) and container and has_window(container):
        raise Refused(f"{bundle} is open in a window: its session goes on in its Claude tab")


def may_open(caller, bundle):
    """Whether a caller may open the terminal or the window of a bundle: the host, the bundle or
    its parent. Either starts a container and a claude at once, past the cap and the memory check
    (security check 11-03, B11)."""
    return caller in (HOST, bundle) or caller == read_parent(bundle).get("parent")


def check_task(bundle, body, session=None):
    if "task" not in body:
        if "after" in body:
            raise ValueError("after: only with a task")
        if "effort" in body:
            raise ValueError("effort: only with a task")
        if "model" in body:
            raise ValueError("model: only with a task")
        if "provider" in body:
            raise ValueError("provider: only with a task")
        if "priority" in body:
            raise ValueError("priority: only with a task")
        if body.get("resume"):
            raise ValueError("resume: only with a task")
        if "paused" in body:
            raise ValueError("paused: only with a task")
        if "where" in body:
            raise ValueError("where: only with a task")
        return
    task, priority = body["task"], body.get("priority", 0)
    if type(body.get("paused", False)) is not bool:
        raise ValueError("paused: true or false")
    if not isinstance(task, str) or not task.strip() or len(task) > MAX_TASK:
        raise ValueError(f"task: a text of at most {MAX_TASK} characters")
    if CONTROL.search(task):
        raise ValueError("task: no control character but new lines and tabs")
    if "after" in body and not (isinstance(body["after"], str) and AFTER.fullmatch(body["after"])):
        raise ValueError("after: a time of the day, HH:MM")
    if type(priority) is not int or abs(priority) > MAX_PRIORITY:
        raise ValueError(f"priority: an integer from -{MAX_PRIORITY} to {MAX_PRIORITY}")
    if body.get("effort", DEFAULT_EFFORT) not in EFFORTS:
        raise ValueError(f"effort: one of {', '.join(EFFORTS)}")
    raw_provider = body.get("provider")
    raw_model = body.get("model")
    if body.get("resume") and raw_provider is None and raw_model is None and not bundle.startswith(OPS):
        raw_provider = read_provider(bundle)
    provider, _model = infer_provider(raw_provider, raw_model)
    if body.get("resume") and not bundle.startswith(OPS):
        current_provider = read_provider(bundle)
        if provider != current_provider:
            raise ValueError(f"{bundle} uses provider {current_provider}: cannot resume on {provider}")
    if body.get("where", "auto") not in ("auto", "local", "worker"):
        raise ValueError("where: auto, local or worker")
    if provider == "gemini" and body.get("where") == "worker":
        raise ValueError("gemini agents currently run locally only (--where local or auto)")
    if provider == "gemini" and not bundle.startswith(OPS):
        container = get_bundle_container(bundle)
        if container and has_window(container):
            raise Refused(f"{bundle} is open in a VS Code window: close it before starting a Gemini agent")
    with state_lock:
        state = read_state()
    queued = [item for item in state["queue"] if item["bundle"] == bundle]
    if queued and (body.get("resume") or any(item.get("build") for item in queued)):
        raise Refused(f"{bundle} is already queued")
    if body.get("resume"):
        if not session and not (get_agent_folder(bundle) / "session").exists():
            raise Refused(f"{bundle} has no session to resume")
        container = get_bundle_container(bundle)
        if container and has_window(container):
            raise Refused(f"{bundle} is open in a window: its session goes on in its Claude tab")


def get_task_priority(bundle):
    if bundle == HOST:
        return 0
    text = read_text(get_agent_folder(bundle) / "priority") or "0"
    return max(-MAX_PRIORITY, min(int(text), MAX_PRIORITY))


def get_next_time(text):
    """The next HH:MM of the host, today or tomorrow."""
    hour, minute = map(int, text.split(":"))
    now = datetime.datetime.now()
    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (start if start > now else start + datetime.timedelta(days=1)).timestamp()


def queue_task(caller, bundle, body, build=None):
    """Queue the task a caller sends, from the parent get_parent names, noted on the host. A
    bundle that queues its own keeps the note: it would be told of its own verdict."""
    parent = get_parent(caller, body)
    if parent != bundle:
        keep_parent(bundle, parent)
    return enqueue(parent, bundle, body, build)


def get_parent(caller, body):
    """The parent of the bundle a caller queues a task for: the caller, or for the host the ops
    agent window that asks (`window`, the AGENT_WINDOW bctl sends), which the ops container
    cannot prove but runs as the host anyway. A bundle is its own caller."""
    window = body.get("window")
    if caller == HOST and isinstance(window, str) and window.startswith(OPS):
        if SESSION_ID.fullmatch(window.removeprefix(OPS)):
            return window
    return caller


def keep_parent(bundle, parent):
    """Note on the host the window that queued the task of a bundle, told of its cards and of its
    verdict (tell_parent): the bundle writes its .agent/parent, and could name any window there.
    A task of the host drops the note."""
    with parents_lock:
        if parent == HOST:
            (PARENTS_DIR / bundle).unlink(missing_ok=True)
            return
        PARENTS_DIR.mkdir(parents=True, exist_ok=True)
        write_parent(bundle, {"parent": parent, "since": None})


def note_task_start(bundle):
    """Count the verdict of the agent of a bundle from now on: the one of the task that starts,
    never the end of an earlier run (tell_verdict)."""
    with parents_lock:
        kept = read_parent(bundle)
        if kept:
            write_parent(bundle, {**kept, "since": time.time()})


def write_parent(bundle, kept):
    fresh = PARENTS_DIR / f".{bundle}.new"
    fresh.write_text(json.dumps(kept))
    fresh.replace(PARENTS_DIR / bundle)


def enqueue(caller, bundle, body, build=None, session=None, first=False, restored=None, *, review_delivery=None):
    """Queue the task of a bundle. `build` is the script that makes a bundle not made yet: the
    agent starts in its bare folder and runs it with `bctl build` once it needs the code. With no
    priority, the task of an agent takes the one of the agent's own task. `session` is the session
    a resume goes on with, when it is not the last one of the agent: never taken from a request,
    as the sessions of every bundle share one folder. `first` puts the task before the other tasks
    of its bundle. `restored` is when the window of an agent a shutdown closed was last seen open,
    and why it had work left (park_lost)."""
    priority = body["priority"] if "priority" in body else get_task_priority(caller)
    after = get_next_time(body["after"]) if "after" in body else None
    effort, queued = body.get("effort"), time.time()
    raw_provider = body.get("provider")
    raw_model = body.get("model")
    if body.get("resume") and raw_provider is None and raw_model is None and not bundle.startswith(OPS):
        raw_provider = read_provider(bundle)
        raw_model = model_for_provider(raw_provider, read_text(get_agent_folder(bundle) / "model"))
    provider, model = infer_provider(raw_provider, raw_model)
    default_model = DEFAULT_GEMINI_MODEL if provider == "gemini" else DEFAULT_MODEL
    check_native_owner(bundle)
    with state_lock:
        state = read_state()
        if bundle in state.get("native_handoffs", {}):
            raise Refused(f"{bundle} has a native Deck session")
        queue = state["queue"]
        position = next(
            (index for index, item in enumerate(queue) if item.get("priority", 0) < priority),
            len(queue),
        )
        behind = [index + 1 for index, item in enumerate(queue) if item["bundle"] == bundle]
        position = behind[0] - 1 if first and behind else max([position, *behind])
        queue.insert(
            position,
            {
                "after": after,
                "build": build,
                "bundle": bundle,
                "effort": None if effort == DEFAULT_EFFORT else effort,
                "model": None if model in (None, default_model) else model,
                "parent": caller,
                "paused": body.get("paused", False),
                "priority": priority,
                **({"provider": provider} if provider != "claude" else {}),
                "queued": queued,
                "resume": bool(body.get("resume")),
                "task": body["task"],
                **({"where": body["where"]} if body.get("where") else {}),
                **({"github": True} if body.get("github") else {}),
                **({"login": True} if body.get("login") else {}),
                **({"once": True} if body.get("once") else {}),
                **({"restored": restored} if restored else {}),
                **({"session": session} if session else {}),
                **({"review_delivery": review_delivery} if review_delivery else {}),
            },
        )
        if caller == HOST and build and build[0] == "create_bundle.py" and is_review_bundle(bundle):
            # Commit proof of dispatch alongside the queue entry. The entry may have
            # started before the submitting client gets a receipt.
            state.setdefault("review_dispatches", {})[bundle] = hashlib.sha256(body["task"].encode()).hexdigest()
        state.get("relaunches", {}).pop(bundle, None)
        if bundle in state.get("deletions", []):
            state["deletions"].remove(bundle)
            state.get("drops", {}).pop(bundle, None)
            state.get("askers", {}).pop(bundle, None)
            print(f"{bundle} is kept: a task came after the yes to its deletion", flush=True)
        write_state(state)
    launch_queued()
    with state_lock:
        queue = read_state()["queue"]
    for place, item in enumerate(queue, 1):
        if item["bundle"] == bundle and item["queued"] == queued:
            return {
                "bundle": bundle,
                "priority": priority,
                "queued": place,
                "waits_for": item.get("waits_for"),
            }
    return {"bundle": bundle, "priority": priority, "started": True}


def is_busy(bundle, alive):
    """Whether an agent runs or waits in the bundle: a task with no verdict, in a container that
    runs or was just launched.
    """
    folder = get_agent_folder(bundle)
    return alive and (folder / "task.md").is_file() and not (folder / "done").exists()


def get_alive_launches(launches):
    """The launches still alive after a restart of the daemon. The spawn of a queued task dies with
    the daemon until its terminal starts: the stranded check queues the task again. A window opened
    by hand is recorded once open, after its task.md."""
    alive = {}
    for bundle, launched in launches.items():
        folder = get_agent_folder(bundle)
        if (folder / "terminal").exists() or (get_mtime(folder / "task.md") or 0) < launched - 1:
            alive[bundle] = launched
    return alive


def get_starting(launches, open_windows, now):
    """The bundle of an agent that was launched and has not begun its run, None when no such.

    A terminal that begins no run counts for LAUNCH_GRACE, as a launch with no container does,
    while it lives: one killed before its run starts no agent, and a journal line says so once.
    """
    held = sorted(os.path.basename(folder) for folder in open_windows)
    for bundle in (*launches, *held):
        folder = get_agent_folder(bundle)
        launched = launches.get(bundle) or get_mtime(folder / "terminal") or 0
        if (
            now - launched < LAUNCH_GRACE
            and (folder / "task.md").is_file()
            and not (folder / "run.lock").exists()
            and not (folder / "done").exists()
        ):
            if not (folder / "terminal").exists() or is_held(folder):
                return bundle
            if (bundle, launched) not in stale_starts:
                stale_starts.add((bundle, launched))
                print(f"stale wait: {bundle}: its terminal died before its run", flush=True)
    return None


def get_resumed(item):
    """The prompt of a task: a session queued again with no prompt of its own learns that its
    window closed meanwhile, with what it ran in the background."""
    if item.get("resume") and item["task"] == GO_ON:
        text = RECONNECTED if item.get("github") else LOGIN_BACK if item.get("login") else RESUMED
        return text.format(time=format_time(item["queued"]))
    return item["task"]


def has_login():
    """Whether the main login of claude-switch lives longer than the time before
    claude-switch-renew renews it."""
    left = get_login_left(time.time())
    return left is not None and left > LOGIN_BEFORE


def get_login_left(now):
    """The seconds the main login of claude-switch lives yet, None when it cannot be read or holds
    no access token: `expiresAt` (milliseconds) of the copy the switch sends with, the file it reads
    itself. It is the switch's own login of the main account (claude-switch README, main-login.sh),
    never the host's ~/.claude, which may be any account. Not `login_expires` of its status.json:
    it follows the copy a minute late, and stops once the thread that writes it died. No token is
    kept nor printed."""
    try:
        login = json.loads(read_text(SWITCH_LOGIN) or "")["claudeAiOauth"]
        left = login["expiresAt"] / 1000 - now if login["accessToken"] else math.nan
    except (KeyError, OverflowError, TypeError, ValueError):
        return None
    return left if math.isfinite(left) else None


def ask_github():
    """Have the host open its GitHub connection again, which Bitwarden asks Seb: GITHUB_ASK
    seconds apart at most, while a task waits for it."""
    start = GITHUB_MUX / "request" / "start"
    if time.time() - (get_mtime(start) or 0) >= GITHUB_ASK:
        start.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            write_text(start, f"{time.time()}\n")


def is_github_up():
    """Connect rather than test the file: a crash of the host leaves the socket file with
    nothing listening."""
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        try:
            client.connect(str(GITHUB_MUX / "sock" / "github"))
        except OSError:
            return False
    return True


def is_deleting(bundle):
    return any(
        job["verb"] == f"delete {bundle}" and job["state"] in ("waiting", "running")
        for job in jobs.values()
    )


def write_task(item, keep=()):
    folder = get_agent_folder(item["bundle"])
    if folder.is_symlink():
        folder.unlink()
    if folder.exists() and (
        (folder / "session").exists() or read_text(folder / "task.md") != item["task"].strip()
    ):
        kept = {
            "history",
            "where",
            *keep,
            *(("session", "agy-conversation") if item.get("resume") else ()),
        }
        move_to_history(folder, kept)
    folder.mkdir(exist_ok=True)
    write_text(folder / "parent", f"{item['parent']}\n")
    note_task_start(item["bundle"])
    task_text = note_review_task_start(item)
    if "queued" in item:
        write_text(folder / "queued", f"{item['queued']}\n")
    write_text(folder / "priority", f"{item.get('priority', 0)}\n")
    write_text(folder / "task.md", task_text)
    if item.get("session"):
        write_text(folder / "session", f"{item['session']}\n")
    provider, model = infer_provider(item.get("provider"), item.get("model"))
    if not item["bundle"].startswith(OPS):
        write_provider(item["bundle"], provider)
    if provider != "claude":
        write_text(folder / "provider", f"{provider}\n")
    else:
        (folder / "provider").unlink(missing_ok=True)
    for name, value in (("effort", item.get("effort")), ("model", model if provider == "gemini" else item.get("model"))):
        if value:
            write_text(folder / name, f"{value}\n")
        else:
            (folder / name).unlink(missing_ok=True)
    if item.get("where") in ("local", "worker") and not item.get("once"):
        write_text(folder / "where", f"{item['where']}\n")


def move_to_history(folder, kept):
    """Move the files of an `.agent/` folder but `kept` to a new folder of its history, through
    descriptors of folders that are no link: the bundle writes all of them, and a `history` that
    is no folder is replaced."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    stamp = time.strftime("%Y%m%d-%H%M%S")
    agent = os.open(folder, flags)
    try:
        with contextlib.suppress(FileExistsError):
            os.mkdir("history", dir_fd=agent)
        if not stat.S_ISDIR(os.stat("history", dir_fd=agent, follow_symlinks=False).st_mode):
            os.unlink("history", dir_fd=agent)
            os.mkdir("history", dir_fd=agent)
        history = os.open("history", flags, dir_fd=agent)
        try:
            os.mkdir(stamp, dir_fd=history)
            moved = os.open(stamp, flags, dir_fd=history)
        finally:
            os.close(history)
        try:
            for name in set(os.listdir(agent)) - set(kept):
                os.rename(name, name, src_dir_fd=agent, dst_dir_fd=moved)
        finally:
            os.close(moved)
    finally:
        os.close(agent)


def launch_queued():
    """Start what the queue can start now. Return whether a task waits for an agent to start."""
    open_windows = get_open_windows()
    with state_lock:
        state = read_state()
        now = time.time()
        # Count a window from its launch, as its container shows in podman only once it is built.
        # Free the slot of a launch agent-terminal.py marked `done`: no container could start.
        state["launches"] = {
            bundle: launched
            for bundle, launched in state["launches"].items()
            if now - launched < LAUNCH_GRACE
            and get_worktree_bundle_folder(bundle) not in open_windows
            and (get_mtime(get_agent_folder(bundle) / "done") or 0) < launched
        }
        # VS Code drops a launch at logout or when it restores its windows: take the task again.
        queued = {item["bundle"] for item in state["queue"]}
        relaunches = state.setdefault("relaunches", {})
        stranded = []
        root = pathlib.Path(get_worktree_container_folder())
        for task in sorted(root.glob("*/*/.agent/task.md")):
            bundle = task.parent.parent.name
            if (task.parent / "session").exists():
                relaunches.pop(bundle, None)
            elif (
                (text := read_text(task, MAX_TASK))
                and str(task.parent.parent) not in open_windows
                and bundle not in state["launches"]
                and bundle not in queued
                and relaunches.get(bundle, 0) < MAX_RELAUNCHES
            ):
                relaunches[bundle] = relaunches.get(bundle, 0) + 1
                parent = read_text(task.parent / "parent")
                provider = read_provider(bundle)
                model = model_for_provider(provider, read_text(task.parent / "model"))
                stranded.append(
                    {
                        "bundle": bundle,
                        "effort": read_text(task.parent / "effort"),
                        "model": model,
                        "parent": parent,
                        "priority": get_task_priority(bundle),
                        "provider": provider,
                        "queued": float(read_text(task.parent / "queued") or now),
                        "task": text,
                    },
                )
        state["queue"][:0] = stranded
        env = session_env()
        has_display = env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")
        starting = get_starting(state["launches"], open_windows, now)
        free = read_disk_free()
        memory = describe_memory(open_windows)
        paced = False
        queue = []
        for item in state["queue"]:
            bundle = item["bundle"]
            folder = get_agent_folder(bundle)
            if why := get_obsolete_agree(item):
                print(f"dropped the agree of review {item['review_delivery']['id']} for {bundle}: {why}", flush=True)
                continue
            fits = count_agents(open_windows) + len(state["launches"]) < MAX_AGENTS
            has_room = item.get("forced") or (fits and not memory["short"] and not memory["busy"])
            if bundle.startswith(OPS):
                if item.get("paused"):
                    item["waits_for"] = "a manual resume"
                elif get_window_pids(bundle):
                    item["waits_for"] = "its window to close"
                elif (item.get("after") or 0) > now:
                    item["waits_for"] = f"its time, {format_time(item['after'])}"
                elif has_display and has_room:
                    try:
                        resume_ops(bundle, get_resumed(item))
                    except (Refused, ValueError) as error:
                        print(f"dropped the task of {bundle}: {error}", flush=True)
                    continue
                else:
                    item["waits_for"] = get_room_wait(has_display, fits, memory)
                queue.append(item)
                continue
            if not folder.parent.is_dir() and not item.get("build"):
                print(f"dropped the task of {bundle}: its folder is gone", flush=True)
                continue
            # A pass that dies after a launch saves no state, and the next one reads it queued.
            if (folder / "session").exists() and (
                read_text(folder / "queued") == str(item["queued"])
            ):
                continue
            is_running = get_worktree_bundle_folder(bundle) in open_windows
            bare = bundle in state.get("builds", {})
            container = is_running and get_bundle_container(bundle)
            can_start = has_display and (is_running or has_room)
            in_terminal = (folder / "terminal").exists() and (container or is_held(folder))
            large = (item.get("resume") or in_terminal) and get_large_context(item, folder)
            if large and not in_terminal:
                make_fresh(item, folder, large)
            earlier = next((kept for kept in queue if kept["bundle"] == bundle), None)
            if earlier:
                item["waits_for"] = (
                    f"the task queued before it for the bundle to start (from {earlier['parent']},"
                    f" since {format_time(earlier['queued'])})"
                )
            elif item.get("paused"):
                item["waits_for"] = "a manual resume"
            elif is_deleting(bundle):
                item["waits_for"] = "the deletion of its checkout"
            elif not large and goes_to_terminal(item, folder, now) and tell_terminal(item):
                continue
            elif is_busy(bundle, is_running or bundle in state["launches"]):
                item["waits_for"] = get_previous_end(folder)
            elif free < DISK_STOP and (
                in_terminal or not get_agent_worker(item, folder, is_running, bare)[0]
            ):
                item["waits_for"] = f"disk space ({free:.0f} GB left, {DISK_STOP:.0f} needed)"
            elif in_terminal and not (waits_for := get_terminal_wait(item, now)) and (
                large
                or item.get("fresh")
                or (
                    not item.get("resume")
                    and (item.get("provider") or "claude") != read_provider(bundle)
                )
            ):
                if not item.get("resume") and (item.get("provider") or "claude") != read_provider(bundle):
                    leave_switched_terminal(item, folder)
                else:
                    leave_large_terminal(item, folder, large)
                item["waits_for"] = "the terminal of the previous agent of the bundle to close"
            elif in_terminal and not waits_for:
                hand_to_terminal(item)
                continue
            elif in_terminal:
                item["waits_for"] = waits_for
            elif container and has_window(container):
                if (item.get("provider") or "claude") == "gemini":
                    item["waits_for"] = "its VS Code window to close"
                else:
                    # The claude-autoopen extension of the window starts it.
                    item["task"] = get_resumed(item)
                    write_task(item)
                    continue
            elif (item.get("after") or 0) > now:
                item["waits_for"] = f"its time, {format_time(item['after'])}"
            elif item.get("github") and not is_github_up():
                item["waits_for"] = "the GitHub connection of the host"
                ask_github()
            elif item.get("login") and not has_login():
                item["waits_for"] = (
                    "the main login of claude-switch, which claude-switch-renew renews"
                )
            elif remote_agent.is_remote(folder.parent):
                if not (waits_for := type_remote(item)):
                    continue
                item["waits_for"] = waits_for
            elif bundle in building_for_worker:
                item["waits_for"] = "its build here, then a worker"
            elif item.get("build") and get_agent_worker({**item, "build": None}, folder, False)[0]:
                if not is_github_up():
                    item["waits_for"] = "the GitHub connection of the host"
                    ask_github()
                elif building_for_worker:
                    item["waits_for"] = f"the build of {min(building_for_worker)} here"
                else:
                    building_for_worker.add(bundle)
                    state.setdefault("building", []).append(bundle)
                    start_job(
                        item["parent"],
                        "build",
                        lambda log, bundle=bundle, build=item["build"]: build_for_worker(
                            log, bundle, build
                        ),
                        lock=None,
                        bundle=bundle,
                    )
                    item["waits_for"] = "its build here, then a worker"
            elif (worker := get_agent_worker(item, folder, is_running, bare))[0]:
                item["task"] = get_resumed(item)
                write_task(item)
                # The job waits for the lock of the bundle: meanwhile no pass starts another task.
                touch(folder / "remote-starting")
                WORKERS.send_agent(worker[0], bundle)
                start_job(
                    item["parent"],
                    "remote-agent",
                    lambda log, bundle=bundle, worker=worker[0]: start_remote(log, bundle, worker),
                    lock=None,
                    bundle=bundle,
                )
                continue
            elif worker[1]:
                item["waits_for"] = worker[1]
            elif can_start and starting:
                item["waits_for"] = f"the agent of {starting} to start"
                paced = True
            elif can_start:
                item["task"] = get_resumed(item)
                if item.get("build"):
                    prepare_folder(bundle)
                    state.setdefault("builds", {})[bundle] = item.pop("build")
                    item["task"] = f"{NOT_BUILT}\n\n{item['task']}"
                write_task(item)
                if not is_running:
                    state["launches"][bundle] = now
                start_job(
                    item["parent"],
                    "spawn",
                    lambda log, bundle=bundle: open_terminal(log, bundle),
                    lock=None,
                    bundle=bundle,
                )
                starting = bundle
                continue
            else:
                item["waits_for"] = get_room_wait(has_display, fits, memory)
                if not is_running and not bare and get_task_where(item, folder) == "auto":
                    item["waits_for"] += f", or {get_worker_wait()}"
            queue.append(item)
        for item in queue:
            kind = get_wait_limit(item["waits_for"])[0]
            if item.get("wait_kind") != kind:
                item.update(wait_kind=kind, waits_since=now)
        state["queue"] = queue
        write_state(state)
    return paced


def get_room_wait(has_display, fits, memory):
    if not has_display:
        return "a desktop session"
    if not fits:
        return "a slot"
    if memory["short"]:
        return "memory on the host"
    return "the CPU of the host"


def log_addresses(*containers):
    """Print the bundle or the container behind each address, as a gateway log shows only that."""
    inspect = subprocess.run(
        ["podman", "inspect", *containers],
        capture_output=True,
        check=False,
        text=True,
    )
    for container in json.loads(inspect.stdout or "[]"):
        folder = (container["Config"].get("Labels") or {}).get("devcontainer.local_folder")
        name = os.path.basename(folder) if folder else container["Name"]
        for network in (container["NetworkSettings"].get("Networks") or {}).values():
            if network.get("IPAddress"):
                print(f"address {network['IPAddress']} {name}", flush=True)


def keep_launching():
    def on_events():
        running = subprocess.run(
            ["podman", "ps", "-q"],
            capture_output=True,
            check=False,
            text=True,
        ).stdout.split()
        if running:
            log_addresses(*running)
        delete_safely()
        while True:
            proc = subprocess.Popen(
                [
                    "podman",
                    "events",
                    "--filter",
                    "type=container",
                    "--filter",
                    "event=start",
                    "--filter",
                    "event=died",
                    "--format",
                    "{{.ID}} {{.Status}}",
                ],
                stdout=subprocess.PIPE,
                text=True,
            )
            for line in proc.stdout:
                note_container_event()
                container, _, status = line.strip().partition(" ")
                if status == "start":
                    log_addresses(container)
                launch_safely()
                if status == "died":
                    delete_safely()
            proc.wait()
            note_container_event()
            time.sleep(5)

    def on_timer():
        checked = float("-inf")
        while True:
            warn_disk()
            delete_safely()
            restore_safely()
            restart_safely()
            free_safely()
            tell_safely()
            try:
                keep_remote_agents()
                outside.collect_all()
                ask_orphans()
                bring_back_short()
            except Exception:
                traceback.print_exc()
            if time.monotonic() - checked > REVIEW_CHECK:
                checked = time.monotonic()
                drop_reviews_safely()
                log_memory()
                log_cpu_safely()
                build_node_modules_safely()
            time.sleep(START_CHECK if launch_safely() else 60)

    def on_told():
        remotes, listed, asked = {}, float("-inf"), float("-inf")
        while True:
            try:
                if time.monotonic() - listed > REMOTE_LIST_EVERY:
                    remotes, listed = get_remote_agents(), time.monotonic()
                tell_remote_agents(remotes)
                if time.monotonic() - asked > DIALOG_EVERY:
                    asked = time.monotonic()
                    ask_dialogs(get_dialog_places())
            except Exception:
                traceback.print_exc()
            time.sleep(REMOTE_TOLD_EVERY)

    threading.Thread(target=on_events, daemon=True).start()
    threading.Thread(target=on_timer, daemon=True).start()
    threading.Thread(target=on_told, daemon=True).start()


def launch_safely():
    try:
        paced = launch_queued()
    except Exception:
        traceback.print_exc()
        return False
    return paced


def get_task_where(item, folder):
    """Where a task starts: `local`, `auto`, `worker` or `worker:NAME`. The session of an ops
    agent window starts here, and so does any with no worker, or `auto` until REMOTE_AUTO."""
    where = item.get("where") or read_text(folder / "where") or "auto"
    if item["bundle"].startswith(OPS) or not WORKERS.names:
        return "local"
    if where == "auto" and not REMOTE_AUTO:
        return "local"
    return where


def get_agent_worker(item, folder, is_running, bare=False):
    """(the worker that starts the agent of this task, why it waits): a task goes `auto` by
    default, to a worker with an agent place, else here; one placed on a worker waits for it
    (README.md, "Remote agents"). A bundle open in a window stays here, and so does one not built
    yet until build_for_worker built it, or one whose agent started `bare` here and built nothing
    since. One placed on a worker waits for its container to stop here.
    """
    where = get_task_where(item, folder)
    if item.get("provider") == "gemini" or item.get("model") in GEMINI_MODELS:
        return None, None
    if where == "local" or item.get("build") or bare:
        return None, None
    if is_running:
        return None, None if where == "auto" else "its container here to stop"
    wanted = where.removeprefix("worker:") if where.startswith("worker:") else None
    found = WORKERS.choose_agent(wanted)
    if found or where == "auto":
        return found, None
    return None, get_worker_wait(wanted)


def get_worker_wait(wanted=None):
    names = [wanted] if wanted else WORKERS.names
    waits = [wait[1] for name in names if (wait := WORKERS.get_agent_wait(name))]
    return "a place for an agent" + (
        f": {'; '.join(waits)}" if waits else f" on {wanted or 'a worker'}"
    )


def build_for_worker(log, bundle, build):
    """Make here the bundle of a task a worker would take, as a worker makes no bundle (Seb,
    2026-11-02). Its task then starts as any other, on a worker with a place, else here. After a
    failed build the task keeps it and starts here, in its bare folder, as before."""
    built = False
    try:
        prepare_folder(bundle)
        run_script(log, *build)
        built = True
    except Exception as error:
        log.write(traceback.format_exc())
        print(f"{bundle}: its build for a worker failed, it starts here: {error}", flush=True)
    try:
        with state_lock:
            state = read_state()
            item = next(
                (item for item in state["queue"] if item["bundle"] == bundle and item.get("build")),
                None,
            )
            if item and built:
                item.pop("build")
            elif item:
                item.update(where="local", once=True)
            write_state(state)
    finally:
        building_for_worker.discard(bundle)
        set_building(bundle, False)
    launch_queued()


def start_remote(log, bundle, worker):
    """The agent of the task on WORKER, else here as any task, as it started nowhere."""
    agent = get_agent_folder(bundle)
    session = read_text(agent / "session") or str(uuid.uuid4())
    write_text(agent / "session", f"{session}\n")
    transcript = get_own_transcript(session, bundle)
    folder = pathlib.Path(get_worktree_bundle_folder(bundle))
    try:
        remote_agent.start(
            log, bundle, folder, worker, WORKERS, get_base_from_bundle_name(bundle), session,
            transcript is not None, env=session_env() if is_github_up() else None,
        )
    except Exception as error:
        log.write(traceback.format_exc())
        print(f"{bundle}: its agent starts here, not on {worker}: {error}", flush=True)
        queue_here(bundle)
        return
    finally:
        WORKERS.end_send(worker, bundle)
    print(f"{bundle}: its agent started on {worker}", flush=True)


def queue_here(bundle):
    """Queue again, to start here that once, the task of a bundle whose agent started on no
    worker: its queue entry went when its start began."""
    agent = get_agent_folder(bundle)
    transcript = get_own_transcript(read_text(agent / "session"), bundle)
    provider = read_provider(bundle)
    model = model_for_provider(provider, read_text(agent / "model"))
    task = {
        "task": read_text(agent / "task.md") or GO_ON,
        "where": "local",
        "once": True,
        "priority": get_task_priority(bundle),
        "effort": read_text(agent / "effort") or None,
        "model": model,
        "provider": provider,
        "resume": transcript is not None,
    }
    enqueue(read_text(agent / "parent") or HOST, bundle, task)


def keep_remote_agents():
    """Each remote agent: its tunnel up, its end once its job ended, and its job ended once it
    gave its verdict FREE_AFTER ago, as a terminal closes here. While a worker leaves,
    a bundle placed on it with no agent there runs its next tasks here. An agent its worker no
    longer lists ends as lost, and a start no job of this daemon runs is dropped with its
    stand-in, its task queued here, each with a `stale wait` line: the tasks behind them waited
    for good (README.md, "Stuck tasks").
    """
    root = pathlib.Path(get_worktree_container_folder())
    remotes = [folder / ".agent" / "remote.json" for folder in get_remote_folders()]
    remote_agent.take_left_notes(get_bundle_path)
    queued = set()
    if remotes:
        with state_lock:
            state = read_state()
        queued = {item["bundle"] for item in state["queue"]} | set(state.get("deletions", []))
    hok_waiting = None
    hok_read_once = False
    for found in remotes:
        folder = found.parent.parent
        bundle = folder.name
        try:
            line, lost = remote_agent.keep(bundle, folder, WORKERS)
            done = get_mtime(found.parent / "done")
            session = read_text(found.parent / "session")
            remote = remote_agent.read_remote(folder)
            if line is None and remote and not done:
                line = end_typed_turn(bundle, found.parent, session)
            if line is None and remote and is_gone(bundle, remote):
                line, lost = remote_agent.finish(bundle, folder, {"reason": "gone from its worker"})
                line = line and f"stale wait: {line}"
            elif line is None and remote and WORKERS.is_leaving(remote["worker"]):
                line = leave_worker(bundle, folder, remote["worker"], done, session)
            elif (
                line is None
                and done
                and time.time() - done > FREE_AFTER
                and bundle not in queued
                and not (found.parent / "pause").exists()
                and not is_deleting(bundle)
                and is_remote_free(bundle, session, hok_waiting=())
            ):
                if not hok_read_once:
                    hok_waiting = get_hok_callers()
                    hok_read_once = True
                if hok_waiting is not None and bundle not in hok_waiting:
                    line = remote_agent.end(bundle, folder)
        except Exception:
            traceback.print_exc()
            continue
        if line:
            print(line, flush=True)
        if lost and not (found.parent / "done").exists():
            if get_own_transcript(read_text(found.parent / "session"), bundle):
                enqueue(HOST, bundle, {"task": GO_ON, "resume": True})
            else:
                enqueue(HOST, bundle, {"task": read_text(found.parent / "task.md") or GO_ON})
    for starting in sorted(root.glob("*/*/.agent/remote-starting")):
        bundle = starting.parent.parent.name
        age = time.time() - (get_mtime(starting) or 0)
        if (
            age > REMOTE_GONE_AFTER
            and not (starting.parent / "remote.json").exists()
            and not WORKERS.is_sending(bundle)
        ):
            starting.unlink(missing_ok=True)
            remote_agent.drop_start(bundle)
            line = f"stale wait: {bundle}: no start of its agent runs on a worker"
            if (starting.parent / "task.md").exists() and not (starting.parent / "done").exists():
                queue_here(bundle)
                line += ", its task is queued here"
            print(line, flush=True)
    leaving = {f"worker:{name}": name for name in WORKERS.names if WORKERS.is_leaving(name)}
    for placed in sorted(root.glob("*/*/.agent/where")) if leaving else ():
        folder = placed.parent.parent
        name = leaving.get(read_text(placed))
        if name and not remote_agent.is_remote(folder):
            set_place(folder.name, "local")
            print(f"{folder.name}: placed here, {name} is leaving", flush=True)


def ask_orphans():
    """One card for each agent a worker listed for REMOTE_GONE_AFTER that no bundle here has: its
    folder is gone, or names no agent on that worker, so nothing would stop it (2026-11-02:
    saas-19.2-website-snippets-leak-runbot-955924--seb ran a day on sebpc after its deletion).
    His yes cancels its job. Asked once per run of this daemon, as he may say no."""
    listed, _silent = WORKERS.list_jobs()
    seen = set()
    for job in listed:
        worker, bundle = job["worker"], job["bundle"]
        try:
            folder = pathlib.Path(get_worktree_bundle_folder(bundle))
        except IndexError:
            continue
        if job["state"] != "agent" or is_known_agent(worker, bundle, folder):
            continue
        seen.add((worker, bundle))
        since = orphans.setdefault((worker, bundle), time.time())
        if since and time.time() - since > REMOTE_GONE_AFTER:
            orphans[(worker, bundle)] = None
            print(hold_orphan(worker, bundle, job["since"], folder, job.get("job")), flush=True)
    for key in [key for key, since in orphans.items() if since and key not in seen]:
        del orphans[key]


def bring_back_short():
    """The agent of a worker whose run waited there RUN_MEMORY_WAIT for memory comes back here,
    as deck's Move to local: its claude stops in that tool call, its session goes on here, and
    its runs take the queue of the laptop. An agent there has no laptop to run it on, as a run
    sent there from here has (Seb, 2026-12-07: a run of an agent of sebpc waited 1.8 h)."""
    listed, _silent = WORKERS.list_jobs()
    for job in listed:
        bundle = job["bundle"]
        if job["state"] != "waiting" or job["blocker"] != "memory":
            continue
        if time.time() - job["since"] < RUN_MEMORY_WAIT:
            continue
        try:
            folder = pathlib.Path(get_worktree_bundle_folder(bundle))
        except IndexError:
            continue
        remote = remote_agent.read_remote(folder)
        if not remote or remote["worker"] != job["worker"]:
            continue
        key = (bundle, remote["job"])
        if key in brought_back:
            continue
        brought_back.add(key)
        try:
            place_agent(HOST, {}, {"bundle": bundle, "where": "local"})
        except (Refused, ValueError) as error:
            print(f"{bundle}: its run waits for memory on {job['worker']}, kept there: {error}", flush=True)
            continue
        minutes = round((time.time() - job["since"]) / 60)
        print(
            f"{bundle}: its run waited {minutes} min for memory on {job['worker']}, its agent comes back here",
            flush=True,
        )


def forget_gone():
    """Each bundle a worker keeps that is gone here, unused there for GONE_UNUSED, is dropped
    there: a deletion here never reached the worker, which kept it 14 days (2026-12-09: 26 of
    the 59 bundles of sebpc, its disk at its floor and Deck CI refused). One whose agent
    started there and whose end did not come back stays: its tree may hold commits that this
    machine lacks (Seb, 2026-11-03)."""
    listed, silent = WORKERS.list_jobs()
    silent = {entry["worker"] for entry in silent}
    for name in WORKERS.names:
        if name in silent or not WORKERS.is_up(name):
            continue
        try:
            disk = WORKERS.look(name, "disk", 1)
        except Refused:
            continue
        busy = {job["bundle"] for job in listed if job["worker"] == name}
        agents = {agent["bundle"]: agent for agent in disk.get("agents") or () if type(agent) is dict}
        for entry in disk.get("bundles") or ():
            bundle = entry.get("bundle") if type(entry) is dict else None
            unused = entry.get("unused") if type(entry) is dict else None
            if type(bundle) is not str or type(unused) not in (int, float) or unused < GONE_UNUSED:
                continue
            try:
                folder = get_worktree_bundle_folder(bundle)
            except (IndexError, ValueError):
                continue
            base = os.path.dirname(folder)
            if not os.path.isdir(base) or glob.glob(os.path.join(glob.escape(os.path.dirname(base)), "*", bundle)):
                continue
            if os.path.lexists(folder) or bundle in busy or WORKERS.is_sending(bundle):
                continue
            agent = agents.get(bundle) or {}
            end = agent.get("end") if type(agent.get("end")) is dict else {}
            started, ended = agent.get("started"), agent.get("ended")
            back = end.get("back") is True and ended is not None and started is not None and ended <= started
            if started is not None and not back:
                if (name, bundle) not in kept_gone:
                    kept_gone.add((name, bundle))
                    print(f"{bundle}: gone here, kept on {name}: its agent's tree never came back", flush=True)
                continue
            try:
                WORKERS.forget(name, bundle)
            except Refused as error:
                print(f"{bundle}: gone here, not forgotten on {name}: {error}", flush=True)
                continue
            print(f"{bundle}: gone here, forgotten on {name}", flush=True)


def keep_forgetting_gone():
    while True:
        time.sleep(GONE_EVERY)
        try:
            forget_gone()
        except Exception:
            traceback.print_exc()


def is_known_agent(worker, bundle, folder):
    """Whether the agent a worker lists is the one of a bundle here, or one starting or moving."""
    remote = remote_agent.read_remote(folder)
    if remote:
        return remote["worker"] == worker
    return remote_agent.is_remote(folder) or WORKERS.is_sending(bundle) or bundle in moving_back


def hold_orphan(worker, bundle, since, folder, listed_job=None):
    """The card of an agent no bundle here has, or why there is none: the job to cancel is the
    one of the record of its start, else the one the worker lists (2026-12-07: an agent of
    sebpc with no record here held 1 GB there 3 days, and a run waited on it)."""
    record = remote_agent.load_remote(remote_agent.record_path(bundle))
    if not record or record["worker"] != worker:
        record = {"worker": worker, "job": listed_job} if listed_job else None
    if not record:
        return f"stale wait: {bundle}: its agent runs on {worker}, and nothing here names its job"
    sessions = list((TRANSCRIPTS / bundle).glob("*.jsonl")) if BUNDLE_NAME.fullmatch(bundle) else []
    newest = max(sessions, key=get_mtime, default=None)
    written = newest and format_time(get_mtime(newest))
    item = {
        "client": HOST,
        "key": f"orphan {worker} {bundle}",
        "lines": [
            f"job {record['job']}, on {worker} since {format_time(since)}",
            f"the bundle here has no agent on {worker}"
            if folder.is_dir()
            else "its bundle has no folder here",
            f"its newest session here: {newest.stem}, written last at {written}"
            if newest
            else "no session of it here",
            f"its tree stays on {worker} until the worker drops it (14 days, or a short fast disk)",
        ],
        "reason": "no bundle here has this agent, so nothing would stop it",
        "send": {"orphan": {"worker": worker, "bundle": bundle, "job": record["job"]}},
        "title": f"cancel the agent of {bundle} on {worker}",
        "yes": f"its job is cancelled on {worker}, and its tunnel and stand-in here go",
    }
    return f"{bundle}: its agent runs on {worker} with no bundle here: hok {hold(item)}"


def send_orphan(item):
    """Seb's yes to cancel an agent no bundle here has. A bundle whose agent went back to a worker
    since keeps its stand-in, as the stand-in is named after the bundle."""
    worker, bundle, job = (item["send"]["orphan"][key] for key in ("worker", "bundle", "job"))
    try:
        remote_agent.ssh(WORKERS, worker, "cancel", bundle, job, timeout=60)
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"{worker}: {error}") from None
    record = remote_agent.load_remote(remote_agent.record_path(bundle)) or {}
    folder = pathlib.Path(get_worktree_bundle_folder(bundle))
    if record.get("job") == job and not remote_agent.is_remote(folder):
        remote_agent.drop_orphan(bundle, record)
    print(f"{bundle}: its agent on {worker} is cancelled, no bundle here had it", flush=True)
    return f"the agent of {bundle} on {worker} is cancelled (job {job}), its tree stays there"


def is_gone(bundle, remote):
    """Whether the worker of a remote agent listed no agent of its bundle for REMOTE_GONE_AFTER,
    in answers asked after its start: its job ended there and its end never came here. Not
    while it moves back, which ends it on its own."""
    listed = WORKERS.lists_agent(remote["worker"], bundle, remote.get("started", 0))
    job = (bundle, remote["job"])
    if listed or bundle in moving_back:
        missing_agents.pop(job, None)
    if listed is not False or bundle in moving_back:
        return False
    return time.time() - missing_agents.setdefault(job, time.time()) > REMOTE_GONE_AFTER


def leave_worker(bundle, folder, worker, done, session):
    """The agent of a bundle on a worker that leaves (README.md, "Remote agents"): one at work
    goes on here in a terminal, same session; an idle one that gave its verdict stops there. The
    next tasks of both run here. Once per bundle while its move runs; one whose claude has not
    started yet waits for it. Returns a line for the journal or None."""
    if bundle in moving_back:
        return None
    if done and get_session_status(bundle, session) != "busy":
        if remote_agent.end(bundle, folder):
            set_place(bundle, "local")
            return f"{bundle}: its agent stops on {worker}, the worker is leaving"
        return None
    if not get_transcript(session, bundle):
        return None
    moving_back.add(bundle)

    def work(log):
        try:
            log.write(remote_agent.move_back(log, bundle, folder, WORKERS) + "\n")
            set_place(bundle, "local")
            open_terminal(log, bundle, takeover=f"{bundle}: back from its worker, same session")
        finally:
            moving_back.discard(bundle)

    start_job(HOST, "bring-back", work, lock=None, bundle=bundle)
    return f"{bundle}: back from {worker}, the worker is leaving"


def bring_back(caller, query, body):
    """The agent of a bundle back from its worker, its session going on in a terminal here
    (README.md, "Remote agents"). The host or that bundle asks."""
    bundle = body.get("bundle") or ""
    if caller not in (HOST, bundle):
        raise Refused("bring-back: only the host and the bundle itself")
    if not BUNDLE_NAME.fullmatch(bundle) or not os.path.isdir(get_worktree_bundle_folder(bundle)):
        raise ValueError(f"no bundle folder for {bundle}")
    folder = pathlib.Path(get_worktree_bundle_folder(bundle))
    if not remote_agent.is_remote(folder):
        raise Refused(f"the agent of {bundle} runs here already")

    def work(log):
        log.write(remote_agent.move_back(log, bundle, folder, WORKERS) + "\n")
        open_terminal(log, bundle, takeover=f"{bundle}: back from its worker, same session")

    return start_job(caller, "bring-back", work, lock=None, bundle=bundle)


def place_agent(caller, query, body):
    """Put the agent of a bundle here (`local`) or on a worker of WORKERS (README.md, "Remote
    agents"). An agent at work goes on with its session there, first of the tasks of its bundle:
    after its turn here, as for a requeue, or once its work tree came back from its worker. One
    that gave its verdict and is idle closes here, and any other bundle keeps the place for its
    next task. Only the host asks."""
    bundle, where = body.get("bundle") or "", body.get("where")
    if caller != HOST:
        raise Refused("place: only the host and the ops container move an agent")
    if set(body) != {"bundle", "where"} or where not in ("auto", "local", *WORKERS.names):
        raise ValueError(
            f"place: a bundle, and where: {', '.join(('auto', 'local', *WORKERS.names))}"
        )
    if not BUNDLE_NAME.fullmatch(bundle) or not os.path.isdir(get_worktree_bundle_folder(bundle)):
        raise ValueError(f"no bundle folder for {bundle}")
    provider = read_provider(bundle)
    if provider == "gemini" and where not in ("auto", "local"):
        raise ValueError("gemini agents currently run locally only (--where local or auto)")
    if where == "auto":
        set_place(bundle, where)
        launch_queued()
        return 200, {"bundle": bundle, "where": where}
    folder = pathlib.Path(get_worktree_bundle_folder(bundle))
    agent = get_agent_folder(bundle)
    remote = remote_agent.read_remote(folder)
    with state_lock:
        state = read_state()
    if remote and remote["worker"] == where:
        raise Refused(f"the agent of {bundle} runs on {where} already")
    if not remote and remote_agent.is_remote(folder):
        raise Refused(f"the agent of {bundle} is starting on a worker: move it once it runs")
    if bundle in state["launches"]:
        raise Refused(f"the agent of {bundle} is starting here: move it once it runs")
    if where != "local" and (unreachable := WORKERS.get_unreachable(where)):
        if unreachable[0] == "no link":
            WORKERS.ask(where)
        raise Refused(unreachable[1])
    container = get_bundle_container(bundle)
    if not remote and where != "local" and container and has_window(container):
        raise Refused(f"{bundle} is open in a window: its agent stays here until it closes")
    session = read_text(agent / "session")
    in_terminal = not remote and bool(session and get_window_pids(bundle))
    if in_terminal and where == "local":
        raise Refused(f"the agent of {bundle} runs here already")
    done = (agent / "done").exists()
    goes_on = (remote or in_terminal) and (
        not done or get_session_status(bundle, session) == "busy"
    )
    if goes_on and any(item["bundle"] == bundle and item.get("resume") for item in state["queue"]):
        raise Refused(f"the session of {bundle} is queued already")
    if goes_on and not get_transcript(session, bundle):
        raise Refused(f"the claude of {bundle} has not started yet: move it once it runs")
    model = model_for_provider(provider, read_text(agent / "model"))
    task = {
        "priority": get_task_priority(bundle),
        **({"provider": provider} if provider != "claude" else {}),
        **({"model": model} if model else {}),
        "resume": True,
        "task": GO_ON,
    }
    if remote:

        def work(log):
            log.write(remote_agent.move_back(log, bundle, folder, WORKERS) + "\n")
            if where == "local":
                open_terminal(log, bundle, takeover=f"{bundle}: back from its worker, same session")
                return
            if (agent / "remote-back").exists() or (agent / "remote-lost").exists():
                kept = read_text(agent / "where") or "local"
                log.write(f"{bundle}: its work tree did not come back, it stays {kept}\n")
            else:
                set_place(bundle, where)
            if goes_on:
                enqueue(caller, bundle, task, first=True)
                log.write(f"{bundle}: its session is queued to go on, same session\n")

        return start_job(caller, "place", work, lock=None, bundle=bundle)
    set_place(bundle, where)
    answer = {"bundle": bundle, "where": where}
    if not in_terminal:
        launch_queued()
        return 200, answer
    # Queued before the window closes: stop_after_turn tells that task when it cut a turn.
    if goes_on:
        answer |= enqueue(caller, bundle, task, first=True)
    why = f"when Seb moved it to {where}"
    args = bundle, session, why, not done
    threading.Thread(target=stop_after_turn, args=args, daemon=True).start()
    return 202, {**answer, "wait": PAUSE_WAIT}


def set_place(bundle, where):
    """Where the next tasks of a bundle start, `.agent/where` over the `where` of its queued
    tasks."""
    agent = get_agent_folder(bundle)
    agent.mkdir(exist_ok=True)
    if where == "auto":
        (agent / "where").unlink(missing_ok=True)
    else:
        write_text(agent / "where", "local\n" if where == "local" else f"worker:{where}\n")
    with state_lock:
        state = read_state()
        for item in state["queue"]:
            if item["bundle"] == bundle:
                item.pop("where", None)
        write_state(state)


def delete_safely():
    try:
        close_deleted()
        delete_stopped()
    except Exception:
        traceback.print_exc()


def restart_safely():
    try:
        restart_old_terminal()
    except Exception:
        traceback.print_exc()


def restore_safely():
    try:
        restore_lost_windows()
    except Exception:
        traceback.print_exc()


def free_safely():
    for free in (free_done_terminals, requeue_failed_terminals, requeue_usage_limited, requeue_silent_reviewers):
        try:
            free()
        except Exception:
            traceback.print_exc()


def tell_safely():
    try:
        tell_verdicts()
    except Exception:
        traceback.print_exc()


def drop_reviews_safely():
    for drop in (stop_replaced_reviewers, drop_idle_reviews, drop_closed_pairs):
        try:
            drop()
        except Exception:
            traceback.print_exc()


def log_cpu_safely():
    try:
        log_cpu()
    except Exception:
        traceback.print_exc()


def local_branches(bundle):
    return [
        repo
        for repo in get_repos()
        if subprocess.run(
            [*GIT, "rev-parse", "--verify", "--quiet", f"refs/heads/{bundle}"],
            capture_output=True,
            check=False,
            cwd=get_repo_folder(repo),
        ).returncode
        == 0
    ]


def is_made(folder):
    """Whether create or fetch reached its end, where they leave this file (a link, before)."""
    return os.path.exists(f"{folder}/{MADE}") or os.path.islink(f"{folder}/.devcontainer")


def get_unpushed(bundle, repo):
    return subprocess.run(
        [*GIT, "log", "--oneline", f"refs/heads/{bundle}", "--not", "--remotes"],
        capture_output=True,
        check=False,
        cwd=get_repo_folder(repo),
        text=True,
    ).stdout.strip()


def fetch_dev_branch(bundle, repo):
    """Whether the branch of the bundle was fetched from its dev remote. A push git-gate held goes
    out from the gate at Seb's yes, so the dev remote ref of the base repo stays on the head
    before."""
    refspec = f"+refs/heads/{bundle}:{get_remote_dev_ref(bundle, repo)}"
    try:
        return not subprocess.run(
            [*GIT, "fetch", "--quiet", "--no-write-fetch-head", "--no-auto-maintenance"]
            + [get_remote_dev_repo(repo), refspec],
            capture_output=True,
            check=False,
            cwd=get_repo_folder(repo),
            env=session_env(),
            timeout=FETCH_TIMEOUT,
        ).returncode
    except subprocess.TimeoutExpired:
        return False


def prune_dev_branch(bundle, repo):
    """Drop the dev remote ref of the branch when the dev remote has the branch no more: git-gate
    sends a deletion from the gate at Seb's yes, which leaves that ref in the base repo. A remote
    that does not answer keeps it."""
    folder, ref = get_repo_folder(repo), get_remote_dev_ref(bundle, repo)
    if subprocess.run(
        [*GIT, "rev-parse", "--verify", "--quiet", ref],
        capture_output=True,
        check=False,
        cwd=folder,
    ).returncode:
        return
    try:
        listed = subprocess.run(
            [*GIT, "ls-remote", "--exit-code", get_remote_dev_repo(repo), f"refs/heads/{bundle}"],
            capture_output=True,
            check=False,
            cwd=folder,
            env=session_env(),
            timeout=FETCH_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return
    if listed.returncode == 2:
        subprocess.run(
            [*GIT, "update-ref", "-d", ref], capture_output=True, check=False, cwd=folder
        )


def check_unpushed(bundle, script):
    for repo in local_branches(bundle):
        if get_unpushed(bundle, repo) and (
            not fetch_dev_branch(bundle, repo) or get_unpushed(bundle, repo)
        ):
            raise Refused(f"{bundle} has unpushed commits in {repo}, {script} would reset them")


def get_branch_prs(repo, branch):
    """The PRs whose head is this branch, of any state: their state by `owner/name#number`."""
    github_repo = get_github_repo(repo)
    res = subprocess.run(
        ["gh", "pr", "list", "-R", github_repo, "--head", branch, "--state", "all"]
        + ["--json", "number,state"],
        capture_output=True,
        check=False,
        text=True,
    )
    if res.returncode:
        raise Refused(f"gh failed on the PRs of {branch}: {res.stderr.strip()}")
    return {f"{github_repo}#{pr['number']}": pr["state"].lower() for pr in json.loads(res.stdout)}


def get_branch_ref(bundle, repo):
    """The head of the branch of the bundle: while its agent runs on a worker, the one it sent
    back (remote-runs README, "Agents"), as the branch here moves only once its work tree is back.
    """
    mirror = f"refs/remote-runs/{bundle}/{repo}/{bundle}"
    if remote_agent.is_remote(pathlib.Path(get_worktree_bundle_folder(bundle))) and not (
        subprocess.run(
            [*GIT, "rev-parse", "--verify", "--quiet", mirror],
            capture_output=True,
            check=False,
            cwd=get_repo_folder(repo),
        ).returncode
    ):
        return mirror
    return f"refs/heads/{bundle}"


def get_cherry(bundle, repo):
    """The commits of the branch over its base, each with whether the base has its change under
    another sha (same patch-id). Empty when the base is not fetched.
    """
    base = get_remote_ref(get_base_for_repo(get_base_from_bundle_name(bundle), repo), repo)
    lines = subprocess.run(
        [*GIT, "cherry", base, get_branch_ref(bundle, repo)],
        capture_output=True,
        check=False,
        cwd=get_repo_folder(repo),
        text=True,
    ).stdout.splitlines()
    return {line[2:]: line.startswith("-") for line in lines}


def get_others_commits(bundle, repo, drop=()):
    """The committers of the commits of the branch no remote has, refused when one is Seb and its
    base does not have its change, unless the commit is in `drop`.
    """
    folder = get_repo_folder(repo)
    commits = [
        line.split()
        for line in subprocess.run(
            [*GIT, "log", "--format=%H %ce", get_branch_ref(bundle, repo), "--not", "--remotes"],
            capture_output=True,
            check=False,
            cwd=folder,
            text=True,
        ).stdout.splitlines()
    ]
    me = subprocess.run(
        [*GIT, "config", "user.email"],
        capture_output=True,
        check=False,
        cwd=folder,
        text=True,
    ).stdout.strip()
    cherry = get_cherry(bundle, repo) if commits else {}
    work = [committer for sha, committer in commits if not cherry.get(sha) and sha not in drop]
    if work and (not me or me in work):
        raise Refused(f"{bundle} has commits in {repo} that no remote has")
    return [committer for _sha, committer in commits]


def check_uncommitted(bundle):
    """Refused when a worktree of the bundle has a file not committed, which --force would drop.
    The files a cut delete_bundle.py removed are none (delete_bundle.get_uncommitted)."""
    cut = (DELETING / bundle).exists()
    for repo in get_repos():
        worktree = get_worktree_bundle_repo_folder(bundle, repo)
        if os.path.isdir(worktree) and (
            files := get_uncommitted(
                subprocess.run(
                    [*GIT, "status", "--porcelain"],
                    capture_output=True,
                    check=False,
                    cwd=worktree,
                    text=True,
                ).stdout,
                cut,
            )
        ):
            shown = ", ".join(line.strip() for line in files[:UNCOMMITTED_SHOWN])
            more = f" and {len(files) - UNCOMMITTED_SHOWN} more" if len(files) > UNCOMMITTED_SHOWN else ""
            raise Refused(f"{bundle} has uncommitted files in {repo}: {shown}{more}")


def drop_probes(log, bundle):
    """Put each worktree of a reviewer bundle back on its commit: git-gate made it of committed
    revisions and its reviewer never commits, so a file left there is a probe (Seb's pick in hok,
    2026-12-07, after a probe test kept 16.0-odoo-review-8b22653024664b8eae82a6f3de5bec5c--seb)."""
    for repo in get_repos():
        worktree = get_worktree_bundle_repo_folder(bundle, repo)
        if not is_bundle_worktree(worktree):
            continue
        status = subprocess.run(
            [*GIT, "status", "--porcelain"], capture_output=True, check=False, cwd=worktree, text=True
        ).stdout
        if files := status.splitlines():
            log.write(f"{bundle} drops in {repo}: {', '.join(line.strip() for line in files)}\n")
            subprocess.run([*GIT, "reset", "--hard", "--quiet"], check=False, cwd=worktree)
            subprocess.run([*GIT, "clean", "-d", "--force", "--quiet"], check=False, cwd=worktree)


def get_review_commits(log, bundle, repo):
    """Unpushed commits on a reviewer bundle's branch, logged to drop: git-gate makes a reviewer
    bundle from base and the reviewer resets its branch onto the author's local commits, which no
    remote has once amended, challenged, or replaced."""
    commits = [
        line.split(" ", 1)
        for line in subprocess.run(
            [*GIT, "log", "--format=%H %s", get_branch_ref(bundle, repo), "--not", "--remotes"],
            capture_output=True,
            check=False,
            cwd=get_repo_folder(repo),
            text=True,
        ).stdout.splitlines()
    ]
    if commits:
        shown = ", ".join(f"{sha[:12]} {subject}" for sha, subject in commits)
        log.write(f"{bundle} drops unpushed commits in {repo}: {shown}\n")
    return [sha for sha, _subject in commits]


def get_dropped(bundle, commits):
    """The commits no PR needs, as full sha, subject and whether no remote has them by repo: each
    one named must be a commit of the branch over its base.
    """
    if bad := [commit for commit in commits if not re.fullmatch(r"[0-9a-f]{7,40}", commit)]:
        raise ValueError(f"not a commit sha of 7 characters or more: {', '.join(bad)}")
    dropped, left = {}, set(commits)
    for repo in local_branches(bundle):
        base = get_remote_ref(get_base_for_repo(get_base_from_bundle_name(bundle), repo), repo)
        over_base, unpushed = (
            subprocess.run(
                [*GIT, "log", "--format=%H %s", get_branch_ref(bundle, repo), "--not", *others],
                capture_output=True,
                check=False,
                cwd=get_repo_folder(repo),
                text=True,
            ).stdout.splitlines()
            for others in ([base], ["--remotes"])
        )
        for line in over_base:
            sha, _, subject = line.partition(" ")
            if named := {commit for commit in commits if sha.startswith(commit)}:
                dropped.setdefault(repo, []).append((sha, subject, line in unpushed))
                left -= named
    if left:
        raise ValueError(f"no commit of {bundle} over its base: {', '.join(sorted(left))}")
    return dropped


def check_deletion(bundle, drop=()):
    """What the deletion drops, a line by repo where the bundle has its branch, and whether
    delete_bundle needs --force. Refused while a repo holds work: a commit whose change its base
    does not have and that `drop` does not name, of Seb when no remote has it, else on a push no
    PR uses yet, an open PR, or a file not committed, which delete_bundle refuses too, after the
    yes (2026-12-07: a probe test left in master-threads-panel-lists-runbot-957862--seb).
    """
    lines, force = {}, False
    for repo in local_branches(bundle):
        pushed = subprocess.run(
            [*GIT, "rev-parse", "--verify", "--quiet", get_remote_dev_ref(bundle, repo)],
            capture_output=True,
            check=False,
            cwd=get_repo_folder(repo),
        )
        committers = get_others_commits(bundle, repo, drop)
        if pushed.returncode and not committers:
            lines[repo] = f"no commit of its own, not on {get_remote_dev_repo(repo)}"
            continue
        prs = get_branch_prs(repo, bundle)
        cherry = get_cherry(bundle, repo) if not prs else {}
        if not prs and not (cherry and all(cherry[sha] or sha in drop for sha in cherry)):
            raise Refused(
                f"{bundle} has commits in {repo} that no remote has"
                if pushed.returncode
                else f"{bundle} is pushed in {repo}, a PR may use it:"
                " --drop names each commit no PR needs",
            )
        if opened := [pr for pr, state in prs.items() if state == "open"]:
            raise Refused(f"{bundle} has an open PR in {repo}: {', '.join(opened)}")
        base = get_base_for_repo(get_base_from_bundle_name(bundle), repo)
        lines[repo] = ", ".join(f"{pr} {state}" for pr, state in prs.items()) or (
            f"its commits are in {base}"
            if all(cherry.values())
            else f"not on {get_remote_dev_repo(repo)}"
            if pushed.returncode
            else f"on {get_remote_dev_repo(repo)} with no PR, where it stays"
        )
        if committers:
            force = True
            lines[repo] += f", commits of {', '.join(sorted(set(committers)))} that no remote has"
    check_uncommitted(bundle)
    return lines, force


def add_repo(caller, query, body):
    """Add the worktree of a repo a bundle was made without. A container asks for its own only."""
    bundle = body.get("bundle") or ("" if caller == HOST else caller)
    if caller != HOST and bundle != caller:
        raise Refused("a bundle adds a repo to itself only")
    repo = body.get("repo") or ""
    if repo not in get_repos():
        raise ValueError(f"repo must be one of {', '.join(sorted(get_repos()))}")
    if not BUNDLE_NAME.fullmatch(bundle) or not is_made(get_worktree_bundle_folder(bundle)):
        raise ValueError(f"no bundle {bundle}")
    if os.path.exists(get_worktree_bundle_repo_folder(bundle, repo)):
        raise Refused(f"{repo} is already in {bundle}")

    def work(log):
        run_script(log, "add_repo.py", bundle, repo)
        return {"bundle": bundle, "repo": repo}

    return start_job(caller, "add-repo", work, bundle=bundle)


def get_leftovers(bundle):
    """The folders of a bundle that delete_bundle removes after its worktrees and branches: a
    failure there leaves them, about 1 GB, with no folder nor branch to name the bundle."""
    roots = (CLAUDE_CONFIG_CONTAINER, BUNDLE_DB_CONTAINER, EXTENSIONS_CONTAINER)
    return [path for root in roots if os.path.isdir(path := os.path.join(root, bundle))]


def delete(caller, query, body):
    """Hold the deletion of a bundle for Seb's yes in hok. A container asks for its own, or for
    the one of a bundle whose last task it queued."""
    bundle = body.get("bundle") or ("" if caller == HOST else caller)
    if not BUNDLE_NAME.fullmatch(bundle) or bundle in STICKY_BUNDLES:
        raise ValueError(f"not a bundle name: {bundle}")
    if caller not in (HOST, bundle, read_text(get_agent_folder(bundle) / "parent")):
        raise Refused("a bundle asks for the deletion of itself or of its children only")
    if HELD is None:
        raise Refused("no gateway-core beside useful-things: hok cannot list the deletion")
    check_native_owner(bundle)
    folder = get_worktree_bundle_folder(bundle)
    for repo in local_branches(bundle):
        prune_dev_branch(bundle, repo)
    dropped = get_dropped(bundle, body.get("drop") or [])
    drop = [sha for commits in dropped.values() for sha, _subject, _lost in commits]
    branches, _force = check_deletion(bundle, drop)
    folders = [folder] if os.path.isdir(folder) else get_leftovers(bundle)
    if not branches and not folders:
        raise ValueError(f"no bundle {bundle}")
    with state_lock:
        queued = next((item for item in read_state()["queue"] if item["bundle"] == bundle), None)
    report = get_report(bundle) if get_window_pids(bundle) else None
    groups = [group["title"] for group in tab_groups.get_groups().get(bundle, [])]
    item = {
        "client": caller,
        "key": f"delete {bundle}",
        "lines": [
            *(f"the folder {path}" for path in folders),
            *([f"the branch in {repo}: {line}" for repo, line in branches.items()] or ["no branch"]),
            *(
                f"its commit in {repo} that no remote has, lost: {sha[:12]} {subject}"
                if lost
                else f"its commit in {repo} with no PR, kept on a remote: {sha[:12]} {subject}"
                for repo, commits in dropped.items()
                for sha, subject, lost in commits
            ),
            "its container, and the databases named after it",
            *([f"its queued task, from {queued['parent']}"] if queued else []),
            *([f"its tab groups in Firefox: {', '.join(groups)}"] if groups else []),
            *(
                ["its agent window, which ends on this report:"]
                + [f"  {line}".rstrip() for line in report.splitlines()]
                if report
                else []
            ),
        ],
        "reason": str(body.get("reason") or ""),
        "send": {"bundle": bundle, **({"drop": drop} if drop else {})},
        "title": f"delete the bundle {bundle}",
        "yes": f"once its agent ended its turn, {get_stop(bundle)}, then delete_bundle deletes it",
    }
    return 200, {"bundle": bundle, "held": hold(item)}


def get_stop(bundle):
    """What ends the agent of a bundle Seb said yes to delete, before delete_bundle runs."""
    remote = remote_agent.read_remote(pathlib.Path(get_worktree_bundle_folder(bundle)))
    if remote:
        return f"it stops on {remote['worker']} and its work tree comes back"
    return "its window closes and its container stops"


def get_report(bundle):
    """The report of the verdict of a bundle's agent when its session ended on it: its agent
    window then shows nothing more to read."""
    agent = get_agent_folder(bundle)
    report, session = read_text(agent / "result.md"), read_text(agent / "session")
    transcript = session and get_transcript(session, bundle)
    if read_text(agent / "done") is None or not report or not transcript:
        return None
    return report if (get_last_text(transcript) or "").strip() == report else None


def close_window(bundle):
    """Close the agent window of a bundle, as Seb would: its claude and its container stop."""
    for pid in get_window_pids(bundle):
        try:
            os.kill(pid, signal.SIGUSR1)
        except ProcessLookupError:
            pass


def close_dead_window(bundle):
    """Close the agent windows a bundle or an ops session left on "Press Enter to close" once its
    claude ended, and wait for them to end: an ops window removes its agent folder as it ends, and
    close_window would close the new window too. A window whose agent runs stays."""
    if is_agent_running(bundle):
        return
    close_window(bundle)
    deadline = time.monotonic() + WINDOW_CLOSE_WAIT
    while get_window_pids(bundle):
        if time.monotonic() > deadline:
            raise Refused(f"{bundle}: the agent window where its claude ended stays open")
        time.sleep(0.5)


def is_told_bundle(bundle):
    """Whether a line of the host reaches the agent of a bundle: its terminal here types it, or
    tell_remote_agents in its session on its worker."""
    folder = get_agent_folder(bundle).parent
    return bundle in get_terminals() or remote_agent.read_remote(folder) is not None


def get_terminals(ops=False):
    """The agent-terminal.py process of each bundle, and of each ops window with ops."""
    terminals = {}
    for path in pathlib.Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = path.read_bytes().split(b"\0")
        except OSError:
            continue
        if len(args) > 2 and args[1].endswith(b"/agent-terminal.py"):
            bundle = args[2].decode(errors="replace")
            if (ops or not bundle.startswith(OPS)) and is_host_process(path.parent.name):
                terminals[bundle] = int(path.parent.name)
    return terminals


def restart_old_terminal():
    """Open a new terminal on the agent of a bundle whose terminal started before the last change
    of TERMINAL_CODE, which it does not load again: the new one takes the session over and the old
    window closes. Only when its session is idle, as a background command a turn left (a PR watch)
    would end with its claude, nor the reset of the usage limit, that its claude goes on with by
    itself, and while no terminal is attached to its tmux (is_watched). One per call, each bundle once an hour at most."""
    changed = max(get_mtime(path) or 0 for path in TERMINAL_CODE)
    for bundle, pid in get_terminals().items():
        agent = get_agent_folder(bundle)
        try:
            _parent, started = read_stat(pid)
        except (OSError, IndexError, ValueError):
            continue
        if (
            started >= changed
            or time.time() - restarted.get(bundle, float("-inf")) < RESTART_RETRY
            or read_text(agent / "terminal") != str(pid)
            or (agent / "pause").exists()
            or is_deleting(bundle)
            or get_session_status(bundle, read_text(agent / "session")) != "idle"
            or TITLE.is_resuming(read_text(agent / "session"), bundle)
        ):
            continue
        if is_watched(bundle):
            continue
        restarted[bundle] = time.time()
        if dies_with_terminal(bundle, pid):
            continue
        print(f"{bundle}: its terminal restarts on the code of {format_time(changed)}", flush=True)
        takeover = f"restarts on the bundle-ctl code of {format_time(changed)}, same session"
        open_terminal(sys.stdout, bundle, takeover)
        return


def dies_with_terminal(bundle, pid):
    """Whether the container of a bundle stops when the unit of its terminal PID ends: its conmon
    runs in the cgroup of that systemd service, where systemd kills it, as for a container the
    terminal started before agent-terminal.py ran `up` in a scope of its own. A new terminal would
    take the session over in a container that stops under its claude (2026-12-02). A scope, as
    window-picker.py starts, lasts as long as the conmon in it."""
    container = get_bundle_container(bundle)
    if not container:
        return False
    conmon = subprocess.run(
        ["podman", "inspect", "--format", "{{.State.ConmonPid}}", container],
        capture_output=True,
        check=False,
        text=True,
    ).stdout.strip()
    try:
        cgroup = (PROC / str(pid) / "cgroup").read_text()
        return conmon.isdigit() and (PROC / conmon / "cgroup").read_text() == cgroup and (
            cgroup.strip().endswith(".service")
        )
    except OSError:
        return False


def get_hok_callers():
    """The bundles with a pending hok card waiting for Seb, None when hok cannot be read."""
    if not HOK_WAITING.is_file():
        return set()
    try:
        rows = read_hok_waiting()
    except (Refused, OSError):
        return None
    callers = set()
    for row in rows:
        if caller := row.get("caller"):
            callers.add(caller)
        for replaced in row.get("replaced") or ():
            callers.add(replaced)
    return callers


def can_free_transcript(transcript):
    """Whether the last answer of a transcript finished without waiting for Seb or a background
    command: opens on a verdict or ends on Nothing left, never ends on Waiting for you, and
    leaves no background command or agent running."""
    answer = get_last_text(transcript) or ""
    if not cut.is_verdict(answer) or cut.is_waiting_for_you(answer):
        return False
    return cut.read_session(transcript)["background"] == 0


def free_done_terminals():
    """Close the terminal of each bundle whose agent ended its run on a verdict, so that its
    container gives its memory back: the CI, the staging and the reviews of its PRs are for the
    next triage. Only once its session is idle on a finished verdict (not Waiting for you, no
    pending hok card, no background command running), for FREE_AFTER, and while no terminal is
    attached to it, as for restart_old_terminal. A task queued for the bundle goes on in that
    session instead (can_go_on)."""
    with state_lock:
        state = read_state()
    queued = {item["bundle"] for item in state["queue"]} | set(state.get("deletions", []))
    hok_waiting = None
    hok_read_once = False
    for bundle, pid in get_terminals().items():
        agent = get_agent_folder(bundle)
        session = read_text(agent / "session")
        transcript = session and get_transcript(session, bundle)
        if (
            bundle in queued
            or read_text(agent / "terminal") != str(pid)
            or not (agent / "done").exists()
            or (agent / "pause").exists()
            or is_deleting(bundle)
            or not transcript
            or time.time() - (get_mtime(transcript) or 0) < FREE_AFTER
            or get_session_status(bundle, session) != "idle"
            or TITLE.is_resuming(session, bundle)
        ):
            continue
        if not can_free_transcript(transcript):
            continue
        if is_watched(bundle):
            continue
        if not hok_read_once:
            hok_waiting = get_hok_callers()
            hok_read_once = True
        if hok_waiting is None or bundle in hok_waiting:
            continue
        print(f"{bundle}: its agent ended on its verdict, its terminal closes", flush=True)
        threading.Thread(target=close_freed, args=(bundle,), daemon=True).start()


def requeue_failed_terminals():
    """Put back in the queue the agent of each bundle whose session ended more turns in a row on an
    API error than its terminal tries again (TITLE.RETRIES), so that it frees its slot: the queue
    starts it again with GO_ON after REQUEUE_AFTER minutes, longer at each turn that ends so again.
    One whose last turn ended on the wait for the main login goes at once, and waits for that login
    in the queue. Not after its verdict, as it holds no slot then, and only while no terminal is
    attached to it, as for free_done_terminals."""
    with state_lock:
        state = read_state()
    queued = {item["bundle"] for item in state["queue"]} | set(state.get("deletions", []))
    for bundle, pid in get_terminals().items():
        agent = get_agent_folder(bundle)
        session = read_text(agent / "session")
        if (
            bundle in queued
            or read_text(agent / "terminal") != str(pid)
            or (agent / "done").exists()
            or (agent / "pause").exists()
            or is_deleting(bundle)
            or not session
            or get_session_status(bundle, session) != "idle"
        ):
            continue
        login = TITLE.is_login_wait(session, bundle)
        errors = TITLE.count_api_errors(session, TITLE.RETRIES + len(REQUEUE_AFTER), bundle)
        if not login and errors <= TITLE.RETRIES:
            continue
        if is_watched(bundle):
            continue
        if login:
            print(f"{bundle}: its claude waits for the main login, back to the queue", flush=True)
            requeue_agent(HOST, {}, {"bundle": bundle}, login=True)
            continue
        minutes = REQUEUE_AFTER[errors - TITLE.RETRIES - 1]
        after = time.strftime("%H:%M", time.localtime(time.time() + minutes * 60))
        print(
            f"{bundle}: {errors} turns in a row ended on an API error,"
            f" back to the queue until {after}",
            flush=True,
        )
        requeue_agent(HOST, {}, {"bundle": bundle}, after=after)


def requeue_usage_limited():
    """Put back in the queue each agent whose claude stopped on the usage limit while claude-switch
    has an account free: its claude goes on at the reset of the 429 it got, 4 days later for the
    weekly one of 2026-11-18, and a new claude on its session sends through the switch again. An
    agent terminal or an ops window goes as Back to queue does. An agent on a worker stops there,
    and its session is queued to go on there. Not when its reset comes within LIMIT_SOON, and only
    while no terminal here is attached to it, as for free_done_terminals. Once per
    state of the switch: an agent that stops on the limit again waits for an account to change.
    A session that waits goes too: with the limit message last, its dialog is the
    /rate-limit-options menu Claude opens by itself at the limit, which held 14 agents from
    2026-11-20 to 11-23."""
    now = time.time()
    switch = get_switch_state(now)
    if switch != limit_requeues["switch"]:
        limit_requeues.update(switch=switch, agents=set())
    free = [account for account, is_free, _until in switch if is_free]
    if not free:
        return
    with state_lock:
        state = read_state()
    queued = {item["bundle"] for item in state["queue"]} | set(state.get("deletions", []))
    terminals, remotes = get_terminals(ops=True), get_remote_agents()
    for name in sorted({*terminals, *remotes} - queued):
        agent = get_agent_folder(name)
        ops = name.startswith(OPS)
        session = name.removeprefix(OPS) if ops else read_text(agent / "session")
        container = os.path.basename(HOST_FOLDER or "") if ops else name
        local = name not in remotes and not ops
        if (
            not session
            or (name, session) in limit_requeues["agents"]
            or (agent / "pause").exists()
            or is_deleting(name)
            or (local and read_text(agent / "terminal") != str(terminals[name]))
            or any(
                (agent / kept).exists()
                for kept in ("remote-down", "remote-ending", "remote-moving")
            )
            or get_session_status(container, session) not in ("idle", "shell", "waiting")
        ):
            continue
        resets = TITLE.get_limit_reset(session, name)
        if not resets or resets < now + LIMIT_SOON:
            continue
        if name in terminals and is_watched(name):
            continue
        limit_requeues["agents"].add((name, session))
        where = f" on {remotes[name]}" if name in remotes else ""
        print(
            f"{name}: its claude{where} waits for the usage limit until {format_time(resets)},"
            f" and claude-switch has {' and '.join(free)} free: back to the queue",
            flush=True,
        )
        try:
            if name in remotes:
                requeue_remote_agent(name)
            else:
                requeue_agent(HOST, {}, {"bundle": name})
        except (Refused, ValueError) as error:
            print(f"{name}: not back to the queue: {error}", flush=True)


def get_switch_state(now):
    """Each account of claude-switch, whether it sends a message now, and until when it is out,
    from its status.json (claude-switch README): free when not out, with no identity block nor
    refused token, and for the backup with a token. Empty when the file cannot be read."""
    try:
        accounts = sorted(json.loads(read_text(SWITCH_STATUS) or "").items())
    except (AttributeError, ValueError):
        return ()
    state = []
    for account, entry in accounts:
        try:
            until = float(entry.get("out_until") or 0)
        except (AttributeError, TypeError, ValueError):
            continue
        if not math.isfinite(until):
            continue
        is_free = (
            until <= now
            and not entry.get("blocked_reason")
            and not entry.get("refused")
            and (account != "backup" or entry.get("token") is True)
        )
        state.append((account, is_free, until))
    return tuple(state)


def requeue_remote_agent(bundle):
    """Stop the claude of a bundle's agent on its worker as `bctl close` does, and queue its
    session again, last, as Back to queue does here: it goes on there once its job ended."""
    provider = read_provider(bundle)
    model = model_for_provider(provider, read_text(get_agent_folder(bundle) / "model"))
    task = {
        "priority": get_last_priority(bundle),
        **({"provider": provider} if provider != "claude" else {}),
        **({"model": model} if model else {}),
        "resume": True,
        "task": GO_ON,
    }
    check_task(bundle, task)
    remote_agent.end(bundle, get_agent_folder(bundle).parent)
    enqueue(HOST, bundle, task)


def close_freed(bundle):
    """Close the agent window of a bundle as Seb would, its Firefox tab groups aside: its `pause`
    keeps them, as they hold the pages its report asks him to open."""
    pause = get_agent_folder(bundle) / "pause"
    write_text(pause, f"{time.time() + WINDOW_CLOSE_WAIT}\n")
    try:
        close_window(bundle)
        deadline = time.monotonic() + WINDOW_CLOSE_WAIT
        while get_window_pids(bundle) and time.monotonic() < deadline:
            time.sleep(0.5)
    finally:
        pause.unlink(missing_ok=True)


def get_large_context(item, folder):
    """The tokens of context of the session a task would go on in, when that session gave its
    verdict with more than FRESH_OVER: the task then starts a new session (Seb, 2026-11-19), as a
    larger context costs more than it brings. 0 for a session at work, going on alone, or named
    by the task."""
    if item["task"] == GO_ON or item.get("session") or not (folder / "done").exists():
        return 0
    transcript = get_own_transcript(read_text(folder / "session"), item["bundle"])
    context = get_context(transcript) if transcript else 0
    return context if context > FRESH_OVER else 0


def make_fresh(item, folder, context):
    """Turn a task that would go on in a large session into the first prompt of a new one, with
    the last report of the old session and where its transcript is."""
    session = read_text(folder / "session")
    transcript = get_own_transcript(session, item["bundle"])
    report = (transcript and get_last_text(transcript) or "(none)").strip()[:FRESH_REPORT]
    item["task"] = FRESH_START.format(
        tokens=context // 1000, report=report, session=session, task=item["task"]
    )[:MAX_TASK]
    item.update(fresh=True, resume=False)
    print(
        f"{item['bundle']}: its session holds {context // 1000}k, a new one takes the task",
        flush=True,
    )


def leave_switched_terminal(item, folder):
    """Close an idle terminal whose provider differs from the queued task so a fresh container and
    terminal start on the requested provider."""
    if (folder / "pause").exists() or is_watched(item["bundle"]):
        return
    wanted = item.get("provider") or "claude"
    print(f"{item['bundle']}: its terminal closes to switch provider to {wanted}", flush=True)
    threading.Thread(target=close_freed, args=(item["bundle"],), daemon=True).start()


def leave_large_terminal(item, folder, context):
    """Close the terminal of a large session that gave its verdict and is idle, while no terminal is
    attached to it as for free_done_terminals, so that the task starts a new session. An attached
    one is Seb's: the task waits for him to close it."""
    if not item.get("fresh"):
        make_fresh(item, folder, context)
    if (folder / "pause").exists() or is_watched(item["bundle"]):
        return
    print(f"{item['bundle']}: its terminal closes for a new session", flush=True)
    threading.Thread(target=close_freed, args=(item["bundle"],), daemon=True).start()


def get_terminal_wait(item, now):
    """What a task behind the agent of a terminal waits for before that terminal types it as the
    next prompt of the session, None when nothing: the verdict of that agent, then an idle session
    (no turn, his or a PR event's, no dialog, no wait for the usage limit). A task that names
    another session waits for the terminal to close."""
    agent = get_agent_folder(item["bundle"])
    session = read_text(agent / "session")
    if item.get("session") not in (None, session):
        # The `died` event of its last terminal comes back here.
        return "the terminal of the previous agent of the bundle to close"
    if not (agent / "done").exists():
        return get_previous_end(agent)
    if (item.get("after") or 0) > now:
        return f"its time, {format_time(item['after'])}"
    if get_dialog(item["bundle"]):
        return "the answer to the question of the previous agent of the bundle"
    if (
        (agent / "pause").exists()
        or get_session_status(item["bundle"], session) not in ("idle", "shell")
        or TITLE.is_resuming(session, item["bundle"])
    ):
        return "the previous agent of the bundle to be idle"
    return None


def get_previous_end(agent):
    """The wait of a task behind the agent at work in its bundle, with since when it works."""
    started = get_mtime(agent / "run.lock")
    since = f" (at work since {format_time(started)})" if started else ""
    return f"the previous agent of the bundle to end{since}"


def hand_to_terminal(item):
    """Leave the task to the terminal of the agent of its bundle, which types it as the next prompt
    of the same session and begins its run (agent-terminal.py): no window opens or closes. What
    that terminal and its PR watch use stays, and so do the model and the effort of the session,
    which claude keeps."""
    agent = get_agent_folder(item["bundle"])
    provider = read_provider(item["bundle"])
    model = model_for_provider(provider, read_text(agent / "model"))
    effort = read_text(agent / "effort")
    write_task({**item, "resume": True, "provider": provider, "model": model, "effort": effort}, keep=TERMINAL_FILES)
    print(f"{item['bundle']}: the task from {item['parent']} goes to its terminal", flush=True)


def goes_to_terminal(item, folder, now):
    """Whether a `--resume` task with a text of its own goes at once to the agent terminal that
    runs its session, idle or busy (Seb, 2026-10-29): the queue would wait for a verdict, which a
    session opened by hand never gives (hok 519). Not a session the daemon queued again, nor while
    the daemon closes that terminal, nor before the terminal typed the task it holds (no run.lock).
    """
    return (
        item.get("resume")
        and item["task"] != GO_ON
        and not item.get("build")
        and not item.get("session")
        and not item.get("review_delivery")
        and (item.get("after") or 0) <= now
        and (folder / "run.lock").exists()
        and not (folder / "pause").exists()
        and not remote_agent.is_remote(folder.parent)
        and item["bundle"] in get_terminals()
    )


def tell_terminal(item):
    """Leave the task in the folder its terminal types from, as a hok event, then keep its files as
    hand_to_terminal does, run.lock too: the turn that takes it writes `done` or `waiting` at its
    end. False when the line could not be left: the task then waits as before."""
    agent = get_agent_folder(item["bundle"])
    session = read_text(agent / "session")
    text = as_typed(item["task"])
    try:
        if not session:
            raise OSError("no session in .agent/session")
        leave_told(item["bundle"], session, f"Task from {item['parent']}: {text}")
    except OSError as error:
        print(f"{item['bundle']}: the task from {item['parent']} was not left: {error}", flush=True)
        return False
    provider = read_provider(item["bundle"])
    model = model_for_provider(provider, read_text(agent / "model"))
    effort = read_text(agent / "effort")
    item = {**item, "provider": provider, "model": model, "effort": effort}
    write_task(item, keep=(*TERMINAL_FILES, "run.lock"))
    print(f"{item['bundle']}: the task from {item['parent']} is left in its terminal", flush=True)
    return True


def as_typed(text):
    """A text as a terminal types it: a control character but a new line goes as a space, as an
    escape would act as a key."""
    return "".join(char if char.isprintable() or char == "\n" else " " for char in text)


def type_remote(item):
    """Type a task in the session of the agent of its bundle on its worker, as its terminal here
    would (Seb, 2026-11-02): a `--resume` task with a text of its own at once, idle or busy, any
    other once that agent gave its verdict and is idle, a background command left open or not.
    Not on a dialog, where its Enter would pick the first answer, nor while its job ends. What the
    task waits for, None once typed."""
    bundle = item["bundle"]
    agent = get_agent_folder(bundle)
    session = read_text(agent / "session")
    remote = remote_agent.read_remote(agent.parent)
    if (
        not remote
        or not session
        or item.get("build")
        or item.get("fresh")
        or item.get("where") == "local"
        or (item.get("provider") or "claude") == "gemini"
        or item.get("session") not in (None, session)
        or (agent / "remote-ending").exists()
        or (agent / "remote-moving").exists()
    ):
        return "the end of its agent on its worker"
    worker = remote["worker"]
    told = (
        item.get("resume")
        and item["task"] != GO_ON
        and not item.get("session")
        and not item.get("review_delivery")
    )
    if not told and not (agent / "done").exists():
        return f"the verdict of its agent on {worker}"
    if get_dialog(bundle):
        return f"the answer to the question of its agent on {worker}"
    statuses = ("idle", "busy", "shell") if told else ("idle", "shell")
    if (
        (agent / "pause").exists()
        or get_session_status(bundle, session) not in statuses
        or TITLE.is_resuming(session, bundle)
    ):
        return f"its agent on {worker} to be idle"
    if (agent / "remote-down").exists():
        return f"the link to {worker}"
    text = as_typed(item["task"])
    if told:
        text = f"Task from {item['parent']}: {text}"
    since = get_status_since(bundle, session)
    if error := remote_agent.type_keys(bundle, f"{PASTE_START}{text}{PASTE_END}"):
        return f"the link to {worker} ({error})"
    provider = read_provider(bundle)
    model = model_for_provider(provider, read_text(agent / "model"))
    effort = read_text(agent / "effort")
    kept = [path.name for path in agent.iterdir() if path.name.startswith("remote")]
    item = {**item, "resume": True, "provider": provider, "model": model, "effort": effort}
    write_task(item, keep=(*TERMINAL_FILES, "run.lock", *kept))
    with contextlib.suppress(FileExistsError):
        (agent / "run.lock").mkdir()
    write_text(agent / "remote-typed", f"{since}\n")
    print(f"{bundle}: the task from {item['parent']} is typed on {worker}", flush=True)
    start_job(
        item["parent"],
        "type",
        lambda log: press_remote_enter(bundle, session),
        lock=None,
        bundle=bundle,
    )
    return None


def press_remote_enter(bundle, session):
    """The Enter of a task typed on a worker, REMOTE_ENTER_AFTER after its text, as claude takes
    both sent together as a paste, where Enter is a new line. Not on a dialog that opened since."""
    time.sleep(REMOTE_ENTER_AFTER)
    if get_session_status(bundle, session) == "waiting":
        print(f"{bundle}: no Enter on its worker, a dialog opened after the text", flush=True)
    elif error := remote_agent.type_keys(bundle, "\r"):
        print(f"{bundle}: the Enter of its task did not reach its worker: {error}", flush=True)


def get_told_folders(bundle, session):
    """Where the host leaves the lines of a session of a bundle, then those of its earlier
    sessions, which go to the one that runs it now, as agent-terminal.py takes them."""
    told = TOLD_DIR / bundle
    try:
        earlier = sorted(path for path in told.iterdir() if path.name != session)
    except OSError:
        earlier = []
    return [told / session, *earlier]


_UNSET = object()


def is_remote_free(bundle, session, hok_waiting=_UNSET):
    """Whether the claude of a remote agent that gave its verdict may stop, as its terminal here
    would close (free_done_terminals): idle (not busy, dialog or background shell), not waiting for
    a usage-limit reset, no line of the host waiting for it, no pending hok card, its transcript
    unchanged for FREE_AFTER, and its last answer ending on a finished verdict rather than Waiting
    for you or a running background command."""
    if (
        get_session_status(bundle, session) != "idle"
        or TITLE.is_resuming(session, bundle)
        or (session and any(map(PRWATCH.has_lines, get_told_folders(bundle, session))))
    ):
        return False
    transcript = session and get_transcript(session, bundle)
    if transcript and (
        time.time() - (get_mtime(transcript) or 0) <= FREE_AFTER
        or not can_free_transcript(transcript)
    ):
        return False
    if hok_waiting is _UNSET:
        hok_waiting = get_hok_callers()
    return hok_waiting is not None and bundle not in hok_waiting


def tell_remote_agents(bundles):
    """Type in the session of the agent of each bundle, while it runs on a worker, the lines the
    host left for it (a hok answer, what Seb posted from Firefox, the end of a bundle it started),
    then the PR events its stand-in leaves in its .agent/pr-events, as its terminal here would:
    the window of a remote agent only shows its claude (README.md, "Remote agents"). Idle, busy or
    on a background command, not on a dialog, where the Enter would pick the first answer, nor
    while its job ends or its link is down: the lines wait. A line there that prwatch.py did not
    write stays for the hook of a session here: the bundle writes that folder."""
    for bundle in bundles:
        agent = get_agent_folder(bundle)
        session = read_text(agent / "session")
        if not SESSION_ID.fullmatch(session or ""):
            continue
        folders = get_told_folders(bundle, session)
        if (
            not any(map(PRWATCH.has_lines, [*folders, agent / "pr-events"]))
            or not remote_agent.read_remote(agent.parent)
            or any(
                (agent / name).exists()
                for name in ("remote-down", "remote-ending", "remote-moving")
            )
            or get_session_status(bundle, session) not in ("idle", "busy", "shell")
            or TITLE.is_resuming(session, bundle)
        ):
            continue

        def note(said, bundle=bundle):
            print(f"{bundle}: {said}", flush=True)

        lines = []
        for line in [line for folder in folders for line in PRWATCH.take(folder, note)]:
            if line[:1].isalpha() and not CONTROL.search(line) and "\t" not in line:
                lines.append(line)
            else:
                print(f"{bundle}: dropped a line that would type keys: {line[:100]!r}", flush=True)
        lines += PRWATCH.take(agent / "pr-events", note, PRWATCH.is_told)
        if not lines:
            continue
        if error := remote_agent.type_keys(bundle, f"{PASTE_START}{' '.join(lines)}{PASTE_END}"):
            print(f"{bundle}: the lines of the host wait for the link: {error}", flush=True)
            for line in lines:
                leave_event(TOLD_DIR / bundle, line, session)
            continue
        count = f"{len(lines)} line{'s' * (len(lines) != 1)}"
        print(f"{bundle}: {count} of the host typed on its worker", flush=True)
        start_job(
            HOST,
            "type",
            lambda log, bundle=bundle, session=session: press_remote_enter(bundle, session),
            lock=None,
            bundle=bundle,
        )


def get_dialog_places():
    """The bundles and ops windows whose questions come as cards: the worker of each bundle whose
    agent runs on one, None for one whose agent runs in an agent terminal here and for each ops
    window."""
    return {**dict.fromkeys(get_terminals(ops=True)), **get_remote_agents()}


def is_ops_window(name):
    return name.startswith(OPS) and bool(SESSION_ID.fullmatch(name.removeprefix(OPS)))


def ask_dialogs(places):
    """A card in hok for the question the claude of each agent waits on, one question at a time,
    and no card once its dialog closed (README.md, "Remote agents"). places: as
    get_dialog_places() returns them."""
    if HELD is None:
        return
    noted = {path.stem for path in DIALOGS_DIR.glob("*.json")} if DIALOGS_DIR.is_dir() else set()
    for bundle in sorted({*places, *noted}):
        if not BUNDLE_NAME.fullmatch(bundle) and not is_ops_window(bundle):
            continue
        if line := ask_dialog(bundle, bundle in places, places.get(bundle)):
            print(line, flush=True)


def ask_dialog(bundle, runs, worker):
    """Hold the card of the next question of the dialog of an agent that runs on a worker or in a
    terminal here (worker None), drop the one of a dialog that closed, or send the Escape of an
    answer again. A line for the journal or None."""
    dialog = get_dialog(bundle) if runs else None
    note = read_dialog_note(bundle)
    if note and not is_same_dialog(note, dialog):
        missed = dialogs_missing.setdefault(bundle, time.monotonic())
        if runs and dialog is None and time.monotonic() - missed < DIALOG_EVERY:
            return None
        return drop_dialog(bundle)
    dialogs_missing.pop(bundle, None)
    if not dialog:
        return None
    where = worker or LAPTOP
    if note and note["state"] == "answered":
        if time.time() - note["sent"] < DIALOG_ESCAPE_AGAIN:
            return None
        note["sent"] = time.time()
        write_dialog_note(bundle, note)
        if error := type_escape(bundle, worker, note["session"]):
            return f"{bundle}: the Escape of its answered dialog did not reach {where}: {error}"
        return f"{bundle}: its answered dialog still waits on {where}, Escape sent again"
    card = note and note["card"]
    if card and not (HELD_DIR / f"{card[1:]}.json").exists():
        note["card"] = None
    if note and (note["state"] != "asked" or note["card"]):
        return None
    note = note or {"session": dialog["session"], "tool": dialog["tool"], "index": 0, "answers": []}
    card = hold(get_dialog_item(bundle, worker, dialog, note["index"]))
    write_dialog_note(bundle, {**note, "card": card, "state": "asked"})
    return f"{bundle}: its agent on {where} asks a question: hok {card}"


def drop_dialog(bundle):
    """Drop the card of a dialog that closed, or of an agent no longer on a worker nor in a
    terminal here, with no answer of it running: the lock of take() in held.py."""
    with HELD.lock:
        note = read_dialog_note(bundle)
        folder = get_agent_folder(bundle)
        remote = None if bundle.startswith(OPS) else remote_agent.read_remote(folder.parent)
        runs = (remote or {}).get("worker") or bundle in get_terminals(ops=True)
        if not note or is_same_dialog(note, runs and get_dialog(bundle)):
            return None
        (DIALOGS_DIR / f"{bundle}.json").unlink(missing_ok=True)
        dialogs_missing.pop(bundle, None)
        card = note["card"]
        path = HELD_DIR / f"{(card or ' ')[1:]}.json"
        if not card or (HELD.read_json(path) or {}).get("key") != f"dialog {bundle}":
            return None
        path.unlink(missing_ok=True)
        path.with_suffix(".pick").unlink(missing_ok=True)
    return f"{bundle}: its dialog closed, hok {card} goes"


def get_dialog(bundle):
    """The question the claude of an agent waits on: its session, the id of its
    AskUserQuestion call and its questions, in the words of the agent, sized: each text on one
    line, a block of code and a preview as their lines. None when its claude waits on nothing, or
    on another dialog. The transcript comes from the agent: read as data. An ops window has its
    session in its name, its record in the ops container, and its transcript in the folders of
    ops alone."""
    ops = bundle.startswith(OPS)
    session = bundle.removeprefix(OPS) if ops else read_text(get_agent_folder(bundle) / "session")
    container = os.path.basename(HOST_FOLDER or "") if ops else bundle
    if (
        not SESSION_ID.fullmatch(session or "")
        or get_session_status(container, session) != "waiting"
    ):
        return None
    transcript = get_transcript(session, bundle) if ops else get_own_transcript(session, bundle)
    for entry in reversed(read_entries(transcript, DIALOG_TAIL) if transcript else []):
        if entry.get("type") not in ("assistant", "user") or entry.get("isSidechain"):
            continue
        message = entry.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        blocks = (
            [block for block in content if isinstance(block, dict)]
            if isinstance(content, list)
            else []
        )
        kinds = {str(block.get("type")) for block in blocks}
        if entry["type"] == "assistant" and kinds == {"thinking"}:
            continue
        calls = [block for block in blocks if block.get("type") == "tool_use"]
        if entry["type"] != "assistant" or len(calls) != 1:
            return None
        if calls[0].get("name") != "AskUserQuestion" or not isinstance(calls[0].get("id"), str):
            return None
        questions = get_questions(calls[0].get("input"))
        tool = calls[0]["id"][:200]
        return questions and {"session": session, "tool": tool, "questions": questions}
    return None


def get_questions(data):
    """The questions of an AskUserQuestion call, or None when they do not have its shape."""
    questions = data.get("questions") if isinstance(data, dict) else None
    if not isinstance(questions, list) or not 1 <= len(questions) <= MAX_DIALOG_QUESTIONS:
        return None
    found = []
    for question in questions:
        options = question.get("options") if isinstance(question, dict) else None
        if not isinstance(options, list) or not 1 <= len(options) <= MAX_DIALOG_OPTIONS:
            return None
        if not all(isinstance(option, dict) for option in options):
            return None
        labels = [size_text(option.get("label"), "label") for option in options]
        if not all(labels):
            return None
        parts = get_question_parts(question.get("question"))
        found.append(
            {
                "header": size_text(question.get("header"), "header"),
                "parts": parts,
                "several": question.get("multiSelect") is True,
                "options": [
                    [label, size_text(option.get("description"), "description")]
                    for label, option in zip(labels, options, strict=True)
                ],
                "previews": [get_preview(option.get("preview")) for option in options],
                "references": get_references(question.get("question")),
                "pulls": get_pull_links(" ".join(part.get("text", "") for part in parts)),
            },
        )
    return found


def size_text(text, kind):
    """A text of the agent on one line, its control characters dropped, cut to DIALOG_SIZES."""
    if not isinstance(text, str):
        return ""
    text = " ".join("".join(char if char.isprintable() else " " for char in text).split())
    return cut_text(text, DIALOG_SIZES[kind])


def cut_text(text, most):
    return text if len(text) <= most else f"{text[: most - 3]}..." if most > 3 else ""


def get_question_parts(text):
    """The question of an agent as parts, in order: its words on one line, DIALOG_SIZES for them
    all, and each block of code between fences, as its lines (README.md, "Remote agents")."""
    parts, words, code, fence = [], [], [], None
    left = {"lines": DIALOG_CODE["lines"], "words": DIALOG_SIZES["question"]}

    def add_words():
        text = cut_text(size_text(" ".join(words), "question"), left["words"])
        left["words"] -= len(text)
        parts.extend([{"text": text}] if text else [])
        words.clear()

    for line in text.splitlines() if isinstance(text, str) else []:
        if fence is None and (fence := FENCE.fullmatch(line)):
            add_words()
        elif fence is not None and is_fence_end(line, fence[1]):
            parts.append(size_code(code, fence[2], left))
            code, fence = [], None
        elif fence is not None:
            code.append(line)
        else:
            words.append(line)
    if fence is not None:
        parts.append(size_code(code, fence[2], left))
    add_words()
    return parts


def get_preview(text):
    """The preview of an option, as its lines, or as the lines of the fence that holds it whole."""
    lines = text.strip("\n").splitlines() if isinstance(text, str) and text.strip() else []
    if not lines:
        return None
    left = {"lines": DIALOG_CODE["lines"]}
    fence = FENCE.fullmatch(lines[0])
    if fence and len(lines) > 1 and is_fence_end(lines[-1], fence[1]):
        return size_code(lines[1:-1], fence[2], left)
    return size_code(lines, "", left)


def get_references(text):
    """The files and lines a question names as `path:line` or `path:first-last`, each once,
    DIALOG_READ at most: [path, first, last], last None for one line."""
    found = []
    for path, first, last in CODE_REFERENCE.findall(text if isinstance(text, str) else ""):
        reference = [path, int(first), int(last) if last else None]
        if reference not in found and len(found) < DIALOG_READ["references"]:
            found.append(reference)
    return found


def get_pull_links(text):
    """The PRs the words of a question link, DIALOG_COMMENTS["pulls"] at most, each once:
    [repo, number, the ids of the comments or reviews its links name, DIALOG_COMMENTS["asked"]
    at most]."""
    found = {}
    for repo, number, anchor in PULL_LINK.findall(text if isinstance(text, str) else ""):
        key = (repo, int(number))
        if key not in found and len(found) >= DIALOG_COMMENTS["pulls"]:
            continue
        asked = found.setdefault(key, [])
        if anchor and int(anchor) not in asked and len(asked) < DIALOG_COMMENTS["asked"]:
            asked.append(int(anchor))
    return [[repo, number, asked] for (repo, number), asked in found.items()]


def get_comment_lines(pulls):
    """A row for each PR a question links: its comments, review bodies and review threads as
    GitHub has them, or why none were read. Only a PR of a repo of the bundles is read, within
    DIALOG_COMMENTS["seconds"] for them all (README.md, "Remote agents")."""
    lines = []
    deadline = time.monotonic() + DIALOG_COMMENTS["seconds"]
    for repo, number, asked in pulls:
        url = f"https://github.com/{repo}/pull/{number}"
        row = {"label": "comments", "pr": f"{repo}#{number}", "url": url, "asked": asked}
        if repo.lower() not in get_bundle_github_repos():
            lines.append({**row, "why": "not read: not a PR of a repo of the bundles"})
            continue
        try:
            found = {**row, **shape_pull_comments(read_pull(repo, number, deadline), asked)}
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            subprocess.SubprocessError,
        ) as error:
            found = {**row, "why": cut_text(f"not read: {error}", 300)}
        if len(json.dumps(found)) > DIALOG_COMMENTS["size"]:
            found = {**row, "why": "not read: too many comments to carry here, see GitHub"}
        lines.append(found)
    return lines


def get_bundle_github_repos():
    """OWNER/NAME of the GitHub repo of each base repo, lower case."""
    found = set()
    for repo in get_repos():
        with contextlib.suppress(OSError, KeyError, ValueError, subprocess.SubprocessError):
            found.add(get_github_repo(repo).lower())
    return found


def read_pull(repo, number, deadline):
    """The PR as one GraphQL query of gh gives it, a failure too, kept DIALOG_COMMENTS["kept"]
    seconds. At most DIALOG_COMMENTS["reads"] reads a minute, none for DIALOG_COMMENTS["rest"]
    seconds after GitHub gave no answer in time: the thread that holds the cards also types in
    the agents, and a container writes the question."""
    now = time.monotonic()
    for key, (at, _kept) in list(pulls_read.items()):
        if now - at >= DIALOG_COMMENTS["kept"]:
            del pulls_read[key]
    if (repo, number) in pulls_read:
        kept = pulls_read[(repo, number)][1]
        if isinstance(kept, Exception):
            raise kept
        return kept
    if now - github_late[0] < DIALOG_COMMENTS["rest"]:
        raise ValueError("GitHub gave no answer in time, asked again within a minute")
    pulls_reads[:] = [at for at in pulls_reads if now - at < 60]
    if len(pulls_reads) >= DIALOG_COMMENTS["reads"]:
        raise ValueError(f"{DIALOG_COMMENTS['reads']} PRs read in the last minute already")
    if deadline - now <= 0:
        raise ValueError(f"the {DIALOG_COMMENTS['seconds']} s of the card went on another PR")
    pulls_reads.append(now)
    try:
        kept = fetch_pull(repo, number, deadline - now)
    except subprocess.TimeoutExpired:
        github_late[0] = time.monotonic()
        kept = ValueError(f"GitHub gave no answer in {DIALOG_COMMENTS['seconds']} s")
    except ValueError as error:
        kept = error
    pulls_read[(repo, number)] = (time.monotonic(), kept)
    if isinstance(kept, Exception):
        raise kept
    return kept


def fetch_pull(repo, number, seconds):
    owner, name = repo.split("/")
    res = subprocess.run(
        ["gh", "api", "graphql", "-f", f"query={PULL_COMMENTS}", "-f", f"owner={owner}"]
        + ["-f", f"name={name}", "-F", f"number={number}"],
        capture_output=True,
        check=False,
        text=True,
        timeout=seconds,
    )
    if res.returncode:
        raise ValueError(cut_text(" ".join(res.stderr.split()) or "gh failed", 200))
    try:
        pull = json.loads(res.stdout)["data"]["repository"]["pullRequest"]
    except (KeyError, TypeError, ValueError):
        pull = None
    if not isinstance(pull, dict):
        raise ValueError("GitHub gave no such PR")
    return pull


def get_comment_id(url):
    """The id of a comment or a review, from the anchor of its URL: GitHub's ids passed what
    databaseId holds, a 32-bit Int."""
    found = COMMENT_ID.search(url) if isinstance(url, str) else None
    return int(found[1]) if found else None


def get_nodes(value, key):
    nodes = ((value.get(key) if isinstance(value, dict) else None) or {}).get("nodes")
    return [node for node in nodes or [] if isinstance(node, dict)]


def get_total(value, key, shown):
    total = ((value.get(key) or {}) if isinstance(value, dict) else {}).get("totalCount")
    return max((total if type(total) is int else shown) - shown, 0)


def shape_pull_comments(pull, asked):
    """The comments of a PR as a card carries them, a pending review left out: the linked ones
    and the newest first, DIALOG_COMMENTS["comments"] at most and DIALOG_COMMENTS["total"]
    characters for their bodies and the ends of the diff hunks of their threads, which end on
    the line commented."""
    asked = set(asked)
    comments, threads, bodies = [], [], []

    def add(node, kind, at="createdAt", **extra):
        comment = {
            "id": get_comment_id(node.get("url")),
            "kind": kind,
            "author": str((node.get("author") or {}).get("login") or "ghost"),
            "at": str(node.get(at) or ""),
            "url": str(node.get("url") or ""),
            **extra,
        }
        bodies.append((comment, str(node.get("body") or "")))
        return comment

    for node in get_nodes(pull, "comments"):
        comments.append(add(node, "comment"))
    for node in get_nodes(pull, "reviews"):
        state = str(node.get("state") or "")
        if state != "PENDING" and (str(node.get("body") or "").strip() or state != "COMMENTED"):
            comments.append(add(node, "review", "submittedAt", state=state))
    cut = sum(get_total(pull, key, len(get_nodes(pull, key))) for key in ("comments", "reviews"))
    cut += get_total(pull, "reviewThreads", len(get_nodes(pull, "reviewThreads")))
    for node in get_nodes(pull, "reviewThreads"):
        posted = [
            each
            for each in get_nodes(node, "comments")
            if (each.get("pullRequestReview") or {}).get("state") != "PENDING"
        ]
        replies = posted[: DIALOG_COMMENTS["replies"]]
        if not replies:
            continue
        line = node.get("line") or node.get("originalLine")
        start = node.get("startLine") or node.get("originalStartLine")
        thread = {
            "path": str(node.get("path") or ""),
            "line": line if type(line) is int else None,
            "start": start if type(start) is int and start != line else None,
            "outdated": node.get("isOutdated") is True,
            "resolved": node.get("isResolved") is True,
            "hunk": replies[0].get("diffHunk"),
            "comments": [
                add(
                    each,
                    "thread",
                    review=get_comment_id((each.get("pullRequestReview") or {}).get("url")),
                )
                for each in replies
            ],
            "cut": get_total(node, "comments", len(replies)),
        }
        threads.append(thread)
    is_asked = lambda comment: bool({comment["id"], comment.get("review")} & asked)  # noqa: E731
    first = sorted(bodies, key=lambda pair: pair[0]["at"], reverse=True)
    first.sort(key=lambda pair: not is_asked(pair[0]))
    kept = {id(comment) for comment, _body in first[: DIALOG_COMMENTS["comments"]]}
    cut += len(first) - len(kept)
    comments = [comment for comment in comments if id(comment) in kept]
    for thread in threads:
        thread["comments"] = [comment for comment in thread["comments"] if id(comment) in kept]
    threads = [thread for thread in threads if thread["comments"]]
    hunks = [(thread, thread["comments"][0]) for thread in threads]
    pieces = [(comment, body, comment) for comment, body in first if id(comment) in kept]
    pieces += [(thread, thread["hunk"], comment) for thread, comment in hunks]
    pieces.sort(key=lambda piece: piece[2]["at"], reverse=True)
    pieces.sort(key=lambda piece: not is_asked(piece[2]))
    left = DIALOG_COMMENTS["total"]
    for owner, text, _comment in pieces:
        if "path" in owner:
            owner["hunk"] = get_hunk(text)
            size = sum(len(line) + 1 for line in owner["hunk"])
            owner["hunk"] = owner["hunk"] if size <= left else []
        else:
            owner["body"], owner["cut"] = get_body(text, min(DIALOG_COMMENTS["body"], left))
            size = sum(len(line) + 1 for line in owner["body"])
        left -= min(size, max(left, 0))
    comments.sort(key=lambda comment: comment["at"])
    return {
        "title": size_text(pull.get("title"), "description"),
        "comments": comments,
        "threads": threads,
        "cut": cut,
    }


def get_body(text, most):
    """A body of GitHub in lines, its control characters dropped, most characters and
    DIALOG_COMMENTS["lines"] lines at most, and whether some of it was left out."""
    text = "".join(
        char if char.isprintable() or char == "\n" else " " for char in text.expandtabs()
    )
    lines, left, cut = [], most, False
    for line in text.strip().splitlines():
        line = line.rstrip()
        cut = cut or len(line) > DIALOG_COMMENTS["width"]
        line = cut_text(line, DIALOG_COMMENTS["width"])
        left -= len(line) + 1
        if left < 0 or len(lines) >= DIALOG_COMMENTS["lines"]:
            return lines, True
        lines.append(line)
    return lines, cut


def get_hunk(text):
    """The header of a diff hunk of GitHub and its last DIALOG_COMMENTS["hunk"] lines, the line
    numbers of the header moved to the first line kept."""
    lines = [
        cut_text("".join(char if char.isprintable() else " " for char in line.expandtabs()), 300)
        for line in (text if isinstance(text, str) else "").splitlines()
    ]
    found = re.fullmatch(
        r"@@ -([0-9]+)(?:,[0-9]+)? \+([0-9]+)(?:,[0-9]+)? @@(.*)", lines[0] if lines else ""
    )
    if not found:
        return []
    old, new, body = int(found[1]), int(found[2]), lines[1:]
    for line in body[: max(len(body) - DIALOG_COMMENTS["hunk"], 0)]:
        old += line[:1] not in ("+", "\\")
        new += line[:1] not in ("-", "\\")
    body = body[-DIALOG_COMMENTS["hunk"] :]
    return [f"@@ -{old} +{new} @@{found[3]}", *body]


def get_read_lines(bundle, worker, references):
    """The lines around each path:line a question names, read from the tree of its agent: the
    folder of its bundle, the checkout of its job on a worker, or the mounts of the ops container
    for an ops window. A path that is no text file there gets no line: `host:8069` reads as one
    (README.md, "Remote agents")."""
    if not references:
        return []
    if worker:
        return get_worker_read_lines(bundle, worker, references)
    get_candidates = get_ops_candidates if bundle.startswith(OPS) else get_bundle_candidates
    lines = []
    for path, first, last in references:
        try:
            candidates = get_candidates(bundle, path)
        except (OSError, KeyError, ValueError, subprocess.SubprocessError):
            candidates = []
        for root, inside, shown in candidates:
            if (text := read_tree_file(root, inside)) is not None:
                code = get_read_code(text, first, last)
                why = {"why": "no such line in that file"}
                lines.append({"label": "read", "path": shown, **(code or why)})
                break
    return lines


def get_worker_read_lines(bundle, worker, references):
    """get_read_lines for an agent on a worker, which keeps the tree of its job until the job
    ends: one `agent-read` of the worker a reference, with the candidates of
    get_bundle_candidates that the worker takes, DIALOG_READ["seconds"] for them all, as the
    thread that holds the cards also types in the agents. Past that time, or with no connection,
    each reference left gets a row that says why, and a worker that gave no answer in time is
    not asked again for DIALOG_READ["rest"] seconds, so that a pass of several cards waits on it
    once."""
    try:
        remote = remote_agent.read_remote(pathlib.Path(get_worktree_bundle_folder(bundle)))
    except (OSError, ValueError):
        remote = None
    deadline = time.monotonic() + DIALOG_READ["seconds"]
    late = f"not read: {worker} gave no answer in {DIALOG_READ['seconds']} s"
    lines, why = [], None
    if not remote or remote["worker"] != worker:
        why = f"not read: its agent left {worker}"
    elif time.monotonic() - workers_late.get(worker, -math.inf) < DIALOG_READ["rest"]:
        why = late
    elif not WORKERS.is_up(worker):
        why = f"not read: no connection to {worker}"
    for path, first, last in references:
        try:
            candidates = get_bundle_candidates(bundle, path)
        except (OSError, KeyError, ValueError):
            candidates = []
        shown = {inside: each for _root, inside, each in candidates if is_worker_path(inside)}
        shown = dict(list(shown.items())[: DIALOG_READ["paths"]])
        if not shown:
            continue
        left = deadline - time.monotonic()
        why = why or (late if left <= 0 else None)
        if why:
            lines.append({"label": "read", "path": path, "why": why})
            continue
        try:
            answer = remote_agent.ssh(
                WORKERS, worker, "agent-read", bundle, remote["job"], *shown, timeout=left
            )
        except subprocess.TimeoutExpired:
            workers_late[worker] = time.monotonic()
            why = late
            lines.append({"label": "read", "path": path, "why": why})
            continue
        except (OSError, RuntimeError, ValueError) as error:
            said = re.sub(r"^(agent-read: )+", "", " ".join(str(error).split()))
            said = cut_text(f"not read: {worker} said: {said}", DIALOG_SIZES["description"])
            lines.append({"label": "read", "path": path, "why": said})
            continue
        read = answer.get("read") if isinstance(answer, dict) else None
        if isinstance(read, str) and read in shown and isinstance(answer.get("text"), str):
            code = get_read_code(answer["text"], first, last)
            no_line = {"why": "no such line in that file"}
            lines.append({"label": "read", "path": shown[read], **(code or no_line)})
    return lines


def is_worker_path(inside):
    """Whether the worker takes a path in the checkout of a job: the parts of CODE_REFERENCE, none
    empty, `.` or `..`, nor longer than 255, 1024 characters in all (remote-runs README, "Verbs").
    The others are no file of the tree here either."""
    parts = inside.split("/")
    fits = all(part not in ("", ".", "..") and len(part) <= 255 for part in parts)
    return fits and len(inside) <= 1024


def get_bundle_candidates(bundle, path):
    """Where a path of the agent of a bundle may be on the host, in order: (folder, path in it,
    path shown). /workspace is the folder of the bundle; a relative path may start in a repo."""
    root = pathlib.Path(get_worktree_bundle_folder(bundle))
    if path.startswith("/workspace/"):
        return [(root, path.removeprefix("/workspace/"), path.removeprefix("/workspace/"))]
    if path.startswith(("/", "~")):
        return []
    inside = [path, *(f"{repo}/{path}" for repo in get_repos())]
    inside += [f"odoo/addons/{path}", f"odoo/odoo/addons/{path}"]
    return [(root, each, each) for each in inside]


def get_ops_candidates(_bundle, path):
    """Where a path of an ops window may be on the host, in order: (folder, path in it, path
    shown), the folder the source of the mount of the ops container that holds it. A relative
    path starts in ~/repo, its working folder; ~ is the home of the container, then Seb's."""
    if path.startswith("~/"):
        rest = path.removeprefix("~/")
        paths = [f"{OPS_HOME}/{rest}", f"{pathlib.Path(CONFIG['REPO_ROOT']).parent}/{rest}"]
    else:
        paths = [path if path.startswith("/") else f"{CONFIG['REPO_ROOT']}/{path}"]
    mounts = get_ops_mounts()
    candidates = []
    for each in paths:
        for destination, source in mounts:
            if each.startswith(f"{destination}/"):
                candidates.append(
                    (pathlib.Path(source), each.removeprefix(f"{destination}/"), each)
                )
                break
    return candidates


def get_ops_mounts():
    """The mounts of the ops container, (destination, source), the deepest destination first."""
    label = f"label=devcontainer.local_folder={HOST_FOLDER}"
    found = subprocess.run(
        ["podman", "ps", "-q", "--filter", label],
        capture_output=True,
        check=False,
        text=True,
        timeout=10,
    ).stdout.split()
    if not HOST_FOLDER or not found:
        return []
    inspect = subprocess.run(
        ["podman", "inspect", found[0]],
        capture_output=True,
        check=False,
        text=True,
        timeout=10,
    )
    mounts = (json.loads(inspect.stdout or "[]") or [{}])[0].get("Mounts") or []
    places = [(mount["Destination"].rstrip("/"), mount["Source"]) for mount in mounts]
    return sorted(places, key=lambda place: -len(place[0]))


def read_tree_file(root, inside):
    """The text of a file under root, a folder of the host an agent writes: each folder on the
    way opened with no link followed, a regular file of DIALOG_READ["size"] at most, or None."""
    parts = inside.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    try:
        folder = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        for part in parts[:-1]:
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
            os.close(folder)
            folder = fd
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except OSError:
        return None
    finally:
        os.close(folder)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size > DIALOG_READ["size"]:
        os.close(fd)
        return None
    with os.fdopen(fd, "rb") as file:
        data = file.read(DIALOG_READ["size"] + 1)
    try:
        return data.decode() if len(data) <= DIALOG_READ["size"] else None
    except UnicodeDecodeError:
        return None


def get_read_code(text, first, last):
    """The lines a reference names, with DIALOG_READ["around"] lines on each side of one line, or
    a range of DIALOG_READ["lines"] at most, each after its number, the named ones marked."""
    lines = text.splitlines()
    end = last or first
    if not 1 <= first <= len(lines) or end < first:
        return None
    start = first if last else max(first - DIALOG_READ["around"], 1)
    stop = min(end if last else first + DIALOG_READ["around"], len(lines))
    stop = min(stop, start + DIALOG_READ["lines"] - 1)
    numbered = [
        f"{'>' if first <= number <= end else ' '}{number:>6}  {lines[number - 1].expandtabs()}"
        for number in range(start, stop + 1)
    ]
    code = size_code(numbered, "", {"lines": DIALOG_READ["lines"]})
    return {**code, "first": start, "last": stop}


def is_fence_end(line, fence):
    return bool(re.fullmatch(rf"\s*{re.escape(fence[0])}{{{len(fence)},}}\s*", line))


def size_code(lines, language, left):
    """Lines of code of an agent as they came, its tabs as spaces and its control characters
    dropped, cut to DIALOG_CODE. left: the lines still allowed, taken. cut: the lines left out."""
    most = max(left["lines"], 0)
    left["lines"] -= min(len(lines), most)
    shown = []
    for line in lines[:most]:
        line = "".join(char if char.isprintable() else " " for char in line.expandtabs())
        shown.append(cut_text(line.rstrip(), DIALOG_CODE["width"]))
    style = "diff" if language.lower() in ("diff", "patch") else "text"
    return {"code": shown, "cut": len(lines) - len(shown), "style": style}


def read_entries(path, size):
    """The entries of the last size bytes of a transcript, no link followed."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return []
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return []
        file.seek(max(0, info.st_size - size))
        lines = file.read(size).split(b"\n")
    entries = []
    for line in lines[1:] if info.st_size > size else lines:
        with contextlib.suppress(ValueError, RecursionError):
            entry = json.loads(line)
            if isinstance(entry, dict):
                entries.append(entry)
    return entries


def get_dialog_item(bundle, worker, dialog, index):
    """The card of one question of a dialog: its words go in the part of what the agent says."""
    question = dialog["questions"][index]
    count = len(dialog["questions"])
    which = f"question {index + 1} of {count}" if count > 1 else "the question"
    if index + 1 < count:
        yes = (
            "keeps the option you typed by its number, or your words, and the next question of the"
            f" dialog comes as a card: the dialog closes once all {count} are answered"
        )
    else:
        yes = (
            f"closes its dialog on {worker or LAPTOP} (Escape), and the option you typed by its"
            " number, or your words, goes to its claude as its next prompt"
        )
    labels = [label for label, _description in question["options"]]
    ops = bundle.startswith(OPS)
    who = f"the ops window {dialog['session'][:8]}" if ops else f"{bundle}, its agent"
    return {
        "client": "ops" if ops else bundle,
        "key": f"dialog {bundle}",
        "lines": [
            {"label": "header", "text": question["header"]},
            *({"label": "question", **part} for part in question["parts"]),
            *get_read_lines(bundle, worker, question["references"]),
            *get_comment_lines(question["pulls"]),
            *get_option_lines(question),
        ],
        "options": len(labels),
        "send": {
            "dialog": {
                "bundle": bundle,
                "header": question["header"] or f"question {index + 1}",
                "index": index,
                "labels": labels,
                "session": dialog["session"],
                "several": question["several"],
                "tool": dialog["tool"],
                "worker": worker,
            },
        },
        "session": dialog["session"],
        "several": question["several"],
        "title": f"answer {which} of {who} on {worker or LAPTOP}",
        "yes": yes,
    }


def get_option_lines(question):
    """Each option of a question under its number: its label and description, then its preview."""
    lines = []
    options = zip(question["options"], question["previews"], strict=True)
    for number, ((label, description), preview) in enumerate(options, 1):
        text = f"{label}: {description}" if description else label
        lines.append({"label": str(number), "text": text})
        lines += [{"label": str(number), **preview}] if preview else []
    return lines


def is_same_dialog(note, dialog):
    return bool(dialog) and [note["session"], note["tool"]] == [dialog["session"], dialog["tool"]]


def read_dialog_note(bundle):
    """What the daemon keeps of the dialog of an agent: its session and call, the question
    its card asks, the answers so far, and its state: asked, refused, or answered (its Escape
    sent at `sent`). Only the daemon writes the folder."""
    try:
        note = json.loads((DIALOGS_DIR / f"{bundle}.json").read_text())
    except (OSError, ValueError):
        return None
    keys = {"answers", "card", "index", "session", "state", "tool"}
    return note if isinstance(note, dict) and keys <= note.keys() else None


def write_dialog_note(bundle, note):
    DIALOGS_DIR.mkdir(parents=True, exist_ok=True)
    fresh = DIALOGS_DIR / f".{bundle}.json"
    fresh.write_text(json.dumps(note))
    fresh.replace(DIALOGS_DIR / f"{bundle}.json")


def send_dialog(item):
    """Seb's answer to a question of an agent, typed in hok as the number of an option, with
    words after it or not, or as his own words: kept for the next question of the dialog, or, at
    the last one, Escape to its claude and one line with every answer, typed as the lines of the
    host once the dialog closed. Runs in take() of held.py, under its lock."""
    sent = item["send"]["dialog"]
    bundle, worker = sent["bundle"], sent["worker"]
    note = read_dialog_note(bundle)
    dialog = get_dialog(bundle)
    if (
        not note
        or note["state"] != "asked"
        or not note["card"]
        or [note[key] for key in ("session", "tool", "index")]
        != [sent[key] for key in ("session", "tool", "index")]
        or not is_same_dialog(note, dialog)
    ):
        raise ValueError("its dialog closed or changed meanwhile: nothing was typed")
    pick = HELD_DIR / f"{note['card'][1:]}.pick"
    said = read_text(pick, MAX_PICK * 4) or ""
    pick.unlink(missing_ok=True)
    answer = get_dialog_answer(said, sent)
    answers = [*note["answers"], answer]
    if sent["index"] + 1 < len(dialog["questions"]):
        write_dialog_note(
            bundle, {**note, "answers": answers, "card": None, "index": sent["index"] + 1}
        )
        return f"kept: question {sent['index'] + 2} of the dialog of {bundle} comes as a card"
    close_dialog(bundle, worker, note, answers)
    return (
        f"its dialog on {worker or LAPTOP} closes, and your answer goes to its claude as its next"
        " prompt"
    )


def close_dialog(bundle, worker, note, answers):
    """Escape to the claude of an agent, then one line with every answer of its dialog, typed as
    the lines of the host once the dialog closed: from told/ by the stand-in of a remote agent,
    as leave_told() leaves it for a terminal here."""
    if error := type_escape(bundle, worker, note["session"]):
        raise OSError(error)
    text = f"Seb answered your question in hok, which closed its dialog: {'; '.join(answers)}."
    if worker:
        (TOLD_DIR / bundle).mkdir(parents=True, exist_ok=True)
        leave_event(TOLD_DIR / bundle, text, note["session"])
    else:
        leave_told(bundle, note["session"], text)
    note = {**note, "answers": answers, "card": None, "sent": time.time(), "state": "answered"}
    write_dialog_note(bundle, note)
    print(
        f"{bundle}: Seb answered its question in hok, Escape sent to {worker or LAPTOP}", flush=True
    )


def type_escape(bundle, worker, session):
    """Escape to the claude of an agent: on its worker, or as the `stop` its terminal here takes
    (take_stop of agent-terminal.py), as deck's Stop does. Why it was not sent, None once it
    was."""
    if not worker:
        folder, why = get_deck_window({"agent": bundle, "session": session})
        if folder is None:
            return why
        try:
            folder.mkdir(exist_ok=True)
            write_text(folder / "stop", "")
        except OSError as error:
            return f"the stop was not left: {error}"
        return None
    agent = get_agent_folder(bundle)
    if any((agent / name).exists() for name in ("remote-down", "remote-ending", "remote-moving")):
        return f"its link to {worker} is down, or its job ends"
    if error := remote_agent.type_keys(bundle, ESCAPE):
        return f"the link to {worker}: {error}"
    return None


def get_dialog_answer(said, sent):
    """One answer of the line typed to the agent, from what Seb typed: the labels of the options
    he gave by number, as the card showed them, and his words. OSError, which keeps the card,
    when it names no option and has no words, or an option the question does not have."""
    said = " ".join("".join(char if char.isprintable() else " " for char in said).split())
    if not said:
        raise OSError("a yes to a question needs the number of an option, or your own words")
    labels, words = [], said[:MAX_PICK]
    if match := PICK.fullmatch(said):
        numbers = list(dict.fromkeys(int(number) for number in re.findall(r"[0-9]+", match[1])))
        if wrong := [number for number in numbers if not 1 <= number <= len(sent["labels"])]:
            raise OSError(f"no option {wrong[0]} in this question")
        if numbers[1:] and not sent["several"]:
            raise OSError("this question takes one option")
        labels = [sent["labels"][number - 1] for number in numbers]
        words = (match[2] or "")[:MAX_PICK]
    if labels and words:
        return f"{sent['header']}: {', '.join(labels)}, and in his words: {words}"
    if labels:
        return f"{sent['header']}: {', '.join(labels)}"
    return f"{sent['header']}: in his own words: {words}"


def refuse_held(item):
    """Seb's no to what was held: a no to a question of an agent leaves its dialog as it is,
    and no card asks it again. With his words, it closes the dialog and they go to the agent as
    his answer, as a pick does (Seb, 2026-11-06). Runs in take() of held.py, under its lock."""
    sent = item.get("send", {}).get("dialog")
    note = sent and read_dialog_note(sent["bundle"])
    if not note or [note["session"], note["tool"]] != [sent["session"], sent["tool"]]:
        return None
    write_dialog_note(sent["bundle"], {**note, "card": None, "state": "refused"})
    words = "".join(char if char.isprintable() else " " for char in item.get("words", ""))
    words = " ".join(words.split())
    if not words or not is_same_dialog(note, get_dialog(sent["bundle"])):
        return None
    answer = f"{sent['header']}: none of the options, in his words: {words[:MAX_PICK]}"
    close_dialog(sent["bundle"], sent["worker"], note, [*note["answers"], answer])
    return (
        f"Its dialog on {sent['worker'] or LAPTOP} closes, and your words go to its claude as your"
        " answer."
    )


def get_status_since(bundle, session):
    """When the claude of a bundle's session took its status, in ms of the clock of its machine, 0
    when its newest record does not say."""
    record = get_session_records(bundle).get(session) or {}
    stamp = record.get("statusUpdatedAt") or record.get("updatedAt")
    return stamp if type(stamp) is int else 0


def has_prompt_since(transcript, since):
    """Whether a person's prompt, as a typed task is, reached the session at `since` (ms of the
    clock of its machine) or after: not a tool result nor a line claude adds itself. Read from
    the end, back to the first entry older than `since`, no link followed."""
    try:
        fd = os.open(transcript, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    with os.fdopen(fd, "rb") as file:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        end, rest = file.seek(0, os.SEEK_END), b""
        while end > 0:
            start = max(0, end - PROMPT_CHUNK)
            file.seek(start)
            lines = (file.read(end - start) + rest).split(b"\n")
            rest = lines.pop(0) if start else b""
            for line in reversed(lines):
                if (found := read_prompt(line, since)) is not None:
                    return found
            end = start
    return False


def read_prompt(line, since):
    """True for a person's prompt at `since` or after, False for an entry older than `since`,
    None for any other line of a transcript. A prompt typed while a turn runs is an attachment."""
    try:
        entry = json.loads(line)
        stamp = datetime.datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
    except (AttributeError, KeyError, RecursionError, TypeError, ValueError):
        return None
    if stamp.timestamp() * 1000 < since:
        return False
    origin = entry.get("origin") if entry.get("type") == "user" else None
    if entry.get("type") == "attachment" and isinstance(entry.get("attachment"), dict):
        origin = entry["attachment"].get("origin")
    if isinstance(origin, dict) and origin.get("kind") == "human":
        return True
    return None


def end_typed_turn(bundle, agent, session):
    """The end of the turn of a task typed on a worker, written here as client/agent-stop.py writes
    it: in the job it writes no `waiting` once its own `.agent/done` is there. Once the
    session is idle again since the task was typed, and took a prompt since: a background command
    that ends turns `shell` into `idle` with no turn, after an Enter that did not land.
    A line for the journal on a verdict."""
    since = read_text(agent / "remote-typed") or ""
    transcript = session and get_transcript(session, bundle)
    if (
        not re.fullmatch(r"[0-9]{1,16}", since)
        or not transcript
        or get_session_status(bundle, session) not in ("idle", "shell")
        or get_status_since(bundle, session) <= int(since)
        or not has_prompt_since(transcript, int(since))
    ):
        return None
    message = (get_last_text(transcript) or "").strip()
    if not message or read_text(agent / "result.md") == message:
        return None
    write_text(agent / "result.md", message)
    if not cut.is_verdict(message):
        write_text(agent / "waiting", "")
        return None
    write_text(agent / "done", "0\n")
    (agent / "waiting").unlink(missing_ok=True)
    (agent / "remote-typed").unlink(missing_ok=True)
    return f"{bundle}: its agent on its worker gave its verdict on the task typed there"


def clean(text):
    """Text of a caller as a card shows it: an escape sequence could redraw the card."""
    return "".join(char if char.isprintable() else f"\\x{ord(char):02x}" for char in text)


def clean_value(value):
    """A value of a line of a card: its text cleaned, each one of a list or a dict too, a number,
    a boolean and None kept."""
    if isinstance(value, list):
        return [clean_value(each) for each in value]
    if isinstance(value, dict):
        return {clean(str(key)): clean_value(each) for key, each in value.items()}
    return value if value is None or type(value) in (int, bool) else clean(value)


def hold(item):
    """Hold a request for Seb's yes in hok, the text of its caller cleaned: the id hok lists."""
    lines = [
        clean(line) if isinstance(line, str) else {key: clean_value(v) for key, v in line.items()}
        for line in item["lines"]
    ]
    item = {**item, "lines": lines}
    if "reason" in item:
        item["reason"] = clean(item["reason"])
    return f"{HELD_LETTER}{HELD.add(HELD_DIR, item)}"


def hold_ops(caller, query, body):
    """`bctl open ops --hold --task TEXT`: the task held for Seb's yes in hok whoever asks, the
    host too, for a task written from text of outside (a report of the review board). A route of
    its own, so that a daemon that does not know it answers 404 and opens nothing (security check
    2026-11-12, W9)."""
    task = body.get("task")
    if set(body) - {"task", "window"} or not isinstance(task, str) or not task.strip():
        raise ValueError("hold-ops: a task alone")
    if len(task) > MAX_TASK:
        raise ValueError(f"task: a text of at most {MAX_TASK} characters")
    if not HOST_FOLDER:
        raise Refused("ops: no ops container on this host")
    return hold_ops_task(caller, task)


def hold_bundle_task(caller, query, body):
    """`bctl open BUNDLE --hold --task TEXT`: the task held for Seb's yes in hok whoever asks, the
    host too: the automatic triage asks so the agent jobs it does not start by itself. A route of
    its own, as hold_ops: a daemon that does not know it answers 404 and queues nothing."""
    bundle = body.get("bundle") or ""
    if "task" not in body or body.get("terminal"):
        raise ValueError("hold-task: a task, with no terminal")
    if "name" in body:
        return hold_pr_task(caller, body)
    if not BUNDLE_NAME.fullmatch(bundle) or not is_made(get_worktree_bundle_folder(bundle)):
        raise Refused(f"{bundle} is not made: bctl create or fetch it with its task")
    check_task(bundle, body)
    return hold_task(caller, bundle, body)


def hold_pr_task(caller, body):
    """`bctl fetch PR_LINK --hold --task TEXT`: as open --hold, on the bundle of a PR, which the yes
    fetches when it is not made yet. The automatic triage asks so the review of a PR the review
    board gives Seb, by an author outside the odoo org (Seb, 2026-11-18: odoo#302139 waited 31
    hours with no card)."""
    pr_match = isinstance(body["name"], str) and PR_URL.fullmatch(body["name"])
    if not pr_match:
        raise ValueError("hold-task: name, the link of a PR")
    pr = get_pr(*pr_match.groups(), "baseRefName,headRefName")
    bundle = pr["headRefName"]
    if not BUNDLE_NAME.fullmatch(bundle) or pr["baseRefName"] not in STICKY_BUNDLES:
        raise ValueError(f"not a bundle name: {bundle}")
    body = {key: value for key, value in body.items() if key not in ("bundle", "name", "open")}
    check_task(bundle, body)
    if is_made(get_worktree_bundle_folder(bundle)):
        return hold_task(caller, bundle, body)
    check_unpushed(bundle, "pfb")
    outside.check_fetch(bundle, pr_match[0])
    return hold_task(caller, bundle, body, ["fetch_bundle.py", pr_match[0], "--no-open"])


def hold_ops_task(caller, task):
    """Hold the task a bundle sends to a new ops agent for Seb's yes in hok, or the one the host
    asks to hold (hold_ops). The same task asked again takes back the request that waits."""
    if HELD is None:
        raise Refused("no gateway-core beside useful-things: hok cannot list the task")
    item = {
        "client": caller,
        "key": f"ops {caller} {hashlib.sha256(task.encode()).hexdigest()}",
        "lines": task.splitlines(),
        "send": {"task": (HELD_TASK if caller == HOST else OPS_TASK.format(bundle=caller)) + task},
        "title": "send a task to a new ops agent",
        "yes": "an ops agent window opens on the task below, with hctl and the drafts",
    }
    return 200, {"bundle": "ops", "held": hold(item)}


def may_queue(caller, bundle):
    """Whether a task of the caller goes to the queue of a bundle with no yes: from the host, the
    bundle itself, or the one that queued its last task."""
    return caller in (HOST, bundle, read_text(get_agent_folder(bundle) / "parent"))


def hold_fetch(caller, bundle, name, body, sender):
    """Hold the fetch a bundle on an outside PR asks for Seb's yes in hok: the fetched bundle is
    not marked and reads the shared memory (security check 11-03, B6). The yes fetches it, with
    its task when it has one."""
    if HELD is None:
        raise Refused("no gateway-core beside useful-things: hok cannot list the fetch")
    build = ["fetch_bundle.py", name, "--no-open"]
    task = body.get("task")
    if task:
        body = {**body, "task": OPS_TASK.format(bundle=caller) + task}
    item = {
        "client": caller,
        "key": f"fetch {caller} {bundle} {hashlib.sha256(json.dumps(body).encode()).hexdigest()}",
        "lines": [
            f"{caller} is on a PR of an author outside odoo: {sender.get('url')}",
            *([f"its task for {bundle}:", *task.splitlines()] if task else []),
        ],
        "send": {"fetch": {"body": body, "build": build, "bundle": bundle}},
        "title": f"fetch the bundle {bundle}, asked by a bundle on an outside PR",
        "yes": f"{bundle} is fetched{', and the task below queued for it' if task else ''}",
    }
    return 200, {"bundle": bundle, "held": hold(item)}


def send_fetch(item):
    """Seb's yes to a fetch held by hold_fetch: queued as from the host, or built at once."""
    fetched = item["send"]["fetch"]
    bundle, body = fetched["bundle"], fetched["body"]
    if "task" in body:
        body = {**body, "task": add_said(body["task"], item)}
        try:
            check_task(bundle, body)
        except Refused as error:
            raise ValueError(str(error)) from None
        enqueue(HOST, bundle, body, fetched["build"])
        return f"{bundle} is fetched, then its agent runs the task of {item['client']}"

    def work(log):
        return build(log, HOST, bundle, body, *fetched["build"])

    start_job(HOST, "fetch", work, bundle=bundle)
    return f"{bundle} is being fetched"


def hold_task(caller, bundle, body, build=None):
    """Hold the task a bundle sends to a bundle it may not queue on for Seb's yes in hok, or the
    one any caller asks to hold (hold_bundle_task): the agent of that bundle runs it in auto mode
    and pushes its branch. The same task asked again takes back the request that waits."""
    if HELD is None:
        raise Refused("no gateway-core beside useful-things: hok cannot list the task")
    task = (HELD_TASK if caller == HOST else OPS_TASK.format(bundle=caller)) + body["task"]
    item = {
        "client": caller,
        "key": f"task {caller} {bundle} {hashlib.sha256(task.encode()).hexdigest()}",
        "lines": [
            *(["in its last session"] if body.get("resume") else []),
            *body["task"].splitlines(),
        ],
        "send": {"queue": {"body": {**body, "task": task}, "build": build, "bundle": bundle}},
        "title": f"send a task to the bundle {bundle}",
        "yes": f"the task below is queued for {bundle}, whose agent runs it and pushes its branch",
    }
    return 200, {"bundle": bundle, "held": hold(item)}


def get_live():
    """The sessions a claude of the host or of the ops container runs, and those of the agents on
    a worker."""
    # A bundle writes its own records (security check 11-03, B20).
    ops = pathlib.Path(CLAUDE_CONFIG_CONTAINER, os.path.basename(HOST_FOLDER or ""), "sessions")
    live = cut.get_live_sessions([ops, PROJECTS.parent / "sessions"] if HOST_FOLDER else [])
    return live | {read_text(folder / ".agent" / "session") for folder in get_remote_folders()}


def find_cut():
    """The sessions a crash or a restart cut (cut.py), newest first: the last session of each
    bundle whose container is down, and each session of the ops container that no claude runs.
    One queued already, as after a shutdown (park_lost), waits there."""
    now = time.time()
    live = get_live()
    with state_lock:
        queued = {item["bundle"] for item in read_state()["queue"]}
    # A bundle's session is the one of its .agent/session, in its own folder: a bundle writes the
    # title of any transcript it reaches (security check 11-03, B7).
    paths = []
    for found in pathlib.Path(get_worktree_container_folder()).glob("*/*/.agent/session"):
        bundle = found.parent.parent.name
        if BUNDLE_NAME.fullmatch(bundle) and (path := get_own_transcript(read_text(found), bundle)):
            paths.append((bundle, path))
    if HOST_FOLDER:
        project = re.sub(r"[^A-Za-z0-9]", "-", CONFIG["REPO_ROOT"])
        for folder in (PROJECTS / f"ops{project}", PROJECTS / project):
            paths += [(f"{OPS}{path.stem}", path) for path in folder.glob("*.jsonl")]
    newest = {}
    for name, path in paths:
        try:
            stopped = path.lstat().st_mtime
            if (
                path.is_symlink()
                or now - stopped > cut.WINDOW
                or not cut.SESSION_ID.fullmatch(path.stem)
            ):
                continue
            session = cut.read_session(path)
        except (IndexError, OSError):
            continue
        if stopped > newest.get(name, (0,))[0]:
            newest[name] = (stopped, path, session)
    running = get_open_windows()
    rows = []
    for name, (stopped, path, session) in newest.items():
        why = cut.get_cut(session)
        if (
            not why
            or path.stem in live
            or name in queued
            or (not name.startswith(OPS) and get_worktree_bundle_folder(name) in running)
        ):
            continue
        if None in (session["call"], session["prompt"], session["title"]):
            try:
                whole = cut.read_session(path, path.stat().st_size)
                session = {key: session[key] or whole[key] for key in session}
            except OSError:
                pass
        rows.append(
            {
                "call": session["call"],
                "name": name,
                "prompt": cut.shorten(session["prompt"] or ""),
                "session": path.stem,
                "stopped": stopped,
                "time": format_time(stopped),
                "title": session["title"] or "",
                "why": why,
            },
        )
    return sorted(rows, key=lambda row: row["stopped"], reverse=True)


def list_cut(caller, query, body):
    """The sessions a crash or a restart cut. Only the host and the ops container read them: the
    list shows the prompts of every bundle."""
    if caller != HOST:
        raise Refused("cut: only the host and the ops container list the cut sessions")
    return 200, {"days": cut.WINDOW // 86400, "sessions": find_cut()}


def hold_cut(caller, body):
    """Hold the resume of every cut session for one yes of Seb in hok. The same request asked
    again takes back the one that waits."""
    if body != {"cut": True, "resume": True}:
        raise ValueError("cut: only with resume, and no bundle nor task")
    if caller != HOST:
        raise Refused("cut: only the host and the ops container resume the cut sessions")
    if HELD is None:
        raise Refused("no gateway-core beside useful-things: hok cannot list the sessions")
    rows = find_cut()
    answer = {"days": cut.WINDOW // 86400, "sessions": rows}
    if not rows:
        return 200, answer
    lines = []
    for row in rows:
        named = row["title"] not in ("", row["name"])
        lines.append(row["name"] + (f": {row['title']}" if named else ""))
        lines.append(f"  cut {row['time']}: {row['why']}")
        lines += [f"  last call: {row['call']}"] if row["call"] else []
        lines.append(f"  last prompt: {row['prompt']}")
    lines += [
        "",
        f"What {rows[0]['name']} is told, the others with their own time and last call:",
        *cut.get_prompt(rows[0]).splitlines(),
    ]
    item = {
        "client": caller,
        "key": "resume the cut sessions",
        "lines": lines,
        "send": {
            "resume": [
                {"name": row["name"], "prompt": cut.get_prompt(row), "session": row["session"]}
                for row in rows
            ],
        },
        "title": f"resume {len(rows)} session{'s' * (len(rows) != 1)} a crash or a restart cut",
        "yes": (
            "each ops session goes on at once in an ops agent window, and each bundle session in"
            " its agent terminal through the queue, on the prompt below"
        ),
    }
    answer["held"] = hold(item)
    return 200, answer


def resume_ops(name, prompt):
    """Go on with a cut session of the ops container in an ops agent window, on this prompt, once
    the window where its claude ended closed. The lines of hok left for that window go to the new
    one: the window removes its agent folder as it ends."""
    check_ops_session(name, {"bundle": name, "terminal": True})
    told = [path.read_text() for path in sorted(get_agent_folder(name).glob("pr-events/[!.]*"))]
    close_dead_window(name)

    def work(log):
        get_agent_folder(name).mkdir(parents=True, exist_ok=True)
        for text in told:
            leave_event(get_agent_folder(name), text)
        (get_agent_folder(name) / "task.md").write_text(prompt)
        open_terminal(log, name)
        return {"bundle": name}

    return start_job(HOST, "open", work, ops_lock)


def resume_bundle(name, session, prompt):
    """Queue a cut session of a bundle to go on in its agent terminal, on this prompt, with the
    priority, the model and the effort of the last task of its agent, once the terminal where its
    claude ended closed."""
    body = get_resume_body(name, prompt)
    check_task(name, body, session)
    close_dead_window(name)
    return enqueue(HOST, name, body, session=session)


def get_resume_body(name, prompt):
    provider = read_provider(name)
    body = {"priority": get_task_priority(name), "resume": True, "task": prompt}
    if provider != "claude":
        body["provider"] = provider
    if effort := read_text(get_agent_folder(name) / "effort"):
        body["effort"] = effort
    if model := model_for_provider(provider, read_text(get_agent_folder(name) / "model")):
        body["model"] = model
    return body


def resume_cut(sessions):
    """Seb's yes to the resume of the cut sessions. A session that runs again, or that a crash no
    longer leaves cut, is left as it is. The answer is what hok shows."""
    still = {row["session"] for row in find_cut()}
    opened, queued, left = [], [], []
    for wanted in sessions:
        name = wanted["name"]
        try:
            if wanted["session"] not in still:
                raise Refused("it runs again, or its turn ended since")
            if name.startswith(OPS):
                resume_ops(name, wanted["prompt"])
                opened.append(name)
            else:
                resume_bundle(name, wanted["session"], wanted["prompt"])
                queued.append(name)
        except (Refused, ValueError) as error:
            left.append(f"{name} ({error})")
    parts = [
        opened and f"ops agent windows open on {', '.join(opened)}",
        queued and f"queued to go on in their agent terminal: {', '.join(queued)}",
        left and f"left as they are: {', '.join(left)}",
    ]
    return "; ".join(filter(None, parts))


def is_window_name(name):
    """Whether a name is one of an agent window: a bundle, or ops-SESSION."""
    if name.startswith(OPS):
        return bool(SESSION_ID.fullmatch(name.removeprefix(OPS)))
    return bool(BUNDLE_NAME.fullmatch(name))


def get_window_processes():
    """The agent-tmux.py process that holds each agent of the host, by its bundle or ops session,
    or the agent-terminator.py of a window opened before 2026-11-25."""
    return {name: pid for pid, name in get_holders(WINDOW_SCRIPTS).items()}


def find_lost_windows():
    """The agent windows whose note stays though their process is gone, with the note and when
    each was last seen open: no one closed them, a shutdown, a crash of the X server or a kill did,
    as a close drops the note (agent-tmux.py). The note of a window opened before the notes,
    which the daemon writes for it (adopted), counts after a reboot only, as its close drops none:
    one of this boot whose process is gone for LOST_AFTER is dropped."""
    boot, now = get_boot(), time.time()
    windows = get_window_processes()
    lost = []
    for name, path, note in get_window_notes():
        seen = get_mtime(path) or now
        pid = windows.get(name)
        if note is None or not is_window_name(name):
            path.unlink(missing_ok=True)
        elif pid == note["pid"] and note.get("boot") == boot:
            os.utime(path)
        elif pid is not None:
            write_window_note(name, pid, adopted=True)
        elif not note.get("adopted") or note.get("boot") != boot:
            lost.append((name, path, seen))
        elif now - seen > LOST_AFTER:
            path.unlink(missing_ok=True)
    noted = {name for name, _path, _note in get_window_notes()}
    for name, pid in windows.items():
        if name not in noted and is_window_name(name):
            write_window_note(name, pid, adopted=True)
    return lost


def get_session_transcript(name):
    """The session of the agent of a bundle or of an ops window (ops-SESSION), and its transcript,
    None when it has none."""
    if name.startswith(OPS):
        session = name.removeprefix(OPS)
        return session, get_transcript(session, name)
    session = read_text(get_agent_folder(name) / "session")
    return session, get_own_transcript(session, name)


def park_lost(name, seen):
    """Queue again, paused, the session of an agent window a shutdown or a crash closed when it had
    work left (cut.get_pending), with the priority, the model and the effort of its last task, on
    the prompt of a cut session: it waits for Seb's yes (hold_restore). Whether it did, None while
    its container or its claude still stops, as after a crash of the X server; the journal says
    why not."""
    ops = name.startswith(OPS)
    folder = get_agent_folder(name).parent
    session, transcript = get_session_transcript(name)
    with state_lock:
        queued = any(item["bundle"] == name for item in read_state()["queue"])
    container = not ops and folder.is_dir() and get_bundle_container(name)
    left = None
    if not ops and not folder.is_dir():
        left = "its folder is gone"
    elif not transcript:
        left = "it has no conversation"
    elif queued:
        left = "it is queued already"
    elif get_window_pids(name):
        left = "a new window holds its session"
    elif not ops and (remote_agent.is_remote(folder) or is_deleting(name)):
        left = "it runs on a worker, or Seb said yes to its deletion"
    elif container and has_window(container):
        left = "a VS Code window holds its session"
    elif container or (ops and session in get_live()):
        return None
    row = None if left else cut.read_session(transcript)
    why = row and cut.get_pending(row, ops)
    closed = f"{name}: its window ended at {format_time(seen)} with nobody closing it"
    if not left and not why:
        left = "it had no work left"
    if left:
        print(f"{closed}, left closed: {left}", flush=True)
        return False
    call = row["call"] if cut.get_cut(row) else None
    prompt = cut.get_prompt({"call": call, "stopped": seen}, LOST_WHY)
    body = {"paused": True, "priority": 0, "resume": True, "task": prompt}
    try:
        if ops:
            check_ops_session(name, {"bundle": name})
        else:
            body["priority"] = get_task_priority(name)
            provider = read_provider(name)
            if provider != "claude":
                body["provider"] = provider
            if effort := read_text(get_agent_folder(name) / "effort"):
                body["effort"] = effort
            if model := model_for_provider(provider, read_text(get_agent_folder(name) / "model")):
                body["model"] = model
            check_task(name, body, session)
        enqueue(HOST, name, body, session=session, restored={"seen": seen, "why": why})
    except (Refused, ValueError) as error:
        print(f"{closed}, not queued: {error}", flush=True)
        return False
    print(f"{closed} ({why}): paused in the queue until Seb's yes", flush=True)
    return True


def get_restore_lines(item):
    """What the card of hold_restore says of an agent it resumes."""
    name = item["bundle"]
    _session, transcript = get_session_transcript(name)
    try:
        row = cut.read_session(transcript) if transcript else {}
    except OSError:
        row = {}
    title = row.get("title") or ""
    lines = [name + (f": {title}" if title not in ("", name) else "")]
    lines.append(f"  closed {format_time(item['restored']['seen'])}: {item['restored']['why']}")
    return lines + ([f"  last prompt: {cut.shorten(row['prompt'])}"] if row.get("prompt") else [])


def hold_restore():
    """Hold one card for Seb's yes, whose yes resumes each agent park_lost put in the queue that
    still waits there paused; asked again with the new list when more come before his answer."""
    with state_lock:
        items = [item for item in read_state()["queue"] if item.get("restored") and item.get("paused")]
    if HELD is None or not items:
        return
    lines = [line for item in items for line in get_restore_lines(item)]
    lines += ["", f"What {items[0]['bundle']} is told:", *items[0]["task"].splitlines()]
    count = f"{len(items)} agent{'s' * (len(items) != 1)}"
    item = {
        "client": HOST,
        "key": RESTORE_KEY,
        "lines": lines,
        "send": {"restore": [[item["bundle"], item["queued"]] for item in items]},
        "title": f"resume the {count} a shutdown or a crash closed",
        "yes": (
            "they leave the pause, and the queue starts them a few at a time, as the cap and the"
            " memory let it; a no leaves them paused in the queue, each with its Resume in the"
            " agent list and in deck"
        ),
    }
    try:
        held = hold(item)
        print(f"the resume of the {count} a shutdown closed waits for Seb: hok {held}", flush=True)
    except (OSError, ValueError) as error:
        print(f"no card for the {count} a shutdown closed: {error}", flush=True)


def restore_lost_windows():
    """Park the agents of the windows a shutdown or a crash closed, and ask Seb once for them all
    (Seb, 2026-11-11: "Parked + one card", over a start with no card and a card alone)."""
    parked = False
    for name, path, seen in find_lost_windows():
        done = park_lost(name, seen)
        if done is None and time.time() - seen > LOST_WAIT:
            print(f"{name}: its claude or its container still runs, its window left closed", flush=True)
        elif done is None:
            continue
        path.unlink(missing_ok=True)
        parked = parked or done
    if parked:
        hold_restore()


def resume_restored(parked):
    """Seb's yes to the card of hold_restore: each agent it names that still waits paused in the
    queue leaves the pause, as Resume does. The answer is what hok shows."""
    resumed, left = [], []
    with state_lock:
        state = read_state()
        for name, queued in parked:
            item = next(
                (
                    item
                    for item in state["queue"]
                    if item["bundle"] == name and item["queued"] == queued and item.get("paused")
                ),
                None,
            )
            if item is None:
                left.append(name)
                continue
            item.update(after=None, paused=False)
            for key in ("forced", "github", "login"):
                item.pop(key, None)
            resumed.append(name)
        write_state(state)
    launch_queued()
    parts = [
        resumed and f"out of the pause, started as the queue lets them: {', '.join(resumed)}",
        left and f"no longer paused in the queue: {', '.join(left)}",
    ]
    return "; ".join(filter(None, parts))


def get_held(caller, query, body):
    """What became of a request this caller held for Seb: it waits, or what hok said."""
    if HELD is None:
        raise Refused("no gateway-core beside useful-things")
    number = query.get("id", [""])[0].removeprefix(HELD_LETTER)
    if not number.isdigit():
        raise ValueError(f"not a request: {number}")
    deadline = time.monotonic() + min(int(query.get("wait", ["0"])[0]), JOB_WAIT)
    while True:
        answer = HELD.get_answer(HELD_DIR, number, caller, f"{HELD_LETTER}{number}")
        if answer and answer["state"] == "replaced":
            answer = get_free_disk_answer(number, caller) or answer
        if answer is None:
            raise ValueError(f"no request {HELD_LETTER}{number} of yours")
        if answer["state"] != "waits" or time.monotonic() >= deadline:
            return 200, answer
        time.sleep(1)


def get_proposal(caller, query, body):
    """`GET /proposal?name=NAME`: what hok holds of a proposal (host-ctl README, "Handoff"), NAME
    the caller's own or its `@memory` one: it waits on a card, the note of Seb's answer with its
    time, or none of them. The host may ask any."""
    name = query.get("name", [""])[0]
    if not BUNDLE_NAME.fullmatch(name.removesuffix("@memory")):
        raise ValueError(f"name: {name!r} is no bundle")
    if caller != HOST and name not in (caller, f"{caller}@memory"):
        raise Refused(f"the proposal of {name} is not yours")
    folder = HANDOFF / name
    if folder.is_dir() and not folder.is_symlink() and os.path.lexists(folder / "WHY"):
        return 200, {"state": "waits"}
    for state in ("refused", "not-written", "written"):
        note = HANDOFF / f"{name}.{state}"
        with contextlib.suppress(FileNotFoundError):
            text = note.read_text().strip()
            return 200, {"state": state, "text": text, "at": note.stat().st_mtime}
    return 200, {"state": "none"}


def list_hok(caller, query, body):
    """The requests of hok that wait for the caller: a bundle its own, the host those of the ops
    session `?session=`. `hok waiting` of host-ctl lists them all, read again after HOK_KEPT
    seconds: every agent terminal asks."""
    if not HOK_WAITING.is_file():
        raise Refused("no host-ctl beside useful-things")
    session = query.get("session", [""])[0]
    if caller == HOST and not session:
        raise ValueError("the host names the ops session: ?session=")
    listed = read_hok_waiting()
    if caller == HOST:
        mine = [row for row in listed if (row["caller"], row["session"]) == ("ops", session)]
    else:
        mine = [row for row in listed if row["caller"] == caller]
    return 200, {"requests": mine}


def read_hok_waiting(fresh=False):
    """`hok waiting` of host-ctl, read again after HOK_KEPT seconds by hok-waiting.py, a process
    that stays: started again once it ended, gave no answer within HOK_TIME, or said the code of
    hok changed. `fresh` reads it again at once, for a card asked a second ago."""
    with hok_lock:
        if fresh or time.monotonic() - hok_read["at"] > HOK_KEPT:
            worker = hok_read.get("worker")
            if worker is None or worker.poll() is not None:
                worker = subprocess.Popen(
                    [sys.executable, str(HOK_WORKER), str(HOK_WAITING)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    text=True,
                )
                hok_read["worker"] = worker
            try:
                worker.stdin.write("\n")
                worker.stdin.flush()
                ready = select.select([worker.stdout], [], [], HOK_TIME)[0]
                answer = json.loads(worker.stdout.readline() if ready else "")
            except (OSError, ValueError):
                answer = {"error": f"no answer within {HOK_TIME} s"}
            if answer.get("stale") or "listed" not in answer:
                hok_read.pop("worker").kill()
                worker.wait()
            if "error" in answer:
                raise Refused(f"hok waiting: {answer['error']}")
            hok_read.update(at=time.monotonic(), listed=answer["listed"])
        return hok_read["listed"]


def tell(caller, query, body):
    """`POST /tell {session, text}`: one line of hok, once Seb answered a card of a Claude session,
    for the agent window that runs that session, as a PR event (README.md, "hok events"). A card
    a gateway held names its bundle: `{bundle, text}` tells the session its terminal runs, and
    with `session`, only while it runs that session of the bundle. With `words`, what Seb typed
    with his answer, a conversation no window types the line in goes on, woken on the line and
    the words. Only the host asks (HOST_ONLY): the line is typed as a prompt. `asks` says that its
    claude waits on a dialog, which the terminal types nothing into until Seb answers."""
    text = body.get("text")
    if not isinstance(text, str) or not text.isprintable() or not 0 < len(text) <= MAX_TOLD:
        raise ValueError(f"text: one line of at most {MAX_TOLD} characters")
    words = body.get("words")
    if words is not None and (
        not isinstance(words, str) or len(words) > MAX_TOLD or CONTROL.search(words)
    ):
        raise ValueError(
            f"words: a text of at most {MAX_TOLD} characters, no control character but new lines"
            " and tabs",
        )
    words = (words or "").strip()
    reach = get_reach(body.get("session"), body.get("bundle"), bool(words))
    if reach["parent"]:
        tell_parent(reach["parent"], get_parent_line(reach["parent"], text))
    agent, session = reach["agent"], reach["session"]
    if reach["reach"] == "wake":
        prompt = f"{text}\n\nSeb's words with his answer: {words}"
        if agent.startswith(OPS):
            resume_ops(agent, prompt)
        else:
            resume_bundle(agent, session, prompt)
        print(f"{agent}: woken on {text[:100]}", flush=True)
        return 200, {"bundle": agent, "woke": True, "asks": False}
    if reach["reach"] == "none":
        return 404, {"error": reach["why"]}
    try:
        leave_told(agent, session, text)
    except OSError as error:
        raise Refused(f"{agent}: the line was not left: {error}") from error
    print(f"{agent}: told {text[:100]}", flush=True)
    container = os.path.basename(HOST_FOLDER or "") if agent.startswith(OPS) else agent
    asks = get_session_status(container, session) == "waiting"
    return 200, {"bundle": agent, "asks": asks, **({"woke": False} if words else {})}


def look_reach(caller, query, body):
    """`POST /reach {session, bundle, words}`: what /tell would do now with the line of a card,
    changing nothing (README.md, "hok events"), so that hok refuses Seb's words when they would
    reach nobody. Only the host asks (HOST_ONLY)."""
    words = body.get("words", True)
    if type(words) is not bool:
        raise ValueError("words: true or false")
    found = get_reach(body.get("session"), body.get("bundle"), words)
    if found["reach"] in ("typed", "wake"):
        return 200, {"reach": found["reach"], "bundle": found["agent"]}
    return 200, {"reach": "none", "why": found["why"]}


def get_reach(session, bundle, words):
    """What /tell does with the line of a card, changing nothing: `typed` by the agent window that
    runs the conversation now, `left` in an ops window whose claude ended for the claude that goes
    on there, `wake` with Seb's words when no window types it and the conversation can go on,
    else `none`, with `why`. `agent` is the window, `session` its conversation, and `parent` the
    bundle whose parent hears of the card (tell_parent)."""
    if bundle is not None:
        return get_bundle_reach(session, bundle, words)
    if not isinstance(session, str) or not SESSION_ID.fullmatch(session):
        raise ValueError("session: a session id")
    agent = get_session_agent(session)
    ops = f"{OPS}{session}"
    reach = {
        "agent": agent,
        "parent": None if (agent or "").startswith(OPS) else get_noted_bundle(session),
        "reach": "none",
        "session": session,
        "why": f"no agent window runs {session}",
    }
    if agent and (agent != ops or is_agent_running(ops)):
        return {**reach, "reach": "typed"}
    if agent:
        why = f"the claude of {ops} ended: the line waits in its window for the one that goes on"
        reach = {**reach, "reach": "left", "why": why}
    if not words:
        return reach
    if agent or get_transcript(session, ops):
        found = get_ops_wake(session)
    elif claimant := get_claimant(session, get_bundle_names()):
        found = get_bundle_wake(claimant, session)
    else:
        return reach
    return {**reach, **found} if found["reach"] == "wake" else {**reach, "why": found["why"]}


def get_bundle_reach(session, bundle, words):
    """get_reach for a card that names its bundle, and the session of its agent with `session`:
    that session must be one the agent of this bundle ran (is_bundle_session)."""
    if not isinstance(bundle, str) or not BUNDLE_NAME.fullmatch(bundle):
        raise ValueError("bundle: a bundle name")
    current = read_text(get_agent_folder(bundle) / "session")
    if session is None:
        session = current if SESSION_ID.fullmatch(current or "") else None
    elif not isinstance(session, str) or not SESSION_ID.fullmatch(session):
        raise ValueError("session: a session id")
    elif get_agent_folder(bundle).parent.is_dir() and not is_bundle_session(session, bundle):
        raise ValueError(f"session: no session the agent of {bundle} ran")
    reach = {"agent": bundle, "parent": bundle, "session": session}
    if session and session == current and is_told_bundle(bundle):
        return {**reach, "reach": "typed"}
    if not words:
        return {**reach, "reach": "none", "why": f"no agent window runs {bundle}"}
    return {**reach, **get_bundle_wake(bundle, session)}


def get_ops_wake(session):
    """Whether a session of the ops container can go on in an ops agent window (resume_ops)."""
    name = f"{OPS}{session}"
    if not HOST_FOLDER:
        return {"reach": "none", "why": "no ops container on this host"}
    if session in get_live_in(name):
        return {"reach": "none", "why": LIVE_ELSEWHERE}
    try:
        check_ops_session(name, {"bundle": name, "terminal": True})
    except (Refused, ValueError) as error:
        return {"reach": "none", "why": str(error)}
    return {"reach": "wake", "agent": name}


def get_bundle_wake(bundle, session):
    """Whether a session of a bundle can go on as a `--resume` task of the queue
    (resume_bundle)."""
    if not get_agent_folder(bundle).parent.is_dir() or is_deleting(bundle):
        return {"reach": "none", "why": f"{bundle} is deleted"}
    if not session or not is_bundle_session(session, bundle):
        return {"reach": "none", "why": f"{bundle} has no session to go on with"}
    if session in get_live_in(bundle):
        return {"reach": "none", "why": LIVE_ELSEWHERE}
    try:
        check_task(bundle, get_resume_body(bundle, GO_ON), session)
    except (Refused, ValueError) as error:
        return {"reach": "none", "why": str(error)}
    return {"reach": "wake", "agent": bundle}


def is_bundle_session(session, bundle):
    """Whether the agent of a bundle ran this session: its transcript is in the bundle's own
    folder, not only in the `-workspace` all bundles wrote before 11-03 (review 11-18), no
    transcript of the ops container has its id, and no other bundle holds it in its own folder,
    as for get_claimant (security check 11-03, B17)."""
    if not get_own_transcript(session, bundle):
        return False
    if any((folder / f"{session}.jsonl").exists() for folder in get_projects(OPS)):
        return False
    return {path.parent.name for path in TRANSCRIPTS.glob(f"*/{session}.jsonl")} <= {bundle}


def get_bundle_names():
    """The bundles whose agent ran a session, by their `.agent/session`."""
    found = pathlib.Path(get_worktree_container_folder()).glob("*/*/.agent/session")
    names = [path.parent.parent.name for path in found]
    return [name for name in names if BUNDLE_NAME.fullmatch(name)]


def get_live_in(agent):
    """The sessions a claude runs now in the container of an agent window, the ops container or
    a bundle, from the records of that container only: a bundle writes its own (security check
    11-03, B20)."""
    if agent.startswith(OPS):
        container = os.path.basename(HOST_FOLDER or "")
        folders = [pathlib.Path(CLAUDE_CONFIG_CONTAINER, container, "sessions")]
        folders.append(PROJECTS.parent / "sessions")
    else:
        folders = [pathlib.Path(CLAUDE_CONFIG_CONTAINER, agent, "sessions")]
    return cut.get_live_sessions(folders)


def get_parent_line(bundle, text):
    """The line of hok for a bundle, said to its parent: its first sentence, which names the card
    and what Seb said. The rest tells the bundle how to read what came of it."""
    said = text.removeprefix("hok event: ").split(". ", 1)[0].rstrip(".")
    return f"hok event: {said}, a card of {bundle}, a bundle you started."


def read_parent(bundle):
    try:
        kept = json.loads((PARENTS_DIR / bundle).read_text())
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def tell_parent(bundle, text):
    """Leave a line for the window that queued the task of a bundle (keep_parent): an ops agent
    window, even while its claude ended, or the terminal of a bundle. Nothing for the host or a
    window gone: a tab has nothing to type in."""
    parent = read_parent(bundle).get("parent")
    if not isinstance(parent, str):
        return
    if parent.startswith(OPS):
        session = parent.removeprefix(OPS)
        if not is_agent_running(parent) and not get_agent_folder(parent).is_dir():
            return
    else:
        session = read_text(get_agent_folder(parent) / "session")
        if not is_told_bundle(parent) or not SESSION_ID.fullmatch(session or ""):
            return
    try:
        leave_told(parent, session, text)
    except OSError as error:
        print(f"{parent}: the line on {bundle} was not left: {error}", flush=True)
        return
    print(f"{parent}: told {text[:100]}", flush=True)


def get_noted_bundle(session):
    """The bundle with a parent note whose .agent/session is this session, once its terminal
    closed too (a push Seb answered after the verdict), as get_claimant takes it."""
    return get_claimant(session, [path.name for path in PARENTS_DIR.glob("[!.]*")])


def get_watcher(caller, body):
    """The agent window a watch types into, and its session: the bundle of the caller, or for the
    host the ops window it names (`window`, the AGENT_WINDOW of hok-answer), which the ops
    container cannot prove but runs as the host anyway, as for get_parent."""
    session, window = body.get("session"), body.get("window")
    if not isinstance(session, str) or not SESSION_ID.fullmatch(session):
        raise ValueError("session: a session id")
    if caller != HOST:
        return caller, session
    if window != f"{OPS}{session}":
        raise ValueError("window: the AGENT_WINDOW of an ops window of this session, ops-SESSION")
    return window, session


def is_window_running(agent):
    """Whether the agent window a line is left for runs, as tell_parent asks: an ops window keeps
    its folder while its claude ended, a bundle needs its terminal or its agent on a worker."""
    if agent.startswith(OPS):
        return is_agent_running(agent) or get_agent_folder(agent).is_dir()
    return is_told_bundle(agent)


def find_card(card, fresh=False):
    """The row of `hok waiting` that holds a card, and when the card was asked: hok names several
    requests of one card in `parts`. (None, None) when it does not wait."""
    for row in read_hok_waiting(fresh):
        parts = row.get("parts") or [[name, row["created"]] for name in row["name"].split("+")]
        for name, created in parts:
            if name == card:
                return row, created
    return None, None


def is_told_by_hok(caller, agent, session, row, card):
    """Whether hok tells this window of a card by itself (README.md, "hok events"): it asked it,
    or a bundle it started did. Not a tab group (fN), which hok tells nobody, nor a request a
    gateway holds for the ops container, which names no ops window."""
    asker = row.get("caller")
    if card[0] == "f" or not isinstance(asker, str):
        return False
    if caller == HOST and asker == "ops":
        return card[0] in "g0123456789" and row.get("session") == session
    return asker == agent or read_parent(asker).get("parent") == agent


def get_watched_line(agent, card, asker, text):
    """The line of hok on a card that ended, for a window that watches it: a bundle watching a
    card it did not ask, nor a bundle it started, is told it ended, not what came of it, which
    may hold Seb's words or the exit of a command of the host (security check 11-03, B17)."""
    if agent.startswith(OPS) or asker == agent:
        return text
    if isinstance(asker, str) and BUNDLE_NAME.fullmatch(asker) and is_parent(agent, asker):
        return text
    return (
        f"hok event: Seb answered {card} in hok, a card you watch, asked by another conversation:"
        " that conversation tells what came of it."
    )


def is_parent(agent, bundle):
    return read_parent(bundle).get("parent") == agent


def get_asker(card, kept):
    """Who asked a card that ended: its watch kept it, else the last `hok waiting` read here."""
    if isinstance(kept.get("caller"), str):
        return kept["caller"]
    with hok_lock:
        rows = list(hok_read["listed"])
    for row in rows:
        names = str(row.get("name", "")).split("+")
        parts = row.get("parts") or [[name, None] for name in names]
        if any(part[0] == card for part in parts if isinstance(part, list) and part):
            return row.get("caller")
    return None


def read_watch(card):
    try:
        kept = json.loads((WATCH_DIR / f"{card}.json").read_text())
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def drop_old_watches():
    """Drop the lines kept past WATCH_KEPT, and a watch on a card nobody answered past
    WATCH_EXPIRY: a gateway drops its requests after a week, host-ctl its jobs sooner."""
    for path in WATCH_DIR.glob("*.*"):
        kept = WATCH_KEPT if path.suffix == ".told" else WATCH_EXPIRY
        with contextlib.suppress(OSError):
            if time.time() - path.stat().st_mtime > kept:
                path.unlink()


def watch_card(caller, query, body):
    """`POST /watch {card, session, window}`: type the line of hok on a card in this agent window
    too once Seb answered it, for a session that waits on a card another one asked (README.md,
    "hok events"). A card that ended in the last WATCH_KEPT has its line typed at once."""
    card = body.get("card")
    if not isinstance(card, str) or not CARD_NAME.fullmatch(card):
        raise ValueError("card: a card of hok, as 658, g4 or p1")
    agent, session = get_watcher(caller, body)
    if not is_window_running(agent):
        raise Refused(
            f"no agent window runs {agent}: a tab keeps `hok-answer NAME` in the background"
        )
    row, created = find_card(card, fresh=True)
    WATCH_DIR.mkdir(parents=True, exist_ok=True)
    drop_old_watches()
    if row is None:
        try:
            told = json.loads((WATCH_DIR / f"{card}.told").read_text())
        except (OSError, ValueError):
            return 404, {"error": f"no card {card} waits in hok, nor ended in the last hour"}
        told["text"] = get_watched_line(agent, card, told.get("caller"), told["text"])
        leave_told(agent, session, told["text"])
        print(f"{agent}: told {told['text'][:100]}", flush=True)
        return 200, {"card": card, "state": "told"}
    answer = {"card": card, "state": "watched"}
    if caller == HOST:
        answer.update(action=row.get("action"), caller=row.get("caller"))
    if is_told_by_hok(caller, agent, session, row, card):
        return 200, {**answer, "state": "asked"}
    with watch_lock:
        kept = read_watch(card)
        watchers = kept.get("watchers", []) if kept.get("created") == created else []
        if [agent, session] not in watchers:
            watchers.append([agent, session])
        fresh = WATCH_DIR / f".{card}.new"
        kept = {"caller": row.get("caller"), "created": created, "watchers": watchers}
        fresh.write_text(json.dumps(kept))
        fresh.replace(WATCH_DIR / f"{card}.json")
    print(f"{agent}: watches {card}", flush=True)
    return 200, answer


def look_watch(caller, query, body):
    """`GET /watch?session=S&window=W&card=N...`: for the Stop hook of a session, whether each
    card waits in hok and whether its answer wakes this window (`wakes`: hok tells it, or it
    watches it). With no card, the cards that wait, for `hok-answer --list`: all of them to the
    host, its own to a bundle, with no window to name, which an agent of Deck has not. A bundle
    also gets a card that took the place of its own request (`replaced`), as TOOK_YOURS, with
    no one named: it waits on that card, and only Seb answers it."""
    cards = query.get("card", [])
    if not cards:
        keys = ("name", "caller", "session", "action", "created")
        waiting = []
        for row in read_hok_waiting():
            if caller == HOST or row.get("caller") == caller:
                waiting.append({key: row.get(key) for key in keys})
            elif caller in (row.get("replaced") or ()):
                waiting.append({**{key: row.get(key) for key in keys}, "caller": TOOK_YOURS, "session": ""})
        return 200, {"waiting": waiting}
    agent, session = get_watcher(caller, {key: values[0] for key, values in query.items()})
    found = {}
    for card in cards[:20]:
        if not CARD_NAME.fullmatch(card):
            raise ValueError(f"card: {card} is not a card of hok")
        row, created = find_card(card)
        if row is None:
            row, created = find_card(card, fresh=True)
        if row is None:
            found[card] = {"waits": False, "wakes": False}
            continue
        kept = read_watch(card)
        watched = kept.get("created") == created and [agent, session] in kept.get("watchers", [])
        wakes = watched or is_told_by_hok(caller, agent, session, row, card)
        found[card] = {"waits": True, "wakes": wakes}
    return 200, {"cards": found}


def tell_watchers(caller, query, body):
    """`POST /answered {cards, text}`: the cards of hok that ended, each [name, asked at], and the
    line for the windows that watch them, typed in each one that runs (README.md, "hok events").
    The line stays WATCH_KEPT for a watch that comes after. Only the host asks (HOST_ONLY)."""
    cards, text = body.get("cards"), body.get("text")
    if not isinstance(text, str) or not text.isprintable() or not 0 < len(text) <= MAX_TOLD:
        raise ValueError(f"text: one line of at most {MAX_TOLD} characters")
    if not isinstance(cards, list) or not all(
        isinstance(card, list)
        and len(card) == 2
        and isinstance(card[0], str)
        and CARD_NAME.fullmatch(card[0])
        and isinstance(card[1], (int, float))
        for card in cards
    ):
        raise ValueError("cards: a list of [name, asked at]")
    WATCH_DIR.mkdir(parents=True, exist_ok=True)
    watchers = []
    with watch_lock:
        for name, created in cards:
            kept = read_watch(name)
            asker = get_asker(name, kept)
            if kept.get("created") == created:
                watchers += [
                    (*watcher, name, asker)
                    for watcher in kept.get("watchers", [])
                    if watcher not in [found[:2] for found in watchers]
                ]
                (WATCH_DIR / f"{name}.json").unlink(missing_ok=True)
            fresh = WATCH_DIR / f".{name}.new"
            fresh.write_text(json.dumps({"caller": asker, "created": created, "text": text}))
            fresh.replace(WATCH_DIR / f"{name}.told")
    told = []
    for agent, session, card, asker in watchers:
        if not is_window_running(agent):
            continue
        try:
            leave_told(agent, session, get_watched_line(agent, card, asker, text))
        except OSError as error:
            print(f"{agent}: the line on a card it watches was not left: {error}", flush=True)
            continue
        print(f"{agent}: told {text[:100]}", flush=True)
        told.append(agent)
    return 200, {"told": told}


def tell_verdicts():
    """Each pass, tell_verdict for each bundle with a parent note. The note of a bundle whose
    folder is gone goes PARENT_KEPT after a pass first saw it gone, as hok tells a deletion once
    it ran; a task still queued keeps it, its folder made when it starts."""
    with state_lock:
        queued = {item["bundle"] for item in read_state()["queue"]}
    for path in PARENTS_DIR.glob("[!.]*"):
        if get_agent_folder(path.name).is_dir() or path.name in queued:
            tell_verdict(path.name)
            continue
        with parents_lock:
            kept = read_parent(path.name)
            if "gone" not in kept:
                write_parent(path.name, {**kept, "gone": time.time()})
            elif time.time() - kept["gone"] > PARENT_KEPT:
                path.unlink(missing_ok=True)


def tell_verdict(bundle, gone=False):
    """Tell the parent of a bundle that its agent ended the run of the task that started last
    (note_task_start), once: the bundle writes its .agent/ folder, and could touch `done` again.
    On a verdict, its word goes too, and the sha of a push (get_verdict): never a word of the
    report, which the parent reads with `bctl --json status`, as a text typed in its window
    reads as its prompt (Seb, 2026-11-05, security check 11-03, B10). A bundle `gone` at Seb's
    yes leaves its report where keep_last_answer copies it, on the host."""
    with parents_lock:
        kept = read_parent(bundle)
        agent = get_agent_folder(bundle)
        done = get_mtime(agent / "done")
        if not isinstance(kept.get("since"), (int, float)) or not done or done <= kept["since"]:
            return
        write_parent(bundle, {**kept, "since": None})
    said = f"hok event: the agent of {bundle}, a bundle you started, ended its run"
    word = read_head(agent / "done").strip()
    if word != "0":
        word = word if DONE_WORD.fullmatch(word) else "something else"
        tell_parent(bundle, f"{said} with no verdict: its .agent/done says {word}.")
        return
    verdict = get_verdict(read_head(agent / "result.md"))
    report = f"Its report: agent.result of {bundle} in bctl --json status."
    if gone:
        report = f"Its report is kept on the host in {get_kept(bundle)}, as {bundle} is deleted."
    tell_parent(bundle, f"{said} on {verdict}. {report}")


def get_verdict(report):
    """The verdict the first line of a report opens on, in the words of VERDICTS, with the sha of
    a push: nothing else of the report, which the bundle wrote."""
    first = next((line for line in report.splitlines() if line.strip()), "")
    found = VERDICT.match(first.strip().lstrip("#*_` "))
    if not found:
        return "a report with no verdict word"
    word = VERDICTS[found[1].lower().rstrip(":")]
    sha = found[2] if word == "pushed" else None
    return f"its verdict, {word}: {sha}" if sha else f"its verdict, {word}"


def read_head(path):
    """The start of a file of an .agent/ folder, REPORT_HEAD characters at most: the bundle
    writes it, and could make it as large as its disk."""
    try:
        fd = open_unlinked(path, os.O_RDONLY)
    except OSError:
        return ""
    with open(fd, errors="replace") as file:
        return file.read(REPORT_HEAD) if stat.S_ISREG(os.fstat(fd).st_mode) else ""


def get_deck_window(body):
    """The agent window a request of deck names, `agent` (a bundle, or ops-SESSION), and the
    folder DECK_DIR/AGENT/SESSION where its terminal looks for what deck sends: on the host, as a
    bundle writes its .agent/ folder and would type its own prompts as Seb, and by agent, as a
    bundle may claim the session of another. None, and why, when that window does not run that
    session here."""
    session, agent = body.get("session"), body.get("agent")
    if not isinstance(session, str) or not SESSION_ID.fullmatch(session):
        raise ValueError("session: a session id")
    if not isinstance(agent, str) or not (agent.startswith(OPS) or BUNDLE_NAME.fullmatch(agent)):
        raise ValueError("agent: a bundle or ops-SESSION")
    if agent.startswith(OPS):
        runs = agent == f"{OPS}{session}" and is_agent_running(agent)
    else:
        runs = agent in get_terminals()
        runs = runs and read_text(get_agent_folder(agent) / "session") == session
        if runs and remote_agent.is_remote(pathlib.Path(get_worktree_bundle_folder(agent))):
            return None, f"{agent} runs on a worker: Move to Laptop first"
    if not runs:
        return None, f"no agent window here runs {session} as {agent}"
    (DECK_DIR / agent).mkdir(parents=True, exist_ok=True)
    return DECK_DIR / agent / session, None


def prompt_window(caller, query, body):
    """`POST /prompt {agent, session, text, open}`: a prompt Seb sent from deck, for the agent
    window that runs that session, which types it as his own, and with `open` for a window
    opened again on that session when none runs it (README.md, "Prompts from deck"). Only the
    host asks (HOST_ONLY)."""
    text = body.get("text")
    if not isinstance(text, str) or not 0 < len(text.strip()) <= len(text) <= MAX_TASK:
        raise ValueError(f"text: a prompt of at most {MAX_TASK} characters")
    if CONTROL.search(text):
        raise ValueError("text: no control character but new lines and tabs")
    if text.lstrip().startswith("/"):
        raise Refused("a slash command may open a menu deck does not show: type it in the terminal")
    if any(line.lstrip().startswith("!") for line in text.splitlines()):
        raise Refused("a line that starts with ! may run in a shell: type it in the terminal")
    folder, why = get_deck_window(body)
    worker = folder is None and get_remote_worker(body["agent"], body["session"])
    on = ""
    if worker:
        folder = TOLD_DIR / body["agent"] / body["session"]
        folder.parent.mkdir(parents=True, exist_ok=True)
        on = f", typed on {worker} as the lines of the host"
    elif folder is None and body.get("open"):
        folder = open_for_prompt(caller, body["agent"], body["session"])
        on = ", its window opened again"
    elif folder is None:
        return 404, {"error": why}
    try:
        leave_event(folder.parent, text, folder.name)
    except OSError as error:
        raise Refused(f"{body['agent']}: the prompt was not left: {error}") from error
    print(f"{body['agent']}: a prompt from deck, {len(text)} characters{on}", flush=True)
    return 200, {"bundle": body["agent"]}


def open_for_prompt(caller, agent, session):
    """The folder of deck where the terminal of agent looks for its prompts on session, once a
    terminal is asked on that session: an ops agent in a new ops agent window, a bundle in its
    agent terminal, as `bctl open AGENT --terminal` (Seb, 2026-11-11: "the agent in "closed"
    list could be resumed by simply sending a message in their chat"). A bundle terminal takes
    the last session of the bundle, the one kept at its deletion for a deleted bundle: one that
    went on in another session since is refused, as the prompt would wait for a session no
    terminal runs."""
    if not agent.startswith(OPS):
        last = read_text(get_agent_folder(agent) / "session")
        if (last or read_text(get_kept(agent, ".session"))) != session:
            raise Refused(f"{agent}: its bundle went on in another session since")
    elif agent != f"{OPS}{session}":
        raise ValueError(f"agent: {OPS}{session} for that session")
    open_bundle(caller, {}, {"bundle": agent, "terminal": True})
    (DECK_DIR / agent).mkdir(parents=True, exist_ok=True)
    return DECK_DIR / agent / session


def get_remote_worker(agent, session):
    """The worker that runs the agent of a bundle on that session, which its terminal here does
    not type in, open or not: a prompt of deck goes there as the lines of the host in told/
    (README.md, "Prompts from deck"). None for an ops agent, or another session."""
    if agent.startswith(OPS):
        return None
    worker = get_remote_agents().get(agent)
    if not worker or read_text(get_agent_folder(agent) / "session") != session:
        return None
    return worker


def stop_window(caller, query, body):
    """`POST /stop {agent, session}`: Escape in the agent window that runs that session, while a
    turn runs or a dialog waits, or in its claude on its worker for an agent that runs there with
    no terminal here (README.md, "Prompts from deck"). Only the host asks (HOST_ONLY)."""
    folder, why = get_deck_window(body)
    if folder is None and (worker := get_remote_worker(body["agent"], body["session"])):
        return stop_remote(body["agent"], body["session"], worker)
    if folder is None:
        return 404, {"error": why}
    try:
        folder.mkdir(exist_ok=True)
        write_text(folder / "stop", "")
    except OSError as error:
        raise Refused(f"{body['agent']}: the stop was not left: {error}") from error
    print(f"{body['agent']}: a stop from deck", flush=True)
    return 200, {"bundle": body["agent"]}


def stop_remote(bundle, session, worker):
    """Escape to the claude of an agent on a worker, as its terminal here sends it (take_stop of
    agent-terminal.py): while a turn runs or a dialog waits, once in REMOTE_STOP_GAP at most, as a
    second Escape opens the rewind of claude. The prompt deck sends after it waits in told/ until
    the dialog closed, as the answer of a question card does (send_dialog)."""
    agent = get_agent_folder(bundle)
    if any((agent / name).exists() for name in ("remote-down", "remote-ending", "remote-moving")):
        raise Refused(f"{bundle}: its link to {worker} is down, or its job ends")
    last = remote_stops.get(bundle)
    if get_session_status(bundle, session) not in ("busy", "waiting") or (
        last is not None and time.monotonic() - last < REMOTE_STOP_GAP
    ):
        print(f"{bundle}: a stop from deck, with nothing to stop on {worker}", flush=True)
        return 200, {"bundle": bundle}
    remote_stops[bundle] = time.monotonic()
    if error := remote_agent.type_keys(bundle, ESCAPE):
        raise Refused(f"{bundle}: the Escape did not reach {worker}: {error}")
    print(f"{bundle}: a stop from deck, Escape sent to {worker}", flush=True)
    return 200, {"bundle": bundle}


def get_session_agent(session):
    """The agent window that runs a session: ops-SESSION, or the bundle whose .agent/session it
    is. None when no agent-terminal.py runs it and it runs on no worker: a tab has nothing to type
    in. An ops window whose claude ended keeps its folder until it closes, and the window that goes
    on with its session takes the line: a `podman rm` of the ops container ends them all
    (2026-10-29)."""
    ops = f"{OPS}{session}"
    if is_agent_running(ops) or get_agent_folder(ops).is_dir():
        return ops
    return get_claimant(session, dict.fromkeys([*get_terminals(), *get_remote_agents()]))


def get_claimant(session, bundles):
    """The one of these bundles whose .agent/session is this session, None when none or two
    claim it. A bundle writes its .agent/session: it takes no session of the ops container, nor
    one another bundle holds in its own folder of transcripts (security check 11-03, B17)."""
    claims = [
        bundle for bundle in bundles if read_text(get_agent_folder(bundle) / "session") == session
    ]
    if any((folder / f"{session}.jsonl").exists() for folder in get_projects(OPS)):
        return None
    owners = {path.parent.name for path in TRANSCRIPTS.glob(f"*/{session}.jsonl")}
    claims = [bundle for bundle in claims if owners <= {bundle}]
    return claims[0] if len(claims) == 1 else None


def leave_told(agent, session, text):
    """Leave a line for the terminal of an agent window to type as it is: in the pr-events/ of an
    ops window, or in TOLD_DIR/BUNDLE/SESSION, as a bundle writes its .agent/ folder, from where
    its terminal types only what client/prwatch.py writes (README.md, "PR events"). A terminal
    started before TOLD_SINCE reads pr-events/ alone, so its line goes there, as it did then."""
    told = not agent.startswith(OPS) and reads_told(agent)
    folder = TOLD_DIR / agent if told else get_agent_folder(agent)
    folder.mkdir(parents=True, exist_ok=True)
    leave_event(folder, text, session if told else "pr-events")


def leave_event(agent, text, kind="pr-events"):
    """Leave a line in the pr-events/ folder of an agent, as client/prwatch.py does, or a prompt
    in its prompts/ folder, with no link followed: a bundle writes its .agent/ folder."""
    folder = os.open(agent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with contextlib.suppress(FileExistsError):
            os.mkdir(kind, 0o755, dir_fd=folder)
        events = os.open(kind, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
    finally:
        os.close(folder)
    try:
        name = f"{time.time_ns()}.txt"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with open(os.open(f".{name}", flags, 0o644, dir_fd=events), "w") as file:
            file.write(text)
        os.rename(f".{name}", name, src_dir_fd=events, dst_dir_fd=events)
    finally:
        os.close(events)


def get_in_hand():
    """The bundles Seb still has in hand: a hok request of the bundle waits, or a Firefox tab group
    of it is open, whose Agent and VS Code buttons need the bundle."""
    waiting = read_hok_waiting() if HOK_WAITING.is_file() else []
    return {row["caller"] for row in waiting} | set(tab_groups.get_groups())


hok_lock = threading.Lock()
hok_read = {"at": -HOK_KEPT, "listed": []}
open_lock = threading.Lock()
open_folders = {
    "at": -FOLDERS_KEPT,
    "events": 0,
    "folders": set(),
    "read": -1,
    "reading": False,
    "retry_at": 0.0,
}


def delete_stopped(waited=None):
    """Start the deletions Seb said yes to whose container stopped: their jobs, by bundle. The yes
    to the deletion of `waited` waits for its job, and hok then shows its failure."""
    with state_lock:
        if not read_state().get("deletions"):
            return {}
    running = get_open_windows()
    with state_lock:
        state = read_state()
        if not state.get("deletions"):
            return {}
        stopped = [
            bundle
            for bundle in state["deletions"]
            if get_worktree_bundle_folder(bundle) not in running
            and not remote_agent.is_remote(pathlib.Path(get_worktree_bundle_folder(bundle)))
        ]
        state["deletions"] = [bundle for bundle in state["deletions"] if bundle not in stopped]
        drops = {bundle: state.get("drops", {}).pop(bundle, []) for bundle in stopped}
        askers = {bundle: state.get("askers", {}).pop(bundle, HOST) for bundle in stopped}
        write_state(state)
    started = {}
    for bundle in stopped:
        shown = {"hok": bundle == waited}

        def work(log, bundle=bundle, drop=drops[bundle], asker=askers[bundle], shown=shown):
            try:
                check_native_owner(bundle)
                _branches, force = check_deletion(bundle, drop)
                tell_verdict(bundle, gone=True)
                keep_last_answer(bundle)
                run_script(log, "delete_bundle.py", *(["--force"] if force else []), bundle)
            except Exception as error:
                if not isinstance(error, Refused):
                    log.write(traceback.format_exc())
                card = not shown["hok"]
                raise Refused(tell_failed_deletion(bundle, drop, asker, error, log.name, card)) from error
            with state_lock:
                state = read_state()
                state.get("builds", {}).pop(bundle, None)
                write_state(state)

        _code, answer = start_job(HOST, f"delete {bundle}", work, bundle=bundle)
        started[bundle] = jobs[answer["job"]]
        started[bundle]["shown"] = shown
    return started


def tell_failed_deletion(bundle, drop, asker, error, log, card):
    """A deletion Seb said yes to whose job failed: the window that asked and the parent of the
    bundle get a line (2026-12-03: the job of b1 refused
    17.0-channel-attachments-message-access--seb, and nobody knew). Its text is the error of the
    job, which hok shows when the yes waited for it. Else, once the container stopped, a card in
    hok asks his yes again with why: its yes waits for the job, so a failure asks once (2026-12-07:
    9 cards for master-threads-panel-lists-runbot-957862--seb, each failing on the same file)."""
    why = str(error) or repr(error)
    item = {
        "client": asker,
        "key": f"delete {bundle}",
        "lines": [f"its deletion failed after your yes: {why}", f"the log of its job: {log}"],
        "reason": "the deletion Seb said yes to failed",
        "send": {"bundle": bundle, **({"drop": drop} if drop else {})},
        "title": f"delete the bundle {bundle} again",
        "yes": f"its branches are checked again, then {get_stop(bundle)} if it runs, and delete_bundle deletes it",
    }
    text = why
    try:
        text = f"{why}; hok {hold(item)} asks Seb again" if card else why
    except (OSError, ValueError) as held:
        text = f"{why}; no card asks Seb again: {held}"
    line = f"hok event: the deletion of {bundle} failed after Seb's yes: {text}. Its log: {log}"
    print(f"delete {bundle}: {text}", flush=True)
    session = asker != HOST and read_text(get_agent_folder(asker) / "session")
    try:
        if session and SESSION_ID.fullmatch(session):
            leave_told(asker, session, line)
    except OSError as told:
        print(f"{asker}: the line on the failed deletion was not left: {told}", flush=True)
    if read_parent(bundle).get("parent") != asker:
        tell_parent(bundle, line)
    return text


def close_deleted():
    """Close the agent window of each bundle Seb said yes to delete, once no turn of its sessions
    runs, as he would: its container stops, which starts the deletion. A VS Code window is asked to
    close, and a container no window holds any more is stopped. An agent on a worker stops there
    once idle, and its work tree comes back."""
    with state_lock:
        bundles = list(read_state().get("deletions", []))
    for bundle in bundles:
        folder = pathlib.Path(get_worktree_bundle_folder(bundle))
        if remote_agent.read_remote(folder):
            try:
                close_remote_agent(bundle, folder)
            except Refused:
                pass
            continue
        if is_in_turn(bundle):
            continue
        if get_window_pids(bundle):
            close_window(bundle)
        elif not (container := get_bundle_container(bundle)):
            continue
        elif has_window(container):
            get_agent_folder(bundle).mkdir(exist_ok=True)
            write_text(get_agent_folder(bundle) / "close-window", "")
        else:
            stop_container(container)


def stop_container(container):
    subprocess.run(["podman", "stop", container], capture_output=True, check=False)


def is_in_turn(bundle):
    """Whether a claude of the bundle runs a turn, or waits for an answer in one, as the newest
    record of each session a claude runs says."""
    if remote_agent.is_remote(pathlib.Path(get_worktree_bundle_folder(bundle))):
        return True
    live = cut.get_live_sessions([pathlib.Path(CLAUDE_CONFIG_CONTAINER, bundle, "sessions")])
    return any(get_session_status(bundle, session) not in (None, "idle", "shell") for session in live)


def get_kept(bundle, suffix=".md"):
    """Where the last answer of a bundle's agent is kept once the bundle is deleted, and its
    session with the suffix `.session`."""
    return STATE / "deleted" / f"{bundle}{suffix}"


def keep_last_answer(bundle):
    """Copy the last answer of a bundle's agent and its session out of the folder its deletion
    removes: the last text of its session, else the report its Stop hook wrote."""
    agent = get_agent_folder(bundle)
    session = read_text(agent / "session")
    transcript = session and get_transcript(session, bundle)
    answer = (transcript and get_last_text(transcript)) or read_text(agent / "result.md")
    get_kept(bundle).parent.mkdir(parents=True, exist_ok=True)
    if answer:
        get_kept(bundle).write_text(f"{answer.strip()}\n")
    if transcript:
        get_kept(bundle, ".session").write_text(f"{session}\n")


def get_last_use(bundle):
    """When the bundle was last made, given a task, opened in a window, or committed to."""
    folder = pathlib.Path(get_worktree_bundle_folder(bundle))
    paths = [
        folder / MADE,
        *(folder / ".agent").glob("*"),
        *(
            path
            for path in pathlib.Path(CLAUDE_CONFIG_CONTAINER, bundle).glob("*")
            if not path.is_symlink()
        ),
    ]
    for repo in get_repos():
        gitdir = read_text(folder / repo / ".git")
        if gitdir:
            paths.append(pathlib.Path(gitdir.removeprefix("gitdir: ")) / "logs" / "HEAD")
    return max(filter(None, map(get_mtime, paths)), default=0)


def get_closed_windows():
    """When the container of each bundle folder stopped, for the folders where none runs."""
    out = subprocess.run(
        [
            "podman",
            "ps",
            "--all",
            "--filter",
            "label=devcontainer.local_folder",
            "--format",
            '{{.State}} {{.ExitedAt}} {{.Label "devcontainer.local_folder"}}',
        ],
        capture_output=True,
        check=False,
        text=True,
    ).stdout
    closed, alive = {}, set()
    for line in out.splitlines():
        state, exited, folder = line.split(" ", 2)
        if state in ("exited", "stopped") and int(exited) > 0:
            closed[folder] = max(closed.get(folder, 0), int(exited))
        else:
            alive.add(folder)
    return {folder: exited for folder, exited in closed.items() if folder not in alive}


def get_unused_since(bundle, closed):
    """Since when nobody uses the bundle: its last use, or the stop of its container after it."""
    return max(get_last_use(bundle), closed.get(get_worktree_bundle_folder(bundle), 0))


def is_bare(folder):
    """Whether the folder holds an agent and the links of a bundle, and no worktree: its agent
    never ran `bctl build`."""
    return (
        (folder / ".agent").is_dir()
        and not is_made(folder)
        and {path.name for path in folder.iterdir()} <= BARE_FOLDER
    )


def is_parked(item):
    """Whether a queued task is the session of a bundle's agent that waits for Seb's resume or for
    a time of the day: its checkout may go meanwhile."""
    return bool(item.get("resume")) and bool(
        item.get("paused") or (item.get("after") or 0) > time.time(),
    )


def set_rebuild(bundle, session):
    """Let the parked session of a bundle go on bare once its checkout is deleted, and fetch it
    again when its agent asks: False when it is no longer parked. With no session, take that back,
    as the bundle is kept."""
    with state_lock:
        state = read_state()
        item = next((item for item in state["queue"] if item["bundle"] == bundle), None)
        if item and session and is_parked(item):
            item["build"] = ["fetch_bundle.py", bundle, "--no-open"]
            item.setdefault("session", session)
        elif item and not session:
            item.pop("build", None)
        else:
            return False
        write_state(state)
    return True


def read_kept_reviews():
    """Idle bundles whose automatic deletion was refused, by their last-used timestamp, kept on
    disk across daemon restarts so kept bundles do not fail again on every start."""
    try:
        data = json.loads((STATE / "kept-reviews.json").read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        bundle: since
        for bundle, since in data.items()
        if isinstance(bundle, str) and isinstance(since, (int, float))
    }


def write_kept_reviews(kept):
    path = STATE / "kept-reviews.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(kept, sort_keys=True) + "\n")
    tmp.replace(path)


def drop_idle_reviews():
    """Delete the bundles of the PRs of others that nobody used for REVIEW_CLOSED since their
    container stopped, or for REVIEW_IDLE when none ever ran, and those of Seb after OWN_IDLE:
    `bctl fetch` brings one back. One that holds work is kept until it is used again, but not one
    of others that only holds the older head of a PR its author rebased since, nor a disposable
    reviewer bundle whose branch was reset onto the author's local commits. One Seb still has
    in hand is kept (get_in_hand), and the reviewer of a ready review with no verdict yet.
    """
    closed = get_closed_windows()
    open_windows = get_open_windows()
    with state_lock:
        kept = read_kept_reviews()
    state = read_state()
    queue = state.get("queue", [])
    parked = {item["bundle"] for item in queue if is_parked(item)}
    busy = ({item["bundle"] for item in queue} - parked) | set(state.get("building", []))
    busy |= {
        job["verb"].removeprefix("delete ")
        for job in jobs.values()
        if job["verb"].startswith("delete ") and job["state"] in ("waiting", "running")
    }
    busy |= set(get_waiting_reviews())
    started, in_hand, seen = {}, None, set()
    for folder in sorted(pathlib.Path(get_worktree_container_folder()).glob("*/*")):
        bundle = folder.name
        if get_worktree_bundle_folder(bundle) == str(folder):
            seen.add(bundle)
        bare = is_bare(folder)
        own = BUNDLE_SUFFIX in bundle and not bare and not is_review_bundle(bundle)
        if (
            bundle in STICKY_BUNDLES
            or bundle in busy
            or (bare and bundle in parked)
            or remote_agent.is_remote(folder)
            or not BUNDLE_NAME.fullmatch(bundle)
            or not (bare or is_made(folder) or (DELETING / bundle).exists())
            or str(folder) in open_windows
            or get_worktree_bundle_folder(bundle) != str(folder)
        ):
            continue
        since = get_unused_since(bundle, closed)
        stopped = str(folder) in closed or is_review_bundle(bundle)
        idle = OWN_IDLE if own else REVIEW_CLOSED if stopped else REVIEW_IDLE
        if time.time() - since < idle or kept.get(bundle) == since:
            continue
        if bundle in state.get("native_handoffs", {}) and has_native_owner(bundle):
            continue
        if in_hand is None:
            in_hand = get_in_hand()
        if bundle in in_hand:
            continue

        def work(log, bundle=bundle, since=since, bare=bare, own=own, parked=bundle in parked):
            if (
                has_native_owner(bundle)
                or get_worktree_bundle_folder(bundle) in get_open_windows()
                or get_unused_since(bundle, get_closed_windows()) != since
            ):
                log.write(f"{bundle} was used since {format_time(since)}\n")
                return {}
            if parked and not set_rebuild(bundle, read_text(get_agent_folder(bundle) / "session")):
                log.write(f"{bundle} is kept: its session left the queue\n")
                return {}
            if bare and not is_bare(pathlib.Path(get_worktree_bundle_folder(bundle))):
                log.write(f"{bundle} was built since\n")
                return {}
            try:
                review = is_review_bundle(bundle)
                if review:
                    drop_probes(log, bundle)
                force = not own and any(
                    [
                        get_others_commits(
                            bundle,
                            repo,
                            drop=get_review_commits(log, bundle, repo) if review else (),
                        )
                        for repo in local_branches(bundle)
                    ],
                )
                if force:
                    check_uncommitted(bundle)
                keep_last_answer(bundle)
                run_script(log, "delete_bundle.py", *(["--force"] if force else []), bundle)
            except Refused:
                with state_lock:
                    kept_now = read_kept_reviews()
                    kept_now[bundle] = since
                    write_kept_reviews(kept_now)
                if parked:
                    set_rebuild(bundle, None)
                raise
            if bare:
                with state_lock:
                    state = read_state()
                    state.get("builds", {}).pop(bundle, None)
                    write_state(state)

        print(f"delete {bundle}: unused since {format_time(since)}", flush=True)
        _code, answer = start_job(HOST, f"delete {bundle}", work, bundle=bundle)
        started[bundle] = jobs[answer["job"]]
    stale = set(kept) - seen
    if stale:
        with state_lock:
            kept_now = read_kept_reviews()
            if any(bundle in kept_now for bundle in stale):
                for bundle in stale:
                    kept_now.pop(bundle, None)
                write_kept_reviews(kept_now)
    return started


def drop_closed_pairs():
    """Remove the bug and fix trees of serve-for-seb from each bundle whose container stopped
    REVIEW_CLOSED ago, as their servers stopped with it. Their databases stay in the server of the
    bundle, where the next `bug-fix.sh build` drops them.
    """
    open_windows = get_open_windows()
    for folder, exited in get_closed_windows().items():
        state = pathlib.Path(folder, ".bug-fix")
        if not state.is_dir() or folder in open_windows or time.time() - exited < REVIEW_CLOSED:
            continue
        bundle = state.parent.name
        for repo in get_repos():
            for side in ("bug", "fix"):
                tree = state.parent / f"{bundle}-{side}-{repo}"
                entry = pathlib.Path(get_repo_folder(repo), ".git", "worktrees", tree.name)
                if read_text(entry / "gitdir") == f"/workspace/{tree.name}/.git" and re.fullmatch(
                    "[0-9a-f]{40}",
                    read_text(entry / "HEAD") or "",
                ):
                    shutil.rmtree(entry, ignore_errors=True)
                shutil.rmtree(tree, ignore_errors=True)
        shutil.rmtree(state, ignore_errors=True)
        print(f"{bundle}: bug and fix trees removed", flush=True)


def send_deletion(item):
    """Seb's yes to a deletion: it runs now when the container of the bundle stopped, else at its
    stop. The answer is what hok shows him.
    """
    bundle, drop = item["send"]["bundle"], item["send"].get("drop", [])
    with bundle_locks.setdefault(bundle, threading.Lock()):
        try:
            check_native_owner(bundle)
            check_deletion(bundle, drop)
        except Refused as error:
            raise ValueError(str(error)) from None
        with state_lock:
            state = read_state()
            deletions = state.setdefault("deletions", [])
            if bundle not in deletions:
                deletions.append(bundle)
            if drop:
                state.setdefault("drops", {})[bundle] = drop
            else:
                state.get("drops", {}).pop(bundle, None)
            state.setdefault("askers", {})[bundle] = item["client"]
            state["queue"] = [queued for queued in state["queue"] if queued["bundle"] != bundle]
            write_state(state)
    tab_groups.ask({"op": "close", "bundle": bundle})
    stop = get_stop(bundle)
    close_deleted()
    has_agent = (get_agent_folder(bundle) / "session").exists()
    kept = f", its last answer is kept in {get_kept(bundle)}" if has_agent else ""
    job = delete_stopped(waited=bundle).get(bundle)
    if job is None:
        return f"{bundle} is deleted once its agent ended its turn: {stop} then{kept}"
    wait_job(job)
    if job["state"] == "done":
        return f"{bundle} deleted{kept}"
    job["shown"]["hok"] = False
    return f"{bundle} is being deleted, see {job['log']}"


def send_task(item):
    """Seb's yes to the task a bundle sends to another one: queued as from the parent of that
    bundle, so that the yes does not make the sender its parent. One the host held is queued as
    from the host."""
    queued = item["send"]["queue"]
    bundle, body = queued["bundle"], queued["body"]
    body = {**body, "task": add_said(body["task"], item)}
    try:
        check_task(bundle, body)
    except Refused as error:
        raise ValueError(str(error)) from None
    if item["client"] == HOST:
        queue_task(HOST, bundle, body, queued["build"])
    else:
        parent = read_text(get_agent_folder(bundle) / "parent") or HOST
        enqueue(parent, bundle, body, queued["build"])
    return f"the task of {item['client']} is queued for {bundle}"


def send_held(item):
    """Seb's yes to what was held: the deletion of a bundle, the task a bundle sends to a new ops
    agent or to another bundle, the resume of the cut sessions, what frees the disk, or the answer
    to a question of a remote agent. The words Seb typed with his yes to a task end that task."""
    if "dialog" in item["send"]:
        return send_dialog(item)
    if "resume" in item["send"]:
        return resume_cut(item["send"]["resume"])
    if "restore" in item["send"]:
        return resume_restored(item["send"]["restore"])
    if "queue" in item["send"]:
        return send_task(item)
    if "fetch" in item["send"]:
        return send_fetch(item)
    if "free_disk" in item["send"]:
        return send_free_disk(item)
    if "node_modules" in item["send"]:
        base, package = (item["send"]["node_modules"][key] for key in ("base", "package"))
        _code, answer = start_job(
            HOST,
            "node-modules",
            lambda log: refresh_node_modules(log, base, package),
        )
        job = jobs[answer["job"]]
        wait_job(job)
        if job["state"] == "done":
            return f"the node_modules of {base} is built: the bundles on its package.json load it"
        return f"the node_modules of {base} is being built, see {job['log']}"
    if "orphan" in item["send"]:
        return send_orphan(item)
    if "bundle" in item["send"]:
        return send_deletion(item)
    _code, answer = open_ops(HOST, "ops", {"task": add_said(item["send"]["task"], item)})
    wait_job(jobs[answer["job"]])
    return f"an ops agent window opens on the task of {item['client']}"


def add_said(task, item):
    """A held task, ended by the words Seb typed with his yes (`said`, from take() of held.py)."""
    said = item.get("said")
    if not isinstance(said, str) or not said.strip():
        return task
    return f"{task}\n\nSeb said with his yes: {cut_text(as_typed(said).strip(), MAX_TOLD)}"


def wait_job(job):
    """Wait a while for a job a yes started: a failure is what hok shows."""
    deadline = time.monotonic() + DELETE_WAIT
    while job["state"] in ("waiting", "running") and time.monotonic() < deadline:
        time.sleep(0.5)
    if job["state"] == "failed":
        raise ValueError(f"{job['result']['error']}, see {job['log']}")


def get_waiting_reviews():
    """The ready reviews with no verdict yet whose author bundle is still there, by reviewer, but
    those whose author was told to ask a new one (requeue_silent_reviewers)."""
    with state_lock:
        tries = read_state().get("review_tries", {})
    return {
        reviewer: record
        for reviewer, record in ready_review.waiting(STATE.parent / "git-gate/odoo-reviews").items()
        if os.path.isdir(get_worktree_bundle_folder(record["author"])) and tries.get(record["id"], 0) <= REVIEW_TRIES
    }


def requeue_silent_reviewers():
    """Queue again the reviewer of a ready review with no verdict once its agent stopped: its
    claude ended without `bctl review-verdict`, and the author would wait on a review nobody does.
    Its session goes on, or a new reviewer bundle starts from the brief when the old one is gone.
    REVIEW_TRIES times a review: then its author is told to ask a new one."""
    reviews = get_waiting_reviews()
    if not reviews:
        return
    with state_lock:
        state = read_state()
    queued = {item["bundle"] for item in state["queue"]}
    queued |= set(state.get("deletions", [])) | set(state.get("building", []))
    running = set(get_terminals()) | set(get_open_windows())
    for reviewer, record in reviews.items():
        folder = pathlib.Path(get_worktree_bundle_folder(reviewer))
        if (
            reviewer in queued
            or reviewer in running
            or str(folder) in running
            or is_deleting(reviewer)
            or (folder.is_dir() and remote_agent.is_remote(folder))
            or time.time() - get_last_use(reviewer) < REVIEW_QUIET
        ):
            continue
        key, author = record["id"], record["author"]
        with state_lock:
            state = read_state()
            tries = state.setdefault("review_tries", {}).get(key, 0) + 1
            state["review_tries"][key] = tries
            write_state(state)
        if tries > REVIEW_TRIES:
            print(f"{reviewer}: stopped {REVIEW_TRIES} times with no verdict, {author} is told", flush=True)
            lost = REVIEW_LOST.format(reviewer=reviewer, id=key, tries=REVIEW_TRIES)
            enqueue(HOST, author, {"resume": True, "task": lost})
            continue
        session = read_text(get_agent_folder(reviewer) / "session")
        print(f"{reviewer}: its agent stopped with no verdict, queued again ({tries})", flush=True)
        if folder.is_dir() and session:
            go_on = REVIEW_GO_ON.format(id=key, author=author)
            enqueue(HOST, reviewer, {"resume": True, "task": go_on, "where": "auto"}, session=session)
        else:
            launch_review(author, record, ready_review.brief(record))


def get_last_priority(bundle):
    """The priority of a task sent last in the queue, as Back to queue does, but 0 at least for the
    reviewer of a ready review with no verdict: the push of its author waits on it. On 2026-12-03
    one sent back at 16:52 waited behind every later task, then for disk space, 6 hours."""
    with state_lock:
        priority = min((item.get("priority", 0) for item in read_state()["queue"]), default=0)
    return max(priority, 0) if bundle in get_waiting_reviews() else priority


def describe_reviewer(record):
    """Where the reviewer of a ready review with no verdict stands, for its author, who reads it in
    `bctl review-status` when git-gate holds a push on that review: `bctl status` says "stopped"
    for a reviewer whose task waits in the queue, and an author took it as lost (2026-12-03)."""
    reviewer = record["reviewer"]
    with state_lock:
        state = read_state()
    queue = state["queue"]
    place = next((place for place, item in enumerate(queue, 1) if item["bundle"] == reviewer), None)
    if place:
        waits_for = queue[place - 1].get("waits_for") or "the next pass of the queue"
        return f"queued, place {place} of {len(queue)}, waits for {waits_for}. It starts by itself."
    folder = pathlib.Path(get_worktree_bundle_folder(reviewer))
    running = set(get_terminals()) | set(get_open_windows())
    if reviewer in running or str(folder) in running or (folder.is_dir() and remote_agent.is_remote(folder)):
        return "at work."
    tries = state.get("review_tries", {}).get(record["id"], 0)
    if tries >= REVIEW_TRIES:
        return f"stopped {tries} times with no verdict. Run `bctl review-ready` again for a new reviewer."
    return (
        f"stopped with no verdict. bundle-ctl queues it again once it was not used for"
        f" {REVIEW_QUIET // 60} minutes, restart {tries + 1} of {REVIEW_TRIES}."
    )


def launch_review(author, record, task, sent=None):
    """Create the reviewer bundle of a ready review, its agent queued on the brief TASK, unless
    SENT, the hash of the task the queue already took, says it is queued."""
    reviewer = get_bundle_name_from_base_and_name(record["base"], record["name"])
    if reviewer != record["reviewer"]:
        raise Refused("The gate and bundle-ctl disagree on the reviewer bundle name")
    repos = [repo.split("/")[1] for repo in record["revisions"]]
    if outside.inherit(reviewer, author):
        task = OUTSIDE_TASK.format(bundle=author) + task
    if sent == hashlib.sha256(task.encode()).hexdigest():
        return {"bundle": reviewer, "dispatched": True}
    body = {"base": record["base"], "name": record["name"], "branch_repos": repos, "task": task}
    _, receipt = create(HOST, {}, {**body, "where": "auto", "open": False})
    return receipt


def get_obsolete_agree(item):
    """Why the queued agree delivery ITEM is dropped before it starts, else "" (README.md,
    "Independent Odoo push review")."""
    delivery = item.get("review_delivery")
    if not isinstance(delivery, dict) or not isinstance(delivery.get("revisions"), dict):
        return ""
    return ready_review.obsolete_agree(
        STATE.parent / "git-gate/odoo-reviews",
        delivery,
        lambda: current_review_heads(item["bundle"], delivery["revisions"]),
    )


def is_review_bundle(bundle):
    return re.search(r"-odoo-review-[a-f0-9]{32}" + re.escape(BUNDLE_SUFFIX) + r"$", bundle) is not None


def current_review_heads(bundle, revisions):
    """Read current branch heads for each repo in revisions to detect stale review deliveries."""
    heads = {}
    folder = pathlib.Path(get_worktree_bundle_folder(bundle))
    is_remote = folder.is_dir() and remote_agent.read_remote(folder) is not None
    for repo in sorted(revisions):
        name = repo.split("/")[-1]
        repo_dir = get_repo_folder(name)
        if not repo_dir or not os.path.isdir(repo_dir):
            heads[repo] = None
            continue
        refs_to_try = [f"refs/heads/{bundle}"]
        if is_remote:
            refs_to_try.insert(0, f"refs/remote-runs/{bundle}/{name}/{bundle}")
        sha = None
        for ref in refs_to_try:
            proc = subprocess.run(
                [*GIT, "rev-parse", "--verify", "--quiet", ref],
                capture_output=True,
                check=False,
                cwd=repo_dir,
                text=True,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                sha = proc.stdout.strip()
                break
        heads[repo] = sha
    return heads


def note_review_task_start(item):
    """Record or clear active review feedback when a task starts on a bundle.
    Returns the task text to write (adding a stale notice if HEAD moved while queued)."""
    folder = STATE.parent / "git-gate/odoo-reviews"
    bundle = item["bundle"]
    task_text = item["task"]
    rd = item.get("review_delivery")
    if isinstance(rd, dict) and rd.get("id"):
        stale = bool(rd.get("stale"))
        stale_detail = str(rd.get("stale_detail") or "")
        if not stale and isinstance(rd.get("revisions"), dict):
            stale_now, detail_now = ready_review.detect_stale(
                rd["revisions"], current_review_heads(bundle, rd["revisions"]),
            )
            if stale_now:
                stale = True
                stale_detail = detail_now
                detail = f" ({stale_detail})" if stale_detail else ""
                note = (
                    f"WARNING: Stale review: the bundle's HEAD moved while this delivery waited"
                    f" in the queue{detail}.\n\n"
                )
                task_text = note + task_text
        feedback = {
            **rd,
            "stale": stale,
            "stale_detail": stale_detail,
            "delivered_text": task_text,
            "started_at": time.time(),
        }
        ready_review.write_feedback(folder, bundle, feedback)
        ready_review.log_event(
            folder,
            "task_start",
            reviewer=rd.get("reviewer", ""),
            bundle=bundle,
            review_id=rd["id"],
            decision=rd.get("decision", ""),
            stale=stale,
        )
        print(
            f"review task_start bundle={bundle} reviewer={rd.get('reviewer', '')}"
            f" review_id={rd['id']} stale={stale}",
            flush=True,
        )
        return task_text
    # Only a genuine new host-initiated non-review task clears active feedback.
    # Never let a bundle clear its own feedback via self-queued POST /open, nor lose it on GO_ON/retries.
    is_new_host_task = (
        item.get("parent") == HOST
        and not item.get("restored")
        and not item.get("once")
        and not str(task_text).startswith(GO_ON)
        and not str(task_text).startswith("Automated independent review delivery (review id: ")
    )
    if is_new_host_task and folder.is_dir():
        ready_review.clear_feedback(folder, bundle)
    return task_text


def review_request(caller, query, body):
    folder = STATE.parent / "git-gate/odoo-reviews"
    action = body.get("action")
    if caller in (HOST, "ops") or not BUNDLE_NAME.fullmatch(caller):
        raise Refused("Use bctl review from an Odoo bundle container")
    if action == "status":
        status = ready_review.status(folder, caller)
        if status["dispatch"] and not status["verdict"]:
            status["reviewer"] = describe_reviewer(ready_review.frozen(folder, caller))
        return 200, status
    if action == "verdict":
        def bundle_exists(target):
            if not os.path.isdir(get_worktree_bundle_folder(target)) or is_deleting(target):
                return False
            with state_lock:
                return target not in read_state().get("deletions", [])

        def deliver(target_author, task, meta):
            if CONTROL.search(task):
                raise ValueError("A verdict may only contain printable text, newlines and tabs")
            receipt = enqueue(HOST, target_author, {"task": task, "resume": True}, review_delivery=meta)
            print(
                f"review delivery bundle={target_author} reviewer={caller}"
                f" review_id={meta['id']} decision={meta['decision']} stale={bool(meta['stale'])}",
                flush=True,
            )
            return receipt

        try:
            verdict = ready_review.decide(
                folder,
                caller,
                body.get("author", ""),
                body.get("id"),
                body.get("decision"),
                body.get("report"),
                deliver,
                bundle_exists=bundle_exists,
                current_heads=current_review_heads,
            )
        except ValueError as error:
            print(
                f"review rejection reviewer={ready_review.sanitize_log_value(caller)}"
                f" claimed_bundle={ready_review.sanitize_log_value(body.get('author', ''))}"
                f" review_id={ready_review.sanitize_log_value(body.get('id', ''))}"
                f" error={ready_review.sanitize_log_value(error, 240)}",
                flush=True,
            )
            raise
        return 200, verdict
    if action != "ready":
        raise ValueError("Unknown bundle review action")

    def launch(record, task):
        with state_lock:
            sent = read_state().get("review_dispatches", {}).get(record["reviewer"])
        return launch_review(caller, record, task, sent)

    stopped = stop_replaced_reviews(caller)
    dispatch = ready_review.start(folder, caller, body.get("id"), launch)
    with state_lock:
        state = read_state()
        if state.get("review_dispatches", {}).pop(dispatch["reviewer"], None):
            write_state(state)
    if (dispatch.get("receipt") or {}).get("carried"):
        dispatch["note"] = REVIEW_CARRIED.format(line=dispatch["receipt"]["carried"])
    elif dispatch.get("unchanged"):
        dispatch["note"] = REVIEW_UNCHANGED.format(id=dispatch["id"], reviewer=dispatch["reviewer"])
    else:
        dispatch["note"] = REVIEW_ONCE
    if stopped:
        dispatch["replaced"] = stopped
    return 200, dispatch


def stop_replaced_reviews(author):
    """The reviewers of the reviews of AUTHOR that a newer ready review replaced with no verdict,
    stopped as stop_replaced_reviewers does. One reviewer per author bundle (Seb, 2026-12-09: "we
    should never have parallel reviewer of the same bundle", after three 16.0 reviewers of one
    author ran at once)."""
    stopped = []
    for dispatch in ready_review.replaced(STATE.parent / "git-gate/odoo-reviews", author):
        print(f"{dispatch['reviewer']}: review {dispatch['id']} of {author} is replaced, its reviewer stops", flush=True)
        stopped.append(dispatch["reviewer"])
    stop_replaced_reviewers()
    return stopped


def stop_replaced_reviewers():
    """Drop the queued tasks of the reviewer of each replaced review and stop its agent, in a turn
    too, as git-gate would refuse its verdict; its bundle then goes as any idle review bundle. Each
    REVIEW_CHECK too: a reviewer that was starting at the new ready runs only later, and a reviewer
    queued again meanwhile (requeue_silent_reviewers, a failed start on a worker) is dropped then."""
    reviewers = {
        reviewer
        for reviewer in ready_review.replaced_reviewers(STATE.parent / "git-gate/odoo-reviews")
        if BUNDLE_NAME.fullmatch(reviewer) and is_review_bundle(reviewer)
    }
    if not reviewers:
        return
    with state_lock:
        state = read_state()
        queue = [item for item in state["queue"] if item["bundle"] not in reviewers]
        relaunches = state.setdefault("relaunches", {})
        dispatches = state.get("review_dispatches", {})
        if (
            len(queue) != len(state["queue"])
            or any(relaunches.get(reviewer) != MAX_RELAUNCHES for reviewer in reviewers)
            or reviewers & set(dispatches)
        ):
            state["queue"] = queue
            relaunches.update(dict.fromkeys(reviewers, MAX_RELAUNCHES))
            for reviewer in reviewers:
                dispatches.pop(reviewer, None)
            write_state(state)
    for reviewer in sorted(reviewers):
        with state_lock:
            if reviewer in stopping_reviewers:
                continue
            stopping_reviewers.add(reviewer)
        threading.Thread(target=stop_reviewer, args=(reviewer,), daemon=True).start()


def stop_reviewer(bundle):
    """Stop the agent of a replaced reviewer where it runs, as `bctl close --force` does; one that
    starts is stopped at a later REVIEW_CHECK."""
    try:
        folder = get_worktree_bundle_folder(bundle)
        if os.path.isdir(folder) and (remote_agent.is_remote(pathlib.Path(folder)) or get_window_pids(bundle)):
            close_agent_window(HOST, {}, {"bundle": bundle, "force": True})
    except (Refused, ValueError) as error:
        print(f"{bundle}: the replaced reviewer did not stop yet: {error}", flush=True)
    finally:
        with state_lock:
            stopping_reviewers.discard(bundle)


def create(caller, query, body):
    base, name = body.get("base"), body.get("name") or ""
    if caller != HOST and re.fullmatch(r"odoo-review-[a-f0-9]{32}", name):
        raise Refused("This name is reserved for an independent bundle review")
    if base not in STICKY_BUNDLES:
        raise ValueError(f"base must be one of {', '.join(STICKY_BUNDLES)}")
    if not NAME.fullmatch(name):
        raise ValueError("name: lowercase letters, digits, dots and single dashes")
    bundle = get_bundle_name_from_base_and_name(base, name)
    if get_base_from_bundle_name(bundle) != base:
        raise ValueError(f"{bundle} would be read as a bundle of another base")
    branch_repos = body.get("branch_repos") or ["odoo"]
    if unknown := set(branch_repos) - set(get_repos()):
        raise ValueError(f"unknown repos: {', '.join(sorted(unknown))}")
    if "task" not in body:
        check_disk()
    folder = get_worktree_bundle_folder(bundle)
    if is_made(folder) or (not os.path.exists(folder) and local_branches(bundle)):
        raise Refused(f"{bundle} already exists")
    check_unpushed(bundle, "gnb")
    check_task(bundle, body)
    if caller != HOST and outside.inherit(bundle, caller) and "task" in body:
        body = {**body, "task": OUTSIDE_TASK.format(bundle=caller) + body["task"]}
    args = [base, name, "--no-push", "--no-open"]
    for repo in branch_repos:
        args += ["--branch-repo", repo]
    if "task" in body and get_agent_folder(bundle).is_dir() and not may_queue(caller, bundle):
        return hold_task(caller, bundle, body, ["create_bundle.py", *args])
    if "task" in body:
        return 202, queue_task(caller, bundle, body, ["create_bundle.py", *args])

    def work(log):
        return build(log, caller, bundle, body, "create_bundle.py", *args)

    return start_job(caller, "create", work, bundle=bundle)


def fetch(caller, query, body):
    name = body.get("name") or ""
    if pr_match := PR_URL.match(name):
        name = pr_match[0]
        pr = get_pr(*pr_match.groups(), "baseRefName,headRefName")
        bundle, base = pr["headRefName"], pr["baseRefName"]
    else:
        owner, _, bundle = name.rpartition(":")
        if owner and not GITHUB_OWNER.fullmatch(owner):
            raise ValueError(f"not a runbot label: {name}")
        base = get_base_from_bundle_name(bundle)
    if not BUNDLE_NAME.fullmatch(bundle) or base not in STICKY_BUNDLES:
        raise ValueError(f"not a bundle name: {bundle}")
    if "task" not in body:
        check_disk()
    if caller != HOST and is_review_bundle(bundle):
        raise Refused("Review bundles are created by bctl review-ready")
    if is_made(get_worktree_bundle_folder(bundle)):
        if "task" not in body:
            raise Refused(f"{bundle} is already here, open it instead")
        check_task(bundle, body)
        if not may_queue(caller, bundle):
            return hold_task(caller, bundle, body)
        return 202, queue_task(caller, bundle, body)
    check_unpushed(bundle, "pfb")
    check_task(bundle, body)
    outside.check_fetch(bundle, name)
    if caller != HOST and (sender := outside.read_mark(caller)):
        return hold_fetch(caller, bundle, name, body, sender)
    if "task" in body and get_agent_folder(bundle).is_dir() and not may_queue(caller, bundle):
        return hold_task(caller, bundle, body, ["fetch_bundle.py", name, "--no-open"])
    if "task" in body:
        return 202, queue_task(caller, bundle, body, ["fetch_bundle.py", name, "--no-open"])

    def work(log):
        return build(log, caller, bundle, body, "fetch_bundle.py", name, "--no-open")

    return start_job(caller, "fetch", work, bundle=bundle)


def read_package(base):
    """The package.json of the web tooling of odoo on the base branch."""
    ref = f"{get_remote_ref(base, 'odoo')}:addons/web/tooling/_package.json"
    res = subprocess.run(
        [*GIT, "-C", get_repo_folder("odoo"), "show", ref],
        capture_output=True,
        check=False,
        text=True,
    )
    if res.returncode:
        raise Refused(f"no package.json of the web tooling at {ref}: {res.stderr.strip()}")
    return res.stdout


def read_github_package(base):
    """The package.json of the web tooling of odoo on the base branch, as GitHub has it: every
    bundle moves the refs of the shared .git, and writes its objects (security check 11-03, B4).
    None when GitHub does not answer."""
    path = f"odoo/odoo/{urllib.parse.quote(base)}/addons/web/tooling/_package.json"
    try:
        with urllib.request.urlopen(f"{GITHUB_RAW}/{path}", timeout=10) as answer:
            data = answer.read(MAX_PACKAGE + 1)
    except OSError:
        return None
    return data.decode(errors="replace") if len(data) <= MAX_PACKAGE else None


def node_modules_tree(package):
    """The folder of the store of node_modules (scripts/README.md) built from `package`."""
    return pathlib.Path(WORKTREE_CONTAINER) / ".node_modules" / node_modules_key(package.encode())


def refresh_node_modules(log, base, package):
    """npm installs `package` in a folder of its own, in HOST_BOX with the network, which then
    goes in the store under the key of `package`. A tree in the store never changes: a bundle
    linked to it loads it at once, and the others keep theirs. Refused with no HOST_BOX: npm runs
    the scripts of the packages."""
    tree = node_modules_tree(package)
    if (tree / "node_modules" / ".bin").is_dir():
        return {"base": base, "tree": tree.name}
    if not HOST_BOX:
        raise Refused("no HOST_BOX in config.env: npm would run the package scripts unboxed")
    tree.parent.mkdir(exist_ok=True)
    fresh = pathlib.Path(tempfile.mkdtemp(prefix=".node_modules.", dir=WORKTREE_CONTAINER))
    try:
        (fresh / "package.json").write_text(package)
        # The box holds the fresh folder alone, by its resolved path as host-box asks.
        folder = os.path.realpath(fresh)
        install = [HOST_BOX, "--net", "--only", folder, "--dir", folder, "--"]
        install += ["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund"]
        log.write(f"$ {' '.join(install)}\n")
        log.flush()
        res = subprocess.run(
            install,
            cwd=fresh,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
        if res.returncode or not (fresh / "node_modules" / ".bin").is_dir():
            raise Refused(f"npm install exited with {res.returncode}")
        if not tree.is_dir():
            fresh.rename(tree)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
    return {"base": base, "tree": tree.name}


def build_node_modules():
    """Build the tree of the package.json of each base whose odoo head moved, when the store has
    none: a bundle fetches the bases in the shared .git, and the host builds what `bctl
    node-modules` would build for it (Seb, 2026-10-27). The head is only a sign: the package.json
    comes from GitHub."""
    refs = [get_remote_ref(base, "odoo") for base in STICKY_BUNDLES]
    heads = read_base_heads("odoo", refs)
    for base, ref in zip(STICKY_BUNDLES, refs):
        if ref not in heads or package_heads.get(base) == heads[ref]:
            continue
        package = read_github_package(base)
        if package is None:
            continue
        package_heads[base] = heads[ref]
        if not (node_modules_tree(package) / "node_modules" / ".bin").is_dir():
            start_job(
                HOST,
                "node-modules",
                lambda log, base=base, package=package: refresh_node_modules(log, base, package),
            )


def build_node_modules_safely():
    try:
        build_node_modules()
    except Exception:
        traceback.print_exc()


def read_podman(*args):
    """The lines podman prints, each split on its first space."""
    out = subprocess.run(["podman", *args], capture_output=True, check=False, text=True).stdout
    return [line.split(" ", 1) for line in out.splitlines() if " " in line]


def free_disk(caller, query, body):
    """Hold for Seb's yes the removal of what takes disk space for nothing: the stopped containers
    of the bundles, which the next open of each makes again, as their databases and filestore are
    folders of the host, and the podman images no tag names. The /workspace of an agent on a
    worker is on that worker: it gets what is left there, and no card."""
    folder = BUNDLE_NAME.fullmatch(caller) and get_bundle_path(caller)
    if folder and (remote := remote_agent.read_remote(folder)) and not waits_for_host_disk(caller):
        raise Refused(describe_worker_disk(remote["worker"]))
    if HELD is None:
        raise Refused("no gateway-core beside useful-things: hok cannot list the request")
    containers = read_podman(
        "ps",
        "--all",
        "--filter",
        "label=devcontainer.local_folder",
        "--filter",
        "status=exited",
        "--format",
        '{{.ID}} {{.Label "devcontainer.local_folder"}}',
    )
    images = read_podman("images", "--filter", "dangling=true", "--format", "{{.ID}} {{.Size}}")
    free = read_disk_free()
    if not containers and not images:
        raise Refused(f"{free:.0f} GB left, and nothing to remove here: an ops agent frees space")
    item = {
        "client": caller,
        "key": "free-disk",
        "lines": [
            f"{free:.0f} GB left on the disk, {DISK_STOP:.0f} needed for new bundles and agents",
            f"{len(containers)} stopped containers of bundles, made again at the next open:",
            *(f"  {os.path.basename(path)}" for _id, path in containers),
            f"{len(images)} podman images that no tag names:",
            *(f"  {image} {size}" for image, size in images),
        ],
        "reason": str(body.get("reason") or ""),
        "send": {
            "free_disk": {
                "containers": [container for container, _path in containers],
                "images": [image for image, _size in images],
            },
        },
        "title": "free disk space on the host",
        "yes": (
            "removes the containers and the images below, unless one runs or is in use again: no"
            " bundle, branch, database or filestore goes"
        ),
    }
    held = hold(item)
    FREE_DISK_HELD.write_text(f"{held.removeprefix(HELD_LETTER)}\n")
    return 200, {"held": held}


def get_free_disk_answer(number, caller):
    """What became of the free-disk card NUMBER for a bundle that asked it before another took it
    over: one card frees the disk for every bundle, so it waits on it and reads what its yes did
    (2026-12-04: a bundle read "yours will not be sent" and saw no card of its own in hok). None
    when NUMBER is no free-disk card this caller asked."""
    if (read_text(FREE_DISK_HELD) or "").strip() != number:
        return None
    item = HELD.read_json(HELD_DIR / f"{number}.json")
    if item and item.get("key") == "free-disk" and caller in item.get("replaced", ()):
        text = f"it waits for Seb's yes on {HELD_LETTER}{number}, asked again since by {item['caller']}"
        return {"state": "waits", "text": f"{text}: his yes frees the disk for every bundle"}
    result = HELD.read_json(HELD_DIR / f"{number}.result")
    if item or not result or caller not in result.get("replaced", ()):
        return None
    state = "refused" if result.get("said") == "no" else "sent" if result["code"] == 0 else "failed"
    return {"state": state, "text": result["text"]}


def waits_for_host_disk(bundle):
    """Whether a task of BUNDLE, or of the reviewer of its ready review, waits in the queue for
    disk space of the host: an agent on a worker frees it for them (2026-12-03)."""
    bundles = {bundle, *(reviewer for reviewer, record in get_waiting_reviews().items() if record["author"] == bundle)}
    with state_lock:
        queue = read_state()["queue"]
    return any(item["bundle"] in bundles and (item.get("waits_for") or "").startswith("disk space (") for item in queue)


def describe_worker_disk(worker):
    """What is left on the disk of the checkouts of WORKER, which the worker frees itself
    (remote-runs README, "Load")."""
    try:
        disk = WORKERS.look(worker, "disk", 1)
        system = next(each for each in disk["file_systems"] if each["path"] == disk["checkouts"])
        free, size = float(system["free_gb"]), float(system["size_gb"])
        floor = float(disk["fast_floor_gb"] or disk["floor_gb"])
    except (workers.Refused, KeyError, TypeError, ValueError, StopIteration) as error:
        return f"this agent runs on {worker}, its /workspace there: no read of its disk ({error})"
    return (
        f"this agent runs on {worker}, its /workspace there: {free:.1f} of {size:.0f} GB free."
        f" {worker} drops the checkouts of the agents that ended once under {floor:.0f} GB,"
        " and no space of the laptop frees it: no card"
    )


def send_free_disk(item):
    """Seb's yes to free the disk. podman refuses a container that runs again since the card and
    an image a container uses, so the containers go first."""
    before = read_disk_free()
    listed = item["send"]["free_disk"]
    for verb, ids in (("rm", listed["containers"]), ("rmi", listed["images"])):
        if ids:
            subprocess.run(["podman", verb, *ids], capture_output=True, check=False)
    free = read_disk_free()
    text = f"{free - before:.0f} GB freed, {free:.0f} GB left"
    if free < DISK_STOP:
        return f"{text}: still under {DISK_STOP:.0f}, an ops agent frees the rest"
    return text


def node_modules(caller, query, body):
    """Build the node_modules of the package.json of a base's branch, when the store has none:
    at once for the host, held for Seb's yes for a bundle, which asks for its own base only."""
    base = body.get("base") or ("" if caller == HOST else get_base_from_bundle_name(caller))
    if base not in STICKY_BUNDLES:
        raise ValueError(f"base must be one of {', '.join(STICKY_BUNDLES)}")
    if caller != HOST and base != get_base_from_bundle_name(caller):
        raise Refused("a bundle asks for the node_modules of its own base only")
    package = read_package(base)
    tree = node_modules_tree(package)
    if (tree / "node_modules" / ".bin").is_dir():
        return 200, {"base": base, "tree": tree.name}
    if caller == HOST:
        return start_job(
            caller,
            "node-modules",
            lambda log: refresh_node_modules(log, base, package),
        )
    if HELD is None:
        raise Refused("no gateway-core beside useful-things: hok cannot list the request")
    try:
        link = os.readlink(f"{get_worktree_bundle_repo_folder(caller, 'odoo')}/node_modules")
    except OSError:
        link = ""
    linked = re.fullmatch(r"/opt/node_modules/([0-9a-f]{16})/node_modules", link)
    used = linked and read_text(tree.parent / linked[1] / "package.json")
    diff = used and list(difflib.unified_diff(used.splitlines(), package.splitlines(), lineterm=""))
    item = {
        "client": caller,
        "key": f"node-modules {base}",
        "lines": diff[2:] if diff else ["no tree in use yet:", *package.splitlines()],
        "reason": str(body.get("reason") or ""),
        "send": {"node_modules": {"base": base, "package": package}},
        "title": f"build the node_modules of the package.json of {base}",
        "yes": (
            "npm installs this package.json in a box, with the network: the bundles on it load"
            " the new node_modules at once"
        ),
    }
    return 200, {"base": base, "held": hold(item)}


def prepare_folder(bundle):
    UtilsRunner().prepare_worktree_bundle_folder(bundle_name=bundle)


def queue_build(bundle, build):
    """Queue the session of the agent that asked a build under the disk floor, with that build and
    first of the tasks of its bundle, and close its window once its turn ended, as for a requeue:
    its bare folder stays while it waits, and it goes on there once the space is back. None when no
    agent window holds the session, or the session is queued already."""
    agent = get_agent_folder(bundle)
    session = read_text(agent / "session")
    if not session or not get_window_pids(bundle):
        return None
    with state_lock:
        if any(item["bundle"] == bundle and item.get("resume") for item in read_state()["queue"]):
            return None
    task = {
        "priority": get_task_priority(bundle),
        "resume": True,
        "task": RESUMED_BUILD.format(time=format_time(time.time())),
    }
    answer = enqueue(read_text(agent / "parent") or HOST, bundle, task, build, session, first=True)
    why = "when its `bctl build` went back to the queue to wait for disk space"
    threading.Thread(target=stop_after_turn, args=(bundle, session, why), daemon=True).start()
    return answer


def build_bundle(caller, query, body):
    """Make the bundle whose agent started in its bare folder, with the script its task was queued
    with: only that bundle or the host may ask it. Under the disk floor, the agent that asks it in
    its terminal goes back to the queue instead (queue_build)."""
    bundle = body.get("bundle") or caller
    if caller not in (HOST, bundle):
        raise Refused("build: a container builds its own bundle only")
    with state_lock:
        args = read_state().get("builds", {}).get(bundle)
    if not args:
        raise Refused(f"{bundle}: nothing to build, its bundle is made or was never queued")
    free = read_disk_free()
    if caller == bundle and free < DISK_STOP and (answer := queue_build(bundle, args)):
        return 202, {**answer, "free": free, "needed": DISK_STOP, "wait": PAUSE_WAIT}
    check_disk()
    check_unpushed(bundle, "bctl build")

    def work(log):
        set_building(bundle, True)
        try:
            run_script(log, *args)
        finally:
            set_building(bundle, False)
        with state_lock:
            state = read_state()
            state.get("builds", {}).pop(bundle, None)
            write_state(state)
        return {"bundle": bundle}

    return start_job(caller, "build", work, bundle=bundle)


def check_ops_session(bundle, body):
    """Why a session of the ops container cannot move to an ops agent window, or without
    `terminal` to a tab of the ops window."""
    session = bundle.removeprefix(OPS)
    bodies = ({"bundle": bundle}, {"bundle": bundle, "terminal": True})
    if not SESSION_ID.fullmatch(session) or body not in bodies:
        raise ValueError(f"{OPS}SESSION: a session id, alone or with terminal")
    if not get_transcript(session, bundle):
        raise Refused(f"{bundle}: no conversation to go on with")
    if body.get("terminal") and is_agent_running(bundle):
        raise Refused(f"{bundle}: already in a window")


def move_to_tab(log, bundle):
    """Close the ops agent window of a session, and leave the session to the ops-window extension,
    which opens it in a tab of the ops window. The storage of the Claude extension is the one
    folder of the ops container that the host writes too."""
    log.write(f"moving {bundle} to a tab of the ops window\n")
    log.flush()
    close_window(bundle)
    deadline = time.monotonic() + WINDOW_CLOSE_WAIT
    while is_agent_running(bundle):
        if time.monotonic() > deadline:
            raise Refused(f"{bundle}: its agent window still runs the session")
        time.sleep(0.5)
    session = bundle.removeprefix(OPS)
    mode, cut = get_resume(get_transcript(session, bundle))
    storage = pathlib.Path(CLAUDE_CONFIG_CONTAINER) / os.path.basename(HOST_FOLDER)
    storage /= "extension-storage"
    if mode:
        (storage / "session-permission-modes").mkdir(parents=True, exist_ok=True)
        seed = {"mode": mode, "updatedAt": int(time.time() * 1000)}
        (storage / "session-permission-modes" / f"{session}.json").write_text(json.dumps(seed))
    (storage / OPS_OPEN).mkdir(parents=True, exist_ok=True)
    (storage / OPS_OPEN / session).write_text(GO_ON if cut else "")


def open_ops(caller, bundle, body):
    """The ops window, or with a task or `terminal` a new ops agent window, at once: no cap and no
    queue, as for a tab of the ops window. ops-SESSION with `terminal` goes on with the session of
    a tab in an ops agent window, and alone with the session of an ops agent window in a tab. A
    bundle may only send a task, which waits for Seb's yes in hok, as it would run where hctl is."""
    task = body.get("task")
    if "task" in body and (not isinstance(task, str) or not task.strip() or len(task) > MAX_TASK):
        raise ValueError(f"task: a text of at most {MAX_TASK} characters")
    if caller != HOST and HOST_FOLDER and body == {"bundle": "ops", "task": task}:
        return hold_ops_task(caller, task)
    if caller != HOST or not HOST_FOLDER:
        raise Refused("ops: only the host and the ops container open it, a bundle sends a task")
    if bundle != "ops":
        check_ops_session(bundle, body)
        with state_lock:
            state = read_state()
            kept = [item for item in state["queue"] if item["bundle"] != bundle]
            if len(kept) < len(state["queue"]):
                state["queue"] = kept
                write_state(state)
    elif body.get("resume") or {"after", "effort", "model", "paused", "priority", "provider", "hold"} & set(
        body
    ):
        raise ValueError("ops: only a task or terminal")
    name = bundle
    if bundle == "ops" and ("task" in body or body.get("terminal")):
        name = f"{OPS}{uuid.uuid4()}"

    def work(log):
        if name == "ops":
            open_window(log, name)
            return {"bundle": name}
        if bundle != "ops" and not body.get("terminal"):
            move_to_tab(log, name)
            open_window(log, "ops")
            return {"bundle": name}
        if task:
            get_agent_folder(name).mkdir(parents=True)
            (get_agent_folder(name) / "task.md").write_text(task)
        open_terminal(log, name)
        return {"bundle": name}

    return start_job(caller, "open", work, ops_lock)


def open_deleted(caller, bundle, body):
    """The agent terminal of a deleted bundle on the session kept at its deletion, for the host: its
    bare folder is made again, and `bctl build` fetches the bundle if the agent needs the code
    (Seb, 2026-10-28: the Agent button of a Firefox group whose bundle was gone)."""
    session = read_text(get_kept(bundle, ".session")) or ""
    if caller != HOST or not SESSION_ID.fullmatch(session) or not get_transcript(session, bundle):
        raise ValueError(f"no bundle folder for {bundle}")
    if "task" in body or body.get("resume"):
        raise ValueError("terminal: only without a task")
    with state_lock:
        if any(item["bundle"] == bundle for item in read_state()["queue"]):
            raise Refused(f"{bundle}: its task waits in the queue, `bctl schedule {bundle} spot`")

    def work(log):
        if os.path.isdir(get_worktree_bundle_folder(bundle)):
            raise Refused(f"{bundle} was made again meanwhile: open it again")
        prepare_folder(bundle)
        with state_lock:
            state = read_state()
            state.setdefault("builds", {})[bundle] = ["fetch_bundle.py", bundle, "--no-open"]
            write_state(state)
        agent = get_agent_folder(bundle)
        agent.mkdir(exist_ok=True)
        write_text(agent / "session", f"{session}\n")
        write_text(agent / "task.md", "")
        open_terminal(log, bundle)
        return {"bundle": bundle}

    return start_job(caller, "open", work, lock=None, bundle=bundle)


def open_bundle(caller, query, body):
    bundle = body.get("bundle") or ""
    if "cut" in body:
        return hold_cut(caller, body)
    if bundle == "ops" or bundle.startswith(OPS):
        return open_ops(caller, bundle, body)
    if (
        body.get("terminal")
        and BUNDLE_NAME.fullmatch(bundle)
        and not os.path.isdir(get_worktree_bundle_folder(bundle))
    ):
        return open_deleted(caller, bundle, body)
    if not BUNDLE_NAME.fullmatch(bundle) or not os.path.isdir(get_worktree_bundle_folder(bundle)):
        raise ValueError(f"no bundle folder for {bundle}")
    folder = get_worktree_bundle_folder(bundle)
    goes_on = body.get("resume") or body.get("terminal")
    with state_lock:
        building = bundle in read_state().get("builds", {})
    if not is_made(folder) and not (goes_on and (building or is_bare(pathlib.Path(folder)))):
        raise Refused(f"{bundle} is half-made (its create or fetch failed): do it again")
    if not goes_on and "task" not in body and remote_agent.is_remote(pathlib.Path(folder)):
        raise Refused(f"its agent runs on a worker: `bctl bring-back {bundle}` first")
    if body.get("terminal"):
        check_terminal(caller, bundle, body)

        def work(log):
            check_native_owner(bundle)
            if get_window_pids(bundle):
                log.write(f"{bundle}: its agent window is already open\n")
                return {"bundle": bundle}
            agent = get_agent_folder(bundle)
            if not (agent / "session").exists():
                agent.mkdir(exist_ok=True)
                write_text(agent / "session", f"{uuid.uuid4()}\n")
                write_text(agent / "task.md", "")
            open_terminal(log, bundle)
            return {"bundle": bundle}

        return start_job(caller, "open", work, lock=None, bundle=bundle)
    check_task(bundle, body)
    if "task" in body and not may_queue(caller, bundle):
        return hold_task(caller, bundle, body)
    if "task" in body:
        return 202, queue_task(caller, bundle, body)
    if not may_open(caller, bundle):
        raise Refused(f"{bundle}: only the host, the bundle or its parent opens its window")
    return start_job(
        caller,
        "open",
        lambda log: open_or_enqueue(log, caller, bundle, body),
        bundle=bundle,
    )


def set_building(bundle, building):
    with state_lock:
        state = read_state()
        others = [name for name in state.get("building", []) if name != bundle]
        state["building"] = others + [bundle] * building
        write_state(state)


def build(log, caller, bundle, body, script, *args):
    for_agent = "task" in body
    if for_agent:
        set_building(bundle, True)
    try:
        run_script(log, script, *args)
        return open_or_enqueue(log, caller, bundle, body)
    finally:
        if for_agent:
            set_building(bundle, False)


def open_or_enqueue(log, caller, bundle, body):
    if "task" in body:
        return queue_task(caller, bundle, body)
    if body.get("open", True):
        open_window(log, bundle)
        with state_lock:
            state = read_state()
            state["launches"][bundle] = time.time()
            write_state(state)
    return {"bundle": bundle}


VERBS = {
    ("POST", "/switch-provider"): switch_provider,
    ("POST", "/add-repo"): add_repo,
    ("GET", "/branches"): branches,
    ("GET", "/cut"): list_cut,
    ("GET", "/held"): get_held,
    ("GET", "/hok"): list_hok,
    ("GET", "/job"): get_job,
    ("GET", "/proposal"): get_proposal,
    ("GET", "/queue"): get_queue,
    ("GET", "/runs"): list_runs,
    ("GET", "/status"): status,
    ("GET", "/watch"): look_watch,
    ("GET", "/whoami"): whoami,
    ("GET", "/worker"): look_worker,
    ("POST", "/build"): build_bundle,
    ("POST", "/close"): close_agent_window,
    ("POST", "/review"): review_request,
    ("POST", "/create"): create,
    ("POST", "/delete"): delete,
    ("POST", "/fetch"): fetch,
    ("POST", "/force-queue"): force_queue,
    ("POST", "/free-disk"): free_disk,
    ("POST", "/hold-ops"): hold_ops,
    ("POST", "/hold-task"): hold_bundle_task,
    ("POST", "/move"): move_task,
    ("POST", "/node-modules"): node_modules,
    ("POST", "/open"): open_bundle,
    ("POST", "/requeue"): requeue_agent,
    ("POST", "/bring-back"): bring_back,
    ("POST", "/place"): place_agent,
    ("POST", "/schedule"): schedule_task,
    ("POST", "/prompt"): prompt_window,
    ("POST", "/reach"): look_reach,
    ("POST", "/stop"): stop_window,
    ("POST", "/tell"): tell,
    ("POST", "/answered"): tell_watchers,
    ("POST", "/unqueue"): unqueue,
    ("POST", "/watch"): watch_card,
}


class Handler(http.server.BaseHTTPRequestHandler):
    caller = None

    def address_string(self):
        return self.caller or "refused"

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def dispatch(self, method):
        self.caller = identify(self.request)
        url = urllib.parse.urlsplit(self.path)
        verb = VERBS.get((method, url.path))
        length = int(self.headers.get("Content-Length") or 0)
        if self.caller is None:
            code, answer = 403, {"error": "not a bundle container"}
        elif (url.path == "/run" or url.path.startswith("/worker/")) and is_standin(self.request):
            code, answer = 403, {"error": "a remote agent runs on its worker already"}
        elif method == "POST" and url.path.startswith("/worker/"):
            code, answer = self.relay(url)
            if code is None:
                return
        elif length > MAX_BODY:
            code, answer = 413, {"error": f"body over {MAX_BODY} bytes"}
        elif (method, url.path) == ("POST", "/run"):
            try:
                body = json.loads(self.rfile.read(length)) if length else {}
            except ValueError:
                body = {}
            body = body if type(body) is dict else {}
            kind = body.get("kind", "") if body.get("kind") in runs.KINDS else "?"
            print(f"{self.caller} POST /run {kind}".strip(), flush=True)
            router = WORKERS.choose if WORKERS.names and is_in_container(self.request) else None
            runs.serve(RUNS, self, self.caller, body, router)
            return
        elif verb is None:
            code, answer = 404, {"error": f"no verb {method} {url.path}"}
        elif (method, url.path) in HOST_ONLY and is_in_container(self.request):
            code, answer = 403, {"error": "only from the host, a container cannot ask it"}
        else:
            try:
                body = json.loads(self.rfile.read(length)) if length else {}
                code, answer = verb(self.caller, urllib.parse.parse_qs(url.query), body)
            except ValueError as error:
                code, answer = 400, {"error": str(error)}
            except Refused as error:
                code, answer = 409, {"error": str(error)}
        error = clean(str(answer.get("error", "")))
        line = f"{self.address_string()} {method} {clean(url.path)} {code} {error}"
        print(line.strip(), flush=True)
        data = json.dumps(answer).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def relay(self, url):
        """`POST /worker/VERB?worker=NAME&arg=...`: the stream of a bundle to a remote worker
        (README.md, "Remote runs"). Returns (None, None) once the relay answered.
        """
        if not is_in_container(self.request) or self.caller == "host":
            return 403, {"error": "only a bundle sends work to a worker"}
        query = urllib.parse.parse_qs(url.query)
        name = (query.get("worker") or [""])[0]
        verb = url.path.removeprefix("/worker/")
        try:
            code = WORKERS.relay(self, self.caller, name, verb, query.get("arg", []))
        except workers.Refused as error:
            return 409, {"error": str(error)}
        print(f"{self.caller} POST /worker/{verb} {name} ssh={code}", flush=True)
        return None, None


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def check_box():
    """Refuse to serve when the git of PATH is not the one host-ctl renders, which runs git in
    HOST_BOX for the bundle repos: a bundle writes their .git/config (host-ctl README)."""
    git = shutil.which("git")
    try:
        with open(git, "rb") as file:
            boxed = bool(HOST_BOX) and HOST_BOX.encode() in file.read(1 << 16)
    except (OSError, TypeError):
        boxed = False
    if not boxed:
        sys.exit(f"bundle-ctl: the git of PATH ({git}) does not run HOST_BOX ({HOST_BOX})")


def main():
    check_box()
    SOCKET.parent.mkdir(parents=True, exist_ok=True)
    SOCKET.unlink(missing_ok=True)
    os.umask(0o077)
    server = Server(str(SOCKET), Handler)
    with state_lock:
        state = read_state()
        state["building"] = []
        state["launches"] = get_alive_launches(state["launches"])
        write_state(state)
    print(f"listening on {SOCKET}", flush=True)
    RUNS.watch()
    if WORKERS.names:
        threading.Thread(target=WORKERS.keep_polling, daemon=True).start()
        threading.Thread(target=keep_forgetting_gone, daemon=True).start()
    if HELD:
        threading.Thread(
            target=HELD.serve,
            args=(HELD_DIR, send_held, refuse_held),
            daemon=True,
        ).start()
    keep_launching()
    server.serve_forever()


if __name__ == "__main__":
    main()

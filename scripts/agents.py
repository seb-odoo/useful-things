"""The agent state bundle-ctl keeps: its queue in state.json, and the `.agent/` files of each bundle.

Read by the bundle-ctl daemon and by branch_status.py.
"""

import errno
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import stat
import subprocess
import time

from commands import BUNDLE_NAME, get_worktree_bundle_folder
from config import CLAUDE_CONFIG_CONTAINER, HOST_PROJECT, STATE_ROOT, TRANSCRIPTS_CONTAINER

EFFORTS = ("low", "medium", "high", "xhigh")
HANDLED_FOR = 24 * 3600
MAX_HANDLED = 64 * 1024
MAX_NOTE = 4096
MAX_READ = 1 << 20
MAX_RECORD = 64 * 1024
IDLE_AFTER = 15 * 60
LAUNCH_GRACE = 15 * 60
MAX_VALUE = 128
CLAUDE_MODELS = ("haiku", "opus", "sonnet")
GEMINI_MODELS = ("gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen")
DEFAULT_GEMINI_MODEL = "gemini-4-neon"
PROVIDERS = ("claude", "gemini")
MODELS = (*CLAUDE_MODELS, *GEMINI_MODELS)
OPS = "ops-"
PROJECTS = pathlib.Path.home() / ".claude" / "projects"
SESSION_ID = re.compile(r"[0-9a-f-]{36}")
TRANSCRIPTS = pathlib.Path(TRANSCRIPTS_CONTAINER)
STATE = pathlib.Path(STATE_ROOT) / "bundle-ctl"
PROVIDERS_DIR = STATE / "providers"
STATE_FILE = STATE / "state.json"
TAKEOVER = pathlib.Path(__file__).resolve().parent.parent / "bundle-ctl/client/agent-takeover.py"
TOLD_SINCE = 1793359317
VALUE_FORMS = {
    "done": re.compile(r"[0-9]{1,3}|failed|interrupted"),
    "effort": re.compile("|".join(EFFORTS)),
    "model": re.compile("|".join(re.escape(model) for model in MODELS)),
    "parent": BUNDLE_NAME,
    "priority": re.compile(r"-?[0-9]{1,9}"),
    "provider": re.compile("|".join(PROVIDERS)),
    "queued": re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,20})?"),
    "retry": re.compile(r"auth failed, retry [0-9]/[0-9]"),
    "session": BUNDLE_NAME,
    "terminal": re.compile(r"[0-9]{1,10}"),
    "where": re.compile(r"auto|local|worker(?::[a-z][a-z0-9-]{0,39})?"),
}
WINDOWS = STATE / "windows"
WINDOW_SCRIPTS = (b"agent-tmux.py", b"agent-terminator.py")
TMUX = pathlib.Path(os.environ.get("XDG_RUNTIME_DIR") or pathlib.Path.home() / ".cache") / "bundle-ctl" / "tmux"

title_by_session = {}


def infer_provider(provider=None, model=None):
    """Validate and resolve (provider, model). Returns (provider, model) where model may be None
    for the provider's default."""
    if provider is not None and provider not in PROVIDERS:
        raise ValueError(f"provider: one of {', '.join(PROVIDERS)}")
    if model is not None and model not in MODELS:
        raise ValueError(f"model: one of {', '.join(MODELS)}")
    if model in GEMINI_MODELS:
        if provider == "claude":
            raise ValueError(f"model {model} requires provider gemini")
        return "gemini", model
    if model in CLAUDE_MODELS:
        if provider == "gemini":
            raise ValueError(f"model {model} requires provider claude")
        return "claude", model
    if provider == "gemini":
        return "gemini", DEFAULT_GEMINI_MODEL
    return "claude", None


def model_for_provider(provider, model):
    """Return `model` only when it is valid for host-authoritative `provider`, else None.

    Prevents container-writable `.agent/model` from changing a bundle's provider or raising a
    mismatch error in host queue/resume paths.
    """
    if provider == "gemini":
        return model if model in GEMINI_MODELS else None
    return model if model in CLAUDE_MODELS else None


def read_provider(bundle):
    """Host-authoritative provider for a bundle (never trusting container-writable .agent/)."""
    if not BUNDLE_NAME.fullmatch(bundle or ""):
        return "claude"
    value = read_text(PROVIDERS_DIR / bundle)
    return value if value in PROVIDERS else "claude"


def write_provider(bundle, provider):
    """Record the host-authoritative provider for a bundle under STATE/providers."""
    if not BUNDLE_NAME.fullmatch(bundle or "") or provider not in PROVIDERS:
        raise ValueError("invalid bundle or provider")
    PROVIDERS_DIR.mkdir(parents=True, exist_ok=True)
    path = PROVIDERS_DIR / bundle
    if provider == "claude":
        path.unlink(missing_ok=True)
        return
    write_text(path, f"{provider}\n")


def read_text(path, limit=MAX_READ):
    """The text of a regular file, None when it cannot be read or holds more than `limit` bytes.
    The bundle writes its `.agent/` folder: a link there is not followed, a FIFO does not block,
    and a file of VALUE_FORMS gives None unless its value has its form, as the host puts them in
    paths, commands and the queue."""
    form = VALUE_FORMS.get(path.name)
    data = read_bytes(path, MAX_VALUE if form else limit + 1)
    if data is None or len(data) > limit:
        return None
    text = data.decode(errors="replace").strip()
    return text if form is None or form.fullmatch(text) else None


def read_bytes(path, limit, tail=False):
    """At most `limit` bytes of a regular file, its last ones with `tail`, None when it cannot be
    read: what a bundle writes (its `.agent/`, its transcripts and session records) is read with
    no link followed, a FIFO does not block, and a link to /dev/zero or a sparse file of any size
    costs `limit` bytes at most (security check 11-03, B13)."""
    file = open_regular(path)
    if file is None:
        return None
    with file:
        size = os.fstat(file.fileno()).st_size
        if tail and size > limit:
            file.seek(size - limit)
        try:
            return file.read(limit)
        except OSError:
            return None


def open_regular(path):
    """A regular file open for reading in binary, None when it is none or cannot be opened: no
    link followed, no wait on a FIFO."""
    try:
        fd = open_unlinked(pathlib.Path(path), os.O_RDONLY)
    except OSError:
        return None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        return None
    return open(fd, "rb")


def write_text(path, text):
    """Write a file of an `.agent/` folder, in place of a link the bundle left there."""
    with open(open_unlinked(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC), "w") as file:
        file.write(text)


def open_unlinked(path, flags):
    """The descriptor of `path` opened with `flags`, refused when its folder is a link. A link in
    place of the file is refused too, or replaced when `flags` create it."""
    flags |= os.O_NOFOLLOW | os.O_NONBLOCK
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            return os.open(path.name, flags, 0o644, dir_fd=folder)
        except OSError as error:
            if not flags & os.O_CREAT or error.errno != errno.ELOOP:
                raise
        os.unlink(path.name, dir_fd=folder)
        return os.open(path.name, flags, 0o644, dir_fd=folder)
    finally:
        os.close(folder)


def get_agent_folder(bundle):
    """The `.agent/` folder of a bundle, or the folder of an ops agent window (ops-SESSION)."""
    if bundle.startswith(OPS):
        return STATE / "ops" / bundle.removeprefix(OPS)
    return pathlib.Path(get_worktree_bundle_folder(bundle)) / ".agent"


def get_projects(bundle):
    """The folders that hold the transcripts of a bundle, or of an ops window (ops-SESSION): the
    ops container's own, then the host's of before (security check 11-03, K1). Never a folder of
    the other kind: every bundle wrote `-workspace`, and a transcript there named after an ops
    session would become its resume prompt (security check 11-03, B5). A bundle has a folder of
    its own since 11-03 (B7), then `-workspace`, which no bundle writes once it restarted."""
    if bundle.startswith(OPS):
        return [PROJECTS / f"ops{HOST_PROJECT}", PROJECTS / HOST_PROJECT]
    return [TRANSCRIPTS / bundle, PROJECTS / "-workspace"]


def get_own_transcript(session, bundle):
    """The transcript of a session in the own folder of a bundle only, as a file, None when it
    has none there: what the host resumes or acts on (security check 11-03, B7)."""
    if not re.fullmatch(r"[\w-]+", session or "") or not BUNDLE_NAME.fullmatch(bundle):
        return None
    path = TRANSCRIPTS / bundle / f"{session}.jsonl"
    return path if path.is_file() and not path.is_symlink() else None


def get_transcript(session, bundle=""):
    """The transcript of a Claude session of a bundle, or of an ops window, None when it has
    none."""
    if not re.fullmatch(r"[\w-]+", session or ""):
        return None
    paths = [folder / f"{session}.jsonl" for folder in get_projects(bundle)]
    return next((path for path in paths if path.is_file() and not path.is_symlink()), None)


def get_session_records(container):
    """The newest record of each session in the sessions folder of a container, by session."""
    records = {}
    for path in pathlib.Path(CLAUDE_CONFIG_CONTAINER, container, "sessions").glob("*.json"):
        try:
            record = json.loads(read_bytes(path, MAX_RECORD) or b"")
        except ValueError:
            continue
        if not isinstance(record, dict) or not record.get("sessionId"):
            continue
        found = records.get(record["sessionId"], {})
        if (record.get("startedAt") or 0) >= (found.get("startedAt") or 0):
            records[record["sessionId"]] = record
    return records


def get_session_status(bundle, session, since=0):
    """What the claude of a bundle's session does, as its newest record says: `busy` in a turn,
    `waiting` on a dialog, `idle` or `shell` once the turn ended, None with no record or one
    started before `since` (ms): a claude stopped with its container leaves its record."""
    record = get_session_records(bundle).get(session, {})
    return record.get("status") if (record.get("startedAt") or 0) >= since else None


def load_takeover():
    spec = importlib.util.spec_from_file_location("takeover", TAKEOVER)
    takeover = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(takeover)
    return takeover


def get_resume(transcript):
    """The permission mode a session last ran in, and whether its turn was cut: its last message
    is a prompt, or a tool call with no result."""
    if transcript is None:
        return None, False
    takeover = load_takeover()
    author, kinds = takeover.get_last_message(takeover.read_entries(transcript))
    return takeover.get_mode(transcript), author == "user" or "tool_use" in kinds


def get_last_text(transcript):
    """The last message of a session when it is a text of the assistant, thinking aside: None
    when a prompt, a tool call or its result came after."""
    for entry in reversed(load_takeover().read_entries(transcript)):
        if entry.get("type") not in ("assistant", "user") or entry.get("isSidechain"):
            continue
        message = entry.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        content = content if isinstance(content, list) else []
        blocks = [block for block in content if isinstance(block, dict)]
        kinds = {str(block.get("type")) for block in blocks}
        if kinds == {"thinking"}:
            continue
        if entry["type"] != "assistant" or kinds != {"text"}:
            return None
        return "".join(block["text"] for block in blocks if isinstance(block.get("text"), str))
    return None


def get_context(transcript):
    """The tokens the last call of a session sent, cache included: what its next prompt carries."""
    for entry in reversed(load_takeover().read_entries(transcript)):
        message = entry.get("message")
        usage = message.get("usage") if isinstance(message, dict) else None
        if (
            entry.get("type") != "assistant"
            or entry.get("isSidechain")
            or not isinstance(usage, dict)
        ):
            continue
        keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        return sum(usage[key] for key in keys if type(usage.get(key)) is int)
    return 0


def is_host_process(pid, proc="/proc"):
    """Whether a process runs in the pid namespace of this one, the host's: a process of a
    container shows in the /proc of the host too, with the command line it chose (security check
    11-03, B20)."""
    try:
        return os.readlink(f"{proc}/{pid}/ns/pid") == os.readlink(f"{proc}/self/ns/pid")
    except OSError:
        return False


def is_agent_running(bundle):
    """Whether the agent of a bundle or an ops window runs: agent-terminal.py BUNDLE, a process of
    the host. The agent-tmux.py that holds it has the same words as COMMAND, and does not count, nor
    the agent-terminator.py of a window opened before 2026-11-25."""
    for path in pathlib.Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = path.read_bytes().split(b"\0")
        except OSError:
            continue
        if bundle.encode() not in args or not is_host_process(path.parent.name):
            continue
        if any(arg.endswith((b"agent-tmux.py", b"agent-terminator.py")) for arg in args):
            continue
        if any(arg.endswith(b"agent-terminal.py") for arg in args):
            return True
    return False


def read_stat(pid):
    """The parent of a process and when it started, in seconds since the epoch."""
    fields = pathlib.Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    boot = next(
        line.split()[1] for line in pathlib.Path("/proc/stat").read_text().splitlines()
        if line.startswith("btime ")
    )
    return int(fields[1]), int(boot) + int(fields[19]) / os.sysconf("SC_CLK_TCK")


def reads_told(bundle):
    """Whether the agent terminal of a bundle types the lines the host leaves in STATE/told, as one
    started since TOLD_SINCE (2026-10-30 12:21:57, e9b6141) does. One started before reads only
    .agent/pr-events, and keeps its old code until the daemon restarts it, idle and minimized."""
    for path in pathlib.Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = path.read_bytes().split(b"\0")
            if (
                args[1].endswith(b"/agent-terminal.py")
                and args[2] == bundle.encode()
                and is_host_process(path.parent.name)
            ):
                return read_stat(int(path.parent.name))[1] >= TOLD_SINCE
        except (OSError, IndexError, ValueError):
            continue
    return True


def get_window_pids(bundle):
    """The agent-tmux.py processes of the host that hold the agent of a bundle or of an ops session
    (the "window" of the agent, though it has none), and the agent-terminator.py of a window
    opened before 2026-11-25: SIGUSR1 closes both."""
    return [pid for pid, name in get_holders(WINDOW_SCRIPTS).items() if name == bundle]


def is_handled(bundle, news, is_open=False):
    """Whether Seb opened the bundle in VS Code since its last agent task, nothing came since, and
    its window is open or was seen open less than HANDLED_FOR ago.

    The first call after his click keeps `news`, what waits on him then: a later one with an item
    it lacks is something new.
    """
    folder = get_agent_folder(bundle)
    opened = get_mtime(folder / "handled") or 0
    if opened <= (get_mtime(folder / "task.md") or 0):
        return False
    seen_open = folder / "handled.open"
    try:
        if is_open:
            touch(seen_open)
        if time.time() - max(opened, get_mtime(seen_open) or 0) > HANDLED_FOR:
            return False
        seen = folder / "handled.json"
        if (get_mtime(seen) or 0) < opened:
            write_text(seen, json.dumps(news))
            return True
        return not set(news) - set(json.loads(read_text(seen, MAX_HANDLED) or "null"))
    except (OSError, TypeError, ValueError):
        return False


def mark_handled(bundle):
    folder = get_agent_folder(bundle)
    folder.mkdir(exist_ok=True)
    touch(folder / "handled")


def touch(path):
    """Set the time of a file of an `.agent/` folder to now, made when missing, a link replaced."""
    fd = open_unlinked(path, os.O_WRONLY | os.O_CREAT)
    try:
        os.utime(fd)
    finally:
        os.close(fd)


def get_bundle_container(bundle):
    """The id of the bundle's running container, None when it has none."""
    return get_container(get_worktree_bundle_folder(bundle))


def get_container(folder):
    """The id of the running container of a folder, None when it has none."""
    out = subprocess.run(
        ["podman", "ps", "--quiet", "--filter", f"label=devcontainer.local_folder={folder}"],
        capture_output=True,
        check=False,
        text=True,
    ).stdout.split()
    return out[0] if out else None


def has_window(container):
    """Whether a VS Code window is attached to the container: its server then runs in it."""
    out = subprocess.run(
        ["podman", "top", container, "args"],
        capture_output=True,
        check=False,
        text=True,
    ).stdout
    return "server-main.js" in out


def get_mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def format_time(stamp):
    today = time.strftime("%F") == time.strftime("%F", time.localtime(stamp))
    return time.strftime("%H:%M" if today else "%m-%d %H:%M", time.localtime(stamp))


def get_session_title(path):
    if path not in title_by_session:
        try:
            first = (read_bytes(path, MAX_RECORD) or b"").partition(b"\n")[0]
            title_by_session[path] = json.loads(first).get("customTitle")
        except (AttributeError, ValueError):
            return None
    return title_by_session[path]


def get_activity(bundle, session, alive=True):
    """The last write to the transcripts of a bundle's agent, or since when it asks Seb on a
    dialog while it is alive: a claude stopped on one leaves its record `waiting`."""
    record = get_session_records(bundle).get(session) or {} if session and alive else {}
    if record.get("status") == "waiting":
        stamp = record.get("statusUpdatedAt")
        since = f" since {format_time(stamp / 1000)}" if type(stamp) is int else ""
        return f"asks Seb{since}", True
    paths = list((TRANSCRIPTS / bundle).glob("*.jsonl")) if BUNDLE_NAME.fullmatch(bundle) else []
    if found := get_transcript(session, bundle):
        paths.append(found)
    active = max(filter(None, map(get_mtime, paths)), default=None)
    if not active:
        return None, False
    age = time.time() - active
    if age > IDLE_AFTER:
        return f"idle since {format_time(active)}", True
    return f"active {max(1, int(age // 60))} min ago", False


def get_agent(bundle, head_date=0, alive=True):
    folder = get_agent_folder(bundle)
    if not (folder / "task.md").is_file():
        return None
    done = read_text(folder / "done")
    ended = get_mtime(folder / ("waiting" if done is None else "done"))
    if done is not None:
        state = "done"
    elif not alive:
        state = "stopped"
    elif ended is not None:
        state = "waiting"
    else:
        state = "running"
    activity, idle = get_activity(bundle, read_text(folder / "session"), alive)
    queued = read_text(folder / "queued")
    started = get_mtime(folder / "run.lock")
    return {
        "activity": activity,
        "done": done,
        "effort": read_text(folder / "effort"),
        "ended": ended and format_time(ended),
        "idle": idle,
        "model": read_text(folder / "model"),
        "parent": read_text(folder / "parent"),
        "queued": queued and format_time(float(queued)),
        "result": (read_text(folder / "result.md") or "")[:500],
        "retry": read_text(folder / "retry"),
        "stale": state == "done" and head_date > (ended or time.time()),
        "started": started and format_time(started),
        "state": state,
    }


def read_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {"launches": {}, "queue": []}


def get_boot():
    """The id of this boot of the host: a note of a window written in another boot was left by a
    shutdown."""
    try:
        return pathlib.Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def is_host_stopping():
    """Whether the host shuts down: its windows then close with no one asking."""
    state = subprocess.run(
        ["systemctl", "is-system-running"],
        capture_output=True,
        check=False,
        text=True,
    ).stdout.strip()
    return state == "stopping"


def write_window_note(name, pid, adopted=False):
    """Note that the agent window of a bundle or of an ops session (NAME) is open in the process
    PID, its agent-tmux.py: the note stays when a shutdown or a crash ends it, and
    the daemon then brings its agent back (README.md of bundle-ctl, "After a shutdown"). `adopted`
    is a window the daemon found with no note, opened before the notes: its close drops none."""
    WINDOWS.mkdir(parents=True, exist_ok=True)
    note = {"boot": get_boot(), "pid": pid, **({"adopted": True} if adopted else {})}
    fresh = WINDOWS / f".{name}.{pid}.new"
    fresh.write_text(json.dumps(note))
    fresh.replace(WINDOWS / f"{name}.json")


def read_window_note(path):
    """The note of a window, None when it is not one."""
    try:
        note = json.loads(read_bytes(path, MAX_NOTE) or b"")
    except ValueError:
        return None
    return note if isinstance(note, dict) and type(note.get("pid")) is int else None


def get_window_notes():
    """The note of each window, by its name: (name, path, note), the note None when unreadable."""
    return [(path.stem, path, read_window_note(path)) for path in sorted(WINDOWS.glob("*.json"))]


def get_holders(scripts=(b"agent-tmux.py",)):
    """The agent-tmux.py processes of the host, each with the bundle or the ops session (NAME) whose
    agent it holds. The tmux server of each has agent-tmux.py last, with no name after it. With
    WINDOW_SCRIPTS, the agent-terminator.py of a window opened before 2026-11-25 too."""
    holders = {}
    for path in pathlib.Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = path.read_bytes().split(b"\0")
        except OSError:
            continue
        found = [at for at, arg in enumerate(args) if arg.endswith(scripts)]
        if found and len(args) > found[0] + 1 and args[found[0] + 1]:
            if is_host_process(path.parent.name):
                holders[int(path.parent.name)] = args[found[0] + 1].decode(errors="replace")
    return holders


def get_tmux_socket(name, pid):
    """The socket of the tmux server of the agent-tmux.py process PID, which holds the agent of
    NAME. One per process, as a takeover starts a second one while the first still runs. NAME goes
    as a hash, as a socket path holds 107 bytes and a bundle name up to 100."""
    return TMUX / f"{hashlib.sha256(name.encode()).hexdigest()[:16]}.{pid}"


def get_holder_file(name, pid):
    """The file where agent-tmux.py keeps the title of its agent, the pid of its pane and whether
    a terminal is attached to it."""
    socket = get_tmux_socket(name, pid)
    return socket.with_name(f"{socket.name}.json")


def read_holder(name, pid):
    try:
        found = json.loads(read_bytes(get_holder_file(name, pid), MAX_NOTE) or b"")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def is_watched(name):
    """Whether Seb follows the agent of NAME in a terminal attached to its tmux."""
    return any(
        read_holder(name, pid).get("attached") is True
        for pid, held in get_holders().items()
        if held == name
    )


def drop_window_note(name, pid):
    """Drop the note of a window someone closed, unless a newer window of NAME wrote its own."""
    path = WINDOWS / f"{name}.json"
    note = read_window_note(path)
    if note and note["pid"] == pid:
        path.unlink(missing_ok=True)

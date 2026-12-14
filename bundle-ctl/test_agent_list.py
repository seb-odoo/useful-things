#!/usr/bin/env python3
"""What agent-list.py says of each row and of the queue, on .agent/ folders of its own, with a
stand-in for gi, as the ops container has no Gtk: python3 test_agent_list.py"""

import http.server
import importlib.util
import json
import os
import pathlib
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import types

FILTERS = [
    "❌ failed 0",
    "✅ finished 1",
    "✋ waiting 0",
    "⏳ running 1",
    "🚀 starting 0",
    "🔧 ops 1",
    "⏩ fw 1",
    "🤖 runbot 0",
    "🎯 task 0",
    "⭐ mine 1",
    "🧠 analysis 0",
    "📝 review 0",
]
FACETS = [
    (
        set(),
        {"fw"},
        None,
        ["❌ failed 0", "✅ finished 1", "✋ waiting 0", "⏳ running 0", "🚀 starting 0"],
    ),
    ({1}, set(), None, ["🔧 ops 0", "⏩ fw 1", "🤖 runbot 0", "🎯 task 0", "⭐ mine 0"]),
    ({1}, set(), {"mine"}, ["🔧 ops 0", "⏩ fw 1", "🤖 runbot 0", "🎯 task 0", "⭐ mine 1"]),
]
FILTERED = [
    (set(), set(), None, ["fw", "ops", "mine"]),
    ({1}, set(), None, ["fw"]),
    (set(), {"mine", "ops"}, None, ["ops", "mine"]),
    ({1, 3}, {"ops"}, None, ["ops"]),
    (set(), set(), set(), []),
    (set(), set(), {"mine"}, ["mine"]),
    ({1}, set(), {"mine"}, ["fw", "mine"]),
    ({3}, {"ops", "mine"}, {"fw", "mine"}, ["ops", "mine"]),
]
SEARCHED = [
    ("", set(), ["fw", "ops", "mine"], "✅ finished 1"),
    ("  Master-Y ", set(), ["mine"], "✅ finished 0"),
    ("odoo-dev: master-y", set(), ["mine"], "✅ finished 0"),
    ("master", {"fw"}, ["fw"], "✅ finished 1"),
    ("refac", set(), ["ops"], "⏳ running 1"),
    ("none", set(), [], "⭐ mine 0"),
]
MOVES = [
    (["a", "b", "c", "d"], 1, -1, ("b", 1)),
    (["a", "b", "c", "d"], 1, 1, ("b", 3)),
    (["b", "d"], 1, -1, ("d", 2)),
    (["b", "d"], 0, 1, ("b", 4)),
    (["b", "d"], 0, -1, None),
    (["b", "d"], 1, 1, None),
]
HERE = pathlib.Path(__file__).resolve().parent
MEMORY = {"available": 3.1, "room": 0.4, "short": True, "stall": 7, "swap": 9.0}
QUEUE = {
    "agents": 8,
    "max_agents": 15,
    "memory": dict(MEMORY, short=False),
    "queue": [{"bundle": "master-x--seb", "priority": 5, "queued": "14:02", "waits_for": "a slot"}],
}
AGENTS = [
    ("done", {"done": ("0", 720), "result.md": ("needs Seb: the test moved\n\nmore", 720)}, True,
     "done 12 min ago", "needs Seb: the test moved"),
    ("failed", {"done": ("failed", 30), "result.md": ("devcontainer up failed", 30)}, True,
     "failed 30 s ago", "devcontainer up failed"),
    ("waiting", {"waiting": ("", 300), "run.lock": ("", 900)}, False, "waiting for 5 min, shown", ""),
    ("running", {"run.lock": ("", 180)}, True, "running for 3 min", ""),
    ("starting", {}, True, "starting", ""),
    ("closed", {"done": ("0", 120), "result.md": ("pushed: c4d3b85\n\nmore", 120)}, True,
     "done 2 min ago", "Waiting for you: r+ on odoo#5"),
]
CLOSES = {"closed": "Waiting for you: r+ on odoo#5"}
ENDED = "claude ended with code 137"
AGO = time.time() - 300
IDLE = {"status": "idle", "statusUpdatedAt": AGO * 1e3}
OPS_INFOS = [
    (True, None, "", None, ("", "", 0.0)),
    (False, None, "", None, ("shown", "", 0.0)),
    (True, None, "Nothing left: merged", None, ("", "Nothing left: merged", 0.0)),
    (True, 3, "", {"status": "busy", "statusUpdatedAt": AGO * 1e3}, ("running for 5 min", "", AGO)),
    (True, 3, "", {"status": "waiting", "updatedAt": AGO * 1e3}, ("waiting for 5 min", "", AGO)),
    (True, 2, "", IDLE, ("waiting for 5 min", "", AGO)),
    (False, 1, "", IDLE, ("done 5 min ago, shown", "", AGO)),
]
RECORDS = {
    "a.json": {"sessionId": "S1", "startedAt": 1, "status": "idle"},
    "b.json": {"sessionId": "S1", "startedAt": 2, "status": "busy"},
    "c.json": {"startedAt": 3, "status": "busy"},
    "d.json": "{",
}
PROCESSES = {
    1: (0, 1.0, 100, ["/sbin/init"]),
    10: (1, 2.0, 1000, ["/x/native-binary/claude", "--session-id", "S1", "--model", "opus"]),
    11: (10, 0.5, 200, ["bash", "-c", "pytest"]),
    12: (11, 0.25, 50, ["python3"]),
    20: (1, 4.0, 3000, ["claude", "--resume", "S2"]),
    30: (1, 1.0, 10, ["podman", "exec", "ops", "claude", "--session-id", "S1"]),
}
QUEUED = [
    {"bundle": "master-r--seb", "resume": True, "task": "Continue from where you left off."},
    {"bundle": "master-n--seb", "resume": False, "task": "Fix the\n  test"},
    {"bundle": "master-c-fw--seb", "resume": True, "session": "S8", "task": "Go on with it"},
]
QUEUED_LINES = [
    ["queued", "⭐ mine", "master-r--seb", "0", "13:00", "a slot", "yes, go on",
     "Waiting for you: r+ on odoo#7"],
    ["queued", "⭐ mine", "master-n--seb", "0", "13:00", "a slot", "Fix the test", ""],
    ["queued", "⏩ fw", "master-c-fw--seb", "0", "13:00", "a slot", "Go on with it",
     "pushed: abc"],
]
TRANSCRIPTS = {
    "S9": [
        {"type": "user", "origin": {"kind": "human"}, "message": {"content": (
            "Nothing of this bundle is checked out yet: /workspace holds no worktree.\n\n"
            "Rebase on master"
        )}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Force push?"}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}},
        {"type": "user", "origin": {"kind": "human"}, "message": {"content": [
            {"type": "text", "text": "yes, go\n on"},
        ]}},
        {"type": "user", "isMeta": True, "message": {"content": "Stop hook feedback: x"}},
        {"type": "user", "origin": {"kind": "task-notification"}, "message": {"content": "<t>"}},
        {"type": "user", "message": {"content": "[Request interrupted by user]"}},
        {"type": "user", "origin": {"kind": "human"}, "message": {"content": (
            "Continue from where you left off.\n\nSeb closed your window"
        )}},
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "Rebased.\n\n**Waiting for you:** r+ on odoo#7"},
        ]}},
    ],
    "S8": [
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "pushed: abc\n\nmore"},
        ]}},
    ],
}
TERMINATOR = """\
import subprocess
child = subprocess.Popen(["sleep", "30"])
print(child.pid, flush=True)
child.wait()
"""
TITLES = [
    ("✅ ⏩ master-x--seb (fw)", "fw"),
    ("⏳ 🔧 Refactor (ops)", "ops"),
    ("⭐ master-y--seb (mine)", "mine"),
]
NAMES = ["master-x--seb", "Refactor", "master-y--seb"]
TABS = [
    ([], ""),
    ([{"title": "🚀 master-x--seb", "finished": None}], "🚀"),
    (
        [
            {"title": "🚀 master-x--seb", "finished": "PR opened"},
            {"title": "👀 master-x--seb", "finished": "PR merged"},
        ],
        "🚀👀 PR merged, PR opened",
    ),
    (
        [
            {"title": "🚀 master-x--seb", "finished": "PR opened"},
            {"title": "💬 master-x--seb", "finished": None},
        ],
        "🚀💬",
    ),
]
HELPER_GROUPS = [
    {"bundle": "master-x--seb", "finished": None, "title": "🚀 master-x--seb"},
    {"bundle": None, "finished": None, "title": "Reading"},
]
USAGE_FIRST = {"master-x--seb": (None, 2 * 1024**3), "0x2": (None, 1250)}
USAGE_NEXT = {"master-x--seb": (50.0, 2 * 1024**3), "0x2": (0.0, 1250)}


def load_list():
    gi = types.ModuleType("gi")
    gi.require_version = lambda name, version: None
    repository = types.ModuleType("gi.repository")
    repository.Gtk = types.SimpleNamespace(Application=object)
    repository.Gdk = repository.GdkX11 = repository.Gio = repository.GLib = repository.Pango = None
    gi.repository = repository
    sys.modules.update({"gi": gi, "gi.repository": repository})
    spec = importlib.util.spec_from_file_location("agent_list", HERE / "agent-list.py")
    agent_list = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent_list)
    return agent_list


def check_filters(agent_list):
    picker = agent_list.picker
    rows = [
        picker.Row(None, picker.get_rank(title), title, key, key, True) for title, key in TITLES
    ]
    failures = []
    if (found := agent_list.get_filters(rows, set(), set())) != FILTERS:
        failures.append(f"filters {found!r}, expected {FILTERS!r}")
    for ranks, kinds, owned, expected in FACETS:
        found = agent_list.get_filters(rows, ranks, kinds, "", owned)
        if expected not in (found[:5], found[5:10]):
            failures.append(f"filters while {ranks}, {kinds} and {owned} are pressed: {found!r}")
    for ranks, kinds, owned, expected in FILTERED:
        found = [row.key for row in rows if agent_list.is_kept(row, ranks, kinds, "", owned)]
        if found != expected:
            failures.append(f"rows kept by {ranks}, {kinds}, {owned}: {found!r}, not {expected!r}")
    for search, kinds, expected, label in SEARCHED:
        found = [row.key for row in rows if agent_list.is_kept(row, set(), kinds, search)]
        labels = agent_list.get_filters(rows, set(), kinds, search)
        if found != expected or label not in labels:
            failures.append(f"search {search!r}, {kinds}: {found!r} and {labels!r}")
    if (found := [agent_list.get_name(row) for row in rows]) != NAMES:
        failures.append(f"names {found!r}, expected {NAMES!r}")
    titles = [agent_list.get_window_title(rows), agent_list.get_window_title(rows[1:])]
    if titles != ["Agent list (1)", "Agent list"]:
        failures.append(f"window titles {titles!r}, expected the finished one counted")
    title = f"{picker.LOADING} {TITLES[0][0]}"
    row = picker.Row(None, picker.get_rank(TITLES[0][0]), title, "master-x--seb", "0x1", True)
    if (found := agent_list.get_name(row)) != f"{picker.LOADING} master-x--seb":
        failures.append(f"name while VS Code opens {found!r}")
    return failures


def check_ask(agent_list):
    """The answer of the daemon to a request, and the error it gives, on a socket of its own."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            code, answer = (200, {"got": body}) if body.get("bundle") else (400, {"error": "no"})
            data = json.dumps(answer).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        def get_request(self):
            request, _address = super().get_request()
            return request, ("bundle-ctl", 0)

    failures = []
    with tempfile.TemporaryDirectory() as root:
        path = pathlib.Path(root, "ctl.sock")
        server = Server(str(path), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        agent_list.bctl.SOCKETS = (path,)
        for body, expected in (
            ({"bundle": "a"}, {"got": {"bundle": "a"}}),
            ({}, {"error": "400 no"}),
        ):
            if (found := agent_list.ask("POST", "/move", body)) != expected:
                failures.append(f"ask {body!r}: {found!r}, expected {expected!r}")
        server.shutdown()
        server.server_close()
    agent_list.bctl.SOCKETS = (pathlib.Path(root, "gone.sock"),)
    if (found := agent_list.ask("GET", "/queue")) != {"error": "bundle-ctl does not answer"}:
        failures.append(f"ask with no daemon: {found!r}")
    return failures


def check_tabs(agent_list):
    """The Tabs column, then the groups by bundle and an answer of a helper on a socket of its
    own, and none once it is gone."""
    failures = []
    for groups, expected in TABS:
        if (found := agent_list.get_tabs(groups)) != expected:
            failures.append(f"tabs of {groups!r}: {found!r}, expected {expected!r}")

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            request = json.loads(self.rfile.readline())
            answer = {"groups": HELPER_GROUPS} if request["op"] == "groups" else {"got": request}
            self.wfile.write(json.dumps(answer).encode() + b"\n")

    tab_groups = agent_list.tab_groups
    with tempfile.TemporaryDirectory() as root:
        tab_groups.SOCKET = pathlib.Path(root, "host.sock")
        server = socketserver.ThreadingUnixStreamServer(str(tab_groups.SOCKET), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        close = {"op": "close", "bundle": "master-x--seb"}
        found = [tab_groups.get_groups(), tab_groups.ask(close)]
        expected = [{"master-x--seb": HELPER_GROUPS[:1]}, {"got": close}]
        if found != expected:
            failures.append(f"helper answers {found!r}, expected {expected!r}")
        server.shutdown()
        server.server_close()
        tab_groups.SOCKET.unlink()
        if (found := [tab_groups.get_groups(), tab_groups.ask({"op": "show"})]) != [{}, None]:
            failures.append(f"with no helper: {found!r}")
    return failures


def check_queue(agent_list):
    """The columns of queued tasks: a session queued again as it was, a new task whose bundle has
    a row, a session named by its task; then the last prompt of a bundle not built yet."""
    failures = []
    os.environ["BUNDLE_SUFFIX"] = "--seb"
    with tempfile.TemporaryDirectory() as root:
        projects = pathlib.Path(root, "projects")
        (projects / "-workspace").mkdir(parents=True)
        for session, entries in TRANSCRIPTS.items():
            lines = [json.dumps(entry, separators=(",", ":")) for entry in entries]
            (projects / "-workspace" / f"{session}.jsonl").write_text("\n".join(lines) + "\n")
        agent_list.picker.load_title().PROJECTS = projects
        agent_list.get_agent_folder = lambda name: pathlib.Path(root, name, ".agent")
        pathlib.Path(root, "master-r--seb", ".agent").mkdir(parents=True)
        pathlib.Path(root, "master-r--seb", ".agent", "session").write_text("S9\n")
        queue = [dict(item, priority=0, queued="13:00", waits_for="a slot") for item in QUEUED]
        agent_list.ask = lambda method, path: dict(QUEUE, queue=queue)
        title = "⏳ ⭐ master-n--seb (mine)"
        rows = [agent_list.picker.Row(None, 3, title, "master-n--seb", "0x5", True)]
        answer = agent_list.read_queue()
        lines = agent_list.describe_queue(answer, rows)[1]
        for found, expected in zip(lines, QUEUED_LINES):
            if found != expected:
                failures.append(f"queued {found!r}, expected {expected!r}")
        names = [item["name"] for item in answer["queue"]]
        if names != [item["bundle"] for item in QUEUED]:
            failures.append(f"names of the queued tasks: {names!r}")
        path = projects / "-workspace" / "S7.jsonl"
        path.write_text(json.dumps(TRANSCRIPTS["S9"][0], separators=(",", ":")) + "\n")
        if (found := agent_list.get_last_prompt(path)) != "Rebase on master":
            failures.append(f"prompt of a bundle not built yet: {found!r}")
        with path.open("a") as file:
            file.write('{"type":"user","message":' + "[" * 100000 + "]" * 100000 + "}\n")
            file.write('{"type":"user","message":{"content":7}}\n')
        try:
            found = agent_list.get_last_prompt(path)
        except Exception as error:  # noqa: BLE001
            found = type(error).__name__
        if found != "Rebase on master":
            failures.append(f"prompt after a line nested too deep and a bad content: {found!r}")
        answers = [agent_list.read_answer(session, "b") for session in ("S9", "S8", "S0", None)]
        if answers != ["Waiting for you: r+ on odoo#7", "pushed: abc", "", ""]:
            failures.append(f"answers {answers!r}: a close line, else the first line")
    return failures


def check_records(agent_list):
    """The newest record of each session of a container, the broken ones and those with no
    session aside."""
    agents = sys.modules["agents"]
    kept = agents.CLAUDE_CONFIG_CONTAINER
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root, "ops", "sessions")
        folder.mkdir(parents=True)
        for name, record in RECORDS.items():
            (folder / name).write_text(record if isinstance(record, str) else json.dumps(record))
        agents.CLAUDE_CONFIG_CONTAINER = root
        try:
            found = agent_list.get_session_records("ops")
            status = agents.get_session_status("ops", "S1")
            older = agents.get_session_status("ops", "S1", 3)
        finally:
            agents.CLAUDE_CONFIG_CONTAINER = kept
    if found != {"S1": RECORDS["b.json"]} or status != "busy":
        return [f"records {found!r}, status {status!r}: the newest record of S1 alone"]
    if older is not None:
        return [f"status {older!r} of a claude started before: none"]
    return []


def check_reads(agent_list):
    """What a cgroup, a process tree and the holder of an agent read as, on files and processes of
    their own."""
    failures = []
    for session, expected in (("S1", (2.75, 1250)), ("S2", (4.0, 3000)), ("S3", None)):
        if (found := agent_list.read_tree(PROCESSES, session)) != expected:
            failures.append(f"tree of {session}: {found!r}, expected {expected!r}")
    with tempfile.TemporaryDirectory() as root:
        cgroup = pathlib.Path(root)
        (cgroup / "cpu.stat").write_text("usage_usec 2500000\nuser_usec 2000000\n")
        (cgroup / "memory.current").write_text("6000\n")
        (cgroup / "memory.stat").write_text("anon 1000\nfile 5000\nshmem 300\n")
        if (found := agent_list.read_cgroup(cgroup)) != (2.5, 1300):
            failures.append(f"cgroup {found!r}, expected (2.5, 1300)")
        if (found := agent_list.read_cgroup(cgroup / "gone")) is not None:
            failures.append(f"cgroup gone: {found!r}")
        script = pathlib.Path(root, "agent-tmux.py")
        script.write_text(TERMINATOR)
        command = [sys.executable, script, "ops-S1"]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
        try:
            process.stdout.readline()
            agent_list.picker.holders["at"] = float("-inf")
            if (found := agent_list.picker.get_holder(f"tmux:{process.pid}")) != (process.pid, "ops-S1"):
                failures.append(f"holder {found!r}, expected {(process.pid, 'ops-S1')!r}")
            if (found := agent_list.picker.get_holder(f"tmux:{os.getpid()}")) is not None:
                failures.append(f"holder of another process: {found!r}")
        finally:
            process.kill()
            process.wait()
    return failures


def check_usage(agent_list):
    """The CPU and RAM of a bundle row and of an ops row over two reads 5 seconds apart, then the
    disk of the bundle, measured once."""
    clock = [100.0]
    cgroups = [(10.0, 2 * 1024**3), (12.5, 2 * 1024**3)]
    agent_list.picker.get_holder = lambda window: (5, "ops-S1") if window == "0x2" else None
    agent_list.get_worktree_bundle_folder = lambda name: f"/bundles/{name}"
    agent_list.read_cgroup = lambda path: cgroups.pop(0)
    agent_list.read_processes = lambda: PROCESSES
    agent_list.picker.read_window_pids = lambda: {"0x2": "77"}
    agent_list.time = types.SimpleNamespace(monotonic=lambda: clock[0], time=time.time)
    usage = agent_list.Usage()
    usage.get_containers = lambda: {"/bundles/master-x--seb": "cgroup"}
    usage.keys = [("master-x--seb", "0x1"), ("0x2", "0x2")]
    failures = []
    for expected in (USAGE_FIRST, USAGE_NEXT):
        if (found := usage.read()) != expected:
            failures.append(f"usage {found!r}, expected {expected!r}")
        clock[0] += 5
    commands = []

    def run(command, **_kwargs):
        commands.append(command)
        return types.SimpleNamespace(stdout=f"{2 * 1024**2}\t{command[-1]}\n")

    agent_list.subprocess = types.SimpleNamespace(run=run)
    disks = [usage.read_disks(), usage.read_disks()]
    expected = [{"master-x--seb": 2 * 1024**3}] * 2, [["du", "-s", "-k", "/bundles/master-x--seb"]]
    if (disks, commands) != expected:
        failures.append(f"disks {disks!r} by {commands!r}, expected {expected!r}")
    return failures


def check_pick(agent_list):
    """A row asked by --select: an ops agent window by its session, a row that shows later, and
    none after PICK_TIME."""
    failures, selected, shown = [], [], {"0x4", "master-x--seb"}
    agents = agent_list.Agents.__new__(agent_list.Agents)
    agents.select = lambda key: selected.append(key) or key in shown
    row = agent_list.picker.Row(None, 0, "🔧 Refactor (ops)", "0x4", "0x4", True)
    agents.agents_read = [(row, ("", "", 0.0, "", "s1"))]
    agents.pick("ops-s1")
    if selected != ["0x4"] or agents.target is not None:
        failures.append(f"pick of an ops session selected {selected!r}, left {agents.target!r}")
    agents.pick("hok:g12")
    shown.add("hok:g12")
    agents.select_target()
    if selected[1:] != ["hok:g12", "hok:g12"] or agents.target is not None:
        failures.append(f"pick of a row that shows later selected {selected!r}")
    agents.pick("gone")
    agents.target = ("gone", 0.0)
    agents.select_target()
    if agents.target is not None:
        failures.append(f"pick still waits after PICK_TIME: {agents.target!r}")
    return failures


def check_tree(agent_list):
    """The rows another window adds under the agents and after them, the session of each agent,
    and the start of hok, with scripts that stand for it."""
    failures = []
    child = agent_list.Child("hok:7", "🔑 waits", "HOST", "7  deploy", "2 min", "", 50.0)
    line = agent_list.get_child_line(child)
    columns = ["🔑 waits", "HOST", "7  deploy", "2 min", "", "", "", "", ""]
    if line[:12] != [*columns, "hok:7", "", "7  deploy"] or line[14:] != [50.0, -1.0, -1.0, -1.0]:
        failures.append(f"child line {line!r}")
    lines = [["a"] * 9 + ["master-x--seb"], ["b"] * 9 + ["0x4"]]
    group = child._replace(key="hok group:host", state="", name="the host")
    tree = agent_list.get_tree(lines, {"0x4": [child]}, [(group, [child])])
    key = agent_list.KEY
    shape = [(line[key], [kid[key] for kid, _none in kids]) for line, kids in tree]
    if shape != [("master-x--seb", []), ("0x4", ["hok:7"]), ("hok group:host", ["hok:7"])]:
        failures.append(f"tree {shape!r}")
    if tree[2][0][12] != 2 or tree[1][1][0][1] != []:
        failures.append(f"a group sorts after the agents, a child has no rows: {tree!r}")
    ops = group._replace(key="hok group:ops S1", kind="🔧 ops", name="Refactor")
    groups = [(group, [child]), (ops, [child])]
    kept = [
        agent_list.keep_groups(keys, {"0x4": [child]}, groups, shown, search, kinds)
        for keys, shown, search, kinds in (
            (["master-x--seb", "0x4"], True, "", set()),
            (["master-x--seb", "0x4"], False, "", set()),
            (["master-x--seb"], True, "Host", set()),
            (["master-x--seb", "0x4"], True, "x--seb", set()),
            (["master-x--seb"], True, "", {"ops"}),
            (["master-x--seb"], False, "", {"ops", "fw"}),
            (["master-x--seb", "0x4"], True, "", {"fw"}),
        )
    ]
    shape = [([kid.key for kid, _kids in groups], count) for groups, count in kept]
    both = ["hok group:host", "hok group:ops S1"]
    expected = [
        (both, 3),
        ([], 3),
        (["hok group:host"], 1),
        ([], 1),
        (["hok group:ops S1"], 1),
        ([], 1),
        ([], 1),
    ]
    if shape != expected:
        failures.append(f"groups kept by the buttons and the search, the number of hok: {shape!r}")
    picker = agent_list.picker
    rows = [
        picker.Row(0, 0, "x", "master-x--seb", "0x1", True),
        picker.Row(1, 0, "y", "0x4", "0x4", True),
    ]
    read = (picker.get_rows, picker.get_windows, picker.read_window_pids, picker.get_session)
    picker.get_rows, picker.get_windows = lambda windows, shown: rows, lambda: None
    picker.read_window_pids = lambda: {"0x4": "40"}
    picker.get_session = lambda row, pids: f"S-{row.key}-{pids.get(row.window, '')}"
    groups, agent_list.tab_groups.get_groups = agent_list.tab_groups.get_groups, dict
    records = agent_list.get_session_records
    busy = {"status": "busy", "statusUpdatedAt": AGO * 1000}
    agent_list.get_session_records = lambda container: {"S-0x4-40": busy}
    try:
        agents = agent_list.read_agents()
    finally:
        picker.get_rows, picker.get_windows, picker.read_window_pids, picker.get_session = read
        agent_list.tab_groups.get_groups = groups
        agent_list.get_session_records = records
    sessions = [info[-1] for _row, info in agents]
    if sessions != ["S-master-x--seb-", "S-0x4-40"]:
        failures.append(f"sessions {sessions!r}")
    if (found := agents[1][1][0]) != "running for 5 min":
        failures.append(f"state of the ops row from the record of its session: {found!r}")
    kept = (agent_list.HOK, agent_list.START, agent_list.subprocess)
    starts = ((None, False), ("exit(1)", False), ("", True), ("import time; time.sleep(2)", True))
    with tempfile.TemporaryDirectory() as root:
        agent_list.HOK, agent_list.START = pathlib.Path(root, "hokwin.py"), 0.5
        agent_list.subprocess = subprocess
        for script, expected in starts:
            if script is not None:
                agent_list.HOK.write_text(script)
            if (found := agent_list.open_hok()) != expected:
                failures.append(f"hok that runs {script!r}: {found!r}, expected {expected!r}")
        agent_list.HOK.write_text("")
        agent_list.DECK_WINDOW = str(pathlib.Path(root, "deck-window"))
        for deck, expected in (("exit 0", ["deck"]), ("exit 1", ["deck", "hok"])):
            started = []
            pathlib.Path(agent_list.DECK_WINDOW).write_text(f"#!/bin/sh\n{deck}\n")
            pathlib.Path(agent_list.DECK_WINDOW).chmod(0o755)
            opening = agent_list.open_window
            agent_list.open_window = lambda command, opening=opening, started=started: (
                started.append("deck" if command[0] == agent_list.DECK_WINDOW else "hok")
                or opening(command)
            )
            agent_list.open_hok()
            agent_list.open_window = opening
            if started != expected:
                failures.append(f"deck-window that runs {deck!r} opened {started}")
        agent_list.DECK_WINDOW = None
    agent_list.HOK, agent_list.START, agent_list.subprocess = kept
    return failures


def check_hok_wait(agent_list):
    """An agent whose running call waits for Seb's answer in hok waits since that call, not runs:
    a bundle row while its mark is ✋, an ops row from the record of its busy session."""
    failures = []
    title = agent_list.picker.load_title()
    kept = title.PROJECTS, agent_list.get_agent_folder
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - 600))
    call = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "hok-answer g3"}}
    entry = {"type": "assistant", "message": {"content": [call]}, "timestamp": stamp}
    with tempfile.TemporaryDirectory() as root:
        title.PROJECTS = pathlib.Path(root, "projects")
        (title.PROJECTS / "-workspace").mkdir(parents=True)
        (title.PROJECTS / "-workspace" / "H1.jsonl").write_text(f"{json.dumps(entry)}\n")
        agent_list.get_agent_folder = lambda name: pathlib.Path(root, name, ".agent")
        folder = pathlib.Path(root, "master-h--seb", ".agent")
        folder.mkdir(parents=True)
        (folder / "run.lock").write_text("")
        (folder / "session").write_text("H1\n")
        record = {"status": "busy", "sessionId": "H1", "statusUpdatedAt": AGO * 1e3}
        cases = [
            (agent_list.picker.Row(None, 2, "✋ master-h--seb", "master-h--seb", "0x01", True), None),
            (agent_list.picker.Row(None, 3, "⏳ 🔧 Refactor (ops)", "0x0b", "0x0b", True), record),
        ]
        for row, record in cases:
            found = agent_list.get_info(row, "", record)
            if found[0] != "waiting for 10 min" or abs(found[2] - (time.time() - 600)) > 60:
                failures.append(f"row {row.key} waiting on hok: {found!r}")
    title.PROJECTS, agent_list.get_agent_folder = kept
    return failures


def check_turn_end(agent_list):
    """A bundle row whose task run ended shows the end of the last turn of its session when that
    came later, whatever typed its prompt, with that turn's close line; the end of the task run
    when it came last, and when the transcript is missing, unreadable or in a turn."""
    failures = []
    title = agent_list.picker.load_title()
    kept = title.PROJECTS, agent_list.get_agent_folder

    def entry(kind, content, age):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - age))
        return json.dumps({"type": kind, "message": {"content": content}, "timestamp": stamp})

    def answer(text, age):
        return entry("assistant", [{"type": "text", "text": text}], age)

    task = [entry("user", "Fix the error", 7200), answer("Done.\n\nNothing left: pushed", 7000)]
    prompt = [entry("user", "Go on", 900), answer("Asked.\n\nWaiting for you: example", 600)]
    event = [entry("user", "hok event: card t2 said yes", 900), answer("Nothing left: ok", 600)]
    call = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}
    running = [*prompt, entry("user", "Go on", 120), entry("assistant", [call], 100)]
    cases = [
        ("prompt turn after the task", "done", 3600, task + prompt, "done 10 min ago", 600),
        ("event typed after the task", "done", 3600, task + event, "done 10 min ago", 600),
        ("turn after a failed task", "failed", 3600, task + prompt, "done 10 min ago", 600),
        ("task after the last turn", "done", 300, task + prompt, "done 5 min ago", 300),
        ("no transcript", "done", 3600, None, "done 60 min ago", 3600),
        ("unreadable transcript", "done", 3600, ["{not json", "[]"], "done 60 min ago", 3600),
        ("answer with no time", "done", 3600, ['{"type": "assistant"}'], "done 60 min ago", 3600),
        ("turn running", "done", 3600, running, "done 60 min ago", 3600),
    ]
    with tempfile.TemporaryDirectory() as root:
        title.PROJECTS = pathlib.Path(root, "projects")
        (title.PROJECTS / "-workspace").mkdir(parents=True)
        agent_list.get_agent_folder = lambda name: pathlib.Path(root, name, ".agent")
        for number, (name, done, age, lines, expected, since) in enumerate(cases):
            bundle, session = f"master-t{number}--seb", f"T{number}"
            folder = agent_list.get_agent_folder(bundle)
            folder.mkdir(parents=True)
            (folder / "done").write_text(done)
            os.utime(folder / "done", (time.time() - age,) * 2)
            (folder / "session").write_text(f"{session}\n")
            if lines is not None:
                path = title.PROJECTS / "-workspace" / f"{session}.jsonl"
                path.write_text("".join(f"{line}\n" for line in lines))
            close = agent_list.read_answer(session, bundle)
            row = agent_list.picker.Row(None, 1, bundle, bundle, "0x01", True)
            found = agent_list.get_info(row, close)
            if found[0] != expected or abs(found[2] - (time.time() - since)) > 5:
                failures.append(f"{name}: {found!r}, expected {expected!r}")
        close = agent_list.read_answer("T0", "master-t0--seb")
        if close != "Waiting for you: example":
            failures.append(f"close line of the prompt turn after the task: {close!r}")
    title.PROJECTS, agent_list.get_agent_folder = kept
    return failures


def check_pause(agent_list):
    """A row whose window the daemon closes once its turn ended says why after its state: Pause,
    Back to queue, or a close with no task to go on; an ops row by the session of its record."""
    failures = []
    kept = agent_list.get_agent_folder, agent_list.read_state
    queue = [
        {"bundle": "master-p--seb", "paused": True, "resume": True},
        {"bundle": "master-q--seb", "resume": True},
        {"bundle": "master-c--seb", "paused": True},
        {"bundle": "ops-S2", "paused": True, "resume": True},
    ]
    agent_list.read_state = lambda: {"launches": {}, "queue": queue}
    busy = {"status": "busy", "sessionId": "S2", "statusUpdatedAt": AGO * 1e3}
    cases = [
        ("master-p--seb", "pause", None, "running for 5 min, pausing"),
        ("master-q--seb", "pause", None, "running for 5 min, back to queue"),
        ("master-c--seb", "pause", None, "running for 5 min, closing"),
        ("master-n--seb", "", None, "running for 5 min"),
        ("0x0b", "pause", busy, "running for 5 min, pausing"),
        ("0x0b", "", busy, "running for 5 min"),
        ("master-r--seb", "remote-ending", None, "running for 5 min, stopping for 40 s"),
        ("master-m--seb", "remote-moving", None, "running for 5 min, moving"),
    ]
    with tempfile.TemporaryDirectory() as root:
        agent_list.get_agent_folder = lambda name: pathlib.Path(root, name, ".agent")
        for key, pause, record, expected in cases:
            folder = agent_list.get_agent_folder("ops-S2" if record else key)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "run.lock").write_text("")
            os.utime(folder / "run.lock", (AGO,) * 2)
            (folder / "pause").unlink(missing_ok=True)
            if pause:
                (folder / pause).write_text(f"{time.time() + 120}\n")
                os.utime(folder / pause, (time.time() - 40,) * 2)
            row = agent_list.picker.Row(None, 3, key, key, "0x0b" if record else "0x01", True)
            if (found := agent_list.get_info(row, "", record)[0]) != expected:
                failures.append(f"row {key} with pause {pause!r}: {found!r}, expected {expected!r}")
    agent_list.get_agent_folder, agent_list.read_state = kept
    return failures


def main():
    failures = []
    agent_list = load_list()
    with tempfile.TemporaryDirectory() as root:
        agent_list.get_agent_folder = lambda name: pathlib.Path(root, name, ".agent")
        for name, files, minimized, state, answer in AGENTS:
            folder = pathlib.Path(root, name, ".agent")
            folder.mkdir(parents=True)
            for file, (text, age) in files.items():
                (folder / file).write_text(text)
                os.utime(folder / file, (time.time() - age,) * 2)
            rank = len(agent_list.picker.MARKS)
            row = agent_list.picker.Row(None, rank, name, name, "0x01", minimized)
            found = agent_list.get_info(row, CLOSES.get(name, ""))
            ages = [files[file][1] for file in ("done", "waiting", "run.lock") if file in files]
            since = time.time() - ages[0] if ages else 0.0
            if found[:2] != (state, answer) or abs(found[2] - since) > 5:
                failures.append(f"{name}: {found!r}, expected {(state, answer, since)!r}")
        row = agent_list.picker.Row(None, 0, "running", "running", "0x01", True, ENDED)
        if (found := agent_list.get_info(row, "")[0]) != ENDED:
            failures.append(f"bundle whose claude ended on an error: {found!r}")
    row = agent_list.picker.Row(None, 0, "🔧 Refactor (ops)", "0x0b", "0x0b", False, ENDED)
    if (found := agent_list.get_info(row, "")[0]) != f"{ENDED}, shown":
        failures.append(f"ops row whose claude ended on an error: {found!r}")
    for minimized, rank, close, record, expected in OPS_INFOS:
        row = agent_list.picker.Row(None, rank, "🔧 Refactor (ops)", "0x0b", "0x0b", minimized)
        found = agent_list.get_info(row, close, record)
        if found[:2] != expected[:2] or abs(found[2] - expected[2]) > 5:
            failures.append(f"ops row {minimized, rank, record}: {found!r}, expected {expected!r}")
    queue = (
        "8/15 agents at work in a terminal, 1 queued",
        [["queued", "", "master-x--seb", "5", "14:02", "a slot", "", ""]],
    )
    if (found := agent_list.describe_queue(QUEUE)) != queue:
        failures.append(f"queue {found!r}, expected {queue!r}")
    head = agent_list.describe_queue(dict(QUEUE, memory=MEMORY))[0]
    if "; the host is short of memory: 3.1 GB available" not in head:
        failures.append(f"queue while the host is short of memory: {head!r}")
    if (found := agent_list.describe_queue(None)) != ("bundle-ctl does not answer", []):
        failures.append(f"queue with no daemon: {found!r}")
    for flag, state in (("forced", "over the cap"), ("paused", "paused")):
        flagged = dict(QUEUE, queue=[dict(QUEUE["queue"][0], **{flag: True})])
        if (found := agent_list.describe_queue(flagged)[1][0][:6:5]) != [state, "a slot"]:
            failures.append(f"{flag} task: {found!r}")
    stuck = dict(QUEUE, queue=[dict(QUEUE["queue"][0], stuck="13:40")])
    if (found := agent_list.describe_queue(stuck)[1][0][5]) != "stuck since 13:40: a slot":
        failures.append(f"stuck task: {found!r}")
    searched = [agent_list.describe_queue(QUEUE, search=text) for text in ("X--S", "master-y")]
    if searched != [queue, (queue[0], [])]:
        failures.append(f"queue searched {searched!r}, expected the task of master-x--seb alone")
    ops = dict(QUEUE, queue=[{"bundle": "ops-1f2e", "priority": 5, "title": "🔧 Refactor (ops)"}])
    found = [len(agent_list.describe_queue(ops, search=text)[1]) for text in ("refac", "1F2E", "x")]
    if found != [1, 1, 0]:
        failures.append(f"ops task searched by its title, its session, other: {found!r}")
    answer = {"queue": [{"bundle": bundle} for bundle in "abcd"]}
    for bundles, at, step, expected in MOVES:
        if (found := agent_list.get_move(answer, bundles, at, step)) != expected:
            failures.append(f"move {step} of {bundles[at]} in {bundles}: {found!r}")
    failures += check_filters(agent_list) + check_reads(agent_list) + check_usage(agent_list)
    failures += check_ask(agent_list) + check_queue(agent_list) + check_tabs(agent_list)
    failures += check_tree(agent_list) + check_pick(agent_list) + check_records(agent_list)
    failures += check_hok_wait(agent_list) + check_pause(agent_list) + check_turn_end(agent_list)
    for line in failures:
        print(line)
    cases = len(AGENTS) + len(OPS_INFOS) + 4 + 1 + len(FACETS) + len(FILTERED) + 2 + 7 + 3 + 3
    cases += len(QUEUED_LINES) + 1 + 2 + len(SEARCHED) + 1 + len(MOVES) + len(TABS) + 2 + 9 + 3
    cases += 1 + 1 + 1 + 2 + 6 + 1 + 8 + 1
    print(f"{cases - len(failures)}/{cases} cases as expected")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

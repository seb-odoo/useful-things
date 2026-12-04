#!/usr/bin/env python3
"""The run queue, without the daemon: what the hook takes for a heavy command, the order runs
start in, and real `bctl run` clients on a socket of their own: python3 test_runs.py
"""

import importlib.util
import io
import json
import math
import os
import pathlib
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import redirect_stdout
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import daemon
import runs

ENGINE = "./dist/engine-linux-amd64 --server http://localhost:8471"
ODOO = "/home/seb/virtualenvs/odoo20/bin/python odoo-bin -d x"

KINDS = [
    ("cd /workspace/o-sfu && cargo nextest run -p o-sfu-core route_table", ("cargo", 1)),
    ("cargo +1.95.0 test --locked -p o-sfu-core 2>&1 | tail -20", ("cargo", 1)),
    ("cargo --color never -C crates/core t", ("cargo", 1)),
    ("ls; cargo build --release && ./odoo-bin -d x --test-tags /mail", ("cargo", 1)),
    ("cargo metadata --format-version 1 | jq .", ("other", 1)),
    ("cargo tree -p o-sfu-core; cargo fmt --check", None),
    ("cargo nextest run --help", None),
    ("cargo --config build.jobs=2 --version", None),
    (f"cd /workspace/odoo && nice -n 19 {ODOO} --test-tags /mail", ("odoo", 1)),
    (f'db="$(git branch --show-current)-claude" && {ODOO} -i mail', ("odoo", 1)),
    ("timeout 590 python3 odoo-bin -d $(testdb) --test-enable --stop-after-init", ("odoo", 1)),
    ("createdb x && ./odoo-bin -d x \\\n  --init=mail > log 2>&1; echo $?", ("odoo", 1)),
    ("ott /mail:TestUi", ("odoo", 1)),
    ("odoo-bin et --stop-after-init -i mail", ("odoo", 1)),
    (f"nohup nice -n 10 {ODOO} --http-port=8137 > s.log 2>&1 &", ("server", 1)),
    ("obet", ("server", 1)),
    ("N=200 nice -n 19 python3 ./odoo-bin shell -d x < probe.py | grep PROBE", ("shell", 1)),
    (f"cd engine && nice -n 19 {ENGINE} --suite-names '@mail' --workers 2 > run", ("hoot", 2)),
    (f"{ENGINE} --test 'a test; with && operators' --flaky-check 5 --workers=1", ("hoot", 1)),
    (f"{ENGINE} --suite-names '@web'", ("hoot", 4)),
    (f"{ENGINE} --debug --workers 3 --test x", ("hoot", 1)),
    ("twc --once -m '@mail'", ("hoot", 4)),
    ("node /home/seb/repo/TestWarden/release/test-warden.cjs --once --workers 3", ("hoot", 3)),
    (f"for i in 1 2 3; do {ENGINE} --test x --workers 1; done", ("hoot", 1)),
    (f"{ODOO} & sleep 20; {ENGINE} --workers 2; kill %1", ("hoot", 2)),
    (f"bash -c '{ODOO} --test-tags /mail'", ("odoo", 1)),
    (f'S=/tmp/x; E="nice -n 19 {ENGINE} --workers 2"; $E --test x > $S/a', ("hoot", 2)),
    (f'W=2; E="nice -n 19 {ENGINE} --workers $W"; $E --test x', ("hoot", 2)),
    ("S={folder}; bash $S/battery.sh 8331 tag", ("hoot", 3)),
    ("cd {folder} && ./battery.sh", ("hoot", 3)),
    ("bash ~/battery.sh 8331 tag 2>&1 | tail -20", ("hoot", 3)),
    ("bash $HOME/battery.sh", ("hoot", 3)),
    ("bash ~/battery.sh -s 8331", ("hoot", 3)),
    ("bash {folder}/missing.sh", ("other", 1)),
    ("python3 ./odoo-bin -d \"it's --test-tags /mail", ("odoo", 1)),
    ("pkill -f odoo-bin; ps aux | grep odoo-bin; pgrep -af 'odoo-bin|engine-linux-amd64'", None),
    ("kill $(pgrep -f odoo-bin)", None),
    ("python3 odoo-bin --help | grep -E 'with-demo'", None),
    ("./odoo-bin scaffold my_module addons", ("other", 1)),
    ("git log --oneline -3 -- odoo-bin && cat odoo-bin | head", ("other", 1)),
    ("echo 'then run ./odoo-bin -d x --test-tags /mail'", None),
    ("python3 - <<'EOF'\nimport json\nprint(json.dumps({'odoo-bin': 1}))\nEOF", ("other", 1)),
    ("cat > /tmp/x.sh <<'EOF'\n./odoo-bin -d db --test-tags /mail --stop-after-init\nEOF", None),
    ("cat <<EOF >{folder}/w.sh\n# don't\n./odoo-bin -d db --test-tags /mail\nEOF\necho ok", None),
    ("cat > x.sh <<'EOF'\n./odoo-bin -d db --test-tags /mail\nEOF\nbash x.sh", ("odoo", 1)),
    (
        "cat > {folder}/r.sh <<'EOF'\n./odoo-bin -d db -i mail\nEOF\ncd {folder} && ./r.sh",
        ("odoo", 1),
    ),
    (
        f"tee {{folder}}/t.sh >/dev/null <<'EOF'\n{ENGINE} --workers 2\nEOF\nsh {{folder}}/t.sh",
        ("hoot", 2),
    ),
    ("cat <<'EOF' | tee t.sh\n./odoo-bin -d db -i mail\nEOF\nbash t.sh", ("odoo", 1)),
    ("bash <<'EOF'\n./odoo-bin -d db -i mail --stop-after-init\nEOF", ("odoo", 1)),
    ("cat <<'EOF' | bash -s -- x\n./odoo-bin -d db -i mail\nEOF", ("odoo", 1)),
    ("bash <<-EOF\n\t./odoo-bin -d x -i mail\n\tEOF\necho ok", ("odoo", 1)),
    ("cat > notes <<'EOF'\nnone\nEOF\n./odoo-bin -d x --test-tags /mail", ("odoo", 1)),
    ("./odoo-bin shell -d x <<'EOF'\nprint(env['res.partner'])\nEOF", ("shell", 1)),
    ("echo $((1<<2))\n./odoo-bin -d x --test-tags /mail", ("odoo", 1)),
    (f"{ENGINE} --help", None),
    ("which twc; type ott", None),
    ("git -C enterprise grep -n thing HEAD~1000", ("other", 1)),
    ("git log -Sthing --all", ("other", 1)),
    ("waitbar until 'run finished' --due +5m 'test -f /tmp/result'", None),
    ("waitbar until 'host response' --agent abc", None),
    ("waitbar until 'suite passes' 'node suite.cjs'", ("browser", 1)),
    ("git log -1 --skip=100000", ("other", 1)),
    ("output=$(node web/test_workspace_browser.cjs)", ("browser", 1)),
    ("cargo test; echo bctl run", ("cargo", 1)),
    ("git -C enterprise log -n 8 --oneline", None),
    ("rg -n foo bundle-ctl | head", None),
    ("sed -n '30,80p' file", None),
    ("python3 -c 'print(1)'", None),
    ("bctl review-status | python3 -c 'import json,sys; print(json.load(sys.stdin)[0])'", None),
    ("python3 -c 'import subprocess; subprocess.run([\"pytest\"])'", ("other", 1)),
    ("python3 -c 'import json; exec(\"import os\")'", ("other", 1)),
    ("python3 -c 'from . import x'", ("other", 1)),
    ("diff ~/.claude/skills/x/SKILL.md /tmp/SKILL.md", None),
    ("hok-answer --list | grep 12", None),
    ("~/.claude/bin/hok-answer --list", None),
    ("./hok-answer --list", ("other", 1)),
    ("python3 /home/vscode/.claude/deck-uploads/hok/hok.py task --session s --wait 60", None),
    ("python3 ~/.claude/deck-uploads/hok/hok.py job 4f --wait 60", None),
    ("python3 $HOME/.claude/deck-uploads/hok/hok.py ask --session s <<'EOF'\nWhich?\nEOF", None),
    ("echo q | python3 ${HOME}/.claude/deck-uploads/hok/hok.py message --to t --reason r", None),
    ('python3 ~/.claude/deck-uploads/hok/hok.py ops --reason "$(cat /tmp/r)" < t.md', None),
    ("python3 ~/.claude/deck-uploads/hok/hok.py task x && make test", ("other", 1)),
    ("python3 ~/.claude/deck-uploads/hok/hok.py job x; pytest -q", ("other", 1)),
    ('python3 ~/.claude/deck-uploads/hok/hok.py job "$(pytest)"', ("other", 1)),
    ("python3 ~/.claude/deck-uploads/hok/hok.py job x | ./odoo-bin -d x -i mail", ("odoo", 1)),
    ("python3 /tmp/hok.py task x", ("other", 1)),
    ("python3 hok.py task x", ("other", 1)),
    ("~/.claude/deck-uploads/hok/hok.py task x", ("other", 1)),
    ("python3 -c 'import os' ~/.claude/deck-uploads/hok/hok.py", ("other", 1)),
    ("git log -n 5 --oneline origin/master", None),
    ("git -C {folder} log -3 HEAD~2", None),
    ("git log -n 5 --oneline {folder}", ("other", 1)),
    ("git -C {folder} log -n 5 HEAD .", ("other", 1)),
    ("git log -n 5 main -- a/path", ("other", 1)),
    ("git log -n 5 '*.py'", ("other", 1)),
    ("git log -n 5 ':(glob)addons/**'", ("other", 1)),
    ("git log origin/master", ("other", 1)),
    ("git log -n 5 --author=x main", ("other", 1)),
    ("du -sh ~/repo/* | sort -h | tail", None),
    ("python3 -m json.tool x.json", None),
    ("bctl runs --json | python3 -m json.tool --sort-keys", None),
    ("python3 -m json_tool_x x.json", ("other", 1)),
    ("echo 'not run: $(pytest)'", None),
    ("echo \"it's $(pytest)\"", ("other", 1)),
    ("bash -c 'echo $(pytest)'", ("other", 1)),
    ("python3 -m unittest test_pr_release", ("other", 1)),
    ("python3 test_delete.py", ("other", 1)),
    ("python3 test_held_ask.py", ("other", 1)),
    ("python3 web/tools/check-ui.py", ("browser", 1)),
    ("node --expose-gc --no-warnings --import /tmp/register2.mjs suite.mjs", ("browser", 1)),
    ("node web/test_workspace_browser.cjs", ("browser", 1)),
    ("npx playwright test && git restore test.log", ("browser", 1)),
    ("bctl runs; pytest -q", ("other", 1)),
    ("bctl run --kind other -- npm test", ("browser", 1)),
    ("echo $(npm test)", ("browser", 1)),
    ("unknown-script --help", ("other", 1)),
    ("bash -lc 'npx vitest'", ("browser", 1)),
    ("cat <<EOF\n$(pytest)\nEOF", ("other", 1)),
    ("cat <<'EOF'\n$(pytest)\nEOF", None),
    ("until grep -q ok /tmp/x.log; do sleep 5; done", None),
    ("for i in $(seq 60); do test -f x && break; sleep 5; done; if [ -f x ]; then cat x; fi", None),
    ("while read -r line; do echo $line; done < f; { cat a; }; case $x in a) echo a;; esac", None),
    ("for f in a b; do pytest $f; done", ("other", 1)),
    ("~/.claude/bin/waitbar until 'run' 'until grep -q ok /tmp/x; do sleep 5; done'", None),
    ("~/.claude/bin/waitbar until 'run' --due +10m '[ \"$(wc -l < x)\" -ge 40 ]'", None),
    ("$HOME/.claude/bin/waitbar until 'run' 'grep -q ok /tmp/x'", None),
    ("./waitbar until 'run' 'grep -q ok /tmp/x'", ("other", 1)),
    ("diff <(git show a:f) <(git show b:f); echo `date` \"$(cat x)\"", None),
    ("echo \"$(pytest)\" `true`", ("other", 1)),
    ("echo $(cat $(ls))", None),
    ("echo $(pytest", ("other", 1)),
    ("git --git-dir=/workspace/odoo/.git log --format=%H%x09%s origin/master..HEAD", None),
    ("git -C odoo log --oneline --stat a...b -- addons/mail", None),
    ("git --git-dir=/workspace/odoo/.git range-diff origin/master HEAD@{1} HEAD", None),
    ("git log -n 5 origin/master", None),
    ("git log -- addons/mail", ("other", 1)),
    ("git log --oneline", ("other", 1)),
    ("git log a..b --all", ("other", 1)),
]


ROUTE = "python3 {client} run --route --kind {kind} --workers {workers} --require-slot -- "
TW = "/home/seb/repo/TestWarden/engine"
HOOT = f"cd {TW} && ./dist/engine-linux-amd64 --server http://127.0.0.1:$PORT"
HOOT_WRAPS = [
    (f"{HOOT} --suite-names '@mail' --workers 2 > $L/mail.jsonl; echo EXIT=$?", f"cd {TW} && ", 2),
    (f"PORT=$(cat x/port); {HOOT} --test 'a b' --workers 1", f"PORT=$(cat x/port); cd {TW} && ", 1),
    (f"{ENGINE} --suite-names '@mail' --workers 2", "", 2),
    (f"{TW}/test-warden-engine --server=http://localhost:8070 --workers 1", "", 1),
    (
        "for p in 8070 8071; do ./dist/engine-linux-amd64 --server http://127.0.0.1:$p; done",
        "for p in 8070 8071; do ",
        4,
    ),
    (f"{ENGINE} --debug --test x", None, 1),
    (f"{ENGINE} --visible", None, 1),
    (f"{ENGINE} --pause-before-exit --workers 1", None, 1),
    ("./dist/engine-linux-amd64 --suite-names '@mail' --workers 2", None, 2),
    ("./dist/engine-linux-amd64 --server http://runbot.odoo.com --workers 2", None, 2),
    (f"{ENGINE} --server http://localhost:8072 --workers 2", None, 2),
    (
        f"E={TW}/dist/engine-linux-amd64; $E --server http://localhost:8070",
        f"E={TW}/dist/engine-linux-amd64; ",
        4,
    ),
    (f"{ENGINE} --workers 1; pgrep -af engine-linux-amd64", None, 1),
    ("twc --once -m '@mail' --server-url http://localhost:8070", None, 4),
]
WRAPS = [
    ("cd /workspace/odoo && ./odoo-bin -d x -u mail --stop-after-init; echo $?", "cd /workspace/odoo && "),
    ("DB=$(testdb) && timeout 900 ./odoo-bin -d $DB -i web --stop-after-init", "DB=$(testdb) && timeout 900 "),
    ("./odoo-bin -d x --test-tags /mail --stop-after-init 2>&1 | tail -50", ""),
    (f"{ODOO} --test-tags /mail --stop-after-init", ""),
    ("cd odoo; python3 ./odoo-bin -d x -i mail --stop-after-init", "cd odoo; "),
    (
        "python3 -c 'print(1)'; python3 ./odoo-bin -d x -i mail --stop-after-init",
        "python3 -c 'print(1)'; ",
    ),
    ("./odoo-bin -d x --http-port 8070", None),
    ("./odoo-bin --test-tags /mail --stop-after-init", None),
    ("./odoo-bin -d x -i mail --stop-after-init && ./odoo-bin -d x --http-port 8070 &", ""),
    ("bash -c './odoo-bin -d x -i mail --stop-after-init'", None),
    ("ott /mail:TestUi", None),
]
MULTI_WRAPS = [
    "P=$(python3 -c 'print(8070)'); <odoo>python3 odoo-bin -d x --stop-after-init --http-port=$P",
    "<odoo>./odoo-bin -d x -u web --stop-after-init; ls; <odoo>./odoo-bin -d y --stop-after-init",
    (
        f"E={TW}/dist/engine-linux-amd64; S=http://127.0.0.1:8070;"
        ' <hoot2>$E --server $S --workers 2 > a; <hoot1>"$E" --server $S --workers 1 --test x > b'
    ),
    f'E="{TW}/dist/engine-linux-amd64 --server http://127.0.0.1:8171"; <hoot2>$E --workers 2',
    (
        f'PORT=$(cat port); E="{TW}/dist/engine-linux-amd64 --server http://127.0.0.1:$PORT'
        ' --workers 2"; <hoot2>$E --suite-names @mail > a; <hoot2>$E --suite-path /web > b'
    ),
    f'E="nice -n 19 {TW}/dist/engine-linux-amd64"; $E --server http://127.0.0.1:8070',
    "X=$(./odoo-bin -d y -i mail --stop-after-init); ./odoo-bin -d x -i mail --stop-after-init",
    "cat > x.sh <<'EOF'\n./odoo-bin -d y --stop-after-init\nEOF\n./odoo-bin -d x --stop-after-init",
]
MARKS = {"<odoo>": ("odoo", 1), "<hoot1>": ("hoot", 1), "<hoot2>": ("hoot", 2)}
SERVER = "(./odoo-bin -d x --http-port 8174 &); "
MIXED = f"{SERVER}{TW}/dist/engine-linux-amd64 --server http://127.0.0.1:8174 --workers 2"


def check_wraps(failures):
    """Which commands the hook lets go to a remote worker, and where it puts `bctl run --route`."""
    hook = load_hook()
    cases = [(text, before, "odoo", 1) for text, before in WRAPS]
    cases += [(text, before, "hoot", workers) for text, before, workers in HOOT_WRAPS]
    for text, before, kind, workers in cases:
        route = ROUTE.format(client=hook.CLIENT, kind=kind, workers=workers)
        expected = None if before is None else before + route + text[len(before) :]
        found = hook.wrap(text, hook.find_runs(text))
        if found != expected:
            failures.append(f"wrap of {text!r}: {found!r}, expected {expected!r}")
    for marked in MULTI_WRAPS:
        text, expected = marked, marked
        for mark, (kind, workers) in MARKS.items():
            text = text.replace(mark, "")
            route = ROUTE.format(client=hook.CLIENT, kind=kind, workers=workers)
            expected = expected.replace(mark, route)
        expected = None if expected == text else expected
        found = hook.wrap(text, hook.find_runs(text))
        if found != expected:
            failures.append(f"wrap of {text!r}: {found!r}, expected {expected!r}")
    return len(cases) + len(MULTI_WRAPS)


def check_hook(failures):
    """A text with a run that moves and one that stays: the line in front queues the one here."""
    hook = load_hook()
    hook.SOCKET, hook.PAUSE = __file__, HERE / "no-pause"
    stdin = json.dumps({"tool_input": {"command": MIXED}})
    with mock.patch.object(sys, "stdin", io.StringIO(stdin)), redirect_stdout(io.StringIO()) as out:
        hook.main()
    command = json.loads(out.getvalue())["hookSpecificOutput"]["updatedInput"]["command"]
    label = "./odoo-bin -d x --http-port 8174"
    line = f"python3 {hook.CLIENT} run --kind server --workers 1 --require-slot --label='{label}'"
    route = ROUTE.format(client=hook.CLIENT, kind="hoot", workers=2)
    expected = f"{line} || exit $?\n{SERVER}{route}{MIXED[len(SERVER) :]}"
    if command != expected:
        failures.append(f"hook of {MIXED!r}: {command!r}, expected {expected!r}")
    parallel = json.dumps({"tool_input": {"command": "node suite-a.cjs & node suite-b.cjs & wait"}})
    with mock.patch.object(sys, "stdin", io.StringIO(parallel)), redirect_stdout(io.StringIO()) as out:
        hook.main()
    denial = json.loads(out.getvalue())["hookSpecificOutput"]
    if denial.get("permissionDecision") != "deny" or "sequentially" not in denial.get(
        "permissionDecisionReason", ""
    ):
        failures.append(f"concurrent browser runs: {denial!r}")
    hook.SOCKET = str(HERE / "no-queue-socket")
    with mock.patch.object(sys, "stdin", io.StringIO(stdin)), redirect_stdout(io.StringIO()) as out:
        hook.main()
    denial = json.loads(out.getvalue())["hookSpecificOutput"]
    if denial.get("permissionDecision") != "deny" or "socket is missing" not in denial.get(
        "permissionDecisionReason", ""
    ):
        failures.append(f"missing queue socket: {denial!r}")
    return 3


def load_hook():
    spec = importlib.util.spec_from_file_location("run_hook", HERE / "client" / "run-hook.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LABELS = [
    (
        "odoo-bin \x1b]0;fake title\x07\x1b[2K\x1b[1Aqueued 1 master-x--seb",
        "odoo-bin ]0;fake title [2K [1Aqueued 1 master-x--seb",
    ),
    ("a\nrun started master-y--seb hoot", "a run started master-y--seb hoot"),
    ("./odoo-bin -d x \u200b\u202e--test-tags", "./odoo-bin -d x --test-tags"),
]


def check_labels(failures):
    """A label keeps no control character: `bctl runs` prints it in a terminal, and the journal
    names the bundle of each run on its lines (security check 11-03, B16)."""
    for label, expected in LABELS:
        found = runs.check({"label": label})[2]
        if found != expected:
            failures.append(f"label of {label!r}: {found!r}, expected {expected!r}")
    return len(LABELS)


def check_kinds(failures):
    hook = load_hook()
    with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, HOME=folder):
        script = pathlib.Path(folder) / "battery.sh"
        script.write_text(f'#!/bin/bash\nE="{ENGINE} --workers 3"\n$E --suite-names "$2"\n')
        for text, expected in KINDS:
            found = hook.classify(text.replace("{folder}", folder), folder)
            if (found and found[:2]) != expected:
                failures.append(f"kind of {text!r}: {found}, expected {expected}")
    return len(KINDS)


class Host:
    """A queue on 4 cores of 2 CPUs, with processes and a memory the test sets."""

    def __init__(self, path=None):
        self.available = 20.0
        self.births = {}
        self.cpu = {}
        self.room = math.inf
        self.stall = 0.0
        cores = [(0, 1), (2, 3), (4, 5), (6, 7)]
        self.queue = runs.RunQueue(
            cores, 4, path, self.read_memory, self.births.get, self.read_cpu
        )

    def read_cpu(self, pids):
        return {pid: self.cpu.get(pid, 0.0) for pid in pids if pid in self.births}

    def read_memory(self):
        return self.available, self.stall, self.room

    def ask(self, pid, kind, workers=1, bundle=None):
        self.births[pid] = pid
        return self.queue.request(bundle or f"bundle-{pid}", pid, kind, workers, f"label-{pid}")

    def end(self, *pids):
        for pid in pids:
            del self.births[pid]
        self.queue.reap()

    def state(self):
        return (
            {run["pid"]: runs.format_cpus(run["cpus"]) for run in self.queue.running},
            {run["pid"]: run["blocker"] for run in self.queue.waiting},
        )


def order_by_cores():
    host = Host()
    host.ask(1, "hoot", 2)
    host.ask(2, "odoo")
    host.ask(3, "odoo")
    host.ask(4, "hoot", 4)
    host.ask(5, "odoo")
    host.ask(6, "server")
    before = host.state()
    host.end(2)
    middle = host.state()
    host.end(1)
    return before, middle, host.state()


def order_by_memory():
    host = Host()
    host.available = 3.0
    host.ask(1, "odoo")
    host.ask(2, "odoo")
    before = host.state()
    host.available = 7.0
    host.queue.reap()
    ramping = host.state()
    host.queue.running[0]["started"] -= runs.RAMP
    host.queue.reap()
    host.stall = 20.0
    host.ask(3, "odoo")
    return before, ramping, host.state()


def order_by_room():
    host = Host()
    host.room = 3.0
    host.ask(1, "odoo")
    host.ask(2, "odoo")
    before = host.state()
    host.queue.running[0]["started"] -= runs.RAMP
    host.room = 4.0
    host.queue.reap()
    return before, host.state()


def keep_place():
    host = Host()
    host.ask(1, "hoot", 2)
    host.ask(2, "hoot", 2)
    left = host.ask(3, "odoo")
    host.ask(4, "odoo")
    host.queue.leave(left)
    host.ask(5, "odoo")
    host.ask(3, "odoo")
    return [run["pid"] for run in host.queue.waiting]


def lend_after_an_hour():
    host = Host()
    host.ask(1, "hoot", 2)
    host.ask(2, "hoot", 2)
    host.ask(3, "odoo")
    before = host.state()
    host.queue.running[0]["started"] -= runs.HOLD
    host.queue.reap()
    return before, host.state(), [run["lent"] for run in host.queue.describe()["running"]]


def lend_while_idle():
    host = Host()
    found = []
    with mock.patch.object(runs, "get_parent", return_value=0), mock.patch("time.time") as now:
        now.return_value = 1000
        host.ask(1, "hoot", 2)
        host.ask(2, "hoot", 2)
        host.ask(3, "odoo")
        for second, busy in ((0, 0), (30, 50), (61, 100), (125, 101)):
            now.return_value = 1000 + second
            host.cpu.update({1: busy, 2: second})
            host.queue.reap()
            found.append(host.state())
        lent = [run["lent"] for run in host.queue.describe()["running"]]
    return found, lent


def read_cpu_of_tree():
    child = subprocess.Popen(["sh", "-c", "sleep 1 & wait"])
    try:
        time.sleep(0.2)
        used = runs.read_tree_cpu([child.pid, 999999999])
        return child.pid in used, 999999999 in used, used[child.pid] >= 0
    finally:
        child.kill()
        child.wait()


def share_cores_of_parent():
    queue = runs.RunQueue([(0, 1), (2, 3)], 4, None, lambda: (20.0, 0.0, math.inf))
    child = subprocess.Popen(["sleep", "5"])
    try:
        queue.request("bundle", os.getpid(), "hoot", 2, "outer")
        inner = queue.request("bundle", child.pid, "hoot", 2, "inner")
        return inner.get("nested"), inner["cpus"], len(queue.running), len(queue.waiting)
    finally:
        child.kill()
        child.wait()


def adopt_after_restart():
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "runs.json"
        host = Host(path)
        host.ask(1, "odoo")
        host.ask(2, "odoo")
        again = Host(path)
        again.births[2] = 2
        again.queue.load()
        return [run["pid"] for run in again.queue.running]


def cap_per_bundle():
    """The fourth waiting run of a bundle is refused, as on a worker: a bundle that keeps its runs
    waiting holds the others back no longer (security check 11-03, B24). Another bundle still
    waits, and the bundle queues again once one of its runs started."""
    host = Host()
    host.ask(1, "hoot", 2)
    host.ask(2, "hoot", 2)
    for pid in (3, 4, 5):
        host.ask(pid, "odoo", bundle="many")
    found = []
    for pid, bundle in ((6, "many"), (7, "other")):
        try:
            host.ask(pid, "odoo", bundle=bundle)
            found.append("queued")
        except runs.Full as error:
            found.append(str(error))
    host.end(1)
    host.ask(8, "odoo", bundle="many")
    found.append([run["pid"] for run in host.queue.waiting])
    return found


def cap_per_session():
    """Each Ops session of the host has its own 3 waiting runs (Seb, 2026-12-04): Ops agents that
    shared one count got the 429 for a task read. A bundle that names sessions still shares one."""
    host = Host()
    host.ask(1, "hoot", 2)
    host.ask(2, "hoot", 2)
    first, second = "a" * 8 + "-aaaa-aaaa-aaaa-" + "a" * 12, "b" * 8 + "-bbbb-bbbb-bbbb-" + "b" * 12
    found = []
    for pid, bundle, session in (
        (3, "host", first), (4, "host", first), (5, "host", first), (6, "host", first),
        (7, "host", second), (8, "x", first), (9, "x", second), (10, "x", None), (11, "x", None),
    ):
        host.births[pid] = pid
        try:
            host.queue.request(bundle, pid, "odoo", 1, f"label-{pid}", runs.get_session(bundle, {"session": session}))
            found.append("queued")
        except runs.Full as error:
            found.append(str(error))
    return found


QUEUE_CASES = [
    (
        order_by_cores,
        (
            ({1: "0-3", 2: "4-5", 3: "6-7", 6: "0-7"}, {4: "cores", 5: "queue"}),
            ({1: "0-3", 3: "6-7", 6: "0-7"}, {4: "cores", 5: "queue"}),
            ({3: "6-7", 6: "0-7", 4: "0-3", 5: "4-5"}, {}),
        ),
    ),
    (
        order_by_memory,
        (
            ({1: "0-1"}, {2: "memory"}),
            ({1: "0-1"}, {2: "memory"}),
            ({1: "0-1", 2: "2-3"}, {3: "memory"}),
        ),
    ),
    (
        order_by_room,
        (
            ({1: "0-1"}, {2: "memory"}),
            ({1: "0-1", 2: "2-3"}, {}),
        ),
    ),
    (keep_place, [3, 4, 5]),
    (
        lend_after_an_hour,
        (
            ({1: "0-3", 2: "4-7"}, {3: "cores"}),
            ({1: "0-3", 2: "4-7", 3: "0-1"}, {}),
            [True, False, False],
        ),
    ),
    (
        lend_while_idle,
        (
            [
                ({1: "0-3", 2: "4-7"}, {3: "cores"}),
                ({1: "0-3", 2: "4-7"}, {3: "cores"}),
                ({1: "0-3", 2: "4-7"}, {3: "cores"}),
                ({1: "0-3", 2: "4-7", 3: "0-1"}, {}),
            ],
            [True, False, False],
        ),
    ),
    (read_cpu_of_tree, (True, False, True)),
    (share_cores_of_parent, (True, [0, 1, 2, 3], 1, 0)),
    (adopt_after_restart, [2]),
    (cap_per_bundle, ["this bundle has 3 runs waiting already", "queued", [5, 7, 8]]),
    (
        cap_per_session,
        ["queued"] * 3 + ["this session has 3 runs waiting already"] + ["queued"] * 4
        + ["this bundle has 3 runs waiting already"],
    ),
]


def check_queue(failures):
    for case, expected in QUEUE_CASES:
        found = case()
        if found != expected:
            failures.append(f"{case.__name__}: {found}, expected {expected}")
    return len(QUEUE_CASES)


def check_room(failures):
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder)
        (path / "memory.current").write_text(f"{10 * runs.GIGABYTE}\n")
        (path / "memory.stat").write_text(
            f"anon {6 * runs.GIGABYTE}\nfile {3 * runs.GIGABYTE}\nshmem {runs.GIGABYTE}\n",
        )
        found = [runs.read_room(None)]
        for high in ("max", 16 * runs.GIGABYTE):
            (path / "memory.high").write_text(f"{high}\n")
            found.append(runs.read_room(path))
        (path / "pressure").write_text(
            "some avg10=1.50 avg60=9.57 avg300=9.17 total=207148868\n"
            "full avg10=0.07 avg60=4.48 avg300=4.56 total=134719842\n",
        )
        found += [runs.read_stall(seconds, path / "pressure") for seconds in (10, 60, 300)]
    expected = [math.inf, math.inf, 8.0, 1.5, 9.57, 9.17]
    if found != expected:
        failures.append(f"memory: {found}, expected {expected}")
    return 1


def serve(queue, path):
    """The daemon's own server on this queue, every caller taken for the bundle `bundle`."""
    daemon.RUNS = queue
    daemon.identify = lambda connection: "bundle"
    server = daemon.Server(str(path), daemon.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def check_journal(failures):
    """A bundle writes no line of its own in the journal: the kind of a run and the bundle of an
    error went there raw, so `x\naddress 10.88.0.9 master-y--seb` named a bundle behind the
    address of a gateway (security check 11-03, B16)."""
    forged = "x\naddress 10.88.0.9 master-y--seb"
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "ctl.sock"
        server = serve(runs.RunQueue([(0, 1)], 4, None, lambda: (20.0, 0.0, math.inf)), path)
        printed = io.StringIO()
        try:
            with redirect_stdout(printed):
                for verb, body in (("/run", {"kind": forged}), ("/unqueue", {"bundle": forged})):
                    data = json.dumps(body).encode()
                    with socket.socket(socket.AF_UNIX) as client:
                        client.connect(str(path))
                        client.sendall(
                            f"POST {verb} HTTP/1.0\r\nContent-Length: {len(data)}\r\n\r\n".encode()
                            + data
                        )
                        while client.recv(65536):
                            pass
        finally:
            server.shutdown()
            server.server_close()
    lines = printed.getvalue().splitlines()
    if any(line.startswith("address") for line in lines) or len(lines) != 2:
        failures.append(f"journal: {lines}")
    return 1


def start_client(path, *args, shell=None):
    """`bctl ARGS` on the socket at `path`, or with `shell` that text run after `bctl ARGS`."""
    code = (
        "import pathlib, sys; sys.path.insert(0, sys.argv[1]); import bctl;"
        " bctl.SOCKETS = (pathlib.Path(sys.argv[2]),); bctl.RUN_RETRY = 0;"
        " sys.argv[1:] = sys.argv[3:]; bctl.main()"
    )
    command = [sys.executable, "-c", code, str(HERE / "client"), str(path), *args]
    if shell:
        text = " ".join(f"'{word}'" for word in command)
        command = ["bash", "-c", f"{text}\n{shell}"]
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def wait_until(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def check_clients(failures):
    """Real clients: one holds every core, the next waits for it, a server does not, a shell is
    pinned as a command is, a client that dies leaves the queue, and no socket runs the command.
    """
    cpus = sorted(os.sched_getaffinity(0))
    if len(cpus) < 4:
        print("under 4 CPUs here: the clients are not tested")
        return 0
    cores = [tuple(cpus[:2]), tuple(cpus[2:4])]
    show = "import os; print(sorted(os.sched_getaffinity(0)))"
    checks = [("a browser run budgets two cores and 4 GB", runs.get_need("browser", 1) == (2, 4))]
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "ctl.sock"
        queue = runs.RunQueue(cores, 0, None, lambda: (20.0, 0.0, math.inf))
        queue.watch()
        server = serve(queue, path)
        holder = start_client(
            path, "run", "--kind", "hoot", "--workers", "2", "--", sys.executable, "-c",
            f"{show}; import time; time.sleep(3)",
        )
        checks.append(("the first run starts", wait_until(lambda: len(queue.running) == 1)))
        started = time.monotonic()
        waiter = start_client(path, "run", "--kind", "odoo", "--", sys.executable, "-c", show)
        server_run = start_client(path, "run", "--kind", "server", "--", sys.executable, "-c", show)
        dying = start_client(path, "run", "--kind", "odoo", "--", "true")
        checks.append(("two runs wait", wait_until(lambda: len(queue.waiting) == 2)))
        dying.send_signal(signal.SIGKILL)
        checks.append(("a killed client leaves", wait_until(lambda: len(queue.waiting) == 1)))
        listed = start_client(path, "runs").communicate(timeout=10)[0].splitlines()
        checks.append(
            (
                "bctl runs lists them",
                listed[0].split()[:3] == ["running", "bundle", "hoot"]
                and any(line.split()[:4] == ["queued", "1", "bundle", "odoo"] for line in listed)
                and listed[-1].startswith("2/2 cores taken"),
            ),
        )
        shared = server_run.communicate(timeout=10)[0].strip()
        checks.append(("a server shares the pool at once", shared == str(cpus[:4])))
        held, _ = holder.communicate(timeout=10)
        checks.append(("the first run is pinned to both cores", held.strip() == str(cpus[:4])))
        out, err = waiter.communicate(timeout=10)
        waited = time.monotonic() - started
        checks.append(("the next run waits for it", waited > 2 and "waits for 1 core" in err))
        checks.append(("and names what runs", "Running: bundle (hoot" in err))
        checks.append(("then takes the first core", out.strip() == str(cpus[:2])))
        checks.append(("and frees it when it ends", wait_until(lambda: not queue.running)))
        shell = start_client(
            path, "run", "--kind", "odoo", shell=f"{sys.executable} -c '{show}'; sleep 1",
        )
        checks.append(("a shell holds a core", wait_until(lambda: len(queue.running) == 1)))
        out, _ = shell.communicate(timeout=10)
        checks.append(("its next command is pinned", out.strip() == str(cpus[:2])))
        checks.append(("and it frees the core", wait_until(lambda: not queue.running)))
        server.shutdown()
        server.server_close()
        path.unlink()
        alone = start_client(path, "run", "--", "sh", "-c", "echo ran; exit 3")
        out, err = alone.communicate(timeout=10)
        checks.append(
            (
                "no socket: the command runs",
                (out.strip(), alone.returncode, "no run queue" in err) == ("ran", 3, True),
            ),
        )
        strict = start_client(path, "run", "--kind", "browser", "--require-slot", "--", "echo", "ran")
        out, err = strict.communicate(timeout=10)
        checks.append((
            "no socket: a required browser slot prevents execution",
            (out, strict.returncode, "cannot start without a queue slot" in err) == ("", 1, True),
        ))
    failures.extend(f"clients: {name}" for name, passed in checks if not passed)
    return len(checks)


def main():
    failures = []
    count = (
        check_kinds(failures)
        + check_wraps(failures)
        + check_hook(failures)
        + check_labels(failures)
        + check_journal(failures)
        + check_queue(failures)
        + check_room(failures)
        + check_clients(failures)
    )
    for line in failures:
        print(line)
    print(f"{count - len(failures)}/{count} cases as expected")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

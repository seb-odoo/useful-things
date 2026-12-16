#!/usr/bin/env python3
"""Ask the host bundle-ctl daemon for bundle work, from a dev container or from the host.

    bctl whoami
    bctl review-ready
    bctl review-status
    bctl review-verdict AUTHOR ID agree|challenge --file REPORT
    bctl status [--json]
    bctl queue [--json]
    bctl force-queue [BUNDLE]
    bctl move BUNDLE PLACE
    bctl requeue BUNDLE [--paused | --github]
    bctl place BUNDLE auto|local|WORKER
    bctl close BUNDLE
    bctl schedule BUNDLE spot|manual|HH:MM
    bctl unqueue BUNDLE
    bctl branches [--json]
    bctl create BASE NAME [--branch-repo REPO]... [--no-open] [TASK]
    bctl fetch BUNDLE|PR_LINK|OWNER:BRANCH [--no-open] [TASK]
    bctl fetch PR_LINK TASK --hold
    bctl open BUNDLE [TASK] [--resume | --terminal] [--hold] [--wait SECONDS]
    bctl open --cut [--resume [--wait SECONDS]]
    bctl build
    bctl delete [BUNDLE] --reason TEXT [--drop COMMIT]... [--wait SECONDS]
    bctl node-modules [BASE] [--reason TEXT] [--wait SECONDS]
    bctl free-disk [--reason TEXT] [--wait SECONDS]
    bctl run [--kind KIND] [--workers N] [-- COMMAND...]
    bctl runs [--json]
    bctl worker WORKER state|log|memory|disk [--lines N] [--since TIME] [--until TIME] [--json]

TASK is --task TEXT or --task-file FILE, with an optional --priority N, --after HH:MM and
--paused.

create, fetch and open run as a job on the host: bctl prints its log until it ends, which can take
minutes for a new bundle. With a task, create and fetch only queue it, and no window opens: when
its turn comes, its agent starts in the bare folder of the bundle, with no worktree, and runs
`bctl build` once the task needs the code (see build). Once the bundle fits under the cap of
running bundles, Claude runs the task in a terminal of the host, in the bundle's container, and a
VS Code window opened on the bundle later takes the session over in a Claude tab. A bundle whose
window is already open runs the task in that window. A task for a bundle whose agent has not ended
is queued behind it. The queue runs the highest priority first (-100 to 100; by default 0 from the
host, and from an agent the priority of its own task), then in arrival order: bctl status lists it
in that order, with what each task waits for, and "stuck since HH:MM" once it waited on that
past its limit (README.md, "Stuck tasks"). One agent starts at a time: the next task waits until
the run of the last one began. --after keeps a task in the queue until that time of the host
comes, today or tomorrow, and --paused until it is scheduled again: it waits for a manual resume.

queue is that list alone, at once, with the memory left on the host. force-queue lets the tasks
queued now start over the cap, those that wait for their time or for a manual resume aside, or
the one of BUNDLE, its time and its pause too, still one at a time; a task queued later waits for
a slot again. Only the host may ask it: a container gets a 403.

move puts the queued task of a bundle at PLACE in the queue, from 1: it keeps its priority when
that priority fits between the tasks around, else takes the nearest of theirs. schedule sets when
the queued task of a bundle may start: spot, as soon as a slot and the memory let it; manual, once
it is scheduled again; HH:MM, once that time of the host came, today or tomorrow. It no longer goes
over the cap. unqueue drops the queued task of a bundle. The host, that bundle, or the bundle that
queued the task may ask them. A bundle with two tasks queued: they act on the first one the caller
may change.

requeue queues the session of a bundle's agent again, last, and closes its agent window once its
turn ended, 2 minutes at most: meanwhile its Bash calls are refused, on a reason that tells it to
end its turn. A turn cut there goes on told so. With --paused, it waits for a manual resume. Only
the host may ask it, but for --github: an agent that GitHub cannot reach asks it for itself, its
session waits until the GitHub connection of the host is up, and goes on told so.

place puts the agent of a bundle here (local) or on a worker of BUNDLE_CTL_WORKERS. An agent at
work goes on there with its session: after its turn here, as for requeue, or once its work tree
came back from its worker, before the other tasks of the bundle. An idle one that gave its
verdict has its window closed here, and any other bundle keeps the place for its next task. With
auto, the next tasks of the bundle go back to auto and nothing moves. Only the host may ask it.

close closes the agent window of a bundle, with no yes of Seb: its claude and its container stop,
its Firefox tab groups stay, and open --terminal goes on with its session. An agent on a worker
stops there as after its verdict, and its work tree comes back. It is refused while a claude of
the bundle is in a turn or waits for an answer, and while its agent starts or moves. Only the host
may ask it: a container gets a 403, the ops container asks it through hctl.

open --resume gives the task to the last Claude session of the bundle as its next prompt, where a
task alone starts a new session. Without a task, the session is told to go on. While the agent
terminal of the bundle runs that session, the task is typed there at once, idle or busy. A session
that gave its verdict with more than 150k tokens of context gets no task: a new session takes it,
told the last report of the old one and where its transcript is.

A task on a bundle that is made already, or that has an agent, goes to the queue when the host,
that bundle or the bundle that queued its last task sends it. From any other bundle it waits for
Seb in hok, and his yes queues it as from the bundle that queued the last task, so that the sender
gets no say over that bundle. --wait then works as for delete. fetch with a task on a bundle made
already does as open. open --hold holds the task of any caller that way, the host's too, on a
bundle made already, and his yes queues a task of the host as from the host.

open --terminal opens the agent terminal of the bundle again, on its last Claude session, with
no prompt: after the X server took the windows away, for one. It is refused while a terminal holds
that session. When a VS Code window holds it, the window closes and the terminal goes on with the
session, minimized: only the bundle itself or the host may ask it. On a bundle with no agent, the
host gets a new agent there with no prompt.

open ops opens the VS Code window of the ops container, and with a task or --terminal a new Claude
session of that container in an agent window of its own, at once. open ops-SESSION --terminal goes
on with that session in an agent window, once nothing runs it: a session moved from a tab of the
ops window. open ops-SESSION alone closes the agent window of that session and goes on with it in a
tab of the ops window. Only the host and the ops container may ask them, but for open ops with a
task alone from a bundle: it waits for Seb in hok, whose yes opens the ops agent on it. --wait
then works as for delete, and the same task sent again takes back the request that waits.

open --cut lists the Claude sessions a crash or a restart cut in the last 3 days, bundles and ops:
no claude runs them, and their last turn had not ended. With --resume it asks Seb in hok to resume
them all, behind one yes: each ops session goes on in an ops agent window, each bundle session in
its agent terminal through the queue, on a prompt that says what stopped it and what to check
before its last call runs again. --wait then works as for delete. Only the host and the ops
container may ask it.

build makes the bundle of this container, whose agent started in its bare folder: the create or
fetch its task was queued with runs now, and the worktrees appear in /workspace. A restart of the
daemon kills the build: bctl asks it again, which finishes the bundle. When the disk of the host is
short, the session of the agent that asks it in its terminal goes back to the queue with its build
instead, exit 75: its window closes once its turn ended, and once the space is back the session
goes on in its bare folder, told to run build again.

branches is gbs run on the host: the table, or with --json the data agents read.

delete asks Seb in hok to delete a bundle, the bundle of this container when none is named (a
container asks for its own, or for a bundle whose last task it queued). It is refused when a
branch of the bundle has a commit no remote has, or is pushed with no PR. --drop COMMIT names a
commit of the branch that no PR needs: hok lists it, and his yes loses it when no remote has it,
else leaves it on the dev remote. Once his yes came
and the agent ended its turn, its window closes, its container stops, delete_bundle runs, and the
last answer of the agent is kept on the host. With --wait, bctl waits that
long for his answer and prints it: exit 0 on his yes, 126 when he refused, 75 when it still waits.
The same delete asked again takes back the request that waits.

node-modules builds the node_modules of the package.json of the web tooling of a base's branch,
when no bundle had it yet: each bundle links its node_modules to the tree of its own package.json,
read-only, and a bundle that runs loads a new one at once. From a bundle, for its own base, it
waits for Seb in hok, and --wait works as for delete.

free-disk waits for Seb in hok, with --wait as for delete. His yes removes the stopped
containers of the bundles, which their next open makes again, and the podman images no tag
names.

run waits in the run queue of the host until cores and memory are free for a heavy command, then
runs COMMAND pinned to the cores it got, which it holds until COMMAND ends. Without COMMAND the
run is the calling shell: bctl returns once it may go on, and the cores are held until that shell
ends. A hook of the bundles starts every test run, install and server of an agent this way. When
the daemon does not answer, the command runs without the queue. runs lists what runs and waits.

worker reads a worker of BUNDLE_CTL_WORKERS, with no yes of Seb: the state of its daemon (every
job and agent), the units and the last N lines (100) of its daemon's log, its memory and the
slice of its jobs, or its disk and what its state folder holds. Any bundle may ask it. --since
and --until keep the lines of the log in that window: a TIME is `@EPOCH` or `2026-10-30 16:45`,
in the time zone where bctl runs (UTC in a container) unless an offset or ` UTC` ends it.
"""

import argparse
import datetime
import http.client
import json
import os
import pathlib
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse

RUN_ANSWER = 60
RUN_RETRY = 60
SOCKETS = (
    pathlib.Path("/run/bundle-ctl/ctl.sock"),
    pathlib.Path(os.environ.get("XDG_STATE_HOME") or pathlib.Path.home() / ".local/state")
    / "bundle-ctl/sock/ctl.sock",
)
GO_ON = "Continue from where you left off."
EPOCH = re.compile(r"@[0-9]{9,11}")


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, socket_path, timeout):
        super().__init__("bundle-ctl", timeout=timeout)
        self.socket_path = socket_path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.socket_path))


class JobGone(Exception):
    """The daemon no longer knows the job: a restart killed it."""


def request(method, path, body=None, timeout=120, retry=0):
    """The answer of the daemon. With `retry`, a daemon that does not answer, as during its
    restart, is asked again for that many seconds."""
    socket_path = next((path for path in SOCKETS if path.exists()), None)
    if socket_path is None:
        sys.exit("bctl: no bundle-ctl socket, is the daemon running on the host?")
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    deadline = time.monotonic() + retry
    while True:
        connection = UnixConnection(socket_path, timeout)
        try:
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            answer = json.loads(response.read() or b"{}")
            break
        except OSError as error:
            if time.monotonic() >= deadline:
                sys.exit(f"bctl: {socket_path}: {error}")
            time.sleep(3)
        finally:
            connection.close()
    if response.status == 400 and answer.get("error") == "no such job":
        raise JobGone
    if response.status >= 300:
        sys.exit(f"bctl: {response.status} {answer.get('error', '')}")
    return answer


def format_repo(repo, status):
    if not status:
        return f"{repo} ?"
    return f"{repo} -{status['behind']}{' conflict' if status['conflict'] else ''}"


def format_agent(agent):
    words = [agent["state"]]
    if agent["done"]:
        words.append(agent["done"])
    if agent.get("ended"):
        words.append(f"at {agent['ended']}")
    if agent.get("stale"):
        words.append("stale")
    queued, started = agent.get("queued"), agent.get("started")
    return ", ".join(
        filter(
            None,
            [
                " ".join(words),
                agent.get("model") and f"on {agent['model']}",
                agent.get("effort") and f"effort {agent['effort']}",
                queued and queued != started and f"queued {queued}",
                started and f"started {started}",
                agent.get("retry"),
                agent.get("activity"),
            ],
        ),
    )


def print_status(answer):
    for row in answer["bundles"]:
        repos = ", ".join(format_repo(repo, status) for repo, status in row["repos"].items())
        if row["open"]:
            state = "open"
        elif row.get("opening"):
            state = "opening"
        else:
            state = "folder" if row["folder"] else "branch"
        if row["agent"]:
            repos += f"  [agent {format_agent(row['agent'])}]"
        print(f"{row['bundle']:60} {state:7} {repos}")
    print(f"\n{answer['agents']}/{answer['max_agents']} agents at work in a terminal")
    print_queued(answer["queue"])
    runs = answer.get("runs")
    if runs and (runs["running"] or runs["queue"]):
        print(f"{len(runs['running'])} runs, {len(runs['queue'])} queued: bctl runs")


def print_queued(queue):
    for position, item in enumerate(queue, 1):
        asked = f", from {item['after']}" if item.get("after") else ""
        asked += ", over the cap" if item.get("forced") else ""
        asked += f", provider {item['provider']}" if item.get("provider") else ""
        asked += f", on {item['model']}" if item.get("model") else ""
        asked += f", effort {item['effort']}" if item.get("effort") else ""
        asked += ", not built yet" if not item.get("built", True) else ""
        asked += f", from {item['parent']}" if item.get("parent") else ""
        since = f", since {item['queued']}" if item.get("queued") else ""
        since += f", stuck since {item['stuck']}" if item.get("stuck") else ""
        since += f", waits for {item['waits_for']}" if item.get("waits_for") else ""
        print(
            f"queued {position}: {item['bundle']} (priority {item['priority']}{asked}{since})",
        )


def format_room(memory):
    room = memory.get("room")
    return "" if room is None else f"{room} GB left under the limit of the containers, "


def format_memory(memory):
    """What the host has left, as one line that starts with a warning when it is short of it, or
    when its CPU is too busy for one more agent."""
    figures = (
        f"{memory['available']} GB available, {format_room(memory)}{memory['swap']} GB in swap,"
        f" programs stalled {memory['stall']:.0f}% of the last minute"
    )
    if "cpu" in memory:
        figures += f", waited on the CPU {memory['cpu']:.0f}%"
    if memory.get("ramping"):
        figures += f", {memory['ramping']} agents started in the last 10 minutes"
    if memory["short"]:
        return f"the host is short of memory: {figures}"
    return f"the host CPU is busy: {figures}" if memory.get("busy") else f"memory: {figures}"


def print_requeued(answer):
    print(
        f"{answer['bundle']}: its window closes once its turn ends, in {answer['wait']} seconds at"
        f" most; queued {answer['queued']}, waits for {answer['waits_for']}",
    )


def print_build_queued(answer):
    print(
        f"{answer['free']:.0f} GB left on the disk, under {answer['needed']:.0f}: not built. This"
        f" session is queued {answer['queued']} with its build, and its window closes once your"
        f" turn ends, in {answer['wait']} seconds at most: end your turn now. Once the disk is over"
        f" {answer['needed']:.0f} GB, the session goes on here by itself, told to run bctl build"
        " again.",
    )


def print_placed(answer):
    if "wait" in answer:
        print(
            f"{answer['bundle']}: its window closes once its turn ends, in {answer['wait']} seconds"
            " at most",
        )
    if "queued" in answer:
        print(
            f"queued {answer['queued']} to go on on {answer['where']}, waits for"
            f" {answer['waits_for']}",
        )
    elif answer.get("where") == "auto":
        print(f"{answer['bundle']}: its next task starts on a worker with a place, else here")
    elif "where" in answer:
        print(f"{answer['bundle']}: its next task starts on {answer['where']}")


def print_closed(answer):
    if "worker" in answer:
        print(
            f"{answer['bundle']}: its agent stops on {answer['worker']}, its work tree comes back"
        )
        return
    print(
        f"{answer['bundle']}: its agent window is closed, bctl open {answer['bundle']} --terminal"
        " goes on with its session",
    )


def print_queue(answer):
    if answer.get("forced"):
        count = len(answer["forced"])
        print(f"{count} queued task{'s' * (count != 1)} may start over the cap, one at a time")
        for bundle in answer["started"]:
            print(f"started: {bundle}")
    print(f"{answer['agents']}/{answer['max_agents']} agents at work in a terminal")
    if not answer["queue"]:
        print("no task is queued")
    print_queued(answer["queue"])
    print(format_memory(answer["memory"]))


def print_deletion(answer):
    print(
        f"waits for Seb: hok {answer['held']}. His yes closes the window of {answer['bundle']}"
        " once its agent ended its turn, then deletes it.",
    )


def print_held_task(answer):
    yes = f"queues this task for {answer['bundle']}"
    if answer["bundle"] == "ops":
        yes = "opens an ops agent on this task"
    print(f"waits for Seb: hok {answer['held']}. His yes {yes}.")


def print_node_modules(answer):
    if "tree" in answer:
        print(f"the node_modules of {answer['base']} is built: /opt/node_modules/{answer['tree']}")
        return
    print(
        f"waits for Seb: hok {answer['held']}. His yes builds the node_modules of {answer['base']}.",
    )


def print_free_disk(answer):
    print(
        f"waits for Seb: hok {answer['held']}. His yes removes the stopped containers of the"
        " bundles and the podman images no tag names.",
    )


def print_cut(answer):
    for row in answer["sessions"]:
        print(row["name"] + (f"  {row['title']}" if row["title"] not in ("", row["name"]) else ""))
        print(f"  cut {row['time']}: {row['why']}")
        if row["call"]:
            print(f"  last call: {row['call']}")
        print(f"  last prompt: {row['prompt']}")
    count = len(answer["sessions"])
    sessions = f"{count} session{'s' * (count != 1)}"
    if answer.get("held"):
        print(f"waits for Seb: hok {answer['held']}. His yes resumes these {sessions}.")
    elif count:
        print(f"{sessions} cut in the last {answer['days']} days: bctl open --cut --resume")
    else:
        print(f"no session was cut in the last {answer['days']} days")


def print_table(answer):
    sys.stdout.write(answer["table"])


def print_unqueued(answer):
    print(
        f"dropped the task of {answer['bundle']}, from {answer['parent']} since {answer['queued']}",
    )


def format_span(seconds):
    if seconds < 90:
        return f"{round(seconds)} s"
    if seconds < 90 * 60:
        return f"{round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} h"


def format_field(key, value):
    if key in ("age", "unused", "up", "started", "ended") and type(value) is int:
        return format_span(value)
    if type(value) is dict:
        return "  ".join(f"{name}={format_field(name, item)}" for name, item in value.items())
    if type(value) is list:
        return ", ".join(format_field(key, item) for item in value) or "none"
    return str(value)


def to_epoch(text):
    """A time of `bctl worker --since/--until` as the `@EPOCH` the worker takes."""
    epoch = text
    if not EPOCH.fullmatch(text):
        try:
            moment = datetime.datetime.fromisoformat(text.replace(" UTC", "+00:00"))
            epoch = f"@{int(moment.timestamp())}"
        except (ValueError, OverflowError, OSError):
            pass
    if not EPOCH.fullmatch(epoch):
        raise argparse.ArgumentTypeError(f"{text!r}: a time as 2026-10-30 16:45 or @EPOCH")
    return epoch


def print_worker(answer, indent=""):
    """A worker's answer, a field a line and a line per object of a list, then its log. Only
    printable characters: the worker runs the jobs of every bundle."""

    def show(text):
        print("".join(char if char.isprintable() else "?" for char in text))

    for key, value in answer.items():
        if key == "lines":
            continue
        if type(value) is dict and any(type(item) in (dict, list) for item in value.values()):
            show(f"{indent}{key}:")
            print_worker(value, indent + "  ")
        elif type(value) is list and any(type(item) is dict for item in value):
            show(f"{indent}{key}: {len(value)}")
            for item in value:
                show(f"{indent}  {format_field(key, item)}")
        else:
            show(f"{indent}{key}: {format_field(key, value)}")
    for line in answer.get("lines", ()):
        show(line)


def format_cores(count):
    return "1 core" if count == 1 else f"{count} cores"


def print_runs(answer):
    now = time.time()
    for run in answer["running"]:
        cores = format_cores(run["need"]) if run["need"] else "shared"
        cores = "lent" if run["lent"] else cores
        span = format_span(now - run["started"])
        print(f"running   {run['bundle']:50} {run['kind']:6} {cores:7} {span:>7}  {run['label']}")
    for place, run in enumerate(answer["queue"], 1):
        cores, span = format_cores(run["need"]), format_span(now - run["queued"])
        print(
            f"queued {place:<2} {run['bundle']:50} {run['kind']:6} {cores:7} {span:>7}"
            f"  {run['label']}",
        )
    for job in answer.get("remote", ()):
        span, where = format_span(now - job["since"]), f"@{job['worker']}"
        print(f"{job['state']:9} {job['bundle']:50} {job['kind']:6} {where:7} {span:>7}")
    for worker in answer.get("silent", ()):
        last = worker["since"] and time.strftime("%H:%M", time.localtime(worker["since"]))
        print(f"@{worker['worker']}: no answer " + (f"since {last}" if last else "yet"))
    if answer["running"] or answer["queue"] or answer.get("remote") or answer.get("silent"):
        print()
    print(
        f"{answer['cores'] - answer['free']}/{answer['cores']} cores taken (CPUs {answer['cpus']}),"
        f" {answer['available']} GB of memory available, {format_room(answer)}"
        f"{answer['min_free']:g} GB kept free",
    )


def print_place(place):
    now = time.time()
    ahead = ", ".join(
        f"{run['bundle']} ({run['kind']}, {format_span(now - run['started'])})"
        for run in place["ahead"]
    )
    what = "memory on the host" if place["blocker"] == "memory" else format_cores(place["need"])
    print(
        f"bctl run: waits for {what}, place {place['place']} in the queue."
        + (f" Running: {ahead}." if ahead else ""),
        file=sys.stderr,
    )


def wait_for_cores(body):
    """Queue a run and print where it waits: the daemon's answer once it starts, or None and why
    when the queue does not answer.
    """
    told, deadline = None, None
    while True:
        socket_path = next((path for path in SOCKETS if path.exists()), None)
        if socket_path is None:
            return None, "no bundle-ctl socket"
        connection = UnixConnection(socket_path, RUN_ANSWER)
        headers = {"Content-Type": "application/json"}
        try:
            connection.request("POST", "/run", body=json.dumps(body).encode(), headers=headers)
            response = connection.getresponse()
            if response.status != 200:
                error = json.loads(response.read() or b"{}").get("error", "")
                return None, f"{response.status} {error}".strip()
            for line in response:
                answer, deadline = json.loads(line), None
                if "cpus" in answer or "remote" in answer:
                    return answer, None
                if answer != told:
                    if told is None and os.environ.get("CLAUDECODE"):
                        print(
                            "bctl run: a foreground call that outlives its timeout goes to the"
                            " background, and is stopped 10 minutes later: start a long run in"
                            " the background.",
                            file=sys.stderr,
                        )
                    told = answer
                    print_place(answer)
            reason = "the daemon closed the connection"
        except (OSError, ValueError, http.client.HTTPException) as error:
            reason = str(error) or type(error).__name__
        finally:
            connection.close()
        deadline = deadline or time.monotonic() + RUN_RETRY
        if time.monotonic() > deadline:
            return None, reason
        time.sleep(3)


def run(args):
    command = args.run_command[1:] if args.run_command[:1] == ["--"] else args.run_command
    body = {
        "kind": args.kind,
        "label": args.label or " ".join(command),
        "route": bool(args.route and command),
        "session": os.environ.get("AGENT_CTL_SESSION") or os.environ.get("CLAUDE_CODE_SESSION_ID"),
        "shell": not command,
        "workers": args.workers,
    }
    answer, reason = wait_for_cores(body)
    if answer and "remote" in answer:
        import remote

        base = request("GET", "/whoami").get("base") or "master"
        code = remote.run(command, answer["remote"], args.kind, args.workers, base)
        if code is not None:
            sys.exit(code if 0 <= code < 256 else 1)
        answer, reason = wait_for_cores({**body, "route": False})
    if answer is None:
        if args.require_slot:
            sys.exit(f"bctl run: cannot start without a queue slot ({reason})")
        print(f"bctl run: no run queue ({reason}), running without it", file=sys.stderr)
    else:
        if answer["waited"] >= 5:
            cores = f"on {format_cores(answer['need'])}" if answer["need"] else "on shared cores"
            print(
                f"bctl run: started after {format_span(answer['waited'])}, {cores}",
                file=sys.stderr,
            )
        try:
            os.sched_setaffinity(0 if command else os.getppid(), answer["cpus"])
        except OSError as error:
            if args.require_slot:
                sys.exit(f"bctl run: cannot pin to the assigned cores ({error})")
            print(f"bctl run: not pinned to its cores: {error}", file=sys.stderr)
    if command:
        try:
            os.execvp(command[0], command)
        except OSError as error:
            sys.exit(f"bctl run: {command[0]}: {error.strerror}")


def add_task_arguments(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--task", help="run this prompt in the bundle, with Claude")
    group.add_argument("--task-file", type=pathlib.Path, help="same, read from a file")
    parser.add_argument(
        "--after",
        metavar="HH:MM",
        help="with a task: it starts no sooner than this time of the host, today or tomorrow",
    )
    parser.add_argument(
        "--paused",
        action="store_true",
        help="with a task: it waits in the queue until `bctl schedule BUNDLE spot`",
    )
    parser.add_argument(
        "--priority",
        type=int,
        help="with a task: higher leaves the queue first, from -100 to 100 (default: the priority"
        " of this agent's own task, 0 from the host)",
    )
    parser.add_argument(
        "--provider",
        choices=("claude", "gemini"),
        help="with a task: the agent provider (default claude)",
    )
    parser.add_argument(
        "--model",
        choices=("haiku", "opus", "sonnet", "gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen"),
        help="with a task: the model of its agent (default opus for claude, gemini-4-neon for gemini)",
    )
    parser.add_argument(
        "--effort",
        choices=("low", "medium", "high", "xhigh"),
        help="with a task: the effort of its agent (default medium)",
    )
    parser.add_argument(
        "--where",
        choices=("auto", "local", "worker"),
        help="with a task: the machine of its agent, auto a worker with a place, else here"
        " (default auto; README.md, Remote agents)",
    )


def read_task(args):
    if args.task_file:
        return args.task_file.read_text()
    return args.task


def wait_held(held, seconds):
    deadline = time.monotonic() + seconds
    while True:
        wait = max(0, min(50, round(deadline - time.monotonic())))
        answer = request("GET", f"/held?id={held}&wait={wait}", timeout=70)
        if answer["state"] != "waits" or not wait:
            break
    print(answer["text"])
    sys.exit({"refused": 126, "sent": 0, "waits": 75}.get(answer["state"], 1))


def follow(job_id, again=None):
    """Print the log of a job until it ends. `again` starts the job anew once a restart of the
    daemon killed it, and returns its id."""
    offset = 0
    while True:
        path = f"/job?id={job_id}&offset={offset}&wait=50"
        try:
            answer = request("GET", path, timeout=70, retry=RUN_RETRY)
        except JobGone:
            if again is None:
                sys.exit("bctl: a restart of bundle-ctl killed the job: send the command again")
            print("\nbctl: a restart of bundle-ctl killed the job, asked again", file=sys.stderr)
            job_id, offset = again(), 0
            continue
        sys.stdout.write(answer["log"])
        sys.stdout.flush()
        offset = answer["offset"]
        if answer["state"] == "failed":
            sys.exit(f"bctl: {answer['result']['error']}")
        if answer["state"] == "done":
            return answer["result"]


def ready_heads(workspace, author):
    heads = {}
    for repo in workspace.iterdir():
        if not (repo / ".git").exists():
            continue
        branch = subprocess.run(["git", "-C", str(repo), "symbolic-ref", "--short", "-q", "HEAD"],
                                text=True, capture_output=True)
        if branch.returncode == 1:  # detached dependency
            continue
        branch.check_returncode()
        if branch.stdout.strip() == author:
            heads[repo.name] = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                                       text=True).strip()
    if not heads:
        raise SystemExit("No checked-out repository is on this bundle's branch")
    return heads


def main():
    parser = argparse.ArgumentParser(prog="bctl")
    parser.add_argument("--json", action="store_true", help="print the raw answer")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "review-ready",
        help="mark all committed branches ready for independent review, once they are final:"
        " a new one stops the reviewer of the last one",
    )
    commands.add_parser("review-status", help="read the current linked revisions and reviewer verdict")
    verdict = commands.add_parser("review-verdict", help="post the verdict from the assigned review bundle")
    verdict.add_argument("author")
    verdict.add_argument("id")
    verdict.add_argument("decision", choices=("agree", "challenge"))
    verdict.add_argument("--file", type=pathlib.Path, required=True)
    commands.add_parser("whoami", help="the bundle of this container, its base and parent")
    commands.add_parser("status", help="every local bundle: behind/conflict per repo, open")
    commands.add_parser("queue", help="the agent tasks that wait, and the memory left on the host")
    force = commands.add_parser("force-queue", help="let the tasks queued now start over the cap")
    force.add_argument("bundle", nargs="?", help="default: every task queued now")
    commands.add_parser("branches", help="gbs: every local bundle with its PR, grouped")
    create = commands.add_parser("create", help="a new bundle BASE-NAME<suffix>, branched on BASE")
    create.add_argument("base")
    create.add_argument("name")
    create.add_argument(
        "--branch-repo",
        action="append",
        dest="branch_repos",
        help="repo that gets the branch, repeatable (default: odoo)",
    )
    create.add_argument("--no-open", action="store_true")
    add_task_arguments(create)
    fetch = commands.add_parser(
        "fetch",
        help="an existing bundle from runbot or the dev remotes, or the bundle of a PR",
    )
    fetch.add_argument("name")
    fetch.add_argument("--no-open", action="store_true")
    add_task_arguments(fetch)
    fetch.add_argument(
        "--hold",
        action="store_true",
        help="with a task and a PR link: hold it for Seb's yes in hok, which fetches the bundle",
    )
    open_ = commands.add_parser("open", help="a VS Code window on a local bundle")
    open_.add_argument("bundle", nargs="?")
    add_task_arguments(open_)
    open_.add_argument(
        "--cut",
        action="store_true",
        help="no bundle: the sessions a crash or a restart cut, with --resume asked in hok",
    )
    open_.add_argument(
        "--resume",
        action="store_true",
        help="go on with the bundle's last Claude session: the task is its next prompt",
    )
    open_.add_argument(
        "--terminal",
        action="store_true",
        help="the agent terminal on the bundle's last Claude session, or a new one, with no prompt",
    )
    open_.add_argument(
        "--wait",
        default=0,
        type=int,
        help="a task held for Seb, or --cut: seconds to wait for his answer",
    )
    open_.add_argument(
        "--hold",
        action="store_true",
        help="with a task: hold it for Seb's yes in hok, as the task of another bundle",
    )
    commands.add_parser("build", help="make the bundle of this container, started bare")
    add_repo = commands.add_parser(
        "add-repo",
        help="the worktree of a repo the bundle was made without (design-themes, documentation,"
        " runbot, o-sfu, o-spreadsheet)",
    )
    add_repo.add_argument("repo")
    add_repo.add_argument("bundle", nargs="?", help="default: the bundle of this container")
    delete = commands.add_parser("delete", help="ask Seb in hok to delete a bundle")
    delete.add_argument("bundle", nargs="?", help="default: the bundle of this container")
    delete.add_argument(
        "--drop",
        action="append",
        default=[],
        help="a commit no PR needs, listed in hok: lost when no remote has it",
        metavar="COMMIT",
    )
    delete.add_argument("--reason", required=True, help="the line Seb reads before his yes")
    delete.add_argument("--wait", default=0, type=int, help="seconds to wait for his answer")
    node_modules = commands.add_parser(
        "node-modules",
        help="build the node_modules of a base again, once its package.json changed",
    )
    node_modules.add_argument("base", nargs="?", help="default: the base of this container")
    node_modules.add_argument("--reason", help="the line Seb reads before his yes")
    node_modules.add_argument("--wait", default=0, type=int, help="seconds to wait for his answer")
    free_disk = commands.add_parser("free-disk", help="free disk space, after Seb's yes")
    free_disk.add_argument("--reason", help="the line Seb reads before his yes")
    free_disk.add_argument("--wait", default=0, type=int, help="seconds to wait for his answer")
    run_ = commands.add_parser("run", help="a heavy command, once the host has cores for it")
    run_.add_argument(
        "--kind",
        choices=("browser", "cargo", "hoot", "odoo", "other", "server", "shell"),
        default="other",
        help="what runs: a server and a shell share the cores and never wait (default other)",
    )
    run_.add_argument("--require-slot", action="store_true", help=argparse.SUPPRESS)
    run_.add_argument("--label", help="what `bctl runs` shows (default: the command)")
    run_.add_argument(
        "--route",
        action="store_true",
        help="may run on a remote worker when one takes it (README.md, Remote runs)",
    )
    run_.add_argument("--workers", default=1, type=int, help="the workers of a hoot run")
    run_.add_argument("run_command", metavar="COMMAND", nargs=argparse.REMAINDER)
    move = commands.add_parser("move", help="put the queued task of a bundle at another place")
    move.add_argument("bundle")
    move.add_argument("place", type=int, help="from 1, as bctl queue counts")
    bring = commands.add_parser(
        "bring-back", help="the agent of a bundle back from its worker, its session going on here"
    )
    bring.add_argument("bundle")
    place = commands.add_parser(
        "place", help="the agent of a bundle here or on a worker, its session going on there"
    )
    place.add_argument("bundle")
    place.add_argument("where", help="auto, local, or a worker of BUNDLE_CTL_WORKERS")
    requeue = commands.add_parser(
        "requeue",
        help="queue the session of a bundle's agent again, and close its window after its turn",
    )
    requeue.add_argument("bundle")
    waits = requeue.add_mutually_exclusive_group()
    waits.add_argument(
        "--paused",
        action="store_true",
        help="it waits in the queue until `bctl schedule BUNDLE spot`",
    )
    waits.add_argument(
        "--github",
        action="store_true",
        help="it waits in the queue until the GitHub connection of the host is up",
    )
    close = commands.add_parser(
        "close",
        help="close the agent window of a bundle whose claude is idle (host only)",
    )
    close.add_argument("bundle")
    close.add_argument("--force", action="store_true", help="stop it in a turn too")
    schedule = commands.add_parser("schedule", help="set when the queued task of a bundle starts")
    schedule.add_argument("bundle")
    schedule.add_argument(
        "when",
        help="spot: once a slot is free, manual: once scheduled again, HH:MM: at that time",
    )
    commands.add_parser("runs", help="the heavy commands that run and the ones that wait")
    worker = commands.add_parser("worker", help="a read of a worker: state, log, memory or disk")
    worker.add_argument("worker", help="a worker of BUNDLE_CTL_WORKERS")
    worker.add_argument("what", choices=("state", "log", "memory", "disk"))
    worker.add_argument("--lines", type=int, default=100, help="the lines of the log, 2000 at most")
    for key in ("since", "until"):
        worker.add_argument(f"--{key}", type=to_epoch, help="2026-10-30 16:45 or @EPOCH")
    unqueue = commands.add_parser("unqueue", help="drop the queued task of a bundle")
    unqueue.add_argument("bundle")
    switch = commands.add_parser("switch-provider", help="continue an exact bundle session in Deck")
    switch.add_argument("bundle")
    switch.add_argument("provider", choices=("codex",))
    switch.add_argument("--session", required=True)
    switch.add_argument("--return-to-local", action="store_true", help="return the worker's worktree first")
    args = parser.parse_args()
    if args.command == "open" and (
        bool(args.bundle) == args.cut or (args.cut and (args.terminal or read_task(args)))
    ):
        parser.error("open: a BUNDLE, or --cut with no task nor --terminal")
    if (
        args.command == "open"
        and args.hold
        and (read_task(args) is None or args.terminal or (args.bundle == "ops" and args.resume))
    ):
        parser.error("open --hold: a task, and on ops a task alone")
    if args.command == "fetch" and args.hold and read_task(args) is None:
        parser.error("fetch --hold: a task")

    printer = None
    if args.command == "run":
        return run(args)
    if args.command == "switch-provider":
        body = {"bundle": args.bundle, "session": args.session, "provider": args.provider}
        if args.return_to_local:
            body["return_to_local"] = True
        answer = request("POST", "/switch-provider", body)
        if answer.get("delivery") == "returning_worktree":
            print(f"{args.bundle}: waiting for the worker to return its worktree", file=sys.stderr)
            deadline = time.monotonic() + 15 * 60
            while answer.get("delivery") == "returning_worktree" and time.monotonic() < deadline:
                time.sleep(5)
                answer = request("POST", "/switch-provider", body)
    elif args.command == "runs":
        answer = request("GET", "/runs")
        printer = print_runs
    elif args.command == "worker":
        window = {key: getattr(args, key) for key in ("since", "until") if getattr(args, key)}
        query = urllib.parse.urlencode(
            {"worker": args.worker, "what": args.what, "lines": args.lines, **window}
        )
        answer = request("GET", f"/worker?{query}")
        printer = print_worker
    elif args.command == "review-ready":
        gate = os.environ.get("GIT_SSH_COMMAND") or "/opt/git-gate/git-gate-ssh"
        identity = request("GET", "/whoami")
        if not identity.get("bundle"):
            sys.exit("Mark the bundle ready from its own container")
        heads = ready_heads(pathlib.Path("/workspace"), identity["bundle"])
        result = subprocess.run([*shlex.split(gate), "--review-ready"], input=json.dumps(heads), stdout=subprocess.PIPE, text=True)
        if result.returncode:
            sys.exit(result.returncode)
        answer = request("POST", "/review", {"action": "ready", "id": result.stdout.strip()})
    elif args.command == "review-status":
        answer = request("POST", "/review", {"action": "status"})
    elif args.command == "review-verdict":
        answer = request("POST", "/review", {"action": "verdict", "author": args.author, "id": args.id,
                                              "decision": args.decision, "report": args.file.read_text()})
    elif args.command == "whoami":
        answer = request("GET", "/whoami")
    elif args.command == "status":
        answer = request("GET", "/status")
        printer = print_status
    elif args.command == "queue":
        answer = request("GET", "/queue")
        printer = print_queue
    elif args.command == "force-queue":
        answer = request("POST", "/force-queue", {"bundle": args.bundle} if args.bundle else {})
        printer = print_queue
    elif args.command == "move":
        answer = request("POST", "/move", {"bundle": args.bundle, "place": args.place})
        printer = print_queue
    elif args.command == "bring-back":
        answer = follow(request("POST", "/bring-back", {"bundle": args.bundle})["job"])
    elif args.command == "place":
        answer = request("POST", "/place", {"bundle": args.bundle, "where": args.where})
        if "job" in answer:
            answer = follow(answer["job"])
        else:
            printer = print_placed
    elif args.command == "requeue":
        body = {"bundle": args.bundle, "paused": args.paused}
        answer = request("POST", "/requeue", {**body, "github": True} if args.github else body)
        printer = print_requeued
    elif args.command == "close":
        answer = request("POST", "/close", {"bundle": args.bundle, "force": args.force})
        printer = print_closed
    elif args.command == "schedule":
        answer = request("POST", "/schedule", {"bundle": args.bundle, "when": args.when})
        printer = print_queue
    elif args.command == "unqueue":
        answer = request("POST", "/unqueue", {"bundle": args.bundle})
        printer = print_unqueued
    elif args.command == "build":

        def build():
            answer = request("POST", "/build", {})
            if "job" not in answer:
                print_build_queued(answer)
                sys.exit(75)
            return answer["job"]

        answer = follow(build(), again=build)
    elif args.command == "add-repo":
        answer = request("POST", "/add-repo", {"bundle": args.bundle, "repo": args.repo})
        answer = follow(answer["job"])
    elif args.command == "delete":
        answer = request(
            "POST",
            "/delete",
            {"bundle": args.bundle, "drop": args.drop, "reason": args.reason},
        )
        printer = print_deletion
        if args.wait:
            print_deletion(answer)
            sys.stdout.flush()
            wait_held(answer["held"], args.wait)
    elif args.command == "node-modules":
        given = {"base": args.base, "reason": args.reason}
        body = {key: value for key, value in given.items() if value}
        answer = request("POST", "/node-modules", body)
        if "job" in answer:
            answer = follow(answer["job"])
        else:
            printer = print_node_modules
            if args.wait and "held" in answer:
                print_node_modules(answer)
                sys.stdout.flush()
                wait_held(answer["held"], args.wait)
    elif args.command == "free-disk":
        answer = request("POST", "/free-disk", {"reason": args.reason} if args.reason else {})
        printer = print_free_disk
        if args.wait:
            print_free_disk(answer)
            sys.stdout.flush()
            wait_held(answer["held"], args.wait)
    elif args.command == "open" and args.cut:
        if args.resume:
            answer = request("POST", "/open", {"cut": True, "resume": True})
        else:
            answer = request("GET", "/cut")
        printer = print_cut
        if answer.get("held") and args.wait:
            print_cut(answer)
            sys.stdout.flush()
            wait_held(answer["held"], args.wait)
    elif args.command == "branches" and args.json:
        answer = request("GET", "/branches", timeout=150)
    elif args.command == "branches":
        width = shutil.get_terminal_size().columns
        answer = request("GET", f"/branches?format=table&width={width}", timeout=150)
        printer = print_table
    else:
        if args.command == "create":
            body = {"base": args.base, "name": args.name, "open": not args.no_open}
            if args.branch_repos:
                body["branch_repos"] = args.branch_repos
        elif args.command == "fetch":
            body = {"name": args.name, "open": not args.no_open}
        else:
            body = {"bundle": args.bundle}
        task = read_task(args)
        if getattr(args, "terminal", False):
            body["terminal"] = True
        if getattr(args, "resume", False):
            body["resume"] = True
            task = task or GO_ON
        if task is not None:
            body["task"] = task
        if task is not None and os.environ.get("AGENT_WINDOW", "").startswith("ops-"):
            body["window"] = os.environ["AGENT_WINDOW"]
        if args.after is not None:
            body["after"] = args.after
        if args.paused:
            body["paused"] = True
        if args.priority is not None:
            body["priority"] = args.priority
        if getattr(args, "provider", None) is not None:
            body["provider"] = args.provider
        if args.model is not None:
            body["model"] = args.model
        if args.effort is not None:
            body["effort"] = args.effort
        if getattr(args, "where", None) is not None:
            body["where"] = args.where
        if getattr(args, "hold", False) and getattr(args, "bundle", None) == "ops":
            answer = request("POST", "/hold-ops", {"task": task})
        elif getattr(args, "hold", False):
            answer = request("POST", "/hold-task", body)
        else:
            answer = request("POST", f"/{args.command}", body)
        if "job" in answer:
            answer = follow(answer["job"])
        if "held" in answer:
            printer = print_held_task
            if getattr(args, "wait", 0):
                print_held_task(answer)
                sys.stdout.flush()
                wait_held(answer["held"], args.wait)
    if args.json or printer is None:
        print(json.dumps(answer, indent=2))
    else:
        printer(answer)


if __name__ == "__main__":
    main()

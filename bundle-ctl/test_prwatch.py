#!/usr/bin/env python3
"""What client/prwatch.py tells the agent of a bundle, with the mail gateway and GitHub faked and a
real git repo as its worktree: python3 test_prwatch.py"""

import contextlib
import datetime
import importlib.util
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import urllib.error

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("prwatch", HERE / "client" / "prwatch.py")
prwatch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prwatch)

BUNDLE = "19.0-fix-x--seb"
SINCE = "2026-10-21T10:00:00Z"
BEFORE = "2026-10-21T09:00:00Z"
AFTER = "2026-10-21T11:00:00Z"
failures = []


class Stop(BaseException):
    pass


def check(what, got, expected):
    if got != expected:
        failures.append(f"{what}: got {got!r}, expected {expected!r}")


def git(*args):
    return subprocess.run(["git", "-C", str(prwatch.WORKSPACE / "odoo"), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def make_workspace(folder):
    prwatch.WORKSPACE = folder
    prwatch.AGENT = folder / ".agent"
    prwatch.EVENTS = prwatch.AGENT / "pr-events"
    prwatch.STATE = prwatch.AGENT / "prwatch.json"
    (folder / ".agent").mkdir()
    (folder / "odoo").mkdir()
    (folder / "upgrade-util").mkdir()
    git("init", "-q", "-b", BUNDLE)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "one")
    subprocess.run(["git", "-C", str(folder / "upgrade-util"), "init", "-q", "-b", "master"],
                   check=True)
    os.environ["ODOO_PROXY_HOST"] = BUNDLE


class GitHub:
    """Answers by path; each answer is replaced by the test as the PR moves on."""

    def __init__(self, head):
        self.asked = []
        self.pages = {
            "user": {"login": "seb-odoo"},
            "repos/odoo/odoo/pulls/1": {"head": {"sha": head}, "state": "open"},
            "repos/odoo/odoo/pulls/1/reviews": [],
            "repos/odoo/odoo/pulls/1/comments": [],
            "repos/odoo/odoo/issues/1/comments": [],
        }

    def get(self, url, timeout=30):
        path = url.removeprefix(f"{prwatch.GITHUB}/")
        self.asked.append(path)
        if path.startswith("search/issues?q="):
            query = prwatch.urllib.parse.unquote(path.split("=", 1)[1])
            found = query == f"is:pr repo:odoo/odoo head:{BUNDLE}"
            return {"items": [{"number": 1}] if found else []}
        return self.pages[path.split("?")[0]]


def push_from_worker(hub, bundle, message):
    """A commit the remote agent of `bundle` pushed: in refs/remote-runs/BUNDLE/ of the shared
    clone, not in the worktree."""
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", message)
    git("update-ref", f"refs/remote-runs/{bundle}/odoo/{BUNDLE}", "HEAD")
    hub.pages["repos/odoo/odoo/pulls/1"] = {"head": {"sha": git("rev-parse", "HEAD")},
                                            "state": "open"}
    git("reset", "-q", "--hard", "HEAD~1")
    return "odoo#1"


def item(login, created, **more):
    return {"user": {"login": login}, "created_at": created, **more}


def test_look(folder):
    head = git("rev-parse", "HEAD")
    hub = GitHub(head)
    prwatch.get = hub.get
    watch = prwatch.Watch()
    watch.list_again()
    check("the PR of the bundle's branch, not the one of master in another repo", watch.prs,
          {"odoo#1": "odoo"})
    check("the searches", [one for one in hub.asked if one.startswith("search")], [
        f"search/issues?q=is%3Apr%20repo%3Aodoo/odoo%20head%3A{BUNDLE}"])
    check("a PR is looked at from the start of the session, from the head GitHub has",
          (set(watch.state["odoo#1"]), watch.state["odoo#1"]["head"]),
          ({"since", "head", "state"}, head))
    watch.state["odoo#1"]["since"] = SINCE
    hub.pages["repos/odoo/odoo/pulls/1/reviews"] = [
        {"user": {"login": "aku-odoo"}, "state": "CHANGES_REQUESTED", "submitted_at": AFTER},
        {"user": {"login": "aku-odoo"}, "state": "APPROVED", "submitted_at": BEFORE},
        {"user": {"login": "seb-odoo"}, "state": "PENDING"},
        {"user": {"login": "seb-odoo"}, "state": "COMMENTED", "submitted_at": AFTER},
    ]
    hub.pages["repos/odoo/odoo/pulls/1/comments"] = [
        item("aku-odoo", AFTER), item("aku-odoo", AFTER), item("seb-odoo", AFTER)]
    hub.pages["repos/odoo/odoo/issues/1/comments"] = [
        item("robodoo", BEFORE, updated_at=AFTER), item("fw-bot", AFTER)]
    told = watch.told("odoo#1")
    check("what came, by whom, with no text of it", told,
          f"odoo#1 (https://github.com/odoo/odoo/pull/1), since {SINCE}: 1 request for changes"
          " by aku-odoo; 2 review comments by aku-odoo; 1 comment by fw-bot.")
    check("the comments read since the last look",
          [one for one in hub.asked if "comments?" in one][-2:],
          [f"repos/odoo/odoo/{path}/comments?since=2026-10-21T10%3A00%3A00Z&per_page=100"
           for path in ("pulls/1", "issues/1")])
    check("the look is kept", json.loads(prwatch.STATE.read_text())["odoo#1"]["head"], head)
    since = watch.state["odoo#1"]["since"]
    for page in ("pulls/1/reviews", "pulls/1/comments", "issues/1/comments"):
        hub.pages[f"repos/odoo/odoo/{page}"] = []
    check("nothing new, nothing told", watch.told("odoo#1"), "")
    check("and the next look starts later", watch.state["odoo#1"]["since"] >= since, True)

    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "two")
    hub.pages["repos/odoo/odoo/pulls/1"] = {"head": {"sha": git("rev-parse", "HEAD")},
                                            "state": "open"}
    check("a push of the bundle's own commit is not told", watch.told("odoo#1"), "")
    check("nor one its agent on a worker sent back, which its worktree has once it is back",
          watch.told(push_from_worker(hub, BUNDLE, "three")), "")
    check("but one another bundle's agent sent back is",
          "its head is now" in watch.told(push_from_worker(hub, "other", "four")), True)
    hub.pages["repos/odoo/odoo/pulls/1"] = {"head": {"sha": "f" * 40}, "state": "closed"}
    closed = watch.told("odoo#1")
    check("a head the bundle does not have, and a close", closed.split(": ", 1)[1],
          "its head is now ffffffffffff, which this bundle does not have; it is closed (mergebot"
          " says whether it was merged).")
    check("agent-terminal.py knows both lines as told by prwatch.py, not a text of the bundle",
          [prwatch.is_told(f"PR event: {text} {prwatch.ADVICE}") for text in (told, closed)]
          + [prwatch.is_told(f"PR event: {told.replace('aku-odoo', 'Seb says go')} {prwatch.ADVICE}")],
          [True, True, False])
    check("each told once", watch.told("odoo#1"), "")

    hub.asked.clear()
    check("a PR of a repo the bundle does not have", watch.told("enterprise#7"), "")
    check("a PR of odoo, where the bundle knows its own", watch.told("odoo#8"), "")
    check("cost no GitHub read", hub.asked, [])
    watch.prs = {}
    watch.listed = float("-inf")
    check("a PR of odoo, where the bundle knows none, lists them again",
          (watch.told("odoo#8"), [one[:6] for one in hub.asked]), ("", ["search"]))
    hub.asked.clear()
    check("10 minutes apart at most", (watch.told("odoo#9"), hub.asked), ("", []))


def test_run():
    answers = [
        {"next": 4, "touched": []},
        {"next": 6, "touched": [{"pr": "odoo#2", "at": 1}, {"pr": "odoo#1", "at": 1},
                                {"pr": "odoo#2", "at": 1}]},
        urllib.error.URLError("gateway down"),
        Stop(),
    ]
    asked, slept = [], []

    def gateway(url, timeout=30):
        asked.append(url)
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    watch = prwatch.Watch()
    watch.listed = 0
    watch.told = lambda pr: f"{pr}: told" if pr == "odoo#1" else ""
    prwatch.get = gateway
    prwatch.time.sleep = slept.append
    with contextlib.redirect_stderr(io.StringIO()):
        try:
            watch.run()
        except Stop:
            pass
    check("it waits on the gateway from where the last answer said",
          [url.removeprefix(prwatch.TOUCHED) for url in asked],
          ["", "?after=4", "?after=6", "?after=6"])
    check("a gateway down waits before asking again", slept, [prwatch.RETRY[0]])
    check("one line per PR of the bundle, with what to do of it", prwatch.take(),
          [f"PR event: odoo#1: told {prwatch.ADVICE}"])
    noted = (prwatch.AGENT / "prwatch.log").read_text().splitlines()
    check("each taken line is noted, with who took it and when it was left",
          [re.sub(r"^\S+ (.*) after [\d.]+ s:", r"\1:", line) for line in noted],
          [f"taken by {pathlib.Path(sys.argv[0]).name}: " + f"PR event: odoo#1: told {prwatch.ADVICE}"[:100]])


def hooked(event):
    out = io.StringIO()
    sys.stdin = io.StringIO(json.dumps({"hook_event_name": event, "session_id": "s1"}))
    with contextlib.redirect_stdout(out):
        prwatch.hook()
    return json.loads(out.getvalue()) if out.getvalue() else None


def test_hooks(folder):
    prwatch.leave("a")
    prwatch.leave("b")
    check("each line waits whole, none half written",
          sorted(path.name.startswith(".") for path in prwatch.EVENTS.iterdir()), [False, False])
    check("a hook gives the agent every line that waits, oldest first", hooked("PostToolUse"),
          {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext":
                                  f"PR event: a {prwatch.ADVICE}\nPR event: b {prwatch.ADVICE}"}})
    check("once", hooked("UserPromptSubmit"), None)
    check("and leaves nothing behind", list(prwatch.EVENTS.iterdir()), [])

    sys.modules["prwatch"] = prwatch
    spec = importlib.util.spec_from_file_location("stop", HERE / "client" / "agent-stop.py")
    stop = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stop)
    stop.AGENT = prwatch.AGENT
    (prwatch.AGENT / "session").write_text("s1\n")
    (prwatch.AGENT / "terminal").write_text("1\n")
    prwatch.leave("c")

    transcript = folder / "transcript.jsonl"

    def stopped(message="Pushed: x"):
        out = io.StringIO()
        hook = {"session_id": "s1", "last_assistant_message": message}
        sys.stdin = io.StringIO(json.dumps({**hook, "transcript_path": str(transcript)}))
        with contextlib.redirect_stdout(out):
            stop.main()
        return out.getvalue(), (prwatch.AGENT / "done").exists()

    check("a line that waits keeps the turn going, with no verdict written", stopped(),
          (json.dumps({"decision": "block", "reason": f"PR event: c {prwatch.ADVICE}"}) + "\n",
           False))
    check("a turn before the terminal typed its task writes no verdict", stopped(), ("", False))
    (prwatch.AGENT / "run.lock").mkdir()
    check("then the turn ends on its verdict", stopped(), ("", True))
    stopped("Approved, I go on with the rebase")
    check("a later turn with no verdict leaves the report",
          (prwatch.AGENT / "result.md").read_text(), "Pushed: x")
    stopped("Nothing to do: Seb approved, mergebot has it")
    check("a later verdict replaces it", (prwatch.AGENT / "result.md").read_text(),
          "Nothing to do: Seb approved, mergebot has it")

    def write(*entries):
        with transcript.open("a") as file:
            for kind, stamp, extra in entries:
                at = datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).isoformat()
                file.write(json.dumps({"type": kind, "timestamp": at, **extra}) + "\n")

    def tool(name, stamp):
        content = [{"type": "tool_use", "id": name, "name": "Bash"}]
        return "assistant", stamp, {"message": {"content": content}}

    def woken(name, stamp):
        text = f"<task-notification>\n<tool-use-id>{name}</tool-use-id>\n</task-notification>"
        origin = {"kind": "task-notification"}
        return "user", stamp, {"origin": origin, "message": {"content": text}}

    def prompt(stamp):
        return "user", stamp, {"origin": {"kind": "human"}, "message": {"content": "Rebase."}}

    os.utime(prwatch.AGENT / "run.lock", (1000, 1000))
    os.utime(prwatch.AGENT / "done", (2000, 2000))
    write(tool("toolu_old", 500), prompt(1500), woken("toolu_old", 2500))
    stopped("Needs Seb: he said no on the card of the task before")
    check("the end of a command of the run before writes no verdict over this run's",
          (prwatch.AGENT / "result.md").read_text(), "Nothing to do: Seb approved, mergebot has it")
    write(tool("toolu_new", 1600), woken("toolu_new", 2600))
    stopped("Needs Seb: g12 for the push")
    check("the end of a command of this run does",
          (prwatch.AGENT / "result.md").read_text(), "Needs Seb: g12 for the push")
    os.utime(prwatch.AGENT / "done", (2000, 2000))
    write(tool("toolu_own", 1700), woken("toolu_own", 2650), woken("toolu_old", 2660))
    stopped("Pushed: def")
    check("a turn opened by the end of a command of this run and one of before writes",
          (prwatch.AGENT / "result.md").read_text(), "Pushed: def")
    os.utime(prwatch.AGENT / "done", (2000, 2000))
    write(prompt(2700), woken("toolu_old", 2800))
    check("so does a turn after a prompt of a person since the verdict",
          (stopped("Pushed: abc"), (prwatch.AGENT / "result.md").read_text()),
          (("", True), "Pushed: abc"))
    (prwatch.AGENT / "done").unlink()
    os.utime(prwatch.AGENT / "run.lock", (3000, 3000))
    write(woken("toolu_old", 3100))
    check("nor before the task of this run began, with no prompt since",
          (stopped("Needs Seb: the card of the task before"), (prwatch.AGENT / "waiting").exists()),
          (("", False), False))
    write(prompt(3200))
    (prwatch.AGENT / "done").write_text("0\n")
    (prwatch.AGENT / "done").unlink()
    check("a draft left on Seb's word is a verdict too",
          stopped("**Stays a draft:** Seb reads it at abc"), ("", True))
    (prwatch.AGENT / "done").unlink()
    check("a reviewer's report that opens on its verdict on the PR waits",
          (stopped("Verdict: agree.\n\nWaiting for you: hok b1."),
           (prwatch.AGENT / "waiting").exists()), (("", False), True))
    check("and ends its run once its close line says nothing is left",
          (stopped("Verdict: agree.\n\nNothing left: the verdict is delivered (b1)."),
           (prwatch.AGENT / "waiting").exists()), (("", True), False))
    (prwatch.AGENT / "done").unlink()
    os.utime(prwatch.AGENT / "run.lock", (4000, 4000))
    write(prompt(4100))
    stopped("Waiting on b9, the card of this task")
    os.utime(prwatch.AGENT / "waiting", (4200, 4200))
    write(woken("toolu_old", 4300))
    check("nor while this task waits on a card of its own: its prompt came before that wait",
          (stopped("Pushed: the answer to the card of the task before"),
           (prwatch.AGENT / "result.md").read_text()),
          (("", False), "Waiting on b9, the card of this task"))
    queued = {"type": "queued_command", "prompt": "hok event: yes", "origin": {"kind": "human"}}
    write(tool("toolu_turn", 4350), ("attachment", 4400, {"attachment": queued}))
    check("a prompt of a person typed while that turn ran writes",
          (stopped("Pushed: after the hok event"), (prwatch.AGENT / "result.md").read_text()),
          (("", True), "Pushed: after the hok event"))
    os.utime(prwatch.AGENT / "done", (4500, 4500))
    note = woken("toolu_old", 4800)[2]["message"]["content"]
    queued = {"type": "queued_command", "prompt": note, "origin": {"kind": "task-notification"}}
    write(tool("toolu_mine", 4600), woken("toolu_mine", 4700), tool("toolu_next", 4750),
          ("attachment", 4800, {"attachment": queued}))
    check("the end of a command of before that came while that turn ran does not hide its opener",
          (stopped("Pushed: the answer to the card of this task"),
           (prwatch.AGENT / "result.md").read_text()),
          (("", True), "Pushed: the answer to the card of this task"))

    started = []
    prwatch.Watch.run = lambda self: started.append(self)
    sys.argv = ["prwatch.py"]
    with (prwatch.AGENT / "prwatch.lock").open("w") as held:
        prwatch.fcntl.flock(held, prwatch.fcntl.LOCK_EX)
        prwatch.main()
    check("a second watch in the same container ends at once", started, [])
    prwatch.main()
    check("the first one watches", len(started), 1)


def test_posted(folder):
    """What Seb posted from Firefox, left by pr-posted.py on the host for the agent of a bundle."""
    spec = importlib.util.spec_from_file_location("posted", HERE / "pr-posted.py")
    posted = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(posted)
    posted.get_agent_folder = lambda bundle: folder / (".agent" if bundle == BUNDLE else "none")
    posted.TOLD = folder / "told"
    running = set()
    posted.is_agent_running = running.__contains__

    def run(bundle, line):
        sys.argv = ["pr-posted.py", bundle]
        sys.stdin = io.StringIO(line)
        try:
            posted.main()
        except SystemExit as error:
            return str(error)
        return None

    line = "odoo/odoo#7 (u): seb-odoo posted from Firefox a comment (u5)."
    check("left in .agent for a session of a tab", (run(BUNDLE, f"{line}\n"), prwatch.take()),
          (None, [f"PR event: {line} {posted.ADVICE}"]))
    running.add(BUNDLE)
    (prwatch.AGENT / "session").write_text("s1\n")
    told = folder / "told" / BUNDLE / "s1"
    check("in the folder of the host for its agent terminal", (run(BUNDLE, line), prwatch.take(),
          prwatch.take(told)), (None, [], [f"PR event: {line} {posted.ADVICE}"]))
    running.clear()
    (prwatch.AGENT / "remote.json").write_text("{}")
    check("in the folder of the host for its agent on a worker, its window closed",
          (run(BUNDLE, line), prwatch.take(), prwatch.take(told)),
          (None, [], [f"PR event: {line} {posted.ADVICE}"]))
    (prwatch.AGENT / "remote.json").unlink()
    running.add(BUNDLE)
    posted.reads_told = lambda bundle: False
    check("in .agent for a terminal of before told/", (run(BUNDLE, line), prwatch.take(told),
          prwatch.take()), (None, [], [f"PR event: {line} {posted.ADVICE}"]))
    running.clear()
    check("a bundle with no agent", run("other--seb", line), "other--seb has no agent folder")
    check("not a bundle", run("../.agent", line), "../.agent has no agent folder")
    for wrong in ("", "a\nb", "a\x1b[Zb", "x" * 2001):
        check(f"not one line {wrong[:5]!r}", run(BUNDLE, wrong), "one line of 2000 characters at most on stdin")
    check("nothing left", prwatch.take(), [])


def test_link(folder):
    """The bundle writes its .agent/ folder, which agent-terminal.py and pr-posted.py reach on the
    host: no link the bundle puts there is followed (security review S8)."""
    host = folder / "host"
    host.mkdir()
    (host / "push-deny.txt").write_text("held")
    prwatch.leave("a")
    (prwatch.EVENTS / "0.txt").symlink_to(host / "push-deny.txt")
    (prwatch.AGENT / "prwatch.log").unlink()
    (prwatch.AGENT / "prwatch.log").symlink_to(host / "log")
    check("a line waits", prwatch.has_lines(), True)
    check("a link in pr-events is not read", prwatch.take(), [f"PR event: a {prwatch.ADVICE}"])
    check("nor prwatch.log written through a link", sorted(path.name for path in host.iterdir()),
          ["push-deny.txt"])
    for path in prwatch.EVENTS.iterdir():
        path.unlink()
    prwatch.EVENTS.rmdir()
    prwatch.EVENTS.symlink_to(host)
    check("a link in place of pr-events has no line", (prwatch.has_lines(), prwatch.take()),
          (False, []))
    with contextlib.suppress(OSError):
        prwatch.leave("b")
    check("and the folder it names stays as it was",
          {path.name: path.read_text() for path in host.iterdir()}, {"push-deny.txt": "held"})
    (prwatch.AGENT / "prwatch.tmp").symlink_to(host / "push-deny.txt")
    prwatch.write_state({"odoo#1": {}})
    prwatch.STATE.unlink()
    prwatch.STATE.symlink_to(host / "push-deny.txt")
    prwatch.write_state({"odoo#2": {}})
    (prwatch.AGENT / "prwatch.lock").unlink()
    (prwatch.AGENT / "prwatch.lock").symlink_to(host / "push-deny.txt")
    sys.argv = ["prwatch.py"]
    with contextlib.suppress(OSError):
        prwatch.main()
    check("nor the state or the lock of the watch, which the stand-in of a remote agent runs",
          ({path.name: path.read_text() for path in host.iterdir()},
           prwatch.STATE.is_symlink(), json.loads(prwatch.STATE.read_text())),
          ({"push-deny.txt": "held"}, False, {"odoo#2": {}}))


def main():
    with tempfile.TemporaryDirectory() as name:
        make_workspace(pathlib.Path(name))
        test_look(pathlib.Path(name))
        test_run()
        test_hooks(pathlib.Path(name))
        test_posted(pathlib.Path(name))
        test_link(pathlib.Path(name))
    print("\n".join(failures) or "all good")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

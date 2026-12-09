#!/usr/bin/env python3
"""Write .agent/done once a turn of an agent run ends on a verdict: on its first line, or a close
line that starts with "Nothing left".

The run is either in a terminal (agent-terminal.py) or handed over to the Claude tab: agent-run.sh
stops `claude -p` at its first tool call and the tab reruns that turn. A turn that ends without a
verdict line (a background job still running) leaves .agent/waiting instead. A turn that ends
before the terminal typed the task the daemon left for it (no .agent/run.lock) writes nothing.
Once the run gave its verdict, a later turn of the session (a PR event, a hok answer, Seb) writes
again only on a verdict of its own, which replaces the first. A turn that the end of a background
command of an earlier run opened writes nothing, with no prompt of a person since the verdict of
this run, or since its start: the task was typed while that command still ran (`shell`), and its
answer is not this run's.

A PR event that waits (client/prwatch.py) keeps any session of the bundle from ending its turn:
the turn goes on with it.
"""

import datetime
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import prwatch

AGENT = pathlib.Path("/workspace/.agent")
NOTHING_LEFT = re.compile(r"[*_\s]*nothing (is )?left\b", re.IGNORECASE)
SEPARATELY = re.compile(r"[*_\s]*Separately\s*:")
VERDICT = re.compile(
    r"(pushed:|ready to push|needs seb:|stays a draft:|blocked:|nothing to do:)", re.IGNORECASE
)
TOOL_USE_ID = re.compile(r"<tool-use-id>([A-Za-z0-9_-]{1,200})</tool-use-id>")
CHUNK = 1024 * 1024


def read(name):
    try:
        return (AGENT / name).read_text().strip()
    except OSError:
        return None


def is_verdict(message):
    """Whether an answer ends the run: a verdict on its first line, or a close line that says
    nothing is left, as a reviewer's report opens on its verdict on the PR (2026-12-09)."""
    lines = [line for line in message.splitlines() if line.strip()]
    while lines and SEPARATELY.match(lines[-1]):
        lines.pop()
    return bool(lines) and bool(
        VERDICT.match(lines[0].strip().lstrip("#*_` ")) or NOTHING_LEFT.match(lines[-1])
    )


def read_back(transcript):
    """The entries of a transcript, newest first, read by chunks from its end."""
    try:
        file = pathlib.Path(transcript).open("rb")
    except (OSError, TypeError):
        return
    with file:
        end, rest = file.seek(0, 2), b""
        while end > 0:
            start = max(0, end - CHUNK)
            file.seek(start)
            lines = (file.read(end - start) + rest).split(b"\n")
            rest = lines.pop(0) if start else b""
            for line in reversed(lines):
                try:
                    entry = json.loads(line)
                except (RecursionError, ValueError):
                    continue
                if isinstance(entry, dict):
                    yield entry
            end = start


def get_stamp(entry):
    try:
        stamp = datetime.datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
        return stamp.timestamp()
    except (AttributeError, KeyError, TypeError, ValueError):
        return 0


def get_content(entry):
    message = entry.get("message")
    return message.get("content") if isinstance(message, dict) else None


def get_origin(entry):
    """The origin of a prompt: a user entry, or an attachment for one typed while a turn ran."""
    origin = entry.get("origin") if entry.get("type") == "user" else None
    if entry.get("type") == "attachment" and isinstance(entry.get("attachment"), dict):
        origin = entry["attachment"].get("origin")
    return origin if isinstance(origin, dict) else None


def is_old_wake(transcript, started, since):
    """Whether the turn that ends was opened by the end of background commands all started before
    this run (`started`, s), with no prompt of a person since its verdict or its start (`since`).
    Read from the end: the prompts that opened the turn, then back to the calls they name."""
    names, opened = set(), False
    for entry in read_back(transcript):
        origin = get_origin(entry)
        prompt = origin is not None
        if entry.get("type") == "attachment" and prompt and origin.get("kind") != "human":
            continue
        if not opened:
            if prompt and origin.get("kind") == "task-notification":
                content = get_content(entry)
                text = content if isinstance(content, str) else json.dumps(content)
                if not (found := TOOL_USE_ID.search(text)):
                    return False
                names.add(found.group(1))
                continue
            if prompt and not names:
                return False
            if not names or not prompt and entry.get("type") != "assistant":
                continue
            opened = True
        stamp = get_stamp(entry)
        if prompt and origin.get("kind") == "human" and stamp >= since:
            return False
        blocks = get_content(entry) if entry.get("type") == "assistant" else None
        for block in blocks if isinstance(blocks, list) else []:
            if isinstance(block, dict) and block.get("id") in names:
                if stamp >= started:
                    return False
                names.discard(block["id"])
        if not names and stamp and stamp < since:
            return True
    return bool(names) or opened


def main():
    hook = json.load(sys.stdin)
    told = prwatch.take()
    if told:
        print(json.dumps({"decision": "block", "reason": "\n".join(told)}))
        return
    if (
        hook.get("session_id") != read("session")
        or (read("handoff") is None and read("terminal") is None)
        or not (AGENT / "run.lock").exists()
    ):
        return
    started = (AGENT / "run.lock").stat().st_mtime
    ends = (AGENT / "done", AGENT / "waiting")
    since = max([started, *(end.stat().st_mtime for end in ends if end.exists())])
    if is_old_wake(hook.get("transcript_path"), started, since):
        return
    message = hook.get("last_assistant_message") or ""
    verdict = is_verdict(message)
    if not verdict and read("done") is not None:
        return
    (AGENT / "result.md").write_text(message)
    if not verdict:
        (AGENT / "waiting").touch()
        return
    (AGENT / "done.tmp").write_text("0\n")
    (AGENT / "done.tmp").replace(AGENT / "done")
    (AGENT / "waiting").unlink(missing_ok=True)


if __name__ == "__main__":
    main()

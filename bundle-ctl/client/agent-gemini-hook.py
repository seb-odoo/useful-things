#!/usr/bin/env python3
"""Antigravity CLI (agy) lifecycle hooks for Odoo bundle containers.

Configured in bundle-ctl/client/gemini-config/hooks.json (mounted read-only at
/home/vscode/.gemini/config):

- pre-tool:       PreToolUse on run_command. Mirrors run-hook.py: denies new
                  commands while .agent/pause is set (bctl requeue), and wraps
                  heavy commands through `bctl.py run` via `overwrite`.
- pre-invocation: PreInvocation. Records the agy conversation UUID in
                  /workspace/.agent/agy-conversation, marks status busy, and
                  injects waiting PR events from prwatch.py as a systemMessage.
- stop:           Stop. Continues the turn when prwatch.py has waiting PR
                  events; otherwise marks status idle, reads the last assistant
                  reply of the current turn, and updates .agent/result.md,
                  .agent/done or .agent/waiting using agent-stop.py's verdict
                  rules.
"""

import importlib.util
import json
import os
import pathlib
import re
import shlex
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import prwatch  # noqa: E402


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RUN_HOOK = _load("bundle_run_hook", "run-hook.py")
AGENT_STOP = _load("bundle_agent_stop", "agent-stop.py")

AGENT = pathlib.Path("/workspace/.agent")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
CHUNK = 1024 * 1024


def _atomic_write(path, text):
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text)
    tmp.replace(path)


def _read(name):
    try:
        return (AGENT / name).read_text().strip()
    except OSError:
        return None


def _owns_bundle(conv_id):
    """Whether this hook invocation belongs to the bundle's primary agy agent (not a subagent or
    a separate interactive agy run in the same container)."""
    expected_session = _read("session")
    env_session = os.environ.get("BUNDLE_AGY_SESSION", "").strip()
    if expected_session and env_session != expected_session:
        return False
    saved_conv = _read("agy-conversation")
    if saved_conv and UUID_RE.fullmatch(saved_conv):
        if not isinstance(conv_id, str) or conv_id != saved_conv:
            return False
    return True


def _record_conversation(conv_id):
    if not isinstance(conv_id, str) or not UUID_RE.fullmatch(conv_id):
        return
    if not AGENT.is_dir():
        return
    saved = _read("agy-conversation")
    if saved and UUID_RE.fullmatch(saved):
        return
    try:
        _atomic_write(AGENT / "agy-conversation", f"{conv_id}\n")
    except OSError:
        pass


def _write_status(status):
    if not AGENT.is_dir():
        return
    try:
        _atomic_write(AGENT / "agy-status", f"{status}\n")
    except OSError:
        pass


def handle_pre_tool(data):
    left = RUN_HOOK.get_pause()
    if left is not None:
        return {
            "decision": "deny",
            "reason": (
                f"This agent goes back to the queue: its window closes in {left} seconds, and the"
                " session goes on later from here. Run no new command, and end your turn now on"
                " where the work is and what comes next. Your files and this conversation stay as"
                " they are."
            ),
        }
    tool_call = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    command = args.get("CommandLine")
    if not isinstance(command, str) or not command.strip():
        return {}
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) and data.get("cwd") else "/workspace"
    found = RUN_HOOK.classify(command, cwd)
    if not found:
        return {}
    kind, workers, label = found
    if not os.path.exists(RUN_HOOK.SOCKET):
        return {
            "decision": "deny",
            "reason": "The run queue socket is missing. This command needs a run queue slot.",
        }
    runs = RUN_HOOK.find_runs(command, cwd)
    if RUN_HOOK.has_background(command) and sum(
        run[0] not in {"server", "shell"} for run in runs or ()
    ) > 1:
        return {
            "decision": "deny",
            "reason": "Run heavy commands sequentially or use a separate command call for each background job.",
        }
    wrapped = RUN_HOOK.wrap(command, runs) or command
    here = RUN_HOOK.classify(wrapped, cwd)
    if here:
        kind, workers, label = here
        queue = (
            f"python3 {shlex.quote(str(RUN_HOOK.CLIENT))} run --kind {kind} --workers {workers}"
            f" --require-slot --label={shlex.quote(label[: RUN_HOOK.LABEL])}"
        )
        wrapped = f"{queue} || exit $?\n{wrapped}"
    if wrapped == command:
        return {}
    return {
        "decision": "allow",
        "overwrite": {"CommandLine": wrapped},
    }


def handle_pre_invocation(data):
    conv_id = data.get("conversationId")
    if not _owns_bundle(conv_id):
        return {}
    _record_conversation(conv_id)
    _write_status("busy")
    told = prwatch.take()
    if told:
        return {
            "injectSteps": [
                {"systemMessage": {"systemMessage": "\n".join(told)}},
            ],
        }
    return {}


def _pick_transcript(transcript_path):
    if not isinstance(transcript_path, str) or not transcript_path:
        return None
    path = pathlib.Path(transcript_path)
    full = path.with_name("transcript_full.jsonl")
    if full.is_file() and not full.is_symlink():
        return full
    if path.is_file() and not path.is_symlink():
        return path
    return None


def read_last_reply(transcript_path):
    """Return the last non-empty PLANNER_RESPONSE content after the last USER_INPUT."""
    target = _pick_transcript(transcript_path)
    if target is None:
        return ""
    for entry in AGENT_STOP.read_back(target):
        kind = entry.get("type")
        if kind == "USER_INPUT":
            return ""
        if kind == "PLANNER_RESPONSE":
            content = entry.get("content")
            if isinstance(content, str) and content.strip():
                return content
    return ""


def handle_stop(data):
    conv_id = data.get("conversationId")
    if not _owns_bundle(conv_id):
        return {"decision": "stop"}
    _record_conversation(conv_id)
    told = prwatch.take()
    if told:
        _write_status("busy")
        return {"decision": "continue", "reason": "\n".join(told)}
    _write_status("idle")
    if (_read("handoff") is None and _read("terminal") is None) or not (AGENT / "run.lock").exists():
        return {"decision": "stop"}
    reason = str(data.get("terminationReason") or "")
    if reason in {"ERROR", "USER_CANCELED"}:
        return {"decision": "stop"}
    message = read_last_reply(data.get("transcriptPath"))
    if not message:
        return {"decision": "stop"}
    verdict = AGENT_STOP.is_verdict(message)
    if not verdict and _read("done") is not None:
        return {"decision": "stop"}
    try:
        (AGENT / "result.md").write_text(message)
        if not verdict:
            (AGENT / "waiting").touch()
        else:
            _atomic_write(AGENT / "done", "0\n")
            (AGENT / "waiting").unlink(missing_ok=True)
    except OSError:
        pass
    return {"decision": "stop"}


HANDLERS = {
    "pre-tool": handle_pre_tool,
    "pre-invocation": handle_pre_invocation,
    "stop": handle_stop,
}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    handler = HANDLERS.get(mode)
    if handler is None:
        print(json.dumps({}))
        return
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    result = handler(data)
    print(json.dumps(result or {}))


if __name__ == "__main__":
    main()

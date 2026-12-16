#!/usr/bin/env python3
"""Start or reopen a bundle agent with Antigravity CLI (agy).

    agent-gemini.py [--terminal] SESSION [PROMPT]

Called by agent-run.sh when .agent/provider is "gemini" (or .agent/model is a
Gemini model). Keeps the same host-visible contract as Claude Code so
agent-terminal.py, agent-tmux.py, window-title.py, agent-list.py and Deck chat
work without special cases:

- launches prwatch.py alongside agy;
- writes ~/.claude/sessions/<pid>.json with sessionId, name, startedAt and live
  status ("busy" / "idle" / "waiting");
- mirrors ~/.gemini/antigravity-cli/brain/<conv-id>/.system_generated/logs/
  transcript_full.jsonl (or transcript.jsonl) into
  ~/.claude/projects/-workspace/<SESSION>.jsonl in Claude JSONL format.
"""

import contextlib
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
AGENT = pathlib.Path("/workspace/.agent")
CLAUDE_CONFIG = pathlib.Path(
    os.environ.get("CLAUDE_CONFIG_DIR") or pathlib.Path.home() / ".claude"
)
GEMINI_BRAIN = pathlib.Path.home() / ".gemini" / "antigravity-cli" / "brain"

GEMINI_MODELS = ("gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen")
DEFAULT_MODEL = "gemini-4-neon"
EFFORTS = ("low", "medium", "high", "xhigh")
NO_XHIGH_MODELS = {"gemini-4-carbon"}
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
TRAILING_META_RE = re.compile(
    r"\s*<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*", re.DOTALL
)
POLL_SECONDS = 0.5


def read_text(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text)
    tmp.replace(path)


def resolve_model_arg(model, effort):
    """Map bundle model + effort files to an agy --model value."""
    selected = model if model in GEMINI_MODELS else DEFAULT_MODEL
    level = effort if effort in EFFORTS else "medium"
    if selected in NO_XHIGH_MODELS and level == "xhigh":
        level = "high"
    return f"{selected}-{level}"


def find_binary():
    for candidate in (
        os.environ.get("BUNDLE_AGY_BINARY") or "",
        "/opt/google-switch/bin/agy",
        shutil.which("agy") or "",
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def unquote_arg(value):
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        try:
            parsed = json.loads(text)
            if isinstance(parsed, str):
                return parsed.strip()
        except ValueError:
            pass
    return text


def clean_user_content(text):
    if not isinstance(text, str):
        return ""
    match = USER_REQ_RE.search(text)
    if match:
        text = match.group(1)
    else:
        text = TRAILING_META_RE.sub("", text)
    return text.strip()


def translate_tool_call(call, call_id):
    if not isinstance(call, dict):
        return None
    name = str(call.get("name") or "").strip()
    if not name:
        return None
    raw_args = call.get("args") if isinstance(call.get("args"), dict) else call.get("arguments")
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except ValueError:
            raw_args = {}
    args = raw_args if isinstance(raw_args, dict) else {}
    mapped = {}
    if name == "run_command":
        # Map to Bash so window-title.py's hok-wait detection works unchanged.
        name = "Bash"
        cmd = unquote_arg(args.get("CommandLine") or args.get("command") or "")
        if cmd:
            mapped["command"] = cmd[:400]
        summary = unquote_arg(args.get("toolSummary") or args.get("description") or "")
        if summary:
            mapped["description"] = summary[:200]
    else:
        for src, dst in (
            ("toolSummary", "description"),
            ("Description", "description"),
            ("description", "description"),
            ("Path", "file_path"),
            ("path", "path"),
            ("file_path", "file_path"),
            ("CommandLine", "command"),
            ("command", "command"),
            ("query", "query"),
            ("Query", "query"),
            ("pattern", "pattern"),
            ("Pattern", "pattern"),
            ("url", "url"),
            ("Url", "url"),
        ):
            val = unquote_arg(args.get(src))
            if val and dst not in mapped:
                mapped[dst] = val[:240]
    return {"type": "tool_use", "id": call_id, "name": name, "input": mapped}


class TranscriptMirror:
    """Incrementally mirror an agy transcript into Claude's JSONL format and track live status."""

    def __init__(
        self,
        session,
        bundle,
        pid,
        started_ms,
        initial_status="busy",
        agent_dir=AGENT,
        claude_dir=CLAUDE_CONFIG,
        brain_dir=GEMINI_BRAIN,
    ):
        self.session = session
        self.bundle = bundle
        self.pid = pid
        self.started_ms = started_ms
        self.started_s = started_ms / 1000.0
        self.status = initial_status
        self.status_updated_ms = started_ms
        self.agent_dir = pathlib.Path(agent_dir)
        self.claude_dir = pathlib.Path(claude_dir)
        self.brain_dir = pathlib.Path(brain_dir)
        self.session_file = self.claude_dir / "sessions" / f"{pid}.json"
        self.target = self.claude_dir / "projects" / "-workspace" / f"{session}.jsonl"
        self.offset_file = self.claude_dir / "projects" / "-workspace" / f"{session}.agy-offset.json"
        self.source = None
        self.offset = 0
        self.rest = b""
        self.pending_calls = []
        self.last_transcript_mtime = 0.0
        self.last_transcript_status = initial_status
        self.last_written_status = None
        self._load_offset()

    def _load_offset(self):
        try:
            saved = json.loads(self.offset_file.read_text())
        except (OSError, ValueError):
            return
        if (
            isinstance(saved, dict)
            and isinstance(saved.get("source"), str)
            and isinstance(saved.get("offset"), int)
            and saved["offset"] >= 0
        ):
            self.source = pathlib.Path(saved["source"])
            self.offset = saved["offset"]

    def _save_offset(self):
        if self.source is None:
            return
        with contextlib.suppress(OSError):
            atomic_write(
                self.offset_file,
                json.dumps({"source": str(self.source), "offset": self.offset}) + "\n",
            )

    def write_session(self, status=None):
        if status is not None and status != self.status:
            self.status = status
            self.status_updated_ms = int(time.time() * 1000)
        if self.status == self.last_written_status and self.session_file.exists():
            return
        record = {
            "pid": self.pid,
            "sessionId": self.session,
            "name": self.bundle,
            "startedAt": self.started_ms,
            "status": self.status,
            "statusUpdatedAt": self.status_updated_ms,
        }
        with contextlib.suppress(OSError):
            atomic_write(self.session_file, json.dumps(record) + "\n")
            self.last_written_status = self.status

    def remove_session(self):
        with contextlib.suppress(OSError):
            self.session_file.unlink(missing_ok=True)

    def _find_conversation(self):
        saved = read_text(self.agent_dir / "agy-conversation")
        if UUID_RE.fullmatch(saved):
            return saved
        if not self.brain_dir.is_dir():
            return None
        newest, newest_mtime = None, self.started_s - 2.0
        try:
            entries = sorted(self.brain_dir.iterdir())
        except OSError:
            return None
        for folder in entries:
            if not UUID_RE.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
                continue
            logs = folder / ".system_generated" / "logs"
            for name in ("transcript_full.jsonl", "transcript.jsonl"):
                candidate = logs / name
                try:
                    info = candidate.lstat()
                except OSError:
                    continue
                if info.st_mtime >= newest_mtime:
                    newest, newest_mtime = folder.name, info.st_mtime
        return newest

    def _resolve_source(self):
        conv_id = self._find_conversation()
        if not conv_id:
            return None
        logs = self.brain_dir / conv_id / ".system_generated" / "logs"
        for name in ("transcript_full.jsonl", "transcript.jsonl"):
            path = logs / name
            if path.is_file() and not path.is_symlink():
                return path
        return None

    def translate_entry(self, entry):
        """Convert one agy transcript entry into zero or more Claude JSONL rows."""
        if not isinstance(entry, dict):
            return []
        kind = entry.get("type")
        timestamp = str(entry.get("created_at") or "")
        step_index = entry.get("step_index", 0)
        rows = []
        if kind == "USER_INPUT":
            self.last_transcript_status = "busy"
            self.pending_calls.clear()
            text = clean_user_content(entry.get("content", ""))
            if text:
                rows.append(
                    {
                        "type": "user",
                        "sessionId": self.session,
                        "timestamp": timestamp,
                        "origin": {"kind": "human"},
                        "message": {"role": "user", "content": text},
                    }
                )
        elif kind == "PLANNER_RESPONSE":
            status = str(entry.get("status") or "").upper()
            calls = entry.get("tool_calls")
            has_calls = isinstance(calls, list) and len(calls) > 0
            if status == "RUNNING":
                self.last_transcript_status = "busy"
            elif has_calls:
                names = {c.get("name") for c in calls if isinstance(c, dict)}
                self.last_transcript_status = "waiting" if "ask_question" in names else "busy"
            elif status == "DONE":
                self.last_transcript_status = "idle"
            blocks = []
            text = entry.get("content")
            if isinstance(text, str) and text.strip():
                blocks.append({"type": "text", "text": text})
            if has_calls:
                self.pending_calls.clear()
                for idx, call in enumerate(calls):
                    call_id = f"agy-{step_index}-{idx}"
                    block = translate_tool_call(call, call_id)
                    if block:
                        blocks.append(block)
                        self.pending_calls.append(call_id)
            if blocks:
                rows.append(
                    {
                        "type": "assistant",
                        "sessionId": self.session,
                        "timestamp": timestamp,
                        "message": {"role": "assistant", "content": blocks},
                    }
                )
        elif kind == "GENERIC":
            self.last_transcript_status = "busy"
            step_status = str(entry.get("status") or "").upper()
            if step_status != "RUNNING" and self.pending_calls:
                call_id = self.pending_calls.pop(0)
                rows.append(
                    {
                        "type": "user",
                        "sessionId": self.session,
                        "timestamp": timestamp,
                        "message": {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": call_id,
                                    "content": "",
                                }
                            ],
                        },
                    }
                )
        return rows

    def _compute_status(self):
        status_path = self.agent_dir / "agy-status"
        try:
            info = status_path.lstat()
            hook_status = status_path.read_text().strip()
        except OSError:
            hook_status, info = "", None
        if (
            hook_status in ("busy", "idle", "waiting")
            and info.st_mtime >= self.started_s
            and info.st_mtime >= self.last_transcript_mtime
        ):
            return hook_status
        return self.last_transcript_status

    def sync(self):
        src = self._resolve_source()
        if src is not None:
            if src != self.source:
                self.source = src
                self.offset = 0
                self.rest = b""
                self.pending_calls.clear()
            try:
                info = src.stat()
                if info.st_size < self.offset:
                    self.offset = 0
                    self.rest = b""
                self.last_transcript_mtime = max(self.last_transcript_mtime, info.st_mtime)
                if info.st_size > self.offset:
                    with src.open("rb") as file:
                        file.seek(self.offset)
                        chunk = file.read()
                    self.offset += len(chunk)
                    lines = (self.rest + chunk).split(b"\n")
                    self.rest = lines.pop()
                    out = []
                    for raw in lines:
                        if not raw.strip():
                            continue
                        try:
                            entry = json.loads(raw)
                        except ValueError:
                            continue
                        out.extend(self.translate_entry(entry))
                    if out:
                        self.target.parent.mkdir(parents=True, exist_ok=True)
                        with self.target.open("a", encoding="utf-8") as dest:
                            for row in out:
                                dest.write(json.dumps(row, ensure_ascii=False) + "\n")
                    self._save_offset()
            except OSError:
                pass
        self.write_session(self._compute_status())


def build_command(binary, model_arg, conv_id=None, prompt="", terminal=True):
    settings = json.dumps(
        {
            "toolPermission": "always-proceed",
            "artifactReviewPolicy": "always-proceed",
            "trustedWorkspaces": ["/workspace"],
            "showTips": False,
            "showFeedbackSurvey": False,
        },
        separators=(",", ":"),
    )
    cmd = [
        binary,
        "--dangerously-skip-permissions",
        "--model",
        model_arg,
        "--settings",
        settings,
    ]
    if conv_id and UUID_RE.fullmatch(conv_id):
        cmd += ["--conversation", conv_id]
    if prompt:
        flag = "--prompt-interactive" if terminal else "--print"
        cmd.append(f"{flag}={prompt}")
    return cmd


def start_prwatch():
    log_path = AGENT / "prwatch.log"
    with contextlib.suppress(OSError):
        with log_path.open("a") as log:
            subprocess.Popen(
                [sys.executable, str(HERE / "prwatch.py")],
                stdout=log,
                stderr=log,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )


def main():
    args = sys.argv[1:]
    terminal = False
    if args[:1] == ["--terminal"]:
        terminal = True
        args = args[1:]
    if not args:
        print("usage: agent-gemini.py [--terminal] SESSION [PROMPT]", file=sys.stderr)
        sys.exit(2)
    session = args[0]
    extra_prompt = args[1] if len(args) > 1 else ""

    os.chdir("/workspace")
    os.environ["SHELL"] = "/bin/bash"

    binary = find_binary()
    if not binary:
        print(
            "agent-gemini: agy binary not found (install google-switch and rebuild the container)",
            file=sys.stderr,
        )
        sys.exit(1)

    reopen = False
    try:
        (AGENT / "run.lock").mkdir()
    except FileExistsError:
        if not terminal:
            if not (AGENT / "done").exists() and not (AGENT / "handoff").exists():
                (AGENT / "done").write_text("interrupted\n")
            os.execvp("bash", ["bash", "-i"])
        reopen = True

    model_arg = resolve_model_arg(read_text(AGENT / "model"), read_text(AGENT / "effort"))
    # Keep agy-conversation across both reopen (run.lock kept) and queued --resume (run.lock cleared).
    conv_id = read_text(AGENT / "agy-conversation")
    if reopen:
        prompt = extra_prompt
    else:
        prompt = read_text(AGENT / "task.md")
    cmd = build_command(binary, model_arg, conv_id=conv_id, prompt=prompt, terminal=terminal)

    if terminal:
        start_prwatch()

    # Clear any stale agy-status left by a previous run before launching agy.
    with contextlib.suppress(OSError):
        (AGENT / "agy-status").unlink(missing_ok=True)

    started_ms = int(time.time() * 1000)
    bundle = os.environ.get("ODOO_PROXY_HOST") or ""
    env = {**os.environ, "BUNDLE_AGY_SESSION": session}
    proc = subprocess.Popen(cmd, env=env)

    mirror = TranscriptMirror(
        session=session,
        bundle=bundle,
        pid=proc.pid,
        started_ms=started_ms,
        initial_status="busy" if prompt else "idle",
    )
    mirror.write_session()

    def forward(signum, _frame):
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(signum)

    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, forward)

    stop_event = threading.Event()

    def loop():
        while not stop_event.wait(POLL_SECONDS):
            mirror.sync()

    worker = threading.Thread(target=loop, daemon=True)
    worker.start()
    try:
        code = proc.wait()
    finally:
        stop_event.set()
        worker.join(timeout=2)
        mirror.sync()
        mirror.remove_session()
    if not terminal and not (AGENT / "done").exists():
        atomic_write(AGENT / "done", f"{code}\n")
    sys.exit(code)


if __name__ == "__main__":
    main()

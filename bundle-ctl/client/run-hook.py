#!/usr/bin/env python3
"""PreToolUse hook (Bash) of the bundles: start a heavy command through the run queue of the host.

Only known cheap commands run immediately. Other commands wait for cores through bctl.py.
Odoo and TestWarden runs that the worker knows how to execute can still be routed there.

While the daemon waits for the turn of the agent to end before it closes its window (`bctl
requeue`), it refuses every command, on a reason that tells the agent to end its turn.

    echo '{"tool_input": {"command": "./odoo-bin -d x --test-tags /mail"}}' | python3 run-hook.py
"""

import ast
import json
import os
import pathlib
import re
import shlex
import stat
import sys
import time

ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.DOTALL)
CARGO_BUILDS = {
    "b",
    "bench",
    "build",
    "c",
    "check",
    "clippy",
    "d",
    "doc",
    "fuzz",
    "install",
    "llvm-cov",
    "miri",
    "nextest",
    "r",
    "run",
    "rustc",
    "t",
    "test",
}
CARGO_VALUED = {"--color", "--config", "-C", "-Z"}
CLIENT = pathlib.Path(__file__).resolve().parent / "bctl.py"
DEFAULT_WORKERS = 4
CHEAP = set("""
    : bctl bctl.py break cat cd chmod cmp continue cp cut date diff dirname du echo exit export false
    file free gh head hctl hostname id kill ls mkdir mktemp mv pgrep pkill printf ps pwd read
    readlink realpath return rm rmdir sed seq set shift sleep sort stat tail tee test testdb touch
    tr true type uniq uname unset uptime wait wc which whoami
""".split()) | {"[", "]", "[[", "]]"}
CLAUDE_BINS = {"", "~/.claude/bin", "$HOME/.claude/bin", "${HOME}/.claude/bin", os.path.expanduser("~/.claude/bin")}
FILTER_MODULES = {"collections", "json", "re", "sys"}
GIT_CHEAP = {
    "add", "branch", "check-ignore", "config", "fetch", "ls-files", "merge-base",
    "remote", "reset", "restore", "rev-parse", "status", "switch", "tag", "worktree",
}
GIT_GLOBAL_VALUE = {"-C", "-c", "--git-dir", "--work-tree"}
GIT_HISTORY = {"diff", "log", "range-diff", "show"}
GIT_LOG_FORMAT = {
    "--abbrev-commit", "--decorate", "--first-parent", "--name-only", "--name-status",
    "--no-color", "--no-decorate", "--no-merges", "--no-patch", "--numstat", "--oneline",
    "--patch", "--reverse", "--shortstat", "--stat", "-p",
}
GIT_SCAN = re.compile(r"^(?:--all(?:$|=)|--(?:branches|glob|remotes|tags|reflog)(?:$|=)|-[GS])")
BROWSER = re.compile(r"playwright|puppeteer|chrom(?:e|ium)|browser|check-ui\.py|jest|vitest", re.IGNORECASE)
JS = {"node", "nodejs", "npm", "npx", "pnpm", "yarn", "bun", "deno"}
GREP = {"grep", "egrep", "fgrep", "rg"}
GREP_EXTERNAL = re.compile(r"^(?:--pre(?:=|$)|--search-zip$|-[^-]*z)")
DESCRIPTOR = re.compile(r"(?<=\s)\d(?=>)")
FALLBACK = (
    ("cargo", r"\bcargo\s+(?:\+\S+\s+)?(?:b|bench|build|c|check|clippy|nextest|r|run|t|test)\b"),
    ("hoot", r"engine-linux-\w+\s+-|test-warden\.cjs\s"),
    ("odoo", r"odoo-bin\s[^\n;|&]*--(?:stop-after-init|test-file|test-tags)"),
    ("server", r"odoo-bin\s+-"),
)
HELP = {"--help", "--version", "-h"}
HOK_FOLDERS = {f"{home}/.claude/deck-uploads/hok" for home in ("~", "$HOME", "${HOME}", os.path.expanduser("~"))}
INTERACTIVE = {"debug", "pause-before-exit", "visible"}
LOCAL_SERVER = re.compile(r"http://(?:localhost|127\.0\.0\.1):\S")
HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([^\s;&|<>()'\"]+))")
KEYWORDS = {"!", "do", "done", "elif", "else", "esac", "fi", "if", "then", "until", "while", "{", "}"}
LOOP_HEADS = {"case", "for", "select"}
OPS_QUEUE_PROTOCOL = 1
LABEL = 120
MAX_DEPTH = 2
MAX_SCRIPT = 256 * 1024
MAX_WORKERS = 32
ODOO_COMMANDS = {"populate": "odoo", "server": "server", "shell": "shell", "start": "server"}
ODOO_RUN = {
    "--init",
    "--stop-after-init",
    "--test-enable",
    "--test-file",
    "--test-tags",
    "--update",
    "-i",
    "-u",
}
OPERAND = re.compile(r"-.*|[\d.,-]+[smhd]?")
PAUSE = pathlib.Path("/workspace/.agent/pause")
PAUSE_MARGIN = 60
PUNCTUATION = "();<>|&\n"
PYTHON = re.compile(r"python[\d.]*")
QUOTES = ("", "'", '"')
SAFE_WORD = re.compile(r"[\w./-]+")
RANK = ("shell", "server", "other", "odoo", "browser", "cargo", "hoot")
SHELLS = {"bash", "eval", "sh"}
SOCKET = "/run/bundle-ctl/ctl.sock"
TEST_HELPERS = {"otf", "ott", "otta", "ottb"}
VARIABLE = re.compile(r"\$(?:(\w+)|\{(\w+)\})")
WORKERS = re.compile(r"--workers[ =](\d+)")
WRAPPERS = {
    "command",
    "env",
    "exec",
    "ionice",
    "nice",
    "nohup",
    "setsid",
    "stdbuf",
    "taskset",
    "time",
    "timeout",
}


def cut_heredocs(text):
    """The text without the bodies of its heredocs, and these bodies in order. A heredoc that never
    ends keeps its lines in the text, and its body is None.
    """
    kept, bodies, ends, quote, index = [], [], [], "", 0
    while index < len(text):
        char = text[index]
        step = 2 if char == "\\" and quote != "'" else 1
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif text.startswith("<<<", index):
            step = 3
        elif match := HEREDOC.match(text, index):
            ends.append((match[1], next(end for end in match.groups()[1:] if end is not None)))
            step = match.end() - index
        elif char == "\n" and ends:
            kept.append(char)
            index += 1
            for tabs, end in ends:
                tabs = r"\t*" if tabs else ""
                match = re.compile(rf"^{tabs}{re.escape(end)}$", re.MULTILINE).search(text, index)
                bodies.append(match and text[index : match.start()])
                index = match.end() + 1 if match else index
            ends = []
            continue
        kept.append(text[index : index + step])
        index += step
    return "".join(kept), bodies


def closing(text, index):
    """The index of the `)` that closes a `(` opened just before `index`, None when none does."""
    depth, quote = 1, ""
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char in "()":
            depth += 1 if char == "(" else -1
            if not depth:
                return index
        index += 1
    return None


def substitutions(text, quoted=True):
    """The texts of the `$(...)`, `<(...)`, `>(...)` and backquotes that the shell runs in a text:
    none in single quotes. None when one never ends. `quoted` is False for the body of a heredoc,
    where quotes are plain text. A `bash -c` in single quotes is read on its own by `get_kind`.
    """
    bodies, quote, index = [], "", 0
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if quote == "'":
            quote = "" if char == "'" else quote
        elif char in "'\"" and quoted:
            quote = "" if char == quote else quote or char
        elif text.startswith("$((", index):
            index += 2
        elif char == "`":
            end = text.find("`", index + 1)
            if end < 0:
                return None
            bodies.append(text[index + 1 : end])
            index = end
        elif text.startswith("$(", index) or not quote and text.startswith(("<(", ">("), index):
            end = closing(text, index + 2)
            if end is None:
                return None
            bodies.append(text[index + 2 : end])
            index = end
        index += 1
    return bodies


def split_commands(text):
    """The simple commands of a shell text, each as its words, the heredoc it reads, None when it
    reads none, and the files it writes. A `$(...)` is left out. A command after a `|` reads the
    heredoc of the one before.
    """
    text, bodies = cut_heredocs(text)
    text = DESCRIPTOR.sub("", text.replace("\\\n", " "))
    lexer = shlex.shlex(text, posix=True, punctuation_chars=PUNCTUATION)
    lexer.commenters = ""
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    commands, depth, redirect, bodies = [[[], None, []]], 0, "", iter(bodies)
    for token in lexer:
        if not set(token) <= set(PUNCTUATION):
            if not depth and (not redirect or ">" in redirect):
                commands[-1][2 if redirect else 0].append(token)
            redirect = ""
        elif token.endswith(("<(", ">(")):
            depth += 1
        elif "<" in token or ">" in token:
            redirect = token
            body = next(bodies, None) if "<<" in token and "<<<" not in token else None
            if body is not None and not depth:
                commands[-1][1] = body
        else:
            for char in token:
                words = commands[-1][0]
                if char == "(" and (depth or words[-1:] and words[-1].endswith("$")):
                    depth += 1
                elif char == ")" and depth:
                    depth -= 1
                elif not depth:
                    commands.append([[], commands[-1][1] if token == "|" else None, []])
    return [command for command in commands if command[0]]


def expand(words, values):
    """The words with the variables the text set before put in, split as the shell splits them:
    never the value of an assignment in front of the command.
    """
    expanded, leading = [], True
    for word in words:
        leading = leading and bool(ASSIGNMENT.fullmatch(word))
        new = VARIABLE.sub(lambda match: values.get(match[1] or match[2], match[0]), word)
        try:
            expanded += [new] if new == word or leading else shlex.split(new)
        except ValueError:
            expanded.append(word)
    return expanded


def walk(commands):
    """Each command of `split_commands` as its words as written, the same words with the variables
    the text set before put in, the heredoc it reads and the files it writes.
    """
    values = {}
    for raw, stdin, outputs in commands:
        words = expand(raw, values)
        for word in words:
            if not ASSIGNMENT.fullmatch(word):
                break
            name, _, values[name] = word.partition("=")
        yield raw, words, stdin, expand(outputs, values)


def get_path(path, folder):
    return os.path.normpath(os.path.join(folder, os.path.expanduser(os.path.expandvars(path))))


def read_script(path, folder, written):
    """The text of a shell script a command runs, empty when it cannot be read. A script that a
    heredoc of the same text wrote is that heredoc: the hook runs before the file exists.
    """
    path = pathlib.Path(get_path(path, folder))
    if str(path) in written:
        return written[str(path)]
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as file:
            info = os.fstat(file.fileno())
            if stat.S_ISREG(info.st_mode) and info.st_size <= MAX_SCRIPT:
                return file.read(MAX_SCRIPT).decode(errors="replace")
            return ""
    except OSError:
        return ""


def strip_wrappers(words):
    words = list(words)
    while words:
        if words[0] in KEYWORDS or ASSIGNMENT.fullmatch(words[0]):
            del words[0]
        elif os.path.basename(words[0]) in WRAPPERS:
            del words[0]
            while words and (OPERAND.fullmatch(words[0]) or ASSIGNMENT.fullmatch(words[0])):
                del words[0]
        else:
            break
    return words


def get_script(args):
    """The script an interpreter runs and the arguments of that script."""
    index = next((index for index, arg in enumerate(args) if not arg.startswith("-")), None)
    return (None, []) if index is None else (args[index], args[index + 1 :])


def get_hoot(args):
    if HELP.intersection(args):
        return None
    if "--debug" in args or "--visible" in args:
        return "hoot", 1
    asked = WORKERS.search(" ".join(args))
    return "hoot", min(max(int(asked[1]), 1), MAX_WORKERS) if asked else DEFAULT_WORKERS


def get_cargo(args):
    """A cargo call that compiles: its subcommand is the first word that is no option, nor the
    value of one, nor a `+toolchain`."""
    if HELP.intersection(args):
        return None
    words = iter(args)
    for word in words:
        if word in CARGO_VALUED:
            next(words, None)
        elif not word.startswith(("-", "+")):
            return ("cargo", 1) if word in CARGO_BUILDS else None
    return None


def get_odoo(args, letters=None):
    """The kind of an odoo-bin call. `letters` are the editions the shell helper takes first."""
    flags = {arg.partition("=")[0] for arg in args}
    if HELP & flags:
        return None
    if ODOO_RUN & flags or "p" in (letters or ""):
        return "odoo", 1
    if letters is None and args and not args[0].startswith("-"):
        kind = ODOO_COMMANDS.get(args[0])
        return kind and (kind, 1)
    return "shell" if "s" in (letters or "") else "server", 1


def cheap_git(args, folder="."):
    while args and args[0].startswith("-"):
        if args[0] == "-C" and len(args) > 1:
            folder = get_path(args[1], folder)
        args = args[2:] if args[0] in GIT_GLOBAL_VALUE else args[1:]
    if not args:
        return True
    verb, *flags = args
    if verb == "checkout":
        return flags[:1] == ["--"]
    if verb in GIT_CHEAP:
        return not any(GIT_SCAN.match(flag) for flag in flags)
    if verb not in GIT_HISTORY or any(GIT_SCAN.match(flag) for flag in flags):
        return False
    if verb != "log":
        return True
    args = iter(flags)
    counted = ranged = paths = False
    for flag in args:
        if paths:
            continue
        if flag == "--":
            paths = True
            continue
        if flag in {"-n", "--max-count"}:
            limit = next(args, "")
        elif match := re.fullmatch(r"-(?:n)?([0-9]{1,2})|--max-count=([0-9]{1,2})", flag):
            limit = match[1] or match[2]
        elif flag in GIT_LOG_FORMAT or flag.startswith(("--date=", "--format=", "--pretty=")):
            continue
        elif flag.startswith("-"):
            return False
        else:
            ranged |= ".." in flag
            paths |= bool(re.search(r"[*?[]|^:", flag)) or os.path.exists(get_path(flag, folder))
            continue
        if not re.fullmatch(r"[0-9]{1,2}", limit):
            return False
        counted = True
    return ranged or counted and not paths


def is_filter(expressions):
    """A `python3 -c` that reads its input and prints part of it: it imports only FILTER_MODULES,
    and runs no code it builds."""
    modules = set()
    for node in ast.walk(ast.Module(body=expressions, type_ignores=[])):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add(node.module if not node.level else "")
        elif isinstance(node, ast.Name) and node.id in {"__import__", "compile", "eval", "exec"}:
            return False
    return bool(modules) and modules <= FILTER_MODULES


def cheap_python(args):
    if len(args) != 2 or args[0] != "-c":
        return False
    try:
        expressions = ast.parse(args[1]).body
    except SyntaxError:
        return False
    if len(args[1]) <= 2000 and is_filter(expressions):
        return True
    if len(args[1]) > 200:
        return False
    return len(expressions) == 1 and isinstance(expressions[0], ast.Expr) and (
        isinstance(call := expressions[0].value, ast.Call)
        and isinstance(call.func, ast.Name) and call.func.id == "print"
        and not call.keywords and all(isinstance(arg, ast.Constant) for arg in call.args)
    )


def cheap_command(program, args, stdin, cwd="."):
    if program == "sed":
        return (
            len(args) >= 2 and args[0] in {"-n", "-En"}
            and bool(re.fullmatch(r"[0-9]+(?:,[0-9]+)?p", args[1]))
            and all(not arg.startswith("-") for arg in args[2:])
        )
    if program in GREP:
        return not any(GREP_EXTERNAL.match(arg) for arg in args)
    if program in {"bctl", "bctl.py"} and args[:1] == ["run"]:
        return "--require-slot" in args[: args.index("--") if "--" in args else len(args)]
    if program in CHEAP:
        return True
    folder, name = os.path.split(program)
    if name == "hok-answer" and folder in CLAUDE_BINS:
        return True
    if program == "git":
        return cheap_git(args, cwd)
    if program == "cargo":
        return args[:1] in (["metadata"], ["tree"], ["fmt"])
    if PYTHON.fullmatch(program):
        folder, name = os.path.split(get_script(args)[0] or "")
        if name == "hok.py" and folder in HOK_FOLDERS or args[:2] == ["-m", "json.tool"]:
            return True
        return stdin is None and cheap_python(args)
    return False


def get_kind(words, folder, depth, stdin, written):
    """The kind of run a simple command is and its workers, None when it is light. `stdin` is the
    heredoc it reads, and `written` the scripts the text wrote before it.
    """
    if words[:2] in (["command", "-v"], ["command", "-V"]):
        return None
    words = strip_wrappers(words)
    if not words or words[0] in LOOP_HEADS:
        return None
    program, args = words[0], words[1:]
    name = os.path.basename(program)
    if cheap_command(program, args, stdin, folder):
        return None
    if name in ("bctl", "bctl.py") and args[:1] == ["run"]:
        if "--" in args:
            return get_kind(args[args.index("--") + 1 :], folder, depth, stdin, written) or ("other", 1)
        return "other", 1
    if name == "waitbar" and os.path.dirname(program) in CLAUDE_BINS:
        if args[:1] in (["set"], ["clear"]):
            return None
        if args[:1] == ["until"] and len(args) >= 2 and depth < MAX_DEPTH:
            positional = []
            options = iter(args[1:])
            agent = False
            for arg in options:
                flag, equal, _ = arg.partition("=")
                if flag in {"--agent", "--detail", "--due", "--late", "--every", "--for"}:
                    agent |= flag == "--agent"
                    if not equal and next(options, None) is None:
                        return "other", 1
                elif arg.startswith("-"):
                    return "other", 1
                else:
                    positional.append(arg)
            if len(positional) == 1 and agent:
                return None
            if len(positional) == 2:
                found = classify(positional[1], folder, depth + 1)
                return found and found[:2]
        return "other", 1
    if name in SHELLS or name.endswith(".sh"):
        if name == "eval":
            text = " ".join(args)
        elif name in SHELLS and (flag := next(
            (index for index, arg in enumerate(args) if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", arg)),
            None,
        )) is not None:
            text = next(iter(args[flag + 1 :]), "")
        else:
            script = program if name.endswith(".sh") else get_script(args)[0]
            if script in args and "-s" in args[: args.index(script)]:
                script = None
            text = read_script(script, folder, written) if script else stdin or ""
        found = depth < MAX_DEPTH and classify(text, folder, depth + 1)
        return found[:2] if found else ("other", 1)
    if program == "odoo-bin":
        letters = args[0] if args and not args[0].startswith("-") else ""
        return get_odoo(args[1:] if letters else args, letters)
    if program == "obet":
        return get_odoo(args, "et")
    if program in TEST_HELPERS:
        return "odoo", 1
    if name == "cargo":
        return get_cargo(args) or (None if args and HELP.intersection(args) else ("other", 1))
    executable = name
    original_args = args
    if PYTHON.fullmatch(name) or name in {"node", "nodejs"}:
        program, args = get_script(args)
        name = os.path.basename(program or "")
    if name == "odoo-bin":
        return get_odoo(args) or (None if HELP.intersection(args) else ("other", 1))
    if name in ("test-warden-engine", "test-warden.cjs", "twc") or name.startswith("engine-linux-"):
        return get_hoot(args)
    if program == str(CLIENT) and cheap_command("bctl.py", args, stdin):
        return None
    if executable in JS or BROWSER.search(" ".join([executable, *original_args])):
        return "browser", 1
    return "other", 1


def find_runs(text, folder=".", depth=0):
    """Every run of a shell text: its kind, its workers and the words of the command that makes
    it, or None when the text does not split. A script the text runs is read from `folder` when
    its path is relative.
    """
    try:
        commands = split_commands(text)
    except ValueError:
        return None
    found, written = [], {}
    for _, words, stdin, outputs in walk(commands):
        if kind := get_kind(words, folder, depth, stdin, written):
            found.append((*kind, words))
        if stdin is not None:
            program = strip_wrappers(words)
            if program and os.path.basename(program[0]) == "tee":
                outputs += [word for word in program[1:] if not word.startswith("-")]
            written.update((get_path(path, folder), stdin) for path in outputs)
    shell_text, bodies = cut_heredocs(text)
    parts = [(shell_text, True)]
    if re.search(r"<<-?[ \t]*[A-Za-z_]", shell_text):
        parts.extend((body, False) for body in bodies if body is not None)
    for part, quoted in parts:
        inner = substitutions(part, quoted)
        if inner is None:
            browser = BROWSER.search(part) or any(re.search(rf"(?<![\w.-]){name}(?![\w.-])", part) for name in JS)
            found.append(("browser" if browser else "other", 1, ["shell expansion"]))
        for body in inner or ():
            runs = find_runs(body, folder, depth + 1)
            found.extend(runs if runs is not None else [(*classify(body, folder, depth + 1)[:2], ["shell expansion"])])
    return found


def classify(text, folder=".", depth=0):
    """The heaviest run of a shell text: its kind, its workers and the command that makes it."""
    found = find_runs(text, folder, depth)
    if found is None:
        asked = WORKERS.search(text)
        workers = int(asked[1]) if asked else DEFAULT_WORKERS
        return next(
            (
                (kind, min(workers, MAX_WORKERS) if kind == "hoot" else 1, text)
                for kind, pattern in FALLBACK
                if re.search(pattern, text)
            ),
            ("other", 1, "shell command"),
        )
    run = max(found, key=lambda run: (RANK.index(run[0]), run[1]), default=None)
    if run is None:
        return None
    kind, workers, words = run
    if kind in {"browser", "other"}:
        words = strip_wrappers(words)
        label = os.path.basename(words[0]) if words else "shell command"
    else:
        label = " ".join(words)
    return kind, workers, label


def is_movable(kind, words):
    """A lone `odoo-bin` call, alone or behind its python, that stops after init on a DB it
    names, or a run of the TestWarden engine against a server of the bundle, never interactive.
    """
    flags = {word.partition("=")[0] for word in words}
    if kind == "hoot":
        name = os.path.basename(words[0])
        engine = name == "test-warden-engine" or name.startswith("engine-linux-")
        servers = [
            value if equal else "".join(words[index + 1 : index + 2])
            for index, (flag, equal, value) in enumerate(word.partition("=") for word in words)
            if flag in ("--server", "-server")
        ]
        local = len(servers) == 1 and bool(LOCAL_SERVER.match(servers[0]))
        return engine and local and not INTERACTIVE & {flag.lstrip("-") for flag in flags}
    program = words[1:2] if PYTHON.fullmatch(os.path.basename(words[0])) else words[:1]
    if kind != "odoo" or not program or os.path.basename(program[0]) != "odoo-bin":
        return False
    return "--stop-after-init" in flags and bool({"-d", "--database"} & flags)


def get_commands(text):
    return [(words, stdin) for _, words, stdin, _ in walk(split_commands(text))]


def wrap(text, found):
    """The text with each of its movable runs (`is_movable`) started by `bctl.py run --route`,
    which may send it to a remote worker (README.md, "Remote runs"), or None when it has none.
    The other runs stay as they are. None as well when the program of a run is also named where
    it may run unseen (`$(...)`, a heredoc, another command), or when no place for a route
    leaves the text running the same commands.
    """
    commands = list(walk(split_commands(text))) if found else []
    runs, left = {}, list(found or ())
    for index, (_, words, _, _) in enumerate(commands):
        if left and words == left[0][2]:
            runs[index] = left.pop(0)
    movable = {
        index: (kind, workers, strip_wrappers(words))
        for index, (kind, workers, words) in runs.items()
        if is_movable(kind, strip_wrappers(words))
    }
    if not movable or not all(SAFE_WORD.fullmatch(words[0]) for _, _, words in movable.values()):
        return None
    named = " ".join(
        " ".join(raw)
        for index, (raw, words, _, _) in enumerate(commands)
        if index in runs or all(ASSIGNMENT.fullmatch(word) for word in words)
    )
    for kind, _, words in movable.values():
        name = "odoo-bin" if kind == "odoo" else os.path.basename(words[0])
        if text.count(name) != named.count(name):
            return None
    expected = get_commands(text)
    for index, (kind, workers, words) in movable.items():
        program = strip_wrappers(commands[index][0])
        if not program:
            return None
        route = f"python3 {CLIENT} run --route --kind {kind} --workers {workers} --require-slot -- "
        before = expected[index][0][: -len(words)]
        expected[index] = (before + shlex.split(route) + words, expected[index][1])
        written = "|".join(re.escape(quote + program[0] + quote) for quote in QUOTES)
        start = rf"(?<![^\s;&|(])(?:{written})(?![^\s;&|)<>])"
        for match in re.finditer(start, text):
            wrapped = text[: match.start()] + route + text[match.start() :]
            if get_commands(wrapped) == expected:
                text = wrapped
                break
        else:
            return None
    return text


def get_pause():
    """The seconds left before the daemon closes the agent window, None when it waits for no turn.
    A file the daemon left behind counts for PAUSE_MARGIN seconds past its time."""
    try:
        left = float(PAUSE.read_text()) - time.time()
    except (OSError, ValueError):
        return None
    return max(0, round(left)) if left > -PAUSE_MARGIN else None


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))


def has_background(text):
    shell_text, _ = cut_heredocs(text)
    lexer = shlex.shlex(shell_text, posix=True, punctuation_chars=PUNCTUATION)
    lexer.whitespace_split = True
    try:
        return any(token in {"&", ";&", ")&", "&)"} for token in lexer)
    except ValueError:
        return False


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    left = get_pause()
    if left is not None:
        reason = (
            f"This agent goes back to the queue: its window closes in {left} seconds, and the"
            " session goes on later from here. Run no new command, and end your turn now on where"
            " the work is and what comes next. Your files and this conversation stay as they are."
        )
        output = {"hookEventName": "PreToolUse", "permissionDecision": "deny"}
        print(json.dumps({"hookSpecificOutput": {**output, "permissionDecisionReason": reason}}))
        return
    tool_input = data.get("tool_input") or {}
    command = tool_input.get("command") or ""
    cwd = tool_input.get("workdir") or data.get("cwd") or "."
    found = classify(command, cwd)
    if not found:
        return
    kind, workers, label = found
    if not os.path.exists(SOCKET):
        deny("The run queue socket is missing. This command needs a run queue slot.")
        return
    runs = find_runs(command, cwd)
    if has_background(command) and sum(run[0] not in {"server", "shell"} for run in runs or ()) > 1:
        deny("Run heavy commands sequentially or use a separate Bash call for each background job.")
        return
    wrapped = wrap(command, runs) or command
    here = classify(wrapped, cwd)
    if here:
        kind, workers, label = here
        queue = (
            f"python3 {shlex.quote(str(CLIENT))} run --kind {kind} --workers {workers}"
            f" --require-slot --label={shlex.quote(label[:LABEL])}"
        )
        wrapped = f"{queue} || exit $?\n{wrapped}"
    answer = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "permissionDecisionReason": f"{kind} run needs a slot in the host run queue",
            "updatedInput": {**tool_input, "command": wrapped},
        },
    }
    print(json.dumps(answer))


if __name__ == "__main__":
    main()

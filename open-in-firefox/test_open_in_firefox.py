#!/usr/bin/env python3
"""open_in_firefox.py starts Firefox on http and https URLs for its one extension and refuses the
rest, with Firefox faked, then the same through its stdin and stdout as Chrome calls it:
python3 test_open_in_firefox.py"""

import importlib.util
import json
import pathlib
import struct
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("open_in_firefox", HERE / "open_in_firefox.py")
host = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(host)

STARTED = []
OTHER = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/"


class Popen:
    def __init__(self, argv, **_options):
        STARTED.append(argv)


def ask(message, caller=host.EXTENSION):
    """What the host answers and what it started, with Firefox faked."""
    del STARTED[:]
    real, host.subprocess.Popen = host.subprocess.Popen, Popen
    try:
        return host.answer(message, caller), list(STARTED)
    finally:
        host.subprocess.Popen = real


def call(message, caller):
    """The answer of the script itself, framed as Chrome does."""
    data = json.dumps(message).encode()
    done = subprocess.run(
        [sys.executable, "-I", str(HERE / "open_in_firefox.py"), caller],
        capture_output=True,
        check=False,
        input=struct.pack("=I", len(data)) + data,
        timeout=30,
    )
    (size,) = struct.unpack("=I", done.stdout[:4])
    return json.loads(done.stdout[4 : 4 + size])


def exec_of(*arguments, command="firefox"):
    return {"cmd": "exec", "command": command, "arguments": list(arguments), "properties": {}}


def main():
    host.FIREFOX = (sys.executable,)
    cases = []

    def check(name, got, expected):
        cases.append((name, got == expected, got, expected))

    reply, started = ask(exec_of("https://example.com/a?b=c#d", "http://localhost:8069/odoo"))
    check("two URLs: answer", reply, {"code": 0, "stdout": "", "stderr": ""})
    check("two URLs: started", started, [[sys.executable, "https://example.com/a?b=c#d", "http://localhost:8069/odoo"]])
    reply, started = ask(exec_of("https://example.com/", command="/usr/bin/firefox"))
    check("firefox by its path", (reply["code"], len(started)), (0, 1))

    refused = {
        "another program": exec_of("https://example.com/", command="/bin/sh"),
        "a program named like it": exec_of("https://example.com/", command="/tmp/x/firefox-bin"),
        "an option": exec_of("-private-window", "https://example.com/"),
        "a file URL": exec_of("file:///etc/passwd"),
        "a javascript URL": exec_of("javascript:alert(1)"),
        "a data URL": exec_of("data:text/html,x"),
        "an about page": exec_of("about:config"),
        "no host": exec_of("https:///path"),
        "a space": exec_of("https://example.com/ -private-window"),
        "a line end": exec_of("https://example.com/\n-new-instance"),
        "no URL": exec_of(),
        "arguments that are no list": {"cmd": "exec", "command": "firefox", "arguments": "https://example.com/"},
        "a URL that is no text": exec_of(["https://example.com/"]),
        "too many URLs": exec_of(*["https://example.com/"] * (host.MAX_URLS + 1)),
        "a URL too long": exec_of("https://example.com/" + "a" * host.MAX_URL),
        "spawn": {"cmd": "spawn", "command": "firefox", "arguments": ["https://example.com/"]},
        "save-data": {"cmd": "save-data", "data": "x"},
        "dir": {"cmd": "dir", "path": "/"},
        "spec": {"cmd": "spec"},
        "no command": {},
        "no object": ["exec"],
    }
    for name, message in refused.items():
        reply, started = ask(message)
        check(f"refused: {name}", (reply.get("code"), started), (1, []))

    reply, started = ask(exec_of("https://example.com/"), OTHER)
    check("refused: another extension", (reply.get("code"), started), (1, []))
    check("version", ask({"cmd": "version"})[0], {"version": host.VERSION})
    check("env gives no variable", ask({"cmd": "env"})[0], {"env": {}})

    check("script: version", call({"cmd": "version"}, host.EXTENSION), {"version": host.VERSION})
    check("script: refused program", call(exec_of("https://example.com/", command="/bin/sh"), host.EXTENSION)["code"], 1)
    check("script: refused caller", call({"cmd": "version"}, OTHER)["code"], 1)

    for name, passed, got, expected in cases:
        if not passed:
            print(f"FAILED {name}: got {got!r}, expected {expected!r}")
    passed = sum(1 for case in cases if case[1])
    print(f"{passed}/{len(cases)} checks as expected")
    sys.exit(passed != len(cases))


if __name__ == "__main__":
    main()

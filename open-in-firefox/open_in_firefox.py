#!/usr/bin/python3 -I
"""Native messaging host of the Chrome extension "Open in Firefox Browser": it opens http and https
URLs in Firefox and nothing else. It takes the name of the extension's own helper, com.add0n.node,
whose node host runs any command the extension sends (README.md).
Chrome starts it once per message, with the calling extension as first argument: a length (4 bytes,
native order) then JSON, on stdin and on stdout."""

import json
import os
import struct
import subprocess
import sys
import urllib.parse

EXTENSION = "chrome-extension://lmeddoobegbaiopohmpmmobpnpjifpii/"
FIREFOX = ("/snap/bin/firefox", "/usr/bin/firefox")
MAX_MESSAGE = 1024 * 1024
MAX_URLS = 50
MAX_URL = 8192
VERSION = "1.0.0"


def refuse(why):
    return {"code": 1, "stdout": "", "stderr": f"open-in-firefox: {why}"}


def is_web_url(text):
    if not isinstance(text, str) or not 0 < len(text) <= MAX_URL:
        return False
    if any(ord(char) <= 0x20 or ord(char) == 0x7F for char in text):
        return False
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def answer(message, caller):
    if caller != EXTENSION:
        return refuse("called by another extension")
    if not isinstance(message, dict):
        return refuse("the message is no object")
    asked = message.get("cmd")
    if asked == "version":
        return {"version": VERSION}
    if asked == "env":
        return {"env": {}}
    if asked != "exec":
        return refuse(f"{asked!r} is not served")
    program, urls = message.get("command"), message.get("arguments")
    if not isinstance(program, str) or os.path.basename(program) != "firefox":
        return refuse("only firefox is started")
    if not isinstance(urls, list) or not 0 < len(urls) <= MAX_URLS or not all(map(is_web_url, urls)):
        return refuse("only http and https URLs are opened, with no other argument")
    firefox = next((path for path in FIREFOX if os.access(path, os.X_OK)), None)
    if firefox is None:
        return refuse(f"no firefox at {' nor '.join(FIREFOX)}")
    subprocess.Popen(
        [firefox, *urls],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return {"code": 0, "stdout": "", "stderr": ""}


def main():
    head = sys.stdin.buffer.read(4)
    if len(head) < 4:
        return
    (size,) = struct.unpack("=I", head)
    if size > MAX_MESSAGE:
        reply = refuse("the message is too long")
    else:
        try:
            message = json.loads(sys.stdin.buffer.read(size))
        except ValueError:
            message = None
        reply = answer(message, sys.argv[1] if len(sys.argv) > 1 else "")
    data = json.dumps(reply).encode()
    sys.stdout.buffer.write(struct.pack("=I", len(data)) + data)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()

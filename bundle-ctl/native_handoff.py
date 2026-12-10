"""Host client for a legacy bundle's exact Codex handoff in Deck."""
import http.client
import json
import os
import pathlib
import socket


class DeckConnection(http.client.HTTPConnection):
    def connect(self):
        runtime = pathlib.Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
        path = os.environ.get("BUNDLE_CTL_DECK_SOCKET") or str(runtime / "agent-ctl/api.sock")
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(path)


def ask(route, body):
    connection = DeckConnection("agent-ctl", timeout=30)
    try:
        connection.request("POST", "/bundle/" + route, json.dumps({"source": "host", **body}),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        raw = response.read(64 * 1024 + 1)
        if len(raw) > 64 * 1024:
            raise ValueError("Deck handoff receipt is too large")
        result = json.loads(raw)
        if response.status != 200:
            raise ValueError(result.get("error", "Deck refused the handoff"))
        return result["agent"]
    except (OSError, http.client.HTTPException, KeyError, json.JSONDecodeError) as error:
        raise ValueError("Deck handoff delivery is uncertain; retry the same bundle and session") from error
    finally:
        connection.close()

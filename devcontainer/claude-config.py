#!/usr/bin/env python3
"""Prepare the Claude folders of one bundle container, or of the ops container.

    python3 claude-config.py <folder name> --bundle       # initializeCommand of a bundle, on the host
    python3 claude-config.py <folder name> <workspace>    # the one of the ops container

A bundle, and the ops container, have a folder of their own there (home), where what they share of
the host's is mounted (base.jsonc, and host-ctl's devcontainer.base.jsonc), with a dummy login
that the Claude switch sends with the main one (its README): their
claude has no credential to give away, and loads no claude.ai connector. Never give a container a
copy or a link of the host's .credentials.json: Claude saves a refreshed token there, and the next
refresh revokes every other copy. The dummy is kept out
of the bundle's reach (dummy-login), and written again at each start over what a /login there
left. session-env and shell-snapshots are
mounted from a folder of the bundle, as the host's Claude sources its own. So is sessions, where
Claude names the record of a live session after its pid: the claude of every container has the
same few pids, so in a shared folder the records overwrite each other. So is extension-storage,
where the Claude tab keeps the permission mode of each session: in the container, a rebuild wipes
it and the tab resumes in plan. So is .claude.json, the state of Claude, where an MCP server is
kept: one file for every container would carry a server added in one into the others. It starts
as a copy of the host's, with the workspace (/workspace unless given) marked trusted, or
`claude -p` ignores the permissions of the bundle's .claude, its imports from outside allowed, or
an agent stops on the question for the runbot-fix-agents CLAUDE.md that the bundle CLAUDE.md
imports, and the onboarding marked done, or the interactive claude of an agent terminal stops on
its theme picker. So are what Claude keeps for itself and reads again later (backups, cache,
feedback, file-history, ide) and dev-mods, whose mods run in the Claude process of their
session. So are gh and ssh, with the fake GitHub token and SSH key of the bundle (fake-keys.json,
made once): no tool of a bundle sends them, and the gateways and git-gate, which read them in
STATE_ROOT/gateway-callers/fake, hold a card when a request carries one.

What a session takes as orders is mounted read-only in a bundle (see README.md), so what a tab has
to write gets a file of the bundle: settings.json, a copy of the host's where a model picked in a
tab stays, the other files Claude writes there (COPIES), and the project folder, where the shared
files are links and settings.local.json is the bundle's own. What Claude reads in ~/.claude as the
project folder of the home (HOME_PROJECT) is made on the host when missing, for a read-only mount.
"""

import hashlib
import json
import os
import pathlib
import re
import secrets
import shutil
import stat
import string
import subprocess
import sys
import tempfile
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import config  # noqa: E402

ORDERS = (
    "agents",
    "bin",
    "commands",
    "output-styles",
    "plugins",
    "routines",
    "rules",
    "skills",
    "workflows",
)
OWN = (
    "antigravity-config",
    "backups",
    "cache",
    "dev-mods",
    "extension-storage",
    "feedback",
    "file-history",
    "gemini",
    "gh",
    "ide",
    "project",
    "session-env",
    "sessions",
    "shell-snapshots",
    "ssh",
)
# Files Claude writes in its config folder: a copy per container, as the host's Claude reads them.
COPIES = (
    "daemon.json",
    "policy-limits.json",
    "remote-settings-helper-consent",
    "remote-settings.json",
)
# What Claude reads in ~/.claude as the project folder of the home: read-only in a container.
HOME_PROJECT = {
    "launch.json": "{}\n",
    "loop.md": "",
    "scheduled_tasks.json": '{"tasks": []}\n',
    "settings.local.json": "{}\n",
}
# Where base.jsonc mounts the shared project folder and the config repo, read-only.
SHARED_INSIDE = pathlib.Path("/home/vscode/.claude-project")
AGENT_CONFIG_INSIDE = pathlib.Path("/home/vscode/agent-config")
# The CLAUDE.md of the bundles, in the config repo mounted read-only at AGENT_CONFIG_INSIDE.
PROJECT_RULES = AGENT_CONFIG_INSIDE / "odoo/rules/deck/all-providers/main.md"
DUMMY = "sk-ant-oat01-rr-"
GOOGLE_DUMMY = "agy-dummy-"
MAX_STATE = 64 << 20
# What the Claude switch serves a dummy login: it says it has these scopes only.
DUMMY_SCOPES = ["user:inference", "user:profile", "user:sessions:claude_code"]
BASE62 = string.digits + string.ascii_uppercase + string.ascii_lowercase


def make_token():
    """A token shaped as a classic one of GitHub, its checksum included."""
    body = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(30))
    crc, digits = zlib.crc32(body.encode()), ""
    while crc:
        crc, rest = divmod(crc, 62)
        digits = BASE62[rest] + digits
    return f"ghp_{body}{digits.rjust(6, '0')}"


def make_key():
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder, "key")
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(path)],
            capture_output=True,
            check=True,
        )
        return path.read_text(), path.with_name("key.pub").read_text()


def write_file(path, text, mode=0o644):
    """Write a file of a folder the bundle writes, never through a link it left there."""
    if path.is_symlink():
        path.unlink()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w") as file:
        file.write(text)


def get_login(values):
    """The GitHub login of the host's gh, read from its config and never its token."""
    try:
        text = (pathlib.Path(values["HOME"]) / ".config" / "gh" / "hosts.yml").read_text()
    except OSError:
        text = ""
    found = re.search(r"^\s+user: ([\w-]+)$", text, re.MULTILINE)
    return found[1] if found else "vscode"


def write_fakes(own, name, values):
    """The fake GitHub token and SSH key of the bundle, which no tool of it sends: named for the
    gateways and git-gate, which refuse a request that carries one and hold a card in hok."""
    try:
        fakes = json.loads((own / "fake-keys.json").read_text())
        token, key, public = fakes["token"], fakes["key"], fakes["public"]
    except (OSError, ValueError, KeyError, TypeError):
        token, (key, public) = make_token(), make_key()
        fakes = {"token": token, "key": key, "public": public}
        (own / "fake-keys.json").write_text(json.dumps(fakes) + "\n")
    login = get_login(values)
    write_file(
        own / "gh" / "hosts.yml",
        f"github.com:\n    users:\n        {login}:\n            oauth_token: {token}\n"
        f"    git_protocol: https\n    oauth_token: {token}\n    user: {login}\n",
        0o600,
    )
    write_file(own / "ssh" / "id_ed25519", key, 0o600)
    write_file(own / "ssh" / "id_ed25519.pub", public)
    # The first line of an ed25519 key is the same for every key.
    lines = key.splitlines()[2:-1]
    folder = pathlib.Path(values["STATE_ROOT"]) / "gateway-callers" / "fake"
    folder.mkdir(parents=True, exist_ok=True)
    fresh = folder / f".{name}.json"
    fresh.write_text(json.dumps({"bundle": name, "token": token, "key": lines}) + "\n")
    fresh.replace(folder / f"{name}.json")
    return token


def read_own(path):
    """The JSON object of a file the bundle writes, {} when it is none: no link followed, a
    regular file of MAX_STATE at most, as a sparse file of 8 GB ran the host out of memory
    (security check 11-03, B13)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return {}
    with os.fdopen(fd, "rb") as file:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return {}
        data = file.read(MAX_STATE + 1)
    try:
        found = json.loads(data) if len(data) <= MAX_STATE else {}
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


HOST_HOOKS = ("/agent-chat-bridge/hook.mjs",)


def drop_host_hooks(settings):
    """Without the hooks whose program lives only on the host (Kodo's chat bridge, with its own node
    under ~/.local): in a container their command is not found at every event."""
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return
    for event, groups in list(hooks.items()):
        kept = []
        for group in groups:
            inner = [h for h in group.get("hooks", []) if not any(p in h.get("command", "") for p in HOST_HOOKS)]
            if inner:
                kept.append({**group, "hooks": inner})
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]


def write_settings(claude, own, token=None):
    path = own / "settings.json"
    if not (claude / "settings.json").is_file():
        path.touch()
        return
    settings = json.loads((claude / "settings.json").read_text())
    picked = read_own(path).get("model")
    settings.pop("model", None)
    if picked:
        settings["model"] = picked
    # An ask rule prompts even when a hook allowed the call, and in a container the hooks decide.
    settings.get("permissions", {}).pop("ask", None)
    drop_host_hooks(settings)
    settings.setdefault("claudeMdExcludes", []).append(str(claude / "CLAUDE.md"))
    settings["disableClaudeAiConnectors"] = True
    if token:
        settings.setdefault("env", {})["GITHUB_PAT"] = token
    path.write_text(json.dumps(settings, indent=2) + "\n")


def read_plan(values):
    """subscriptionType and rateLimitTier of the switch's own login of the main account
    (claude-switch README, main-login.sh), the account the switch sends a dummy's requests with;
    never the host's login, which may be any account. Nothing else of it is read: {} when it cannot
    be."""
    login = pathlib.Path(values["CONFIG_ROOT"]) / "claude-switch-main" / ".credentials.json"
    try:
        oauth = json.loads(login.read_text())["claudeAiOauth"]
        return {
            key: oauth[key]
            for key in ("subscriptionType", "rateLimitTier")
            if isinstance(oauth.get(key), str) and oauth[key]
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def write_login(own, name, values):
    """The dummy login of the bundle, named for the Claude switch, in its folder of its own, of the
    plan of the switch's main login."""
    home = own / "home"
    if home.is_symlink():
        home.unlink()
    home.mkdir(exist_ok=True)
    try:
        dummy = (own / "dummy-login").read_text().strip()
    except OSError:
        dummy = f"{DUMMY}{secrets.token_urlsafe(36)}"
        (own / "dummy-login").write_text(f"{dummy}\n")
    dummies = pathlib.Path(values["STATE_ROOT"]) / "claude-switch" / "dummies"
    dummies.mkdir(parents=True, exist_ok=True)
    (dummies / hashlib.sha256(dummy.encode()).hexdigest()).write_text(f"{name}\n")
    plan = read_plan(values)
    if "subscriptionType" not in plan:
        print(
            f"no plan in {values['CONFIG_ROOT']}/claude-switch-main/.credentials.json"
            " (claude-switch main-login.sh makes it): the dummy login says max",
            file=sys.stderr,
        )
    login = {
        "accessToken": dummy,
        "refreshToken": "sk-ant-ort01-rr-dummy",
        "expiresAt": 4102444800000,
        "scopes": DUMMY_SCOPES,
        "subscriptionType": plan.get("subscriptionType", "max"),
    }
    if "rateLimitTier" in plan:
        login["rateLimitTier"] = plan["rateLimitTier"]
    path = home / ".credentials.json"
    if path.is_symlink():
        path.unlink()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as file:
        file.write(json.dumps({"claudeAiOauth": login}) + "\n")


def write_google_login(own, name, values):
    """Per-bundle dummy login for google-switch, only when host-authoritative bundle-ctl state
    assigns this bundle to gemini and google-switch/dummies exists on the host. Claude bundles get
    no Google token (any stale token is removed)."""
    gemini = own / "gemini"
    cli_dir = gemini / "antigravity-cli"
    cache_dir = cli_dir / "cache"
    cfg_dir = gemini / "config"
    ag_cfg = own / "antigravity-config"
    for folder in (cli_dir, cache_dir, cfg_dir, ag_cfg):
        if folder.is_symlink():
            folder.unlink()
        folder.mkdir(parents=True, exist_ok=True)
    token_path = cli_dir / "antigravity-oauth-token"
    provider_file = pathlib.Path(values["STATE_ROOT"]) / "bundle-ctl" / "providers" / name
    dummies = pathlib.Path(values["STATE_ROOT"]) / "google-switch" / "dummies"
    try:
        fd = os.open(provider_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "r") as file:
            provider = file.read(64).strip()
    except OSError:
        provider = "claude"
    if provider != "gemini" or not dummies.is_dir():
        if token_path.exists() or token_path.is_symlink():
            token_path.unlink()
        marker = own / "google-dummy-login"
        try:
            old = marker.read_text().strip()
        except OSError:
            old = ""
        if old:
            (dummies / hashlib.sha256(old.encode()).hexdigest()).unlink(missing_ok=True)
        marker.unlink(missing_ok=True)
        return
    try:
        dummy = (own / "google-dummy-login").read_text().strip()
        if not dummy.startswith(GOOGLE_DUMMY):
            raise ValueError("invalid dummy")
    except (OSError, ValueError):
        dummy = f"{GOOGLE_DUMMY}{secrets.token_urlsafe(36)}"
        (own / "google-dummy-login").write_text(f"{dummy}\n")
    (dummies / hashlib.sha256(dummy.encode()).hexdigest()).write_text(f"{name}\n")
    payload = {
        "token": {
            "access_token": dummy,
            "token_type": "Bearer",
            "refresh_token": f"{GOOGLE_DUMMY}refresh",
            "expiry": "2099-01-01T00:00:00Z",
            "expires_in": 315360000,
        },
        "auth_method": "consumer",
        "id_token_email": "bundle@localhost",
    }
    write_file(token_path, json.dumps(payload) + "\n", mode=0o600)
    write_file(
        cache_dir / "onboarding.json",
        json.dumps(
            {
                "consumerOnboardingComplete": True,
                "enterpriseOnboardingComplete": False,
                "onboardingComplete": True,
            }
        )
        + "\n",
    )
    write_file(ag_cfg / "credential-user-scope", "bundle@localhost\n", mode=0o600)


def make_files(claude, own):
    """The files a container mounts over the host's: a mount needs a source, and a file the host
    has not got yet is made here rather than left empty by podman."""
    for name, text in HOME_PROJECT.items():
        if not (claude / name).exists():
            (claude / name).write_text(text)
    for name in COPIES:
        if not (claude / name).exists():
            (claude / name).touch()
        if (own / name).is_symlink():
            (own / name).unlink()
        if not (own / name).exists():
            (own / name).write_bytes((claude / name).read_bytes())


def link_project(shared, project, agent_config=None):
    for path in project.iterdir():
        if path.is_symlink():
            path.unlink()
    repo = agent_config.resolve() if agent_config else None
    for path in shared.iterdir() if shared.is_dir() else ():
        if path.name == "settings.local.json":
            if not (project / path.name).exists():
                shutil.copy(path, project / path.name)
        elif path.suffix != ".lock" and path.name != "CLAUDE.md":
            target = SHARED_INSIDE / path.name
            if repo and path.is_symlink():
                resolved = path.resolve()
                if resolved.is_relative_to(repo):
                    target = AGENT_CONFIG_INSIDE / resolved.relative_to(repo)
            (project / path.name).symlink_to(target)
    if not (project / "CLAUDE.md").exists():
        (project / "CLAUDE.md").symlink_to(PROJECT_RULES)


def main():
    bundle = "--bundle" in sys.argv
    args = [arg for arg in sys.argv[1:] if arg != "--bundle"]
    values = config.load()
    claude = pathlib.Path(values["HOME"]) / ".claude"
    own = pathlib.Path(values["CACHE_ROOT"]) / "devcontainer" / "claude-config" / args[0]
    for name in OWN:
        if (own / name).is_symlink():
            (own / name).unlink()
        (own / name).mkdir(parents=True, exist_ok=True)
    shared = (*ORDERS, f"handoff/{args[0]}", f"projects/{values['HOST_PROJECT']}/memory")
    for name in (*shared, "projects/-workspace"):
        (claude / name).mkdir(parents=True, exist_ok=True)
    (claude / "CLAUDE.md").touch()
    (claude / "agent-start.lock").touch()
    (pathlib.Path(values["SHARE_ROOT"]) / "claude-plans" / "dev").mkdir(parents=True, exist_ok=True)
    token = write_fakes(own, args[0], values) if bundle else None
    write_settings(claude, own, token)
    write_login(own, args[0], values)
    if bundle:
        write_google_login(own, args[0], values)
    make_files(claude, own)
    link_project(
        pathlib.Path(values["SHARED_CLAUDE"]),
        own / "project",
        pathlib.Path(values["HOME"]) / "agent-config",
    )

    state_path = own / ".claude.json"
    seed = claude / ".claude.json"
    state = {}
    if state_path.is_file():
        state = read_own(state_path)
    elif seed.is_file():
        state = json.loads(seed.read_text())
    folder = args[1] if len(args) > 1 else "/workspace"
    workspace = state.setdefault("projects", {}).setdefault(folder, {})
    workspace["hasTrustDialogAccepted"] = True
    workspace["hasClaudeMdExternalIncludesApproved"] = True
    workspace["hasClaudeMdExternalIncludesWarningShown"] = True
    state["hasCompletedOnboarding"] = True
    # In place: the file is bound into a running container, and a rename would leave it behind.
    state_path.write_text(json.dumps(state, indent=2) + "\n")


if __name__ == "__main__":
    main()

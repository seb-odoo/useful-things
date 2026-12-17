#!/usr/bin/env python3
"""What claude-config.py makes for a bundle and for the ops container, in a throwaway home:
python3 test_claude_config.py"""

import hashlib
import json
import os
import pathlib
import re
import string
import subprocess
import sys
import tempfile
import zlib

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import build  # noqa: E402

BUNDLE = "master-probe--seb"
REAL = {"accessToken": "sk-ant-oat01-real", "refreshToken": "sk-ant-ort01-real"}
MAIN = {"accessToken": "sk-ant-oat01-main", "refreshToken": "sk-ant-ort01-main"}
results = []


def check(name, got, expected):
    results.append(got == expected)
    if got != expected:
        print(f"FAIL {name}: got {got!r}, expected {expected!r}")


def run(root, *args):
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(root / "home"),
        "CACHE_ROOT": str(root / "cache"),
        "CONFIG_ROOT": str(root / "config"),
        "SHARE_ROOT": str(root / "share"),
        "STATE_ROOT": str(root / "state"),
        "WORKTREE_ROOT": str(root / "worktrees"),
        "REPO_ROOT": "/home/seb/repo",
    }
    return subprocess.run(
        [sys.executable, "-B", str(HERE / "claude-config.py"), *args],
        env=env,
        capture_output=True,
        check=False,
        text=True,
    )


def read_login(own):
    return json.loads((own / "home" / ".credentials.json").read_text())["claudeAiOauth"]


def check_bundle(root):
    claude = root / "home" / ".claude"
    claude.mkdir(parents=True)
    shared = root / "worktrees" / ".claude"
    shared.mkdir(parents=True)
    (shared / "CLAUDE.md").write_text("the copy of before 2026-12-15\n")
    repo_settings = root / "home" / "agent-config" / "odoo" / "settings" / "deck" / "claude"
    repo_settings.mkdir(parents=True)
    (repo_settings / "settings.json").write_text("{}\n")
    (shared / "settings.json").symlink_to(repo_settings / "settings.json")
    (shared / "other.json").write_text("{}\n")
    real = {**REAL, "subscriptionType": "team", "rateLimitTier": "tier"}
    (claude / ".credentials.json").write_text(json.dumps({"claudeAiOauth": real}))
    main = root / "config" / "claude-switch-main"
    main.mkdir(parents=True)
    oauth = {**MAIN, "subscriptionType": "enterprise", "rateLimitTier": "main-tier"}
    (main / ".credentials.json").write_text(json.dumps({"claudeAiOauth": oauth}))
    ours = {"type": "command", "command": "python3 ~/agent-config/all-projects/hooks/all-harnesses/claude/guard.py"}
    kodo = {"type": "command", "command": "'/x/node' '/x/.local/share/agent-chat-bridge/hook.mjs' claude"}
    hooks = {"Stop": [{"hooks": [ours, kodo]}], "Notification": [{"hooks": [kodo]}]}
    (claude / "settings.json").write_text(json.dumps({"model": "opus", "hooks": hooks}))
    gh = root / "home" / ".config" / "gh"
    gh.mkdir(parents=True)
    (gh / "hosts.yml").write_text(
        "github.com:\n    oauth_token: real-host-token\n    user: seb-odoo\n"
    )
    res = run(root, BUNDLE, "--bundle")
    check("a bundle: exit code", (res.returncode, res.stderr), (0, ""))
    own = root / "cache" / "devcontainer" / "claude-config" / BUNDLE
    login = read_login(own)
    check("a dummy login in its folder", login["accessToken"].startswith("sk-ant-oat01-rr-"), True)
    check("nothing of the host's", REAL["refreshToken"] in json.dumps(login), False)
    found = [MAIN[key] in json.dumps(login) for key in MAIN]
    check("no token of the main login", found, [False] * 2)
    plan = (login["subscriptionType"], login["rateLimitTier"])
    check("the plan of the switch's main login, not the host's", plan, ("enterprise", "main-tier"))
    mode = (own / "home" / ".credentials.json").stat().st_mode & 0o777
    check("for its owner only", oct(mode), "0o600")
    name = hashlib.sha256(login["accessToken"].encode()).hexdigest()
    named = root / "state" / "claude-switch" / "dummies" / name
    check("named for the switch", named.is_file() and named.read_text(), f"{BUNDLE}\n")
    settings = json.loads((own / "settings.json").read_text())
    check("no claude.ai connector", settings.get("disableClaudeAiConnectors"), True)
    check("host-only hooks left out", settings.get("hooks"), {"Stop": [{"hooks": [ours]}]})
    for path in (
        "share/claude-plans/dev",
        "home/.claude/projects/-workspace",
        "home/.claude/projects/-home-seb-repo/memory",
        "home/.claude/rules",
    ):
        check(f"mount source {path}", (root / path).is_dir(), True)
    rules = os.readlink(own / "project" / "CLAUDE.md")
    check(
        "the bundles' CLAUDE.md is in agent-config",
        rules,
        "/home/vscode/agent-config/odoo/rules/deck/all-providers/main.md",
    )
    linked_settings = os.readlink(own / "project" / "settings.json")
    check(
        "a shared link into agent-config links into its container mount",
        linked_settings,
        "/home/vscode/agent-config/odoo/settings/deck/claude/settings.json",
    )
    check(
        "a regular file in shared still links into .claude-project",
        os.readlink(own / "project" / "other.json"),
        "/home/vscode/.claude-project/other.json",
    )
    check("mount source of the lock", (claude / "agent-start.lock").is_file(), True)

    check_fakes(root, own, settings)

    run(root, BUNDLE, "--bundle")
    check("the same dummy at the next start", read_login(own)["accessToken"], login["accessToken"])
    (own / "home" / ".credentials.json").write_text(json.dumps({"claudeAiOauth": REAL}))
    run(root, BUNDLE, "--bundle")
    check("a /login in the bundle is undone", read_login(own)["accessToken"], login["accessToken"])
    (own / "home" / ".credentials.json").unlink()
    target = root / "target"
    target.write_text("kept\n")
    (own / "home" / ".credentials.json").symlink_to(target)
    run(root, BUNDLE, "--bundle")
    check("a link left there is not written through", target.read_text(), "kept\n")
    check("but replaced", (own / "home" / ".credentials.json").is_symlink(), False)


def check_fakes(root, own, settings):
    hosts = (own / "gh" / "hosts.yml").read_text()
    token = re.search(r"oauth_token: (\S+)", hosts)[1]
    body, checksum = token[4:34], token[34:]
    crc, digits = zlib.crc32(body.encode()), ""
    while crc:
        crc, rest = divmod(crc, 62)
        digits = (string.digits + string.ascii_uppercase + string.ascii_lowercase)[rest] + digits
    check(
        "a token of GitHub's shape",
        (token[:4], len(token), checksum),
        ("ghp_", 40, digits.rjust(6, "0")),
    )
    check("nothing of the host's gh", "real-host-token" in hosts, False)
    check("its login", "user: seb-odoo" in hosts, True)
    check("in its environment too", settings.get("env", {}).get("GITHUB_PAT"), token)
    key = (own / "ssh" / "id_ed25519").read_text()
    check("an SSH key", key.startswith("-----BEGIN OPENSSH PRIVATE KEY-----"), True)
    mode = (own / "ssh" / "id_ed25519").stat().st_mode & 0o777
    check("for its owner only", oct(mode), "0o600")
    named = json.loads((root / "state" / "gateway-callers" / "fake" / f"{BUNDLE}.json").read_text())
    lines = key.splitlines()
    check("named for the gateways", (named["bundle"], named["token"]), (BUNDLE, token))
    check("with the lines of its key that no other has", named["key"], lines[2:-1])
    run(root, BUNDLE, "--bundle")
    check("the same at the next start", (own / "gh" / "hosts.yml").read_text(), hosts)
    target = root / "target"
    target.write_text("kept\n")
    (own / "gh" / "hosts.yml").unlink()
    (own / "gh" / "hosts.yml").symlink_to(target)
    run(root, BUNDLE, "--bundle")
    check("a link in its gh folder is not written through", target.read_text(), "kept\n")
    check("but replaced", (own / "gh" / "hosts.yml").read_text(), hosts)


def check_ops(root):
    (root / "home" / ".claude").mkdir(parents=True)
    (root / "home" / ".claude" / "settings.json").write_text("{}\n")
    res = run(root, "ops", str(root / "repo"))
    check("the ops container: exit code", res.returncode, 0)
    said = f"no plan in {root / 'config'}/claude-switch-main/.credentials.json"
    check("with no main login of the switch, says so", res.stderr.startswith(said), True)
    own = root / "cache" / "devcontainer" / "claude-config" / "ops"
    login = read_login(own)
    plan = (login["subscriptionType"], "rateLimitTier" in login)
    check("and its dummy says max, with no tier", plan, ("max", False))
    check("a dummy login of its own", login["accessToken"].startswith("sk-ant-oat01-rr-"), True)
    dummies = root / "state" / "claude-switch" / "dummies"
    named = dummies / hashlib.sha256(login["accessToken"].encode()).hexdigest()
    check("named for the switch", named.read_text(), "ops\n")
    settings = json.loads((own / "settings.json").read_text())
    check("no claude.ai connector", settings.get("disableClaudeAiConnectors"), True)
    check("no fake GitHub token", "GITHUB_PAT" in settings.get("env", {}), False)


def check_mounts():
    mounts = build.read_jsonc(HERE / "base.jsonc")["mounts"]
    targets = {
        mount.split("target=")[1].split(",")[0]: mount.split("source=")[1].split(",")[0]
        for mount in mounts
    }
    folder = "@CACHE_ROOT@/devcontainer/claude-config/${localWorkspaceFolderBasename}/home"
    check("the Claude folder of a bundle is its own", targets.get("/home/vscode/.claude"), folder)
    plans = targets.get("/home/vscode/.claude/plans")
    check("its plans, the dev ones", plans, "@SHARE_ROOT@/claude-plans/dev")
    own = "@CACHE_ROOT@/devcontainer/claude-config/${localWorkspaceFolderBasename}"
    found = [targets.get("/home/vscode/.config/gh"), targets.get("/home/vscode/.ssh")]
    check("its gh and ssh folders are its own", found, [f"{own}/gh", f"{own}/ssh"])
    host = ("@HOME@/.claude", "@HOME@/.claude/plans", "@HOME@/.claude/projects")
    check("no mount of the host's folder or plans", [s for s in targets.values() if s in host], [])
    check("agent-config is mounted read-only", targets.get("/home/vscode/agent-config"), "@HOME@/agent-config")


def check_google_login(root):
    (root / "home" / ".claude").mkdir(parents=True)
    (root / "home" / ".claude" / "settings.json").write_text("{}\n")
    (root / "state" / "google-switch" / "dummies").mkdir(parents=True)
    providers = root / "state" / "bundle-ctl" / "providers"
    providers.mkdir(parents=True)
    own = root / "cache" / "devcontainer" / "claude-config" / BUNDLE

    # Claude bundle gets no Google dummy token.
    res = run(root, BUNDLE, "--bundle")
    check("claude bundle: exit code", res.returncode, 0)
    token_path = own / "gemini" / "antigravity-cli" / "antigravity-oauth-token"
    check("claude bundle: no Google dummy token", token_path.exists(), False)
    check("claude bundle: no Google dummy registered", list((root / "state" / "google-switch" / "dummies").iterdir()), [])

    # Gemini bundle (host-recorded) gets a dummy token registered in google-switch/dummies.
    (providers / BUNDLE).write_text("gemini\n")
    res = run(root, BUNDLE, "--bundle")
    check("gemini bundle: exit code", res.returncode, 0)
    check("gemini bundle: Google dummy token written", token_path.is_file(), True)
    data = json.loads(token_path.read_text())
    token = data.get("token", {}).get("access_token", "")
    check("gemini bundle: dummy token prefix", token.startswith("agy-dummy-"), True)
    check(
        "gemini bundle: dummy refresh token only",
        data.get("token", {}).get("refresh_token"),
        "agy-dummy-refresh",
    )
    mode = token_path.stat().st_mode & 0o777
    check("gemini bundle: token mode 0600", oct(mode), "0o600")
    named = root / "state" / "google-switch" / "dummies" / hashlib.sha256(token.encode()).hexdigest()
    check("gemini bundle: dummy registered for google-switch", named.read_text(), f"{BUNDLE}\n")

    # Switching back to Claude removes the stale Google dummy token and revokes its registration.
    (providers / BUNDLE).unlink()
    run(root, BUNDLE, "--bundle")
    check("switched back to claude: Google dummy token removed", token_path.exists(), False)
    check("switched back to claude: Google dummy registration revoked", named.exists(), False)
    check("switched back to claude: Google dummy marker removed", (own / "google-dummy-login").exists(), False)


def main():
    with tempfile.TemporaryDirectory() as name:
        check_bundle(pathlib.Path(name))
    with tempfile.TemporaryDirectory() as name:
        check_ops(pathlib.Path(name))
    with tempfile.TemporaryDirectory() as name:
        check_google_login(pathlib.Path(name))
    check_mounts()
    print(f"{sum(results)}/{len(results)} checks as expected")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())

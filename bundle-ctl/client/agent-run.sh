#!/usr/bin/env bash
# Start the task of an agent with Claude Code.
#
#   agent-run.sh --terminal SESSION [PROMPT]
#                                     in a terminal (agent-terminal.py), no VS Code: interactive.
#                                     A run that already started is not run again: its session
#                                     opens as it was, on PROMPT when one is given.
#   agent-run.sh SESSION              in an agent window, unattended, stopped at its first tool call:
#                                     the claude-autoopen extension then opens the Claude tab on the
#                                     session, which reruns that turn. A run that ends without a tool
#                                     call writes .agent/done instead. Then keep a shell on its log.
set -u

terminal=
if [ "$1" = --terminal ]; then
	terminal=1
	shift
fi
session="$1"
agent=/workspace/.agent
cd /workspace || exit 1
# To remove once every container has the SHELL of base.jsonc: Claude Code picks zsh without it.
export SHELL=/bin/bash
# The postgres server of the bundle: `devcontainer up --skip-post-create` skips its postStartCommand.
bash "$(dirname "$(readlink -f "$0")")/../../container-rw/bundle-pg.sh"

# Dispatch to Antigravity CLI (agy) when the bundle is configured for Gemini.
provider=$(cat "$agent/provider" 2>/dev/null)
if [ "$provider" = gemini ] || [[ "$(cat "$agent/model" 2>/dev/null)" == gemini-* ]]; then
	exec python3 "$(dirname "$(readlink -f "$0")")/agent-gemini.py" ${terminal:+--terminal} "$session" ${2:+"$2"}
fi

# Run on opus at medium effort unless the task asked otherwise: the bundle can write the files.
case $(cat "$agent/model" 2>/dev/null) in
haiku) model=haiku ;;
sonnet) model=sonnet ;;
*) model=opus ;;
esac
case $(cat "$agent/effort" 2>/dev/null) in
low) effort=low ;;
high) effort=high ;;
xhigh) effort=xhigh ;;
*) effort=medium ;;
esac

# VS Code relaunches a persistent terminal's command after a container restart: never run twice.
reopen=
if ! mkdir "$agent/run.lock" 2>/dev/null; then
	if [ -z "$terminal" ]; then
		[ -e "$agent/done" ] || [ -e "$agent/handoff" ] || echo interrupted >"$agent/done"
		exec bash -i
	fi
	reopen=1
fi

# Every container shares ~/.claude: starts at the same time fail each other's token refresh.
space_starts() {
	flock "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/agent-start.lock" sleep 10
}

if [ -n "$terminal" ]; then
	space_starts
	start=(--session-id "$session")
	if [ -e "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects/-workspace/$session.jsonl" ]; then
		start=(--resume "$session")
	fi
	start+=(--plugin-dir "$(dirname "$(readlink -f "$0")")/../agentbar")
	start+=(--settings '{"prefersReducedMotion":true}')
	setsid python3 "$(dirname "$(readlink -f "$0")")/prwatch.py" >>"$agent/prwatch.log" 2>&1 &
	# Record the mode for the Claude tab: without .agent/mode, the tab resumes the session in plan.
	[ -s "$agent/mode" ] || echo auto >"$agent/mode"
	if [ -n "$reopen" ]; then
		exec claude "${start[@]}" -n "$ODOO_PROXY_HOST" --model "$model" --effort "$effort" \
			--permission-mode "$(cat "$agent/mode")" ${2:+-- "$2"}
	fi
	# The mode `claude -p` runs in: the Claude tab does not restore the bundles' default, dontAsk.
	task=$(cat "$agent/task.md")
	exec claude "${start[@]}" -n "$ODOO_PROXY_HOST" --model "$model" --effort "$effort" \
		--permission-mode auto ${task:+-- "$task"}
fi

# Let Ctrl+C stop the run but not this script, so the tab still opens on the session.
trap : INT
retry=0
while :; do
	space_starts
	# Record the session as the extension does: the Claude tab hides the ones `claude -p` records.
	exec {stream}< <(
		CLAUDE_CODE_ENTRYPOINT=claude-vscode exec claude -p --session-id "$session" -n "$ODOO_PROXY_HOST" \
			--model "$model" --effort "$effort" --verbose --output-format stream-json <"$agent/task.md"
	)
	claude=$!
	python3 "${0%/*}/stream-format.py" --until-tool-use "$agent/result.md" <&"$stream"
	format=$?
	exec {stream}<&-
	kill -TERM "$claude" 2>/dev/null
	wait "$claude"
	code=$?
	if [ "$format" = 0 ] || [ "$retry" = 3 ] ||
		! grep -qE '^Failed to (refresh OAuth token|authenticate)' "$agent/result.md"; then
		break
	fi
	retry=$((retry + 1))
	echo "auth failed, retry $retry/3" >"$agent/retry"
	sleep $((60 + RANDOM % 61))
	session=$(cat /proc/sys/kernel/random/uuid)
	echo "$session" >"$agent/session"
done
if [ "$format" = 0 ]; then
	rm -f "$agent/retry"
	: >"$agent/handoff"
else
	echo "$code" >"$agent/done.tmp" && mv "$agent/done.tmp" "$agent/done"
fi
exec bash -i

# Curated Odoo-dev subset of useful-things/.bashrc, adapted for the Claude sandbox dev container.
# Reached as BASH_ENV and as ~/.bash_aliases in the container; the host sources it from .bashrc.
# Only commands that work in the sandbox are kept. REPO_ROOT, VENV_ROOT and BUNDLE_SUFFIX come
# from the container env, and default to devcontainer/config.py's defaults on the host.

# Make aliases expand in non-interactive shells too (e.g. the in-container Claude Code agent's
# `bash -c` commands, which source this file via BASH_ENV). No-op/harmless in interactive shells.
shopt -s expand_aliases

# Outside the container env, the tool repos sit beside useful-things.
: "${REPO_ROOT:=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)}"
# The image gets CONTAINER_BASHRC as a build arg only, unset at run time.
: "${CONTAINER_BASHRC:=$(readlink -f "${BASH_SOURCE[0]}")}"

# --- git workflow aliases ---
alias gbd="git branch -D"
alias gis="git status"
alias gil="git log"
alias gfo='git fetch odoo -p'
alias gfod='git fetch odoo-dev -p'
alias gpf='git push --force-with-lease'
alias grm='git rebase odoo/master'
alias gr10='git rebase odoo/10.0'
alias gr11='git rebase odoo/11.0'
alias gr12='git rebase odoo/12.0'
alias gr123='git rebase odoo/saas-12.3'
alias gr13='git rebase odoo/13.0'
alias gr14='git rebase odoo/14.0'
alias gr15='git rebase odoo/15.0'
alias gr16='git rebase odoo/16.0'
alias gr17='git rebase odoo/17.0'
alias gr18='git rebase odoo/18.0'
alias gr182='git rebase odoo/saas-18.2'
alias gr183='git rebase odoo/saas-18.3'
alias gr184='git rebase odoo/saas-18.4'
alias gr19='git rebase odoo/19.0'
alias gr191='git rebase odoo/saas-19.1'
alias gr192='git rebase odoo/saas-19.2'
alias gr193='git rebase odoo/saas-19.3'
alias gr194='git rebase odoo/saas-19.4'
alias gr20='git rebase odoo/20.0'
alias gr201='git rebase odoo/saas-20.1'
alias grdr='git rebase odoo-dev/master-discuss-refactoring'
alias grc='git rebase --continue'
alias gcrm='git commit --reuse-message=HEAD@{1}'
alias gca='git commit --amend'
alias gcane='git commit --amend --no-edit'
alias gcad='git commit --amend --date="$(date -R)"'
alias gcadne='git commit --amend --date="$(date -R)" --no-edit'
alias grs='git reset --soft HEAD~1'
alias gwhere='git branch -r --contains'
alias gpfl="git push --force-with-lease --force-if-includes"
alias tig="tig --max-count=100"

function gr()
{
	git rebase "odoo/${1}"
}

# checkout an existing branch
function gcb() { git checkout "${1}-${2}${BUNDLE_SUFFIX:---$USER}"; }

function branchdb() {
    edition=${1}
    # command: Claude Code shadows grep with a ugrep that rejects \*.
    branch=`git branch | command grep \*`
    branch=${branch/\(HEAD detached at odoo-dev\/}
    branch=${branch/\(HEAD detached at }
    branch=${branch/\(HEAD detached from odoo-dev\/}
    branch=${branch/\(HEAD detached from }
    branch=${branch/\(no branch, rebasing }
    branch=${branch/\(no branch, bisect started on }
    branch=${branch/\)}
    d=${branch/\* }
	if [ "$d" == "(no branch" ]; then
    	d=$(basename "${PWD%/odoo}")
	fi
    if [[ "${edition}" == *"e"* ]]; then
        d="${d}-e"
    fi
    if [[ "${edition}" == *"t"* ]]; then
        d="${d}-t"
    fi
    if [[ "${edition}" == *"d"* ]]; then
        d="${d}-d"
    fi
    echo "${d}"
}

# The database a test run uses, named after the bundle so `delete_bundle` finds it again: a name
# invented per run outlives its bundle and nothing ever cleans it up.
#   testdb       -> <branch>-claude       (python runs)
#   testdb hoot  -> <branch>-claude-hoot  (JS/Hoot runs)
# Postgres cuts a name at 63 chars, and two cut names can be the same DB. Past 63, the name is
# the bundle without its suffix and 4 to 8 chars of the md5 of the purpose: <bundle>-1a2b3c4d.
# A bundle over 58 chars leaves no room for 4: its first 45 chars and its md5 stand for it, as in
# get_database_bundle_prefixes of scripts/commands.py, which delete_bundle matches.
function testdb() {
	local branch name hash room
	if [[ "${1}" == bug || "${1}" == fix ]]; then
		echo "testdb: '${1}' is the purpose of bug-fix.sh, take another one" >&2
		return 1
	fi
	branch="$(branchdb)"
	name="${branch}-claude${1:+-${1}}"
	if [ ${#name} -gt 63 ]; then
		name="${branch%"${BUNDLE_SUFFIX:---$USER}"}"
		if [ ${#name} -gt 58 ]; then
			hash=$(printf '%s' "${name}" | md5sum)
			name="${name:0:45}-${hash:0:8}"
		fi
		room=$((62 - ${#name}))
		[ ${room} -gt 8 ] && room=8
		hash=$(printf '%s' "${1}" | md5sum)
		name="${name}-${hash:0:${room}}"
	fi
	echo "${name}"
}

function bug-fix() { bash ~/.claude/skills/deck-serve-for-seb/bug-fix.sh "$@"; }
function odoo-master-password() { bash "$(dirname "${CONTAINER_BASHRC}")/odoo-serve-conf.sh" --password; }

# --- odoo-bin helpers ---
function odoo-bin() {
	local params
	params="$(odoo-bin-params $*)" || return 1
	RES="./odoo-bin ${params}"
	# Only when actually serving: ODOO_PROXY_HOST is set only inside the container, and skip
	# shell/populate editions (s/p) and --stop-after-init runs.
	local serving=""
	if [[ -n "${ODOO_PROXY_HOST}" && "${1}" != *[sp]* && "${RES}" != *"--stop-after-init"* ]]; then
		serving=1
		RES="${RES} --no-database-list"
	fi
	echo "Executing: ${RES}"
	if [[ -n "${serving}" ]]; then
		echo "URL: http://admin.${ODOO_PROXY_HOST}.localhost/?debug=assets"
		bash "$(dirname "${CONTAINER_BASHRC}")/mailpit.sh" && echo "Mails: http://mail.${ODOO_PROXY_HOST}.localhost"
	fi
	eval $RES
}

function odoo-bin-params() {
    edition=${1}
    shift 1
    rest=$*
    d="$(branchdb ${edition})"
	cli=""
	addons_path="./../odoo/odoo/addons,./../odoo/addons"
	if [[ "${edition}" == *"s"* ]]; then
		cli='shell '
	fi
    if [[ "${edition}" == *"p"* ]]; then
        cli='populate '
    fi
	if [[ "${edition}" == *"e"* ]]; then
		addons_path="${addons_path},./../enterprise/"
	fi
	if [[ "${edition}" == *"t"* && -d ./../design-themes ]]; then
		addons_path="${addons_path},./../design-themes/"
	fi
	if [[ "${edition}" == *"d"* ]]; then
		addons_path="${addons_path},~/repo/big-data/"
	fi
	if [[ "${edition}" == *"a"* ]]; then
		addons_path="${addons_path},~/repo/allbuilds.org/odoo-addons"
	fi
	iface=""
	if [[ -n "${ODOO_PROXY_HOST}" && "${edition}" != *[sp]* ]]; then
		# In-container only: bind the bridge IP so the nginx proxy can reach Odoo (master's
		# default is now 127.0.0.1), trust the proxy's forwarded headers, send mails to the Mailpit
		# of the container, take the master password of the bundle, and load demo and test data in
		# new DBs. Placed before ${rest} so an explicit flag can override.
		demo=""
		if grep -q '"--with-demo"' ./odoo/tools/config.py 2>/dev/null; then
			# The demo default flipped to none in saas-18.3, which added --with-demo;
			# saas-18.2 and before load demo data by default and reject the option
			# (optparse errors out before ${rest} could override it).
			demo="--with-demo "
		fi
		if grep -q '"--with-test-data"' ./odoo/tools/config.py 2>/dev/null; then
			demo="${demo}--with-test-data "
		fi
		odoo_conf="$(bash "$(dirname "${CONTAINER_BASHRC}")/odoo-serve-conf.sh")"
		if [[ -z "${odoo_conf}" ]]; then
			echo "odoo-serve-conf.sh gave no config: Odoo would run with the master password admin" >&2
			return 1
		fi
		iface="--http-interface=0.0.0.0 --proxy-mode --smtp-port=1025 -c ${odoo_conf} ${demo}"
	fi
	echo "${cli}-d ${d} --addons-path ${addons_path} --dev replica ${iface}${rest}"
}

alias obet="odoo-bin et"

function otf() {
	odoo-bin et --stop-after-init --test-file $*
}

function ott() {
	odoo-bin et --stop-after-init --test-tags $*
}

function ottb() {
	rm ~/before.log
	odoo-bin et --stop-after-init --logfile ~/before.log --test-tags $*
}

function otta() {
	rm ~/after.log
	odoo-bin et --stop-after-init --logfile ~/after.log --test-tags $*
}

# --- test-warden (parallel JS / Hoot tests) ---
# Faster helper for Odoo's JS tests: runs them in parallel headless-Chrome tabs against the
# in-container server on :8069. Start Odoo first (e.g. `obet`). First run downloads
# chrome-headless-shell into the shared ~/.cache/warden mount.
# Pass --once for a single run: the default re-runs until a failure, so don't use bare in scripts.
#   twc --once                     # all Hoot tests
#   twc --once -m '@mail'          # a whole module (Odoo roots every *.test.js at @<module>)
#   twc --once -m '@web/core/utils/objects'  # narrower: one file's suite; add a describe to go deeper
#   twc --once -t 'simple valid'   # a single test: unique substring of its full name, or 8-char id
#   twc --flaky-check 50 -t '...'  # flaky-hunt one test  (legacy QUnit suites: --suite qunit)
# -m matches a suite's EXACT fullName (@module/subdir/.../describe); a bare leaf name won't match.
# See TestWarden's README.md for the full flag list.
function twc() { node "${REPO_ROOT:-$HOME/repo}/TestWarden/release/test-warden.cjs" "$@"; }

# --- bundle-ctl: create, open and list bundles through the host daemon ---
# A file on PATH and not a function: `timeout`, `xargs` or a hook can only start a file.
_bctl_bin="${BUNDLE_CTL_CLIENT:-${REPO_ROOT:-$HOME/repo}/useful-things/bundle-ctl/client}/bin"
case ":$PATH:" in
	*":${_bctl_bin}:"*) ;;
	*) export PATH="${_bctl_bin}:$PATH" ;;
esac
unset _bctl_bin
alias gbs="bctl branches"
function ocode() { bctl open "${1:-${ODOO_PROXY_HOST}}"; }

# odoo's pre-commit hook reloads the JS tooling when the package.json of the branch changed (a
# rebase), and the `npm install` of its enable.sh reaches no registry from here: in odoo, link the
# tree the host built for that package.json instead, as initialize.py does at a start.
function npm() {
	if [[ -z "${ODOO_PROXY_HOST}" || "$*" != install || ! -f addons/web/tooling/_package.json ]]; then
		command npm "$@"
		return
	fi
	local tree
	tree="/opt/node_modules/$(sha256sum < addons/web/tooling/_package.json | cut -c1-16)/node_modules"
	rm -rf node_modules
	ln -s "${tree}" node_modules
	if [[ ! -d "${tree}" ]]; then
		echo "No node_modules for this package.json in /opt/node_modules: \`bctl node-modules\`" \
			"builds it (a container started before 2026-10-27 has to restart first)." >&2
		return 1
	fi
}

# --- model types (DiscussModelParser) ---
# Regenerates the @types/models.d.ts files from the JS model definitions (community +
# enterprise). Run it after adding/changing a model, field or store patch; it rewrites
# tracked files, so check `git status` after. Works from the bundle root or from a repo dir
# ("odoo" and "enterprise" must be siblings, and enterprise is resolved as <path>/../enterprise).
function model_parser() {
	local community="../odoo"
	[[ -d "${community}/addons/mail" ]] || community="./odoo"
	node "${REPO_ROOT:-$HOME/repo}/DiscussModelParser/dist/type-gen-idx.mjs" \
		--path "${community}" --enterprise "$@"
}

# kill stuck odoo process, by rde-odoo
function killodoo() { ps aux | grep 'odoo-bin' | grep -v grep | awk '{print $2}' | xargs -r kill; }
function killodoo9() { ps aux | grep 'odoo-bin' | grep -v grep | awk '{print $2}' | xargs -r kill -9; }

# --- virtualenvs (mounted at their host path in the container) ---
function odoo-venv-17() {
	source "${VENV_ROOT:-$HOME/virtualenvs}/odoo17/bin/activate"
}

function odoo-venv() {
	source "${VENV_ROOT:-$HOME/virtualenvs}/odoo20/bin/activate"
}

# Add the claude wrapper to PATH once, as BASH_ENV re-runs this file in every nested shell.
case ":$PATH:" in
	*":$HOME/.claude/bin:"*) ;;
	*) export PATH="$HOME/.claude/bin:$PATH" ;;
esac

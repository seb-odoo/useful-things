export PATH=$PATH:$HOME/repo/odoo-ops-tools

# Odoo-dev aliases/functions shared with the dev container (single source of truth)
source ~/repo/useful-things/container-rw/devcontainer.bashrc

alias gbs="python ~/repo/useful-things/scripts/fetch_all.py --keep-gone; python ~/repo/useful-things/scripts/branch_status.py"
alias gfa="python ~/repo/useful-things/scripts/fetch_all.py"
alias gsign="~/repo/useful-things/git-sign/gsign"
alias ducks='while read -r line;do du -sh "$line";done < <(ls -1A) | sort -rh | head -n11'
alias qunit_fail="python qunit_until_fail.py -m mail -m mail_enterprise -m test_mail -m im_livechat -m whatsapp -m voip -m hr_expense -m account_accountant -m hr_holidays -m calendar -m documents -m test_mail_full --no-fail-fast -n 100"
alias pfb="python ~/repo/useful-things/scripts/fetch_bundle.py"
alias ocode="python ~/repo/useful-things/scripts/open_bundle.py"
alias fcode="python ~/repo/useful-things/scripts/open_folder.py"
function orepo() {
	local config="${XDG_CONFIG_HOME:-$HOME/.config}/odoo-dev/config.env"
	local folder
	folder=$(sed -n 's/^BUNDLE_CTL_HOST_FOLDER=//p' "${config}" 2>/dev/null)
	if [[ "${1:-}" == "--host" || -z "${folder}" ]]; then
		code ~/repo/repo.code-workspace
	else
		python ~/repo/useful-things/scripts/open_folder.py "${folder}"
	fi
}
alias delete_bundle="python ~/repo/useful-things/scripts/delete_bundle.py"
alias hoot='npm run start --'
alias hoot_mail='npm run start -- -m "@mail"'
alias mailhog='~/gocode/bin/MailHog'

# Start an app in its own scope, as systemd-oomd kills a whole cgroup at once.
function own_scope() {
	systemd-run --user --scope --collect --quiet "$@" </dev/null &>/dev/null &
}
function tog() {
	own_scope terminator -l 'odoo gits'
}
function tos() {
	own_scope terminator -l 'odoo shell'
}

alias ubash="source ~/.bashrc"

alias hackchromeheadless="google-chrome --headless --remote-debugging-port=8071"

alias list-swap="smem -s swap"
alias reclaim-swap="bash ~/repo/useful-things/reclaim-swap.sh"

# fetch, create, and push a new branch
alias gnb="python ~/repo/useful-things/scripts/create_bundle.py"

function goto()
{
	REPO=$(basename "$PWD")
	[[ "$REPO" =~ ^(odoo|enterprise|owl|sfu|design-themes|upgrade|documentation|upgrade-util|runbot|o-sfu|o-spreadsheet)$ ]] || REPO=odoo
	FULL_NAME=${1#*:}
	BASE=$(python ~/repo/useful-things/scripts/commands.py get_base_from_bundle_name ${FULL_NAME})
	FOLDER=~/src/odoo/$BASE/${FULL_NAME}/${REPO}
	cd $FOLDER
}

function opencode()
{
	BUNDLE_NAME=${1#*:}
	ODOO_BASE=$(python ~/repo/useful-things/scripts/commands.py get_worktree_bundle_folder ${BUNDLE_NAME})
	ODOO_BASE="$ODOO_BASE" bwrap-opencode.sh
}

function gotorepo()
{
	REPO=$(basename "$PWD")
	[[ "$REPO" =~ ^(odoo|enterprise|owl|sfu|design-themes|upgrade|documentation|upgrade-util|runbot|o-sfu|o-spreadsheet)$ ]] || { echo "Invalid repo ${REPO}"; return 1; }
	FOLDER=~/repo/${REPO}
	cd $FOLDER
}

function pfbgt()
{
	python ~/repo/useful-things/scripts/fetch_bundle.py $1
	goto $1
}

function rbundle() {
	webbrowser "https://runbot.odoo.com/runbot/rd-1?search=$(git branch --show-current)"
}

# hard reset to remote branch
function grhr() {
	BRANCH=$(git branch --show-current)
	git fetch odoo-dev +refs/heads/$BRANCH:refs/remotes/odoo-dev/$BRANCH

	read -p "About to reset --hard $BRANCH, type y to confirm: "  yes

	if [ "$yes" == "y" ]; then
	    git reset --hard "odoo-dev/$BRANCH"
	else
	    echo "not reseting"
	fi
}

# opens the PR creation page on odoo-dev for master-discuss-refactoring depending on the current branch
function prdr() {
    BRANCH=$(git branch --show-current)
    REMOTE=${PWD##*/}
    webbrowser "https://github.com/odoo-dev/${REMOTE}/compare/master-discuss-refactoring...odoo-dev:${BRANCH}?expand=1";
}

function webbrowser() { python3 -m webbrowser $1; }

function task() { webbrowser "https://www.odoo.com/web#id=${1}&action=333&active_id=587&model=project.task&view_type=form&menu_id=4720"; }
function runbot() { webbrowser "https://runbot.odoo.com/odoo/action-573/${1}"; }
function open_github() { webbrowser "https://github.com/${1}/${2}/${3}/${4}/${5}"; }

# PR
function oopr() { open_github "odoo" "odoo" "pull" "${1}"; }
function oepr() { open_github "odoo" "enterprise" "pull" "${1}"; }
function otpr() { open_github "odoo" "design-themes" "pull" "${1}"; }

# commit
function ooc() { open_github "odoo" "odoo" "commit" "${1}"; }
function oec() { open_github "odoo" "enterprise" "commit" "${1}"; }
function otc() { open_github "odoo" "design-themes" "commit" "${1}"; }
# branch
function oob() { open_github "odoo" "odoo" "commits" "${1}"; }
function oeb() { open_github "odoo" "enterprise" "commits" "${1}"; }
function otb() { open_github "odoo" "design-themes" "commits" "${1}"; }
# blame
function oobl() { open_github "odoo" "odoo" "blame" "${1}" "${2}"; }
function oebl() { open_github "odoo" "enterprise" "blame" "${1}" "${2}"; }
function otbl() { open_github "odoo" "design-themes" "blame" "${1}" "${2}"; }

function otrace() {
	PIDFile="/tmp/odoo-dev.pid"
	PID=$(<"$PIDFile")
	kill -3 ${PID}
}

# pyflame: 1 (time) 2 (interval)
function oflame() {
	PIDFile="/tmp/odoo-dev.pid"
	PID=$(<"$PIDFile")
	OUTPUT="/tmp/oflame.flame"
	GRAPH="/tmp/oflame.svg"
	sudo pyflame --exclude-idle -s ${1-10} -r ${2-0.0001} -p ${PID} -o ${OUTPUT}
	~/repo/FlameGraph/flamegraph.pl --width 1900 ${OUTPUT} > ${GRAPH}
	webbrowser ${GRAPH}
}

function clearsqllog() {
	sudo rm /var/log/postgresql/postgresql-9.5-main.log*
	sudo service postgresql restart
}

function obadger() {
	pgbadger /var/log/postgresql/postgresql-9.5-main.log -o /tmp/postgresql.html
	webbrowser /tmp/postgresql.html
}

function curltime() {
	curl -so /dev/null -w '%{time_total}\n' $*
}

function manycurltime() {
	max=${1}
	allTimes=()
	shift 1
	for((i=0; i < ${max}; i++))
	do
		cur=$(curltime $*)
		echo $cur
		allTimes[i]=$cur
	done
	tot=0
	for i in ${allTimes[@]}
	do
		cmd="$tot+$i"
		tot=$(echo $cmd | sed -u 's/,/./g' | bc -l)
	done
	echo "$tot $max" | awk '{printf "%0.4f\n", $1 / $2}'
}

function gogogo() {
	firefox &
	tog &
	own_scope code
	# git-cola -r ~/repo/odoo &
	# git-cola -r ~/repo/enterprise &
	# git-cola -r ~/repo/upgrade &
	tos &
	own_scope nohup google-chrome-stable
	nohup flatpak run com.discordapp.Discord > /dev/null 2>&1 &
	echo "All set, have a wonderful day!" &
	date
}

function logmodules () {
	cat ${1} | grep "creating or updating database tables" | sed 's/.*registry\: module \(.*\):.*/\1/' > mod.log
}

function ocoverage() {
	# 1st param: the source to cover
	OPEN=$1
	SOURCE=$2
	CMD=$3
	shift 3

	RES="coverage run --branch --source=${SOURCE} ${CMD} $(odoo-bin-params $*)"
	echo "Executing: ${RES}"
	eval $RES

	# report
	htmldir=/tmp/htmlcov
	rm -r $htmldir
	coverage html -d $htmldir
	if [ "$OPEN" -eq "1" ]; then
		webbrowser "${htmldir}/index.html"
	fi
}

# The prompt in a git repo: git's own (git-sh-prompt of the git package), drawn as bash-git-prompt
# drew it here with its Single_line_Ubuntu theme, but for the number of files of each state. It
# runs git and reads nothing of the repo: bash-git-prompt sourced the .bash-git-rc at its top,
# which a bundle writes (security check 11-03, C6).
if [ -f /usr/lib/git-core/git-sh-prompt ]; then
	source /usr/lib/git-core/git-sh-prompt
	GIT_PS1_SHOWDIRTYSTATE=1
	GIT_PS1_SHOWUNTRACKEDFILES=1
	GIT_PS1_SHOWUPSTREAM=verbose
	__prompt_plain=$PS1

	__prompt_git() {
		local code=$? found words word remote="" state="" mark reset='\[\e[0;0m\]'
		found=$(__git_ps1 "%s")
		if [ -z "$found" ]; then
			PS1=$__prompt_plain
			return
		fi
		read -ra words <<<"$found"
		for word in "${words[@]:1}"; do
			case $word in
			u=) ;;
			u*)
				[[ $word =~ -([0-9]+) ]] && remote+=$'\xe2\x86\x93\xc2\xb7'"${BASH_REMATCH[1]}"
				[[ $word =~ \+([0-9]+) ]] && remote+=$'\xe2\x86\x91\xc2\xb7'"${BASH_REMATCH[1]}"
				;;
			*)
				[[ $word == *+* ]] && state+=" \[\e[0;31m\]"$'\xe2\x97\x8f'"$reset"
				[[ $word == *\** ]] && state+=" \[\e[0;34m\]"$'\xe2\x9c\x9a'"$reset"
				[[ $word == *%* ]] && state+=" \[\e[0;36m\]"$'\xe2\x80\xa6'"$reset"
				;;
			esac
		done
		state=${state:-" \[\e[1;32m\]"$'\xe2\x9c\x94'" $reset"}
		mark="\[\e[0;32m\]"$'\xe2\x9c\x94'" $reset"
		[ "$code" -eq 0 ] || mark="\[\e[0;31m\]"$'\xe2\x9c\x98'" $reset"
		# A name, never code: bash expands what PS1 holds at each prompt.
		__prompt_branch=${words[0]}
		PS1="$mark \[\e[0;37m\]\$(date +%H:%M)$reset \[\e[0;36m\]\w$reset [ \[\e[0;35m\]\${__prompt_branch}$reset${remote:+ $remote$reset} |$state$reset ]$reset \$ "
	}
	PROMPT_COMMAND="__prompt_git${PROMPT_COMMAND:+; $PROMPT_COMMAND}"
fi


function usbkeyopen() {
	sudo cryptsetup luksOpen /dev/sdb USBDrive
	sudo mount /dev/mapper/USBDrive /mnt/USBDrive
}

function usbkeyclose() {
	sudo umount /mnt/USBDrive
	sudo cryptsetup luksClose USBDrive
}

function usbkeysave() {
	rsync -aAXvi --progress --delete ~/.config/ /mnt/USBDrive/.config/
	rsync -aAXvi --progress --delete ~/.ssh/ /mnt/USBDrive/.ssh/
}

function fixwindow() {
    marco --no-composite --replace &
}

function fixusb() {
    if [[ $EUID != 0 ]] ; then
      echo This must be run as root!
      exit 1
    fi

    for xhci in /sys/bus/pci/drivers/?hci_hcd ; do

      if ! cd $xhci ; then
        echo Weird error. Failed to change directory to $xhci
        exit 1
      fi

      echo Resetting devices from $xhci...

      for i in ????:??:??.? ; do
        echo -n "$i" > unbind
        echo -n "$i" > bind
      done
    done
}

# Rebase progressive, the goal is to rebase commit by commit of the target
# branch to be able to resolve conflicts as soon as they happen instead of
# having a big batch of conflicts at the end.
# This is much slower but much easier to handle.
# When a conflict arise, after it is resolved, the same command can be called
# again.
# Typically example: grebaseprog HEAD~1 odoo/master (1 should be the number of commits to be rebased on the current branch)
function grebaseprog() {
    START=$1
    END=$2
    TMPFILE="/tmp/rebase.sh"
    git log --pretty=format:"echo \"rebasing onto %h\" && git rebase %h && \\" --reverse "${START}..${END}" > $TMPFILE
    chmod +x $TMPFILE
    . $TMPFILE
    rm $TMPFILE
}


# ./../upgrade/tools/test-upgrade.py -c saas-13.3 master-clean-notification-seb --auto-drop -i snailmail

# Reminder of what to type to get the JS env from the browser console
function getjsenv() {
    echo "
    odoo.define(function (require) { window.env = require('web.env'); window.tour = require('web_tour.tour'); } );"
}

# Get and install an Odoo db from a dump zip
# Example: odooget et https://runbot136.odoo.com/runbot/static/build/44255209-saas-16-3/logs/44255209-saas-16-3-all.zip
function odooget() {
    zipurl=$2
    dbname=$(branchdb $1)
    zipname=$(basename "$zipurl")
    echo "about to restore zip '$zipname' into db '$dbname'"
    mkdir /tmp/restore-$dbname
    echo "### downloading"
    wget $zipurl -P /tmp/restore-$dbname -q
    unzip -q /tmp/restore-$dbname/$zipname -d /tmp/restore-$dbname
    echo "### restoring filestore"
    rm -r ~/.local/share/Odoo/filestore/$dbname
    mkdir ~/.local/share/Odoo/filestore/$dbname
    mv /tmp/restore-$dbname/filestore/* ~/.local/share/Odoo/filestore/$dbname
    echo "### restoring db"
    dropdb $dbname
    createdb $dbname
    psql -q $dbname < /tmp/restore-$dbname/dump.sql
    echo "### cleaning"
    rm -r /tmp/restore-$dbname
}

function clean-remote-branches() {
	git branch -r |
	grep odoo-dev/ |
	grep -v '>' |
	grep -v 'seb' |
	xargs -L1 |
	awk '{sub(/origin\//,"");print}' |
	xargs git branch -dr
}

function start_sfu() {
	PUBLIC_IP="127.0.0.1"
	echo "PUBLIC_IP: $PUBLIC_IP"
	AUTH_KEY=abc123 DEBUG=mediasoup* LOG_COLOR=1 LOG_LEVEL=debug LOG_TIMESTAMP=1 PUBLIC_IP="$PUBLIC_IP" WORKER_LOG_LEVEL=debug npm run start
}

function cherry_pick() {
	git fetch odoo-dev $1
	git cherry-pick $1
}

for file in ~/.config/odoo-dev/bashrc.d/*.sh; do
	[ -r "$file" ] && source "$file"
done
unset file

# Say that a shell of an agent window runs on the host, as the prompt only shows a path.
if [[ $- == *i* && "${BUNDLE_CTL_AGENT_WINDOW:-}" == ops-* ]]; then
	printf 'On the host, outside the ops container.\n'
	printf '\e]8;;odoo-bundle://%s\e\\orepo\e]8;;\e\\ opens its VS Code window, and a click here moves this session there.\n' \
		"${BUNDLE_CTL_AGENT_WINDOW}"
	unset BUNDLE_CTL_AGENT_WINDOW
elif [[ $- == *i* && -n "${BUNDLE_CTL_AGENT_WINDOW:-}" ]]; then
	printf 'On the host, outside the container of %s.\n' "${BUNDLE_CTL_AGENT_WINDOW}"
	printf '\e]8;;odoo-bundle://%s\e\\ocode %s\e]8;;\e\\ opens its VS Code window.\n' \
		"${BUNDLE_CTL_AGENT_WINDOW}" "${BUNDLE_CTL_AGENT_WINDOW}"
	unset BUNDLE_CTL_AGENT_WINDOW
fi

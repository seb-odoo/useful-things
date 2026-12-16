# bundle-ctl

Lets an agent in a bundle's dev container start other bundles, their containers and their agents.

On the host, `bctl switch-provider BUNDLE codex --session UUID` continues a local
Claude session in the same Odoo workspace. Deck must have an explicit bundle
alias to a Codex-capable project for that folder. The daemon reserves the
successor paused, closes the failed or quota-held terminal and checks the old
session has exited before releasing the replacement. Idle cleanup keeps the workspace
while Deck owns it, including while the successor is queued or parked. Retrying the same bundle
and UUID returns the existing successor. The receipt gives its Deck session and
queue state. `BUNDLE_CTL_DECK_SOCKET` can select a nondefault host socket.
With `--return-to-local` the command asks the worker to return the worktree and
waits for its receipt. A pending return or a failed restoration keeps Codex
paused. The command can be repeated after an interruption.
A container sees only its own bundle folder and reaches neither podman nor the host's VS Code, so a
new bundle, its worktrees, its container and its agent only come from the host: `daemon.py` makes
them on its behalf, behind a few fixed verbs. The git work itself (fetch, rebase, cherry-pick) stays
with the agent of each bundle: github.com goes through `ssh-github-mux`, and VS Code forwards the
SSH agent into the containers it attaches to. The daemon also queues the heavy commands of every
container, test runs first, so that they never take the whole host together (see Runs).

- The daemon listens on `~/.local/state/bundle-ctl/sock/ctl.sock`. Every bundle container mounts
  that folder read-only at `/run/bundle-ctl`: a folder and not the socket, so a daemon restart needs
  no container rebuild, and read-only, so a container cannot replace the socket.
- The caller is identified by the kernel: the peer pid of the connection, its cgroup
  (`libpod-<id>.scope`), then the `devcontainer.local_folder` label of that container. A process on
  the host is `host`, and so is the container of the folder `BUNDLE_CTL_HOST_FOLDER` names, made to
  work on these tools; any other container that is not a bundle gets 403. The stand-in of a
  remote agent carries the folder in `remote-runs.folder` and is its bundle too, but for `POST
  /run` and `/worker/`, refused (see Remote agents).
- The `.agent/` folder sits in the bundle folder, which its container writes. The host takes a
  value there (`session`, `terminal`, `parent`, `priority`, `queued`, `model`, `effort`, `where`)
  only in its form, else as none, never follows a link there, and writes its files in place of
  one. Its history and `pr-events/` go through descriptors of folders that are no link. `python3
  scripts/test_agent_values.py`, `python3 test_queue.py` and `python3 test_prwatch.py` have the
  cases.
- Every file a bundle writes (its `.agent/`, its transcripts, the session records and the
  settings of its claude, the `.git` file of a worktree, `_package.json`) is read by the host as a
  regular file and a bounded number of bytes (`agents.read_text`, `read_bytes`, 1 MB unless said;
  a transcript by its last bytes), and the config part of a remote agent leaves out a file over
  64 MB: a FIFO blocked the queue of every bundle, and a link to `/dev/zero` or a sparse file ran
  the host out of memory (security check 11-03, B13). `python3 test_bundle_files.py` has the
  readers of the daemon and the host displays.
- A task holds no control character but new lines and tabs, as a prompt of deck: in the terminal
  it ends the paste, and what follows goes as keys. `agent-terminal.py` drops such a `task.md`,
  which the bundle writes (B9).
- The text of a caller in a hok card (its reason, a task, a report) shows a character that is not
  printable as its escape, as `hok` does.
- One journal line per request: `journalctl --user -u bundle-ctl -f`. Also `address <ip> <name>`
  for each container that starts (and each one running when the daemon starts), the bundle or the
  container name behind an address, which the gateway logs see alone.

## Independent Odoo push review

Commit each linked change in the author bundle and run `bctl review-ready` there, once the
commits are final: not after each small edit while a review runs.
The command prints the review ID, the independent reviewer bundle and its queue receipt.
Run `bctl review-status` to see the captured revisions and read the reviewer's findings.

An author bundle has one reviewer at a time. A `review-ready` whose revisions git-gate freezes
anew replaces the review that had no verdict yet: before the new reviewer is queued, the old one
loses its queued tasks, and its agent is told to stop, in a turn too (`bctl close --force`,
below). The answer names it in `replaced`, the journal says `REVIEWER: review ID of AUTHOR is
replaced, its reviewer stops`, and `events.log` a `replaced` line. For a day, each minute drops
again a task of that reviewer (queued again as silent, or after a failed start on a worker) and
stops its agent if it runs: one still starting at the new ready runs only later. That day, a
task sent to that bundle by hand goes too. Its bundle then goes as any idle review bundle. On 2026-12-09 a 16.0 bundle marked ready at 14:49, 15:02 and 15:13 had three reviewers at
work at once, each with its container, database and tests, when git-gate would refuse the
verdict of the first two (Seb: "we should never have parallel reviewer of the same bundle").
A `review-ready` on the revisions of the review in progress changes nothing and says so in
`unchanged` and `note`. git-gate counts the head of the target branch in those revisions: once
that branch moved, the same commits make a new review, and the old reviewer stops. The reviewer bundle is not reused for new revisions: git-gate names it
after the review ID and takes a verdict from that bundle only.

Revisions that differ from those of an agreed review only by a rebase with no conflict, a
reworded message or a target branch that moved keep that agree, with no reviewer bundle:
git-gate replays the agreed commits onto the new base and writes the verdict and the dispatch
itself (git-gate README, "Blind replay of Odoo reviews"). The answer of `bctl review-ready`
then says `No reviewer: agree carried from ID: same code, rebased` in its `note` (Seb,
2026-12-09: "review still make stupid things like running all tests for a commit msg change").

The reviewer bundle goes `auto` (see Remote agents): to a worker with a place for an
agent, else here, and it sends its verdict through the stand-in's bctl as from here.
A reviewer queued again with no verdict (below) goes `auto` too: its `.agent/where`
keeps the worker it ran on, which would hold it there while that worker is full.
Review bundles took 31% of the laptop's container CPU on 2026-12-09, with a median of
45 minutes a review (Seb's pick that day: "on sebpc first"). Its brief asks for the tests
of the changed code and its own reproductions only: full test batteries are runbot's job
and the author's.

The reviewer follows its brief and runs
`bctl review-verdict AUTHOR ID agree --file REPORT` or uses `challenge` for an
outstanding finding. The report goes into the author's status immediately and is
delivered automatically to the reviewed bundle's dev agent without a hok delivery card
(separate from the general "send a task to the bundle" action, which stays gated).
The destination is derived strictly from the host-owned review ledger: mismatched
targets, owner mismatches (`--seb`), or missing bundles are rejected and logged.
The verbatim report is wrapped as untrusted reviewer data with a fixed preamble,
flagged as non-blocking on `agree`, and marked stale if the bundle's HEAD moved since
the review was frozen. If the dev agent is busy, the review task queues without
interrupting the running task and starts once it ends. An agree starts no turn for
nothing (Seb, 2026-12-09: "no turn on an agree if the system works well according to
that. if the agent waits for the review to do something else (ask me for a push) it
still needs to be aware of the agreement"; 8 of the first 10 deliveries were agrees
queued behind a busy agent, one of them stale). A stale agree is never queued. A queued
agree is dropped before it starts once its author read the verdict in `bctl
review-status`, which marks it `seen_at`, or once the author's head moved: the journal
says `dropped the agree of review ID for BUNDLE: WHY`. An idle author, whose turn ended
waiting on the review, gets it at once. A challenge is always delivered. When the review task starts,
bundle-ctl records host-only feedback metadata (`git-gate/odoo-reviews/<bundle>.feedback.json`)
so git-gate requires Seb's yes on any resulting push (showing the exact delivered text)
and logs every delivery, rejection, task start and push decision to `events.log`.
The author can send a reply with
`bctl open REVIEWER --task-file FILE --resume`. Refer an unresolved disagreement
to Seb using a hok question card. After changing a linked commit, mark the bundle
ready again. Git-gate checks agreement on the linked revisions before issuing or
sending the usual push card.

A reviewer whose agent stops with no verdict is queued again, as no one else would
end the review. On 2026-12-03 the claude of a bare reviewer ended in a turn, its
container stopped, and the idle check deleted the bundle 10 minutes later: its
author waited on a review that no longer existed. Now the daemon keeps the reviewer
bundle of a ready review with no verdict while its author bundle is there. Each
minute, a reviewer that has no terminal, no window, no queued task and no use for 5
minutes goes on in its session with a reminder to send `bctl review-verdict`, or
starts again from the brief when its bundle is gone. After 3 such restarts of one
review, its author gets a task that says to run `bctl review-ready` again.

While the verdict waits, `bctl review-status` also gives `reviewer`: where the reviewer
stands, in words for the author whose push git-gate holds. It is queued (its place and what
it waits for), at work, stopped (when the daemon queues it again), or stopped 3 times (run
`bctl review-ready` again). `bctl status` says "stopped" for an agent whose task waits in the
queue: on 2026-12-03 an author read it as a lost reviewer, when that reviewer waited at place 17.
A reviewer sent back to the queue (Back to queue, or a worker agent closed by the host) keeps
priority 0 at least, where any other task goes last: that reviewer had waited behind every
task queued after 16:52, then for disk space, 6 hours.
The lock of the review ledger (`ready_review.LOCK`) is taken before the state lock of the
daemon, never after: a verdict queues its delivery while it holds the ledger. A pass of the
queue, which holds the state lock, writes its `task_start` line to `events.log` under a lock
of its own. Before, a verdict sent while a pass started a review task could stop both
threads for good, and the whole queue with them.
`python3 -m unittest test_ready_review` has the cases.

## Install

See the header of `bundle-ctl.service`. It runs with the odoo20 venv, which the scripts need. The
unit sets its own PATH, `~/.local/bin` first, where host-ctl puts the git that boxes the bundle
repos: a container writes their `.git`, and the jobs run git there (`daemon-git` in
`host-ctl/test_escape.py`). The daemon does not start when the git of its PATH does not run
`HOST_BOX` of `config.env`, and its own git calls also turn off `core.fsmonitor`, the hooks and
the pager. `python3 test_node_modules.py` and `python3 test_delete.py` have the cases.

## Verbs

| verb | answer |
| --- | --- |
| `GET /whoami` | the caller's bundle, base and parent |
| `GET /branches` | `gbs --json` run on the host, which deletes the bundles left with merged PRs only; `?format=table&width=N`: its colored table; to a bundle, the report (`result`) and the task of an agent only when it is that bundle or queued its task (B18) |
| `GET /status` | every local bundle branch, as read in the last 30 seconds (agents and the helper of firefox-gateway poll it; each git call of the host starts a host-box, so a read runs git again only on a branch whose commit or base commit moved): base, behind and conflict per repo, folder, opening (launched in the last 15 minutes, container not up yet), open, and its agent: state (`running`, `waiting`, `done`, or `stopped` when its terminal or its window closed before the verdict and it runs on no worker: nothing runs it any more, and a new task may replace it; a stopped agent carries its `task` text, to queue it again as it was, and a done one too, so the triage sees which red its agent already explained at this head), when it was queued, when its run started (none for a task no window took), when it ended, `stale` when a branch of the bundle got a commit, or its dev remote ref an update (the mtime of its reflog), after that end, retry, and the last write to a session titled with the bundle, its own or an earlier agent's tab Seb went on in (`active N min ago`, or `idle since HH:MM` after 15 minutes; a tab opened by hand has no title and does not count), or `asks Seb since HH:MM` while it runs and its session is on a dialog (a question, which hok shows as `bN`, or a permission; a claude stopped on one leaves its record so, which is not shown); the queue, each task with its priority, the bundle that queued it, when, and what it waits for; to a bundle, the task, the report (`result`) and the parent of an agent, and the text, the session and the parent of a queued task, only when it is that bundle or queued its task (security check 11-03, B18; 11-05, B102) |
| `POST /add-repo` | `add_repo.py`: the worktree of a repo the bundle was made without (`design-themes`, `documentation`, `runbot` on `19.0`, `o-sfu`); a container asks for its own only |
| `POST /build` | the `gnb` or `pfb` a task was queued with, for the bundle whose agent started bare (see Bare start); the bundle itself or the host asks; when the disk is short, the session of the agent that asks it in its terminal goes back to the queue with that build (see Disk), and anyone else is refused; refused too when a branch of the bundle has a commit no remote has, which the script would reset |
| `POST /create` | `gnb` with `--no-push`, then a window; with a task, only its queue entry, the bundle being made when its agent asks (see Bare start); refused when the bundle exists, a branch has unpushed commits or, with no task, the disk is short (see Disk) |
| `POST /delete` | the deletion of a bundle, held for Seb's yes in `hok` (see Deletion); a container asks for its own, or for the one of a child |
| `GET /cut` | the Claude sessions a crash or a restart cut, bundles and ops (see Cut sessions); the host and the ops container only |
| `GET /held` | what became of a deletion, a task for ops or for another bundle, a build of `node_modules` or a resume this caller asked (`?id=bN`): it waits, or what Seb said in `hok`; `?wait=S` long-polls it, 50 s at most |
| `GET /hok` | the requests of `hok` that wait for the caller, a bundle its own and the host those of the ops session `?session=`: name, where a yes acts and what it does, when it was asked, put off or not (see the agent list) |
| `POST /fetch` | `pfb` on a bundle name, a PR link or a fork label, then a window; with a task, only its queue entry, as for `create`, and on a bundle made already the task as `open` takes it; refused when the bundle is here and no task comes, a branch has unpushed commits or, with no task, the disk is short |
| `POST /hold-task` | a task on a bundle made already, or with `name` on the bundle of a PR that the yes fetches when it is not made, held as `bN` for Seb's yes in `hok` whoever asks, the host too (see A task for another bundle) |
| `POST /node-modules` | the `node_modules` of the `package.json` of the web tooling of the branch of `base`, built in the store when it has none (see `scripts/README.md`, Shared node_modules): a job for the host; from a bundle, for its own base only, held as `bN` for Seb's yes in `hok`, which shows the change from the `package.json` of the tree it links; `tree` at once when it is built already |
| `POST /open` | a VS Code window on a bundle folder, or with a task its agent, in the bundle's last session with `resume`, or with `terminal` the agent terminal on that session and no prompt; a window or a terminal is asked by the host, the bundle itself or its parent only (B11 of the security check 11-03: it starts a container and a claude at once, past the cap and the memory check), and the terminal is taken from its VS Code window when the bundle itself or the host asks; refused on a half-made bundle, but for `resume` or `terminal` in a bare folder or after its `bctl build` failed, whose session knows how to build it. With `terminal` from the host on a deleted bundle, the session kept at its deletion in its bare folder made again. A task from a bundle that is neither that bundle nor its parent waits for Seb's yes as `bN` (see A task for another bundle). On `ops`, from the host or the ops container only: the ops window, or with a task or `terminal` a new ops agent window, and from a bundle a task alone, held as `bN` for Seb's yes in `hok`; on `ops-SESSION`, that session in an ops agent window with `terminal`, or alone in a tab of the ops window (see Ops agents). With `cut` and `resume` and no bundle, the resume of every cut session, held as `bN` for one yes of Seb (see Cut sessions) |
| `GET /job` | the state and log of a create/fetch/open, long-polled by `bctl` |
| `GET /proposal` | what `hok` holds of the caller's proposal (`?name=BUNDLE`, or `BUNDLE@memory`; the host any): it waits on a card, the note of Seb's answer (`refused`, `not-written`, `written`) with its text and time, or `none`. `hok-answer proposal` asks it, as the handoff folder of an agent on a worker is a copy (host-ctl README, "Handoff") |
| `GET /queue` | the queue of `GET /status` alone, at once: the agents at work in a terminal, the cap, each task with what it waits for, `stuck` once it waited on that past its limit (see Stuck tasks), its text, whether it resumes the session of its bundle and the session it names, where it starts (`where`: `auto`, `local`, `worker` or `worker:NAME`), the memory left on the host, `short` when a start would add to a host that already lacks it, the names of `BUNDLE_CTL_WORKERS`, and in `worker_states` the word of each one that takes no agent now (`no link`, `no answer`, `leaving`, `drained`, `full`), which deck shows beside it; this read asks no connection; to a bundle, the text, the session and the parent of a task only when it is that bundle or queued that task (security check 11-03, B18; 11-05, B102) |
| `POST /free-disk` | the removal of the stopped containers of the bundles and of the podman images no tag names, held as `bN` for Seb's yes in `hok`, whose card lists them with the space left (see Disk) |
| `POST /force-queue` | the tasks queued now may start over the cap, those that wait for their time (`--after`) or for a manual resume (`--paused`) aside, or with `bundle` the task of that bundle, its time and its pause too; then the answer of `GET /queue`, with the tasks it forced and the ones that started. Refused to a container |
| `POST /move` | the queued task of `bundle` put at `place` (from 1), where it keeps its priority when that priority fits between the tasks around it, else takes the nearest of theirs; then the answer of `GET /queue`. The host, that bundle or the one that queued the task asks |
| `POST /bring-back` | the agent of `bundle` back from its worker: its work tree written here, then its session goes on in a terminal (see Remote agents). The host or that bundle asks |
| `POST /place` | the agent of `bundle` put `where`: `local`, or a worker of `BUNDLE_CTL_WORKERS` (see Remote agents). The host or the ops container asks |
| `POST /requeue` | the session of the agent of `bundle`, or of an ops agent window with `ops-SESSION` (see Ops agents), queued again, last, paused with `paused`, and its agent window closed once its turn ended, 2 minutes at most: meanwhile `client/run-hook.py` refuses the Bash calls of a bundle, on a reason that tells it to end its turn, and a turn still running at the end goes on told it was cut (see Cut sessions). With `github`, it waits for the GitHub connection of the host. The host or the ops container asks, or with `github` the bundle itself |
| `POST /close` | the agent window of `bundle` closed with no yes, as after its verdict: its claude and its container stop, its session stays; refused while a claude of the bundle is in a turn or waits for an answer, or while its agent starts (see Agents in a terminal). An agent on a worker stops there as after its verdict and its work tree comes back: its turn is read in the session record the worker mirrors back, and it is refused while it moves (see Remote agents); with `force` (deck's Close, `bctl close --force`, a replaced reviewer), a turn does not refuse it: here its window closes at once, there its claude stops at its next tool call or at the end of the turn, a dialog at once. Refused to a container |
| `POST /prompt` | a prompt Seb sent from deck, typed as his own in the window of `agent` (a bundle, or `ops-SESSION`) while it runs `session`, or on its worker for an agent that runs there with no terminal here; with `open`, a terminal opened again on that session when none runs it; 404 otherwise (see Prompts from deck). Refused to a container |
| `POST /stop` | Escape in the window of `agent` while it runs `session`, in a turn or a dialog, or on its worker for an agent that runs there with no terminal here (see Prompts from deck). Refused to a container |
| `POST /tell` | one line of `hok` for the conversation that asked a card, typed in the agent window that runs it; with `words`, the conversation that no window types it in goes on, woken on the line and Seb's words (see hok events). Refused to a container |
| `POST /reach` | what `POST /tell` would do now with the line of a card, changing nothing: `typed`, `wake`, or `none` with why (see hok events). Refused to a container |
| `POST /schedule` | when the queued task of `bundle` may start: `when` is `spot` (once a slot, the memory and the CPU let it), `manual` (it waits for a manual resume, until it is scheduled again) or `HH:MM` (that time of the host, today or tomorrow); it no longer goes over the cap. Then the answer of `GET /queue`. The host, that bundle or the one that queued the task asks |
| `POST /unqueue` | the queued task of a bundle dropped; the host, that bundle or the one that queued the task asks |
| `POST /run` | a heavy command waits for cores: one JSON line each time its place changes, then the CPUs it got (see Runs) |
| `GET /runs` | the runs that hold cores and the ones that wait, the pool and the memory available |

A `create`, a `fetch` or a `build` that fails leaves a half-made bundle: a folder with no
`.made`, which the scripts write last, after the config files of `enable.sh`. `open` refuses it,
and the same command sent again finishes it. After a failed `bctl build` the agent terminal
still opens on its session, which asked the build (Seb, 2026-10-28: the agent of a bundle whose
build failed while GitHub was down no longer opened from Firefox).
A restart of the daemon kills its jobs, which run in
the cgroup of the unit: `bctl build` then asks its build again once the daemon is back, and prints
`a restart of bundle-ctl killed the job, asked again`; the other verbs say to send them again. On
2026-10-21 a deploy killed a build in `enable.sh`, which `.made` then preceded: enterprise got no
`package.json`, the agent no word, and the pre-commit hook of Odoo removed the `node_modules`
links of the bundle. `python3 test_queue.py` and `scripts/test_optional_repos.py` have the cases.

`create`, `fetch` and `build` refuse a bundle whose branch has a commit no remote of the base repo
has, as their script would reset it. A push that git-gate held goes out from the gate at Seb's
yes, so the dev remote ref of the base repo stays on the head before it. So before it refuses, the
daemon fetches that branch from the dev remote, 60 seconds at most, and refuses only when the
commit is still on no remote (2026-10-29: the triage got the refusal each hour on a fw bundle whose
agent pushed at hok g292, until a fetch by hand). `python3 test_queue.py` has the cases.

`add-repo`, `create`, `fetch` and `open` answer 202 with a job id, and the jobs run one at a time, as two
fetches of one repo collide on its remote refs. The jobs of one bundle also wait for each other. The
agent terminal of a bundle (`open --terminal`, the start of a queued task) waits only for the jobs
of its bundle, and the ops window and the ops agent windows only for each other: neither waits
behind the build of another bundle. A job takes the `DISPLAY` and `SSH_AUTH_SOCK` of the desktop
session from `systemctl --user show-environment`, so it fails until Seb is logged in. The daemon
never pushes.

`bctl` (`client/bctl.py`, stdlib only, defined in `container-rw/devcontainer.bashrc`) calls them
from a container or from the host: `bctl whoami`, `bctl status`. The containers mount `client/`
read-only at its host path. Without the client:

    curl --unix-socket ~/.local/state/bundle-ctl/sock/ctl.sock http://bundle-ctl/whoami

## Stuck tasks

A queued task keeps since when it waits on the same kind of reason (`waits_since`, set by the pass
that gave it a reason of another kind). Past the limit of that kind, `GET /queue` gives `stuck`,
the time it began to wait, `bctl queue` says `stuck since HH:MM, waits for ...` and deck shows the
row in red. No hok card: the red row is the alert (Seb, 2026-11-02: 8 tasks waited an hour on the
agents of sebpc, and nothing showed for how long).

| reason | limit | why |
| --- | --- | --- |
| a manual resume, its time, the task queued before it, a desktop session, the answer to the question of its agent | none | Seb's pause, his time, his login or his answer in hok; the task before it shows its own |
| the GitHub connection of the host, the previous agent of the bundle to end | 4 h | the key comes at his next unlock; agent runs here, 10-28 to 11-02: 90% under 3.9 h, longest 5 h (19 runs) |
| the end or the verdict of its agent on a worker, a place for an agent, its container here to stop | 2 h | agent runs on sebpc: 90% under 94 min, longest 105 min (19 runs) |
| disk space, a slot, memory or the CPU of the host | 2 h | a slot frees when an agent ends |
| its window to close, an agent to be idle | 1 h | a turn of Seb, a background command its turn left, or a dialog that is no question (a permission: no card) |
| the main login, the agent of X to start, the link to a worker | 30 min | claude-switch-renew tries every minute once the login is due, 30 minutes apart at most after failures; a start counts for 15 minutes |
| the terminal of the previous agent to close, the deletion of its checkout, a build for a worker | 15 min | builds: 90% under 1.6 min, longest 2.9 min (86 jobs) |
| any other | 1 h | `WAIT_LIMITS` in `daemon.py` names each reason, and `test_queue.py` fails on one it does not name |

Each pass also checks that what the reason names still exists. When it does not, the wait goes,
the task goes on in the same pass, and the journal gets one `stale wait:` line, as a bug to fix
(`journalctl --user -u bundle-ctl -g 'stale wait'`):

- An agent on a worker that its worker no longer lists, in answers asked after its start, for
  `REMOTE_GONE_AFTER` (2 minutes): its end never came here. It ends as a lost job (see Remote
  agents), and its session is queued again when it gave no verdict.
- A `.agent/remote-starting` that no start of this daemon runs, 2 minutes after it was written: a
  restart of the daemon kills its start, and the file held the tasks of the bundle 30 minutes.
  Its task, which left the queue at the start, is queued again to start here that once, as for a
  start the worker refused, unless it gave its verdict; its stand-in and its dummy login go
  (`remote_agent.drop_start`). Until 2026-11-03 the task vanished: two fw hops queued by
  autotriage, whose start a restart of bundle-ctl killed at 10:26, were never run, and their
  stand-ins ran until the next start of the bundle.
- A terminal killed before its run began: no task waits for its start any more.

`its window to close` reads the window in `/proc` at each pass already. An agent at work here
whose terminal died is not checked: `podman exec` keeps its claude running in the container, so
the terminal says nothing of it, and its tasks show stuck after 4 hours.

## Runs

Agents that each start a test run, an install or a server when they see fit take every core at
once and push the host into swap. So the heavy commands of the containers go through one queue of
the daemon, which gives each of them cores of its own.

- The pool is every core of the machine but the first third, which stays to the desktop.
  `BUNDLE_CTL_RUN_CPUS` (a CPU list such as `4-11`) names other ones. A core is given whole, with
  all its threads.
- `bctl run [--kind KIND] [--workers N] -- COMMAND` asks for a run, waits for its start, pins
  itself to the CPUs it got (`sched_setaffinity`) and becomes COMMAND. Without COMMAND the run is
  the shell that called it: `bctl run` pins that shell and returns, and what the shell starts
  next inherits its CPUs.
- A run holds its cores until its process ends, which the daemon checks every second. No run is
  killed and none has a time limit: `bctl runs` shows since when each one runs. After an hour a
  run lends its cores, so the next one starts on them too: a run nobody ends (a `twc` without
  `--once`) must not stop the queue. A run also lends them while its process and the ones it
  started used less than a tenth of its cores over the last minute (read every 10 seconds in
  `/proc`), and holds them again once it works: on 2026-12-03, a `git fetch` that hung, a
  `waitbar`, an `odoo-bin` that served and a `bctl run --route` to a worker held the 4 cores of the
  pool at 0 CPU, and 20 commands waited up to 10 minutes behind them.

| kind | what | cores | memory counted |
| --- | --- | --- | --- |
| `browser` | browser tests, Node and JavaScript package runners | 2 | 4 GB |
| `cargo` | a cargo that compiles or tests (o-sfu): `build`, `test`, `nextest`, `check`, `clippy`, `run`... | 2 | 4 GB |
| `hoot` | test-warden | one per worker, 2 at most | 1 GB, plus 1.3 GB per worker |
| `odoo` | an `odoo-bin` that tests or installs | 1 | 2 GB |
| `other` | any other command | 1 | 1 GB |
| `server`, `shell` | an `odoo-bin` that serves, `odoo-bin shell` | none of its own: the whole pool, at once | 0.6 GB |

- Runs start in arrival order, and a run that waits holds back the ones behind it.
- While another run holds cores, a run also waits when its start would leave less than
  `BUNDLE_CTL_RUN_MIN_FREE_GB` (default 4) of available memory or take more than the containers
  have left under their limit (see Memory), the runs started in the last minute counted at what
  the table says, or when the host stalls on memory (`some avg10` of `/proc/pressure/memory` at 5
  or more). The first run always starts.
- A client that leaves the queue before its start (a call that timed out) finds its place again
  when the same bundle asks for the same command within 15 minutes.
- A command started by a run that holds cores gets the same ones, and no entry of its own.
- The runs are kept in `runs.json` beside `state.json`: a daemon that restarts takes back the
  ones whose process still lives, and a client that waited asks again by itself for a minute.
- A bundle has 3 runs waiting at most, and so has each Ops session: `bctl run` sends the
  session ID of its agent (`AGENT_CTL_SESSION`, else `CLAUDE_CODE_SESSION_ID`), which the queue
  reads from the host only (Seb, 2026-12-04: Ops agents that shared one count of 3 got the 429
  for a task read). When the queue refuses a hook-managed run,
  the socket is missing, or CPU pinning fails, the command stops with the queue's reason.
  Manual `bctl run` retains its existing fallback unless called with `--require-slot`.
- Labels keep printable characters only. For new generic runs, the hook displays the
  program name in place of its arguments.

`client/run-hook.py` classifies each Bash tool call. It queues unknown commands as `other`
and preserves the Odoo, TestWarden and Cargo classifications. Eligible Odoo and TestWarden
runs can go to a worker. Browser tests, Node scripts and JS runners use the `browser` lane.
Python test scripts, unittest, pytest and history-wide Git searches also queue.

The immediate list lives in `CHEAP` and `cheap_command` in the hook:

- Shell inspection and file operations such as `cd`, `ls`, `cat`, `head`, `tail`, `stat`,
  `cp`, `diff`, `du` and `mkdir`. Read-only line ranges of `sed -n` or `sed -En`, and worktree
  searches with `grep` or `rg` without external preprocessors or archive search. `du` reads the
  disk but takes little CPU, and the queue counts no disk reads (Seb, 2026-12-04).
- Selected Git commands such as `status`, `branch`, `rev-parse`, `diff`, `show`, `range-diff`,
  a `log` bounded by a range (`a..b`, `a...b`, paths after it allowed), and a `log -n N` (99 at
  most) with no path: it stops after N commits, on any ref (Seb, 2026-12-04). A path may walk
  the whole history, so a `log -n N` queues with a word after `--`, a glob or `:` pathspec, or
  a word that names a file or folder from where the command runs (`-C` followed; a `cd` earlier in the same command is
  not). Format flags (`--format=`, `--oneline`, `--stat`, ...) are allowed. Git grep, pickaxe
  and all-ref scans queue.
- Shell keywords and builtins of a loop (`for`, `case`, `done`, `fi`, `esac`, `}`, `read`,
  `break`, `seq`, ...): an `until grep -q ok log; do sleep 5; done` runs at once (2026-12-03, a
  review bundle queued such loops, its waitbar and its `git log a..b` 1 to 7 minutes each).
- Gateway commands `bctl`, `hctl` and `gh`, simple literal `python3 -c 'print(...)'`
  calls, Cargo metadata/tree/format queries and known runner help commands. Waitbar status
  updates, agent waits and polls with cheap checks also run immediately.
- The hok helper of Deck, `python3 ~/.claude/deck-uploads/hok/hok.py` (also written with
  `$HOME` or the full path): it writes a request file and polls its answer. On 2026-12-03 an
  Ops agent could not read its task 4 times in a row, as each `hok.py task` got the 429 of a
  full queue. A command chained to it still queues on its own.
- `hok-answer` and `waitbar` of `~/.claude/bin` (also written `$HOME/.claude/bin`), and a `python3 -c` filter: it imports only `json`, `sys`,
  `re` or `collections` and runs no code it builds, like
  `bctl review-status | python3 -c 'import json,sys; ...'` (2026-12-03, two bundles queued
  behind test runs for such reads). `python3 -m json.tool` also runs at once (Seb, 2026-12-04).
- A `$(...)` in single quotes: the shell does not run it, so it queues nothing. A `$(...)`,
  `<(...)` or backquote that runs is read as a command of its own: `[ "$(wc -l < f)" -ge 40 ]`
  runs at once, `echo "$(pytest)"` queues.

The hook checks compound commands and follows known shell wrappers. Commands it cannot
parse and a `$(...)` that never ends take a slot. Recognizable browser commands in
expansions use the browser budget. Start background heavy jobs in separate
Bash calls so the queue can budget each job.
A quoted heredoc can contain commands as data: `cat > x.sh <<'EOF'` with `odoo-bin` in it waits for nothing. It
counts when a shell reads it (`bash <<'EOF'`, `cat <<'EOF' | sh`), or when the same command then
runs the file it wrote (`bash x.sh` after `EOF`), as that file does not exist yet when the hook
reads it.
The agent writes its command as before, and reads on stderr where it waits:

    bctl run: waits for 1 core, place 2 in the queue. Running: master-a--seb (hoot, 6 min).

The wait counts in the timeout of the Bash call. Claude Code moves a foreground call that
outlives it to the background and stops it 10 minutes later, so a long run is started in the
background. A command typed in a terminal passes no hook: what Seb runs himself never waits.

The journal has one line per start and per end, `run started BUNDLE KIND cpus=4-7 waited=12s` and
`run done BUNDLE KIND ran=95s cpu=3.1`, where `cpu` is how many CPUs the container of the run kept
busy on average: read it before changing the cores of a kind. `python3 test_runs.py` runs the
hook on agent commands, the order of the queue, and real clients on a socket of their own.

The host can include the current session UUID in `POST /close` and `POST /requeue`.
When the bundle has since started a different session, the request returns a conflict
before closing the window, stopping the worker, or adding a queue entry.

## Remote runs

A run can go to a remote worker instead of the laptop's cores: a machine of the `remote-runs`
repo, which has its own README (the sandbox, the load, the sync). Agents change nothing.

- `client/run-hook.py` writes `bctl.py run --route ... --` in front of the program of each
  movable run of a text: `bctl.py run --route ... -- ./odoo-bin ...`. A movable run is an
  `odoo-bin` call, alone or behind its python, that stops after init on a DB it names (`-d` or
  `--database`). The worker's image has the venvs at the laptop's path, so
  `/home/seb/virtualenvs/odoo20/bin/python odoo-bin` runs there as here. It is also a TestWarden
  engine (`engine-linux-*`, `test-warden-engine`) whose one `--server` is `http://localhost:` or
  `http://127.0.0.1:` (the port may be a variable), never with `--debug`, `--visible` or
  `--pause-before-exit`. A variable of the text may hold the program, its options too
  (`E="dist/engine-linux-amd64 --server http://127.0.0.1:$PORT"; $E ...`), and several runs in
  one text each ask the queue in their turn.
- The runs that stay keep the line in front, counted from them alone: servers, shells, `ott`,
  scripts, and `bug-fix.sh` of the deck-serve-for-seb skill, whose install runs in a tree of its own
  that `remote.py` does not send. `twc` too: a shell function, which `bctl.py` cannot start, and
  interactive. A wrapped run that the queue keeps here then runs on the cores of that line, as
  any command of the text. The hook wraps nothing when the name of a program it would wrap is
  also written where a run could hide (`$(...)`, a heredoc, `pgrep`, `type odoo-bin`), or when
  the text with the routes in it would not run the same commands, which it checks by splitting
  that text again.
- `POST /run` with `route`: when a worker of `BUNDLE_CTL_WORKERS` (names, comma separated) has
  answered `status` in the last minute, is not drained, and would start a run within 120 s, the
  daemon answers `{"remote": NAME}` and keeps no run of its own. Else the run waits here as any,
  and the journal says `run kept BUNDLE KIND`. The counts of `run routed` and `run kept` give the
  share of the movable runs that left the laptop.
- `client/remote.py` then sends each worktree as a snapshot (`client/snapshot.py`: the index and
  `.git` are never written; two runs of the bundle make theirs one after the other, behind a lock
  in the cache), the DB the command names when it exists here, submits, and prints
  the job's output as it comes. A DB the command made, or changed with `-i` or `-u`, comes back
  under its name: restored beside, then renamed over the old one, with its filestore but the
  assets, which Odoo makes again. A dump that holds `vector` is restored in a copy of
  `template_vector`, as PGUSER is no superuser and a bundle image older than 2026-11-12 does not
  trust pgvector (devcontainer README, "How it runs Odoo"). A restore that fails, or lacks an
  extension of the dump, changes no DB here, and the command runs here again: an extension lost
  silently left an `ai` installed with no `ai_embedding` table (2026-11-19).
- For an engine run, the client reads the bundle's server that listens on the port of `--server`
  (`/proc/net/tcp`, then the process that holds that socket and runs `odoo-bin`): its cmdline,
  its folder and its environment give the venv, the DB, the addons path and the options. It sends
  that DB, never brought back, and the server as a field of the job, which the worker starts in
  the job before the engine (`remote-runs` README, "Hoot runs"). The engine's lines come as they
  are written, then the end of the server's log on stderr. A server option that changes nothing
  in the job (port, log file, DB access, workers, limits) is dropped; any other one, a config
  file (`-c`), a server that is not `/workspace/odoo/odoo-bin`, an addons path outside the
  worktrees, run the command here.
- Anything that fails before the job started (no connection, refused, a sync error, a job that
  ends on 125 as its server never answered), a stream lost during it, or a job the worker killed
  (137: its memory or its time; -9: the worker lost it), runs the command here, with one line on
  stderr: `bctl run: runs here, not on NAME: why`.
- So does a job whose Odoo logged `Chrome headless failed to start` or `Chrome executable not
  found`: Odoo skips each browser test whose Chrome did not start within 10 s, and exits 0. On
  2026-11-16 a reviewer's `WebSuite` run on sebpc passed that way with no test run (a first start
  from its disk took 7.6 s); the same Chrome starts in 0.5 s in a bundle.
- `POST /worker/VERB?worker=NAME&arg=...` (`workers.py`) is the relay: from a bundle only, the
  verb and each word checked, then a fixed `ssh -F none -S MASTER -o ControlMaster=no -T worker
  VERB BUNDLE ARGS...` through the connection `worker-mux@NAME` holds, the bundle's bytes passed
  both ways, at most what the verb allows. No container gets the master socket: its holder could
  open forwards on the laptop and send any verb. The verb `admin` is never relayed. The ssh of
  `follow`, which takes nothing from the bundle, writes to the bundle's connection itself, from a
  `systemd-run --user --scope` of its own: a restart of the daemon cuts no job (2026-10-30: three
  restarts in 80 minutes each sent the runs of the worker back to the laptop).
  A bundle holds 4 of these streams at once and follows 5 jobs (the 2 a worker runs and the 3 it
  keeps waiting for one bundle), counted by their ssh, which outlive a restart of the daemon; an
  upload that sends nothing for 5 minutes ends. The one connection has 64 sessions, which one
  bundle would take from every other one (security check 11-03, B23).
- No connection: the daemon writes `request/start` of the mux (once every 10 minutes at most),
  which asks Bitwarden while the screen is unlocked, and the run goes here meanwhile.
- `bctl runs` also lists the jobs and agents of each worker that answered in the last minute,
  as `running BUNDLE odoo @sebpc 2 min`, and a worker that did not as `@sebpc: no answer since
  HH:MM`. The worker's `status`, which the daemon asks every 15 seconds as `host`, names every
  bundle to the daemon alone, and is kept only when it holds 64 KB at most, read in 20 s, and its
  counts (`gigabytes_free`, `agents_free`, `wait`) are numbers under 10^9: one count sent as a
  text stopped every start of the laptop at each pass, and a poll that fails leaves the next one
  to come (security check 11-03, G3); `bctl runs` then shows them to any bundle, as the
  laptop's runs.
- `bctl worker WORKER state|log|memory|disk [--lines N] [--since TIME] [--until TIME]`: a read of
  a worker, for any caller, with no card. The daemon asks it as `host` with fixed words, but the
  line count of the log and its window: `status` for the state, `look` for the rest (remote-runs
  README, "Verbs"). The window keeps the last N lines of the log between two times, so the
  journal of workerd needs no admin login (two cards from 10-29 to 11-03): bctl turns a TIME
  typed as `2026-10-30 16:45` (in the time zone where it runs, UTC in a container, unless an
  offset or ` UTC` ends it) into `@EPOCH`, the one form `workers.py` sends and the worker takes
  again, as one word each. bctl prints only printable characters, as a worker runs the jobs of
  every bundle.

`python3 test_runs.py` has the cases of the wrap; the relay and the client are tested from
`remote-runs` (`test_relay`).

## Remote agents

A task's whole agent can run on a worker of `remote-runs` (its README, "Agents"): its claude, its
checkout and its runs, so that it takes no slot, no core and no memory here but a stand-in of
about 30 MB. Seb, 2026-10-27: "all auto, with a way to seamelessly bring back to local if
necessary. but if we have a good setup, full remote should offer the same possibilities as local."

- `bctl open|create|fetch --where local|worker|auto` (`auto` by default, kept in `.agent/where`).
  When a task's turn comes, `auto` goes to a worker of `BUNDLE_CTL_WORKERS` that answered lately,
  is not drained and has a place for an agent (`agents_free` of its `status`) and 1 GB for it
  (`gigabytes_free`, as the worker refuses an agent without), else here as any
  task. An agent sent to a worker takes its place and its GB there until a status asked after its
  start ended, as one pass may send several on the same status. An agent the worker refuses
  starts here that once, at the priority and effort of its task, and the next tasks of its bundle
  are `auto` again. Its session file stays until then: without it, a pass took the task as
  stranded and sent it to the worker again (2026-11-02: four tasks ran on sebpc, and their copy
  waited to run here).
  `worker` waits for one, and its wait in `bctl queue` says what is missing (no connection,
  its key held until the next unlock, no answer, drained, memory, places, or the `agent_wait` of
  the worker's `status`). An `auto` task that waits for room here adds why no worker takes it
  (`the CPU of the host, or a place for an agent: sebpc: the disk is short`). A bundle open in a
  window stays here. A bundle not built yet (see Bare
  start) that a worker would take is built here first, one at a time, as a worker makes no
  bundle; its task then starts as any other (Seb, 2026-11-02). That build waits for the GitHub
  connection of the host, without which `fetch_bundle.py` fails at once (Seb, 2026-11-03: from
  11-02 19:46 to 11-03 07:21, 21 builds failed so, and each agent started bare here only to
  requeue itself for that connection). After a failed build it starts
  here in its bare folder, as without a worker. So does a task for a bundle whose agent started
  bare and never built it (`builds` in `state.json` keeps its build), wherever it is placed: the
  worker gets no repo from that folder. On 2026-11-03 six sessions that `bctl requeue --github`
  sent back after their `bctl build` failed went to sebpc, which refused each with `agent: repos:
  an object of 1 to 8 repos`. A bundle whose agent ran on
  a worker goes there again (`.agent/where` is `worker:NAME`) until it is brought back, so that it
  does not rebuild its DBs on each machine in turn. An agent whose run waited 10 minutes for
  memory on its worker (`blocker` of the waiting jobs in the worker's `status` to `host`) comes
  back here as with `bctl place BUNDLE local`, and its runs then take the queue here: a run of an
  agent there cannot run here as a routed run does (Seb, 2026-12-07: a run of
  18.0-web-push-same-user-rotation--seb waited 1.8 h on sebpc). A task for a bundle whose agent is remote
  is typed in its session there (see below). `auto` stays here until `BUNDLE_CTL_REMOTE_AGENTS=auto` is in
  `~/.config/odoo-dev/config.env`, set once a first agent ran whole on the worker.
- `remote_agent.py` starts it: the stand-in `rrs-BUNDLE` (the runner image, `standin.py` of
  remote-runs, on `devnet`, `--cap-drop=ALL`, 256 MB, labels `remote-runs.folder` and
  `remote-runs.worker`, the base `.git` mounted as in a bundle, and `STANDIN_REPO_ROOT`, with
  which the git of `standin.py` names the admin folder of the bundle's worktree and the base
  `.git` itself: the bundle writes the `.git` file of its worktree and the `commondir` there), the files of its start (`standin.py pack`: the branch and base past what
  the worker's store has, the changes, the untracked files, the session's transcript when it goes
  on), the parts (claude and ruff of the bundle's extension store, else of the ops container's,
  never of another bundle's, whose binary would run in this job (security check 11-05, G101);
  the config of `MOUNTS`, the CA; a store with no ruff sends none), a dummy
  login in `~/.local/state/claude-switch/dummies/`, then `ssh ... tunnel` and the stand-in joined
  by `pair.py` in a `systemd-run --user --scope` of their own (`rr-tunnel-BUNDLE`), so that a
  restart of the daemon cuts no tunnel. Any failure before the job started starts the agent here.
  Before the pack, each repo on the bundle's base fetches that base here, one start at a time
  (`upstream.fetch_base` of `scripts/`, none while GitHub is out of reach), and the order names
  the commit the fetches of the host gave it (`~/.local/state/bundle-ctl/upstream/REPO.json`,
  which no container writes): `standin.py pack` refuses a base at any other commit, read in the
  header of the git bundle, as every bundle writes the refs of the base `.git` and would give the
  job a base of its own (security check 11-05, G102).
  Before the stand-in, `devcontainer/claude-config.py` makes the bundle's Claude folder, as at the
  start of its container: a bundle built for a worker never started one, so its claude got a
  `.claude.json` with no onboarding done. That claude checked the network at
  `platform.claude.com`, which the stand-in refuses, and ended on 1 with no transcript (14 runs
  on sebpc on 2026-11-02). The stand-in starts in a scope of its own too, as podman leaves the
  conmon of a container in the cgroup of its caller: in the unit's, each stop of bundle-ctl waited
  90 s for it, and the socket did not answer meanwhile (3 of the 4 restarts of 2026-10-30).
  Before all that, it drops the records of the session that its earlier jobs mirrored back
  (`sessions/*.json` of the bundle's Claude folder): until the new claude runs, the daemon read
  them as its status, and on 2026-11-03 typed the lines of the host 20 s before that claude
  started, where nothing read them.
- At each start, the files of the config part a proposal can write (`PROPOSED`: the folders of
  `~/.claude` that `ROOTS` of host-ctl `handoff.py` names, the project `.claude`, the memory of the
  bundles, runbot-fix-agents) are kept as the agent gets them, under the names of a proposal, in
  `~/.local/state/bundle-ctl/handoff-base/BUNDLE/`, which no bundle, stand-in or job reaches (the
  ops container reads it). Its time is the time of the copy. `hok` merges a proposal of that agent
  with it (host-ctl README, "Handoff"): on 2026-11-03 a skill file the agent of
  master-bus-group-resubscribe--seb proposed whole, from its copy of 09:37, removed at Seb's yes a
  commit and a paragraph the laptop got after (his yes of 2026-11-05 asked for the merge). The
  next start replaces it, and a start drops the copy of a bundle that is gone. TestWarden and
  DiscussModelParser are not in the part, so a proposal for them is written whole.
- The memory notes the job sends reach the memory of the bundles only as a proposal, one card
  `BUNDLE@memory` in `hok`, as for a bundle on an outside PR (Seb, 2026-11-05, security check
  11-03, G5): a note of a remote agent is read by every bundle, and a taken-over Windows reaches
  the worker VM with no prompt. The stand-in does not mount the memory: `standin.py` leaves each
  note in its run folder (`~/.local/state/bundle-ctl/standin/BUNDLE/memory/`), and each pass of
  the daemon, the end of the job and its next start (`take_notes`) write each note the job
  changed as it wrote it in `~/.claude/handoff/BUNDLE@memory/dev-memory/`, with the copy the job
  got of each one (`dev-memory/` above) in `handoff-base/BUNDLE@memory/`, its time the time of
  that copy, and `WHY` last. `hok` then merges each note with what changed here since the copy
  (host-ctl README, "Handoff"; Seb's yes of 2026-11-05: a note the job wrote whole overwrote
  what the laptop changed in it after the copy). The copy of a note then becomes the job's note,
  as its next change starts from it, and the journal says `BUNDLE: the memory notes NAME, ... of
  its job wait for Seb's yes`. While a proposal waits, the notes of the job wait in the run
  folder. With no copy (a job started before bundle-ctl kept one, on 2026-11-05), the notes go
  whole. On an outside PR a note goes to the copy of the bundle (see Outside PRs in
  `devcontainer/README.md`), merged there with `git merge-file` of the note, the copy and the
  job's note (`--union` where both changed the same lines), and `outside.py` proposes that copy.
  Notes the job sent while a proposal waited stay in the run folder, after its end too, and go
  at the first pass after his answer. `python3 test_remote_agent.py`.
- `MOUNTS` says, for each mount of a bundle (`devcontainer/base.jsonc`), how the remote agent gets
  it: sent in its config, served by the stand-in, in the runner image, made in the job, or of no
  use there. `python3 test_remote_agent.py` fails on a mount it does not name, and checks that the
  config holds no login. What the bundle writes in that config (the memory, its settings, gh,
  ssh, its project files) takes 4 MB a file, 64 MB in all, headers counted, and 5000 entries at
  most: past it the agent starts here, as a sparse file of 150 MB in its `~/.config/gh` made a
  part of 157 MB on a copy (security check 11-03, B22).
- Each pass of the daemon opens a tunnel that dropped again, with its stand-in when it is gone
  (and asks `worker-mux` when the connection is down: Bitwarden asks Seb once the screen is
  unlocked, `.agent/remote-down` says since when); stops the claude of an agent that gave its
  verdict 5 minutes ago and is not busy, as a terminal closes here; sends that stop, or the one
  of a closed terminal, again every 5 minutes while its tunnel is up, until its job ends (a stop
  sent while the tunnel is down is lost: two closes of Seb on 2026-11-05); and once a job ended
  (`~/.local/state/bundle-ctl/standin/BUNDLE/ended`, which the worker answers the next tunnel
  however long the laptop was away), writes its work tree here and drops the stand-in, the dummy
  login and the tunnel. An exec in the stand-in writes that folder too: the daemon takes `ended`
  only as a regular file of 64 KB at most, with no link followed and no wait on a FIFO
  (`agents.read_text`), and the end removes only the regular files there (`python3
  test_remote_agent.py`). The stop after the verdict waits, as a terminal here does, until no line
  of the host waits for that claude (see below), its transcript did not change for 5 minutes, and
  its last answer opens on a verdict: a turn after it may wait for a card of hok. A job lost on
  the worker (a reboot) is queued again on its session, and goes on from its tree there. A work tree that cannot come back (the worktree changed here
  meanwhile) stays in `.agent/remote-back` with the reason in `.agent/remote-conflict`, and the
  bundle's next task runs here. bundle-ctl renews no login: a remote agent, a bundle and the
  ops container have a dummy login (security check 11-03, K1), which claude-switch sends with its
  own login of the main account, made by its `main-login.sh` and renewed by its
  `claude-switch-renew` (claude-switch README). Until 2026-11-26 the switch sent the login of
  the host's `~/.claude`, which may be any account, and a one-shot claude in a container that
  mounted that folder renewed it here. The journal says `BUNDLE: its agent started on NAME` and
  `BUNDLE: its agent on NAME ended (WHY)`.
- A task queued for a bundle whose agent is remote is typed in its session there, as its terminal
  here would type it (Seb, 2026-11-02, as 8 tasks waited an hour for the end of agents on sebpc:
  "can't the task waiting be forwarded to the existing agent instead immediately?"). The daemon
  sends it to the stand-in
  (`standin.py order`, `{"op": "type"}`, which the job writes in the pty of its claude), as a
  paste, then the Enter `REMOTE_ENTER_AFTER` (2 s) apart: sent together, claude takes the Enter
  as a new line of the paste. A `--resume` with a text of its own goes at once, opened by `Task
  from PARENT:`, idle or busy; any other task once the agent gave its verdict and its session is
  idle, with a background command left open (`shell`) or not, which the mirrored session record
  says (Seb, 2026-11-29: a task left 3 days in the queue on an agent in `shell`). Neither goes on
  a dialog (`waiting`): on a question, which hok shows as a card, it waits for `the answer to the
  question of its agent on NAME`, on another one for its agent to be idle. The Enter is not sent
  when one opened after the text, as it would pick its first answer; nor while
  the job ends (`.agent/remote-ending`, `remote-moving`), for another session, for a task with
  `--where local`, or one to build: these wait for `the end of its agent on its worker` and
  start after it as before. A link down (`.agent/remote-down`) or a stand-in that does not take
  the text keeps the task waiting for `the link to NAME`. The files go to `.agent/history/` as for
  a terminal, `run.lock` and the `remote*` files stay, and `.agent/remote-typed` keeps when the
  session took its status (`statusUpdatedAt` of its record, on the clock of the worker). In the
  job, `client/agent-stop.py` writes no `waiting` once its own `.agent/done` is there, so
  the daemon writes the end of a typed turn here once the session is idle again since then and
  took a prompt of a person since (`origin.kind` `human` in its transcript, on a user entry or, for
  one typed while a turn ran, an attachment): a background command
  that ends turns `shell` into `idle` with no turn, after an Enter that did not land. Its
  last text in `result.md`, then `done` on a verdict line, else `waiting`. The 5 minutes after
  the verdict then count from it. One gap with a terminal here: the daemon does not see what Seb
  types in an attached window, and a task typed then lands in his draft. The journal says
  `BUNDLE: the task from PARENT is typed on NAME`. `python3 test_queue.py` has the cases.
- The lines the host leaves for its session in `told/` (a hok answer, what Seb posted from
  Firefox, the end of a bundle it started: see PR events and hok events) are typed there the same
  way, within a second (`REMOTE_TOLD_EVERY`), 10 s for an agent that just started there
  (`REMOTE_LIST_EVERY`), with those of its earlier sessions: one paste, then the Enter. Idle, busy or on a background command; not on a dialog, while the link is down or
  the job ends, where they wait. Its window only attaches, and the hooks of the job read its own
  `.agent/`, so until then no such line reached a remote agent (Seb, 2026-11-02: "agent on sebpc
  don't receive firefox github events?", as his review of enterprise#138246 and two hok answers
  waited in `told/` until the claude of their bundle stopped). The journal says `BUNDLE: N lines
  of the host typed on its worker`, or that they wait for the link. `python3 test_queue.py`.
- A question its claude waits on (`waiting` in the mirrored record, and the last call of its
  transcript an `AskUserQuestion` with no result) becomes a card in hok, `bN`, within 5 s
  (`DIALOG_EVERY`), one question at a time (Seb's pick, 2026-11-05: that day the agents of
  19.0-today-relative-hours-tz--seb and master-channel-member-server-resubscribe--seb waited
  hours on a question only their terminal showed, and his yes to g426 and g427 waited in `told/`
  behind it). Its header, question and options are the words of the agent, each on one line and
  cut (`DIALOG_SIZES`), in the part of the card the agent speaks in (host-ctl README, "A question
  of an agent"). A block of code of the question, between fences, and the preview of an option
  keep their lines, 80 lines at most a question and a preview, 300 characters a line
  (`DIALOG_CODE`), a tab as spaces (Seb, 2026-11-10: "it would be nice if the hok card included
  the context of code itself"). A file and line the question names, `path:line` or
  `path:first-last`, 3 at most, are read too (his pick in hok the same day, "hok reads it too"),
  in the tree of the agent: for a bundle, its folder, which is `/workspace`, then each repo of it
  and `odoo/addons`; for an ops window, the source of the mount of the ops container that holds
  the path, a relative one under `~/repo`. Each folder on the way is opened with no link
  followed, and only a regular text file of 2 MB at most is read (`DIALOG_READ`): 5 lines on
  each side of one line, 40 of a range. An agent on a worker keeps its tree there until its job
  ends: the same paths are read in the checkout of its job, with one `agent-read` of the worker a
  reference (remote-runs README, "Verbs"), 8 s at most for the card (`DIALOG_READ`), as the
  thread that holds the cards also types in the agents. A worker with no connection, or that
  gives no answer in time, leaves a row that says so, and one that gave no answer is not asked
  again for 60 s: the cards of one pass wait on it once. A PR the words of the question link
  (`https://github.com/OWNER/REPO/pull/N`, its `#issuecomment-`, `#discussion_r` or
  `#pullrequestreview-` anchor naming the comment asked), 2 at most and only of a repo of the
  bundles, is read when the card is held, with one GraphQL query of `gh`: its last 100
  comments, reviews and review threads, a pending review left out, 200 comments at most, each
  body cut to 4000 characters and 300 lines, a thread with the last 20 lines of its diff hunk,
  60000 characters for the bodies and hunks of them all, the linked ones and the newest first
  (`DIALOG_COMMENTS`). An id comes from the anchor of its URL: `databaseId` is a 32-bit Int,
  and GitHub's ids passed it. As the thread that holds the cards also types in the agents, and
  the question comes from a container: 10 s for the PRs of a card, 6 reads a minute, a PR read
  kept 2 minutes, and no read for a minute after GitHub gave no answer. hok and deck draw them
  (host-ctl README, "A question of an agent"); a read refused or failed leaves a row that says
  why. Seb answers with the number of an option, words after it or not, or with his
  own words, which `hok` leaves beside the request (`N.pick`). A yes to the last question sends
  Escape to that claude, as deck's Stop does, and leaves one line in `told/`, typed once the
  dialog closed, with the lines that waited behind it: `Seb answered your question in hok, which
  closed its dialog: HEADER: LABEL, and in his words: ...`. A no with no words leaves the dialog,
  and no card asks it again. A no with words closes it the same way, with `HEADER: none of the
  options, in his words: ...` (Seb, 2026-11-06: his no with words on a question of a sebpc
  agent reached nothing, and gateway-core now hands them to `refuse_held`). A yes with no pick, or a number the question does not have, keeps the card. The
  card goes 5 s after the dialog closed otherwise (answered in its terminal, the job ended, the
  agent brought back), and an Escape the dialog did not take goes again after a minute
  (`DIALOG_ESCAPE_AGAIN`), as a key sent while the tunnel is down is lost.
  `~/.local/state/bundle-ctl/dialogs/BUNDLE.json` keeps where each dialog is. An agent in an
  agent terminal here gets the same card, `on the laptop` (Seb, 2026-11-09: "some agent asks me
  questions that didn't end up in hok today", as the agent of 20.0-skills-override-calls-super--seb
  asked on the threads of odoo#301422 in its terminal only): its Escape is the `stop` its
  terminal takes (see Prompts from deck), its line goes with the other lines of the host, and the
  card goes once its terminal closed. One in a VS Code tab gets none: nothing here types in it.
  An ops window gets it too (his pick the same day, over bundles alone): its session is in its
  name, its status in the records of the ops container and its transcript in the folders of ops
  alone (`get_projects`); its card is asked by `ops` for that session, as a card of hctl, so hok
  and deck link it to that window, and its line goes to its `pr-events/` (`leave_told`). hok
  tells nobody of a card with options: that line is the only one. `python3 test_queue.py`.
- Its PR events (see PR events) come after them, the same way. Its stand-in runs
  `client/prwatch.py`, started again a minute after it ends, as the bundle (`devnet`, the names of
  the gateways and their CA, `ODOO_PROXY_HOST`), on the `.agent/` of the bundle here. The daemon
  types the lines of its `pr-events/` that have the shape prwatch.py writes, and leaves the others
  there (what pr-posted.py left while no agent ran) for the hook of a session here: the bundle
  writes that folder, and no hook of the job reads it. In the stand-in rather than the job: a line
  that waits stays here for the next agent of the bundle, here or on a worker, and the worker needs
  no new code. A head the bundle does not have counts the commits its agent sent back
  (`refs/remote-runs/BUNDLE/`, fetched before git-gate lets their push go), as its worktree here
  gets them only once the agent is back: else its own push is told as someone else's. The bundle
  writes its `.agent/`, and the stand-in has mounts the bundle has not: the log of the watch is
  `~/.local/state/bundle-ctl/standin/BUNDLE/prwatch.log`, and prwatch.py writes its state and its
  lock through no link. Until then no prwatch.py ran for a remote agent, here or in the job (Seb,
  2026-11-02, as above). `python3 test_queue.py`, `test_prwatch.py`, `test_remote_agent.py`.
- `agent-terminal.py` of a remote bundle attaches to its claude (`standin.py attach`) and writes
  no `.agent/terminal`: it takes no slot. Closing it stops an agent that gave its verdict and is
  idle (`bctl close`), and leaves one at work running there (Seb's pick, 2026-11-03, over always
  and never: a logout of the laptop closes every terminal, and deck's Terminal opens one to look
  at an agent). `python3 test_terminal.py` has both. A link
  down shows since when and waits. Its title says where, `⭐ BUNDLE @sebpc (mine)`, and so do the
  agent list and `GET /status` (`where` in the agent of the bundle, whose state is the one of an
  agent in a terminal here, never `stopped`). When the daemon stops that claude, after the
  verdict (`.agent/done` is `0`), on a Close (`remote-ending`) or to move it (`remote-moving`),
  the window closes as a terminal here does; any other end keeps it open on its code, ❌ in the
  agent list. Its mark comes from the
  record the worker mirrors back, of a claude started since the run (`.agent/run.lock`), so
  before the window: counted from the window, as here, the verdict read as a run that failed
  before its claude started. On 2026-11-02 four agents of sebpc showed ❌ after their verdict or
  their move. `python3 test_terminal.py` and `python3 test_window_title.py` have the cases.
- From the stop the daemon asks until its end comes back, the agent list and deck add `stopping
  for N s` to its state (`moving` for a move): the end took 19 s to 90 s on 2026-11-02 and 03.
  The Close of the agent list and of deck asks `POST /close` with `force` for such an agent,
  whether its window is open here or not (Seb, 2026-11-03: "when I actually click close in deck,
  it seems it doesn't always close", as the Close of an agent whose window was open here closed
  that window alone, and the agent went on there; 3 Closes in a turn were refused at 13:35).
  `python3 test_agent_list.py` and `test_delete.py`.
- An agent a worker lists for 2 minutes that no bundle here has (its folder is gone, or its
  `remote.json` names no agent on that worker, and none starts or moves) gets one card in hok,
  once per run of the daemon: its job, why, the newest session of the bundle here, and that its
  tree stays on the worker. Seb's yes cancels the job there (`cancel`, not `forget`: the tree
  stays until the worker drops it), and drops its tunnel, its stand-in and its dummy login here.
  The worker lists no job id to a bundle, so the daemon keeps a copy of each `remote.json` in
  `~/.local/state/bundle-ctl/remote/BUNDLE.json`, out of the bundle folder and of what a
  container mounts: the start writes it, the end of the job drops it. It is the remote agent for
  the daemon (`read_remote`, `get_remote_folders`): the `.agent/remote.json` of the bundle is a
  copy for the bundle and the windows, which the bundle writes too. Through it, a bundle had the
  daemon start a stand-in and write `.agent/` files of a remote agent through links it left
  there, with its own text: a line of shell in Seb's `~/.bashrc` (security check 11-03, G1).
  Every `.agent/` file of a remote agent is now read and written through `agents.read_text`,
  `write_text` and `touch` (no link followed, a link replaced), and what the stand-in says when
  a work tree cannot come back goes to `remote-conflict` as one line of printable characters. An agent with no copy gets its card on the job id the worker lists for it in the `status` it gives `host`, and only a `stale wait` line in the journal when the worker lists none (2026-12-07: a done agent of sebpc with no copy held 1 GB there from 12-04, and the run of another bundle's agent waited on it for memory). Until
  2026-11-03 nothing saw such an agent: saas-19.2-website-snippets-leak-runbot-955924--seb ran a
  day on sebpc after its deletion (see Deletion). Seb's pick, 2026-11-03. `python3
  test_queue.py`, `test_remote_agent.py`.
- `bctl bring-back BUNDLE`: claude stops once idle or in a tool call, its work tree comes back and
  is written in the worktrees when they are what was sent (else nothing is overwritten, and the
  commits stay in `refs/remote-runs/BUNDLE/`), the job is cancelled 11 minutes after at most,
  then the session goes on in a terminal here. A VS Code window on a remote bundle is refused
  until then, as its tab would start a second claude on the session: `ocode` and the bundle
  links open its terminal instead, and a window opened another way leaves the session on the
  worker (`claude-autoopen/README.md`).
- `bctl place BUNDLE auto` gives the next tasks of a bundle back to `auto` and moves nothing.
- `bctl place BUNDLE local|WORKER` (deck's Move to) moves an agent whatever it does, and
  `.agent/where` keeps the place for the next tasks of the bundle. An agent at work, or busy
  again after its verdict, goes on with its session there, before the other tasks of its bundle:
  a remote agent once its work tree came back as for a bring-back (then in a terminal here, or
  queued for the other worker), an agent here after its turn as for a requeue, once its
  container stopped. A work tree that did not come back keeps the agent where its tree is: here
  for `.agent/remote-back`, on its old worker for a lost job. An idle agent that gave its verdict
  only has its window closed, as its terminal would type the next task here. Any other bundle
  only takes the place. Refused while the agent starts, here or on a worker, while its session
  is queued already, and for a worker while a VS Code window holds the bundle, or that takes no
  agent until something changes: no connection (asked then), no answer in the last minute,
  drained or leaving (Seb, 2026-11-02: two agents moved to sebpc waited with no connection since
  a reboot). A full worker is not refused: a place frees by itself.
- The agents of a worker that leaves (`leaving` in its `status`, Seb's "Worker - off" on sebpc)
  come back, once each: one at work goes on here in a terminal, same session; an idle one that
  gave its verdict stops there. The next tasks of both run here. One whose claude has not
  started waits for it. A bundle placed on it with no agent there is placed here (Seb,
  2026-10-30): its next task rebuilds its DBs here, and deck's Move to puts it back there.
- What differs from here: its DBs stay on the worker; Remote Control and the claude.ai connectors
  do not work (they use the login outside what claude-switch serves); a link down longer than a
  minute (a suspend, a move between home and office) waits for Seb's Bitwarden yes.

## Memory

The containers sit in one cgroup, the `user.slice` of the user manager. It has `MemoryHigh=20G`
and `CPUWeight=20` (`systemctl --user set-property`, kept in `~/.config/systemd/user.control/`):
above 20 GB the kernel swaps the pages of the containers before the desktop's, and kills nothing;
when the CPU is short, the desktop gets it first. The CPU weight needs the `cpu` controller in the
user manager, which Ubuntu 22.04 does not delegate: the root drop-in
`/etc/systemd/system/user@.service.d/delegate.conf` (`Delegate=cpu cpuset io memory pids`) gives it
from the next boot. It also has `AllowedCPUs=2-11` (Seb, 2026-10-23): CPUs 0-1, one core, only
serve the desktop, as a weight gives the desktop a share but never a free core. In a container
`nproc` says 10. The memory limit was 16 GB until 2026-10-23, when Seb raised it: agents waited
on it while the host still had 6 to 10 GB available.

An agent starts only when 2 GB fit in what is left, and a run when what the Runs table says
fits. What is left is the smaller of:

- what the containers have left: 20 GB minus what they hold besides their file cache (the
  `memory.current`, less `file`, plus `shmem` of the slice); what they swapped out does not count;
- `MemAvailable`, less the 4 GB kept free.

Less what already started and has not taken its memory yet: for an agent, 1 GB for each agent
that began its run in the last 10 minutes, what its session and its container take (claude 0.4
GB, Postgres 0.2 GB measured on 2026-10-23); its install and its tests are counted by the run
queue when they start. At 2 GB, as before, the minute lines of 2026-10-21 were short 132
minutes, 48 at 1 GB. For a run, what the table says for each run in its first minute. And
nothing starts while programs stall on memory (`some` of `/proc/pressure/memory`) 5% of the last
minute for an agent, of the last 10 seconds for a run.

An agent also waits while programs wait on the CPU (`some` of `/proc/pressure/cpu`) 20% of the
last minute, `AGENT_CPU_STALL` (Seb, 2026-10-23): memory alone let 6 agents start in 5 minutes
while the load was 43 on 12 threads. `bctl queue` then says `waits for the CPU of the host`.

`MemAvailable` alone is not enough: it counts the page cache, and read 12 GB on 2026-10-15 while
the host had 9 GB in swap and stalled. Every minute the journal has a line such as
`memory available=11.8 ramping=1 room=0.4 stall=19.17 swap=16.1`: read it before changing one of
these numbers. Since 2026-10-23 it also gives `cpu=`, and ends on `short` or `busy` when an agent
would wait.

## CPU log

Each minute the journal also has a `cpu {...}` line (`cpulog.py`): the threads busy, the wait on
the CPU, the threads of each container by bundle, of each part of the host (`desktop`, each unit
of his apps, `kernel`...), the bundles whose agent is at work, what runs in the run queue, and the
processes over 3 seconds of the minute with their command line. A container counts its short
commands too (a test, a `git log`), as its cgroup does; a process under 3 seconds only shows
there. It reads `/proc/stat`, the `cpu.stat` of about 60 cgroups and the `stat` of each process,
and its `cost` field says the CPU seconds that took.

`python3 cpu-report.py --hours 24` sums these lines: where the CPU went by kind of bundle and by
use (`test` with a run in the run queue, `agent` with its agent at work and no run, `idle` with
neither), the busiest containers, processes and hours. It reads the journal in pieces of 2 hours,
so it also works through `hctl` in the ops container. `python3 test_cpulog.py` has the cases.

At rest the daemon asks podman little (Seb, 2026-10-30: "laptop still as overloaded"; it took
0.6 core with nothing running):

- The folders of the running containers (`podman ps`, 0.3 s of CPU) are read again once a
  container started or died, as the `podman events` of the daemon say, else after 60 s. The
  queue, `GET /queue` and `GET /status` asked them up to 20 times a minute.
- `GET /hok` reads `hok waiting` from `hok-waiting.py`, one process that stays, started again
  when the code of hok changed. It keeps what podman says of the containers 30 s, as the hok
  window does: `approve.py waiting`, started at each read, took 0.2 s to load, then 0.85 s of
  podman for each request that waits. `python3 test_hok.py` and `python3 test_open_folders.py`
  have the cases.
- `GET /branches` runs gbs, which keeps its git answers by commit (scripts README, gbs).

## Disk

A bundle takes about 3 GB at once, so agents that each make one can fill the disk in minutes. The
daemon reads what is left on the disk of the bundles:

- Under `BUNDLE_CTL_DISK_STOP_GB` (default 30), `create` and `fetch` with no task and `build` are
  refused, and the queue holds its tasks, forced ones too: `waits for disk space (20 GB left, 30
  needed)`. They start by themselves once the space is back. A task that a worker takes goes
  there meanwhile (see Remote agents): its agent takes no disk here but its stand-in.
- The `build` of the agent of a bare bundle, asked in its terminal, is not refused there: its
  session goes back to the queue with that build, before the other tasks of its bundle, and its
  window closes once its turn ended, as for `requeue`. `bctl build` says so and exits 75, so the
  agent ends its turn. The task keeps the bare folder (below), waits for disk space like the
  others, and once the space is back the session goes on in that folder, told to run `bctl build`
  again. Seb's yes, 2026-10-29: master-enterprise-init-store-count--seb got the refusal, its
  window closed, and 10 minutes later its bare folder went with its build, back only by a
  `fetch_bundle.py` by hand. The host, an agent in a VS Code window and a session queued already
  still get the 409.
- Under `BUNDLE_CTL_DISK_WARN_GB` (default 60), a desktop notification says what is left, then
  again at each 10 GB less, and again once the disk went 10 GB over that line in between. The
  level warned is kept in `~/.local/state/bundle-ctl/disk-warned`, so a restart of the daemon
  does not warn again.
- `python3 test_queue.py` has the cases.

`bctl free-disk [--wait S]` asks Seb's yes to remove what takes space for nothing: the stopped
containers of the bundles, which the next open of each makes again (their databases and filestore
are folders of the host, `bundle-db`), and the podman images no tag names. Its card lists them
with the space left, a yes removes them, containers first, and says what it freed. podman keeps a
container that runs again since the card, and an image a container still uses. The 409 of the
guard names it. Before, a bundle sent an ops task for this, 6 times from 10-19 to 10-30, each an
agent and several cards (Seb, 2026-10-30: "dedicated cards for common requests"). An ops agent
is still needed when the answer says the disk stays under the floor. An agent on a worker has its
/workspace on that worker, where nothing of the laptop frees it: its free-disk holds no card and
answers, with a 409, what is left on the disk of the worker's checkouts (`checkouts` of `bctl
worker NAME disk`) and the floor under which the worker drops the checkouts of ended agents
(remote-runs README, "Load"). On 2026-11-09 Seb's yes freed 6 GB of the laptop for such an
agent, whose /workspace stayed at 2 GB free. It gets the card of the laptop when a task of its
bundle, or of the reviewer bundle of its ready review, waits in the queue for disk space of the
laptop: on 2026-12-03 the git-gate review of an agent on sebpc waited there with 29 of 30 GB, and
its free-disk only answered the 409. One card frees the disk for every bundle: a free-disk asked
while one waits takes that card over, under the same `bN`, and the bundle that asked it before
still waits on it, then reads what the yes or the no did. The number is kept in
`~/.local/state/bundle-ctl/free-disk-held`. On 2026-12-04 a bundle read "another container asked
since ...: yours will not be sent" while b3 waited for Seb, saw no card in `hok-answer --list`
(which lists the cards of its own bundle only), and reported a bug. `python3 test_free_disk.py`
has the cases.

A bundle of someone else's PR (no `BUNDLE_SUFFIX` in its name) goes by itself once nobody used it
for `BUNDLE_CTL_REVIEW_CLOSED_MINUTES` since its container stopped (default 10, Seb's choice on
2026-10-14: out of the way once its window or terminal closed), or for
`BUNDLE_CTL_REVIEW_IDLE_DAYS` when no container ever ran for it (default 2, Seb's choice on
2026-10-13): no window open, no task queued or being built, no agent on a worker or starting
there (its task left the queue at the start: on 2026-11-03 two bare fw bundles went with the task
their dead start held), and no file newer than that among its
`.made`, its `.agent/` files, its Claude config (written at each window open and Claude start) and
the reflog of its worktrees. Nor while a hok request of it waits or a Firefox tab group of it is
open (`tab_groups.py`): the Agent and VS Code buttons of that group need the bundle (Seb,
2026-10-28, on a group his yes opened 80 minutes after its bare fw bundle was gone), nor while it
is the reviewer of a ready review with no verdict (see Independent Odoo push review). The daemon
looks each minute and runs `delete_bundle.py`, unless the bundle was used while the job waited
for another one. `delete_bundle.py` keeps a bundle with
uncommitted files or a commit no remote has; that one is kept in `kept-reviews.json` across restarts and tried again only after a new use. Commits of others no remote has (the older
head of a PR its author rebased since) and commits whose change the base has go with `--force`,
unless a file is not committed. The reviewer bundle of an Odoo push review (`-odoo-review-ID`)
first gets each worktree back on its commit, the files dropped named in the job log: git-gate made
it of committed revisions and its reviewer never commits, so a file left there is a probe (Seb's
pick in hok, 2026-12-07, after a probe test kept 16.0-odoo-review-8b22653024664b8eae82a6f3de5bec5c--seb
for good); unpushed commits on its branch (from resetting onto the author's local commits before
amend or push) are logged and dropped with `--force` too. `bctl fetch` brings a bundle back.
A folder whose `delete_bundle.py` stopped halfway is looked at too: it has no `.made` then, but
its mark in `deleting/` (scripts/README.md).
The session of its agent is kept in `deleted/BUNDLE.session` beside `state.json`, and `bctl open
BUNDLE --terminal` from the host goes on with it once the bundle is gone: the bare folder is made
again (see Bare start), with `fetch_bundle.py BUNDLE --no-open` as its build. So the Agent button
of a Firefox group still opens the agent of a bundle deleted before the group closed, or while
Firefox was closed (Seb, 2026-10-28: "also can't open from firefox", on a second fw bundle gone
under its group). Refused while a task of the bundle waits in the queue.
`python3 test_delete.py` has the cases.

A bundle of Seb (a name with `BUNDLE_SUFFIX`) goes the same way once unused for
`BUNDLE_CTL_OWN_IDLE_DAYS` (default 7), whether its container ran or not, and never with
`--force`: uncommitted files or a commit no remote has keep it until a new use. An open PR does
not keep it, `bctl fetch` brings it back from its PR. Seb's choice, 2026-10-30: the disk reached
the 30 GB floor 7 times since 10-12, and on 10-30 12 of his bundles idle since 10-22 or before held
25.5 GB, each with an open PR, which `bctl delete` refuses.

A task that is the session of its agent waiting for a manual resume or for its time (`bctl
requeue`, Pause in the agent list, `bctl open --resume` with `--paused` or `--after`) does not keep
such a bundle: its checkout goes the same way, and the task keeps its session and `fetch_bundle.py
BUNDLE --no-open` as its build (Seb, 2026-10-19: close the review agents that wait for him, "in a
way where they free their disk"). When it leaves the queue, the agent goes on with that session in
a bare folder (see Bare start) and fetches the bundle with `bctl build` if it needs the code. A
resume waits while the deletion runs. A bare folder with such a task is kept, as its `.agent/`
holds the session. `python3 test_delete.py` and `python3 test_queue.py` have the cases.

A bare folder (an agent and the links of a bundle, no worktree: its agent never asked `build`) goes
the same way, whatever its name, with `delete_bundle.py` too: its stopped container, its
`bundle-db`, its VS Code extensions and its Claude config go with the folder. Until 2026-10-29 the
daemon removed the folder alone, and the ops session removed by hand 108 extension stores (4.9 GB),
14 `bundle-db` folders and 11 containers left behind. The `tasks` folder where its agent wrote the
tasks it queued (deck-bundle-ctl skill) keeps it bare.

The bug and fix trees that `bug-fix.sh` of the deck-serve-for-seb skill builds in a bundle
(`BUNDLE-bug-REPO`, `BUNDLE-fix-REPO` and their state `.bug-fix`, 2.4 GB for odoo) go
`BUNDLE_CTL_REVIEW_CLOSED_MINUTES` after the container of the bundle stopped, whatever its name:
their servers stopped with it (Seb, 2026-10-29, after 11 such pairs filled the disk).
`bug-fix-shots/` stays. An older pair, made of worktrees, also loses its entries in `.git/worktrees`
of the base repo, each one only when it names that tree and no branch. Its databases stay in the
server of the bundle, where the next `bug-fix.sh build` drops them. `python3 test_delete.py` has the
cases.

## Bare start

A bundle takes minutes and about 3 GB to make, and many tasks need none: a PR closed since, a
review that reading the diff settles, a bug already fixed. So `create` and `fetch` with a task
only queue it, with the script that would make the bundle (Seb's choice on 2026-10-15). When its
turn comes, the daemon prepares the folder (`.agent` and the links, no worktree) and starts the
agent there, its task opened by a note: nothing is checked out, the base repos are read through
their `.git`, GitHub through `gh`. The agent drops the task or does it from there, or runs `bctl
build`, which makes the bundle in that folder, and goes on in the same session. Under the disk
floor, that `build` sends the session back to the queue until the space is back (see Disk). Until
then the queue says `not built yet` and `status` lists the bundle with no repo, as long as its
folder is there: the deletion of a bare bundle forgets its build too. `python3 test_queue.py` has
the cases.

## Wrong version

`client/check-base.sh` is a SessionStart hook of the shared bundle `.claude/settings.json`: when
the open PR of the bundle targets another base, it tells the session to `bctl create` a bundle on
that base with a task to cherry-pick the commits. The agent of the new window does the
cherry-pick, as all the bundles share the base repos' `.git`.

## Deletion

`bctl delete [BUNDLE] --reason TEXT` lets an agent whose work moved to another bundle ask for its
own to go, where it would hand Seb a `delete_bundle` line to type. A bundle asks it too for its
children, the bundles whose last task it queued (their `.agent/parent`): the ones it started for a
measure, say. It is refused while a branch of
the bundle holds work: an open PR, or a commit `--drop` does not name, of Seb when no remote has
it, else on a branch of the dev remote that no PR uses yet, or while a worktree holds a file not
committed, named in the refusal. A branch whose PRs are all closed or merged goes, even with commits of others
no remote has: in a review bundle, the older head of a PR its author rebased since. A commit whose
change the base of the bundle already has under another sha (`git cherry`, same patch-id) is no
work: a branch never pushed whose commits are all in its base goes too, with no PR, as the copy
of a fix that reached master by a forward-port. A branch the dev remote no longer has is no push:
git-gate sends a deletion from the gate at Seb's yes and leaves the dev remote ref in the base
repo, so the request first drops that ref when `git ls-remote` no longer finds the branch.

`--drop COMMIT` (7 characters of its sha or more, once per commit) names a commit of the branch
that no PR needs: the request lists it with its subject. His yes loses a commit no remote has,
and leaves on the dev remote one of a push no PR uses: delete_bundle never deletes a remote
branch. That is the old bundle of a move to another version, whose commits went to the new one by
a cherry-pick (on 2026-11-06, master-skills-first-affected-version--seb, whose push waited for no
PR once its commit was on 20.0). A commit named that the branch does not hold over its base is
refused. The yes checks the branches again with the same commits, so a commit made after the
request still keeps the bundle. While the agent of the bundle runs on a worker, the branch is the
head it sent back (`refs/remote-runs/BUNDLE/REPO/BUNDLE`, remote-runs README, "Agents"): the
branch here moves only once its work tree is back. Until 2026-12-03 the checks read the branch
here: an agent on sebpc that amended its commit twice could drop its first sha alone, and the
deletion failed after Seb's yes, once its tree came back on the amended one.

- The daemon holds the request in `held/` beside `state.json`, in the format of
  `gateway-core/held.py`, and `hok` lists it as `bN` (the `config.py` of host-ctl names the
  folder). No container mounts that folder: who asks cannot answer. Without gateway-core beside
  useful-things, the verb is refused.
- A yes checks the branches again, then runs `delete_bundle.py BUNDLE` as a job, at once when the
  container of the bundle stopped, else when it stops: `deletions` in `state.json` holds the
  bundles that wait for that. It also drops a task queued for the bundle, which the stop of its
  container would start. A task queued after the yes drops the deletion instead: the bundle has
  work again, and its agent asks again once done. On 2026-10-16 such a task started a new agent
  while the deletion ran, which removed the worktrees under it. `delete_bundle.py` removes the
  container before the worktrees: a container started meanwhile makes it fail before anything goes.
- A deletion job that fails after the yes (the branches checked again refuse it, or
  `delete_bundle.py` exits with an error) fails on why: the lines `delete_bundle.py` printed under
  its tree of commands, which no bundle can read in the job log. The session of the bundle that
  asked gets the line `hok event: the deletion of BUNDLE failed after Seb's yes: ...` in `told/`,
  typed by its next terminal, and so does the window that started the bundle (see hok events).
  When the yes waited for the job, hok shows the failure in its answer, and that is all. When it
  did not (the container still ran, or the job outlasted the wait), a new card, `delete the
  bundle BUNDLE again`, for the same caller, holds the error and the job log: its yes checks the
  branches again and waits for the job, so a failure asks Seb once. On 2026-12-03 the job of such
  a yes refused 17.0-channel-attachments-message-access--seb, the answer of the yes still said it
  would go once its agent ended its turn, and nobody was told. On 2026-12-07 each failure of
  master-threads-panel-lists-runbot-957862--seb held a new card: 9 in 30 minutes, each failing on
  the same probe test left in its worktree, which no card named.
- The yes closes the agent window of the bundle once no claude of the bundle is in a turn, as
  the newest record of each live session says (not `idle` nor `shell`: busy, or waiting for an
  answer), so the bundle goes with no click (Seb, 2026-10-20: "shouldn't this terminal close
  automatically when the bundle is deleted?"). An agent that asked its deletion in its turn ends
  that turn on its report first. The check runs at the yes, at each stop of a container and at
  each pass of the queue (every minute at most). A VS Code window on the bundle gets
  `.agent/close-window`, and a container that runs with no window left is stopped: the stop
  starts `delete_bundle.py` while the folder is still there, which the shutdown monitor of VS
  Code needs. When the session of its agent window already ended on the report of its verdict,
  the request shows that report.
- An agent on a worker (see Remote agents) has no window nor container here: the yes stops its
  claude there once its session is idle, as `bctl close` does, and `delete_bundle.py` runs once
  its work tree came back (`.agent/remote.json` gone). The request and its answer say so. Until
  2026-11-03 the deletion ran at once: on 2026-11-02, saas-19.2-website-snippets-leak-runbot-955924--seb
  was deleted 90 s after its agent started on sebpc, and its job ran there for a day with no
  bundle here. `delete_bundle.py` also leaves such a bundle (scripts/README.md).
- The last answer of the agent (the last text of its session, else its `result.md`) is copied
  to `deleted/BUNDLE.md` beside `state.json` before `delete_bundle.py` runs, and the answer of
  the yes names that file. Its session goes to `deleted/BUNDLE.session`, as for a bundle deleted
  as unused.
- The yes also closes the Firefox tab groups of the bundle (Seb, 2026-10-20), which the request
  lists: the helper of firefox-gateway answers on `$XDG_RUNTIME_DIR/firefox-gateway/host.sock`
  (`scripts/tab_groups.py`). `delete_bundle.py` closes them too, so a bundle deleted by gbs, gfa
  or by hand loses its groups as well. With no helper, Firefox closed say, there is nothing to
  close.
- `--wait S` waits that long for his answer and prints it, as `hctl --wait` does: exit 0 on his
  yes, 126 when he refused, 75 when it still waits. The same delete asked again replaces the
  request that waits, under the same `bN`, and waits for it.
- `delete_bundle` refuses uncommitted files too, after the yes: a file written once the yes
  checked the branches. Commits of others need its `--force`, which drops such files too.
  The files a run of `delete_bundle` had removed when a restart of the daemon killed it count as
  no uncommitted file, here as in `delete_bundle` itself (scripts/README.md).
- A bundle with no folder nor branch left is still asked while `delete_bundle.py` has a folder of
  it to remove after the worktrees and branches: its Claude config, its Postgres data and its VS
  Code extensions. The request lists the ones left, and the yes runs `delete_bundle.py` as usual.
  On 2026-10-30, 9 deletions failed on a "Permission denied" in the Claude config and left about
  1 GB each that no request could remove. With none of them, the answer is `no bundle`.
- A deletion here never told the workers, which kept the trees, DBs and agent checkout of the
  bundle 14 days (remote-runs README, "Load"): on 2026-12-09, 26 of the 59 bundles of sebpc
  were gone here, its disk sat at its floor and Deck CI was refused there. Every 15 minutes
  (`GONE_EVERY`) the daemon now reads `look disk` of each worker whose status is fresh and
  sends `forget` for each bundle unused there for an hour whose folder is gone here, under any
  base, while its base folder is there and no job of it runs. A bundle whose agent started there
  stays unless its last stint ended there after it started and that end came back (`back` of
  its `end.json`, newer than its `spec.json`): its tree may hold commits this machine lacks
  (Seb, 2026-11-03). The journal says `BUNDLE: gone here, kept on WORKER` once per run of the
  daemon. `python3 test_queue.py` (`check_forget_gone`) and `test_workers.py` (`check_forget`).
- `python3 test_delete.py` runs each case on git repos of its own.

## A task for another bundle

The agent of a bundle runs its task in auto mode, with the memory every bundle shares. So a task
on a bundle that is there already (`open`, `fetch` of a bundle made already, and `create` or
`fetch` of a folder that holds an `.agent`), `--resume` included, goes to the queue with no yes
only from the host, from that bundle, or from its parent, the bundle that queued its last task
(`.agent/parent`). From any other bundle, a review bundle on the PR of a stranger say, the daemon
holds it as `bN` for Seb's yes in `hok`, opened by "The agent of the bundle X sends this task". His
yes queues it as from the parent: the sender does not become the parent, and its next task waits
for a yes again. The words Seb types with his yes end the task, on `Seb said with his yes:
WORDS` (from `said` of `held.take` in gateway-core). The same task sent again replaces the
request that waits. A `fetch` with no task
of a bundle made already is refused: it is there, `open` it. Until 2026-11-12 a task was refused
too: the bundle of the review board's turn on odoo#300049 was made with no local branch, so `bctl
status` had no row for it, and each pass of the automatic triage sent `bctl fetch` on its PR and
got that refusal.

`bctl open BUNDLE --task TEXT --hold` holds the task that way whoever asks, the host and the ops
container too, with `--resume`, `--priority`, `--effort` and `--model` kept: the automatic triage
asks so the agent jobs it does not start by itself (a draft, a restack, a verify, the resume of an
agent stopped before its verdict), and Seb sees which cards he gets too many of (Seb, 2026-11-12:
"yes, maybe all with card at the start, and I can see which cards I get too much of and adapt").
The bundle must be made. A task of the host opens on a line that says Seb said yes, and his yes
queues it as from the host. It is a route of its own, `POST /hold-task`, as `/hold-ops` (see Ops
agents): a daemon that does not know it answers 404 and queues nothing. `bctl open ops --hold`
still holds a task for a new ops agent. `bctl fetch PR_LINK --task TEXT --hold` holds it the same
way on the bundle of a PR, made or not: his yes fetches the bundle when it is not made, as a
`fetch` with a task does, and a PR of an author outside the odoo org marks it (see Outside PRs of
`devcontainer/README.md`) before he answers. The automatic triage asks so the review of such a PR
that the review board gives Seb (Seb, 2026-11-18: odoo#302139 waited 31 hours with no card). An
older daemon refuses it as a bundle not made. `python3 test_open.py` has the cases.

## Agents in a terminal

A task (`.agent/task.md`) runs with Claude in the bundle's container, without a VS Code window: an
agent window holds 1.1 to 1.8 GB in its container plus about 650 MB of VS Code on the host, an
agent in a terminal about 250 MB. The daemon starts `agent-terminal.py BUNDLE` with no window, in
a tmux server of its own (`agent-tmux.py`, below):

- It creates or starts the container with the `up` of the devcontainer CLI that the Dev Containers
  extension ships, with the arguments of that extension, on the bundle's devcontainer.json. So the
  sandbox has one definition, and VS Code later finds the container by its two labels.
- It copies `~/.gitconfig` into a container that has none, as VS Code does when it attaches: git
  has no identity there otherwise.
- It runs the interactive `claude` in the container (`client/agent-run.sh --terminal`), on the task
  as its prompt, in `auto` like the `claude -p` of an agent window. Seb can type in that terminal.
  Both run on `opus` at `medium` effort, unless its task asked for another model or effort. Never
  on `default`, the default of the account, which Anthropic sets and which is not the
  `ANTHROPIC_MODEL` of the settings.
- That terminal runs claude with `prefersReducedMotion` (Seb, 2026-10-23): its spinner stops
  moving, the seconds still count. On 2026-10-22 the 20 agent terminals took 3 of the 12 CPUs
  to draw it, more than the tests they waited on, and a waiting claude went from 10 redraws a
  second to 3, and from 12% to 7% of a CPU. His VS Code tabs and the ops windows keep the
  animation.
- A turn that ends on a verdict writes `done` (`client/agent-stop.py`), a turn that ends on
  anything else `waiting`. A `waiting` agent keeps its slot of the cap, its container, and its
  session open in its terminal, for Seb to read what ran and to type in. A `done` agent leaves its
  slot, and the daemon closes its terminal a few minutes later (below), so that its container
  gives its memory back. A later turn of the same session (a PR event, a hok answer, a prompt of
  Seb) writes again only on a verdict, which replaces `result.md` and `done`: on 2026-11-05 the
  `nothing to do:` an agent gave after Seb's r+ stayed behind its `needs Seb:`, and the bundle
  read as waiting for him.
- A turn that ends on an API error that a new request may pass (`server_error` in the transcript:
  a 5xx, the API out of reach, an answer cut) writes neither, as no Stop hook runs then. Claude
  has tried again for 4 minutes by then: on 2026-10-21 the network of the host was down 15
  minutes, and 9 agents kept their slot on that error until Seb saw them (his ask, 2026-10-22:
  "either auto retry or drop the agent to be queued later to free a slot"). The terminal types
  `Continue from where you left off.` once the session has been idle 5 minutes on it
  (`RETRY_AFTER`), as it types a PR event, for 5 such turns in a row at most (`RETRIES` of
  `client/window-title.py`). On the sixth, the daemon puts the agent back in the queue as Back to
  queue does, while no terminal is attached to it and before its verdict: its slot goes to the next
  task, and the queue starts the same session again 15 minutes later, then 30, 60, 120 and 240
  after each turn that ends so again (`REQUEUE_AFTER`). The journal says `BUNDLE: 6 turns in a
  row ended on an API error, back to the queue until HH:MM`. A usage limit is not such an error:
  claude goes on at its reset. The errors are counted up the whole transcript, not in its last
  256 KB: each such turn writes the blobs of its request first (`api-request-blob`, 77 KB a turn
  in a bundle), and from 2026-10-30 to 11-02 the tail held 3 errors, never the 6 of the
  requeue, so two terminals typed `Continue from where you left off.` 423 times each, and their
  transcripts reached 53 MB.
- A turn that ends on the 529 claude-switch gives a dummy login while its main login expires
  (`the main login expires: claude-switch-renew renews it`, claude-switch README) gets no
  `Continue from where you left off.`: a request passes once the login is renewed, not before.
  The daemon puts the agent back in the queue at once, unattached as above, and its task waits
  for `the main login of claude-switch, which claude-switch-renew renews`: a login that lives
  longer than the 4 minutes before claude-switch-renew renews it (`LOGIN_BEFORE`). The daemon
  reads the `expiresAt` of the copy the switch sends with and reads itself,
  `~/.local/state/claude-switch-login/.credentials.json`, never the host's `~/.claude`, which
  may be any account, nor `login_expires` of the switch's `status.json`, which follows the copy a
  minute late and stops once the thread that writes it died. No copy, a copy that cannot be
  parsed, with no access token or with an expiry that is no number is no login, and the task
  waits; bundle-ctl renews nothing (see Remote agents). Then the queue starts the session again,
  told that it waited for the login.
  The journal says `BUNDLE: its claude waits for the main login, back to the queue`.
  `python3 test_terminal.py`, `python3 test_restart.py`, `python3 test_window_title.py` and
  `python3 test_queue.py` run each case.
- A turn that ends on the usage limit goes back to the queue once claude-switch has an account
  free (Seb, 2026-11-18). Its claude goes on by itself at the reset of the 429 it got only: that
  day main hit its weekly limit, which resets 4 days later, and the switch kept the backup flagged
  until 11:19, so each agent got the 429 of main, and Seb put 19 of them back in the queue by hand
  once the backup was free. A line typed in such a session does not help: claude answers it with
  its limit message again, and the terminal holds it meanwhile. At each pass the daemon reads
  `~/.local/state/claude-switch/status.json` (claude-switch README), and while an account there
  is free (not out, no `blocked_reason`, not `refused`, and for the backup a `token`), it puts
  back each agent whose session is idle, on a background command or on a dialog, and whose last
  message is the limit message of Claude, before or after its verdict, with a reset more than 10
  minutes away (`LIMIT_SOON`): a reset that comes sooner goes faster than the end of the queue.
  The dialog is the `/rate-limit-options` menu ("What do you want to do?") Claude opens by itself
  at the limit, as no question can follow the limit message: until 2026-11-23 the record said
  `waiting` under it, and 14 agents stopped on 11-20 were never put back once main was free. Not cut
  at the 5 hours of the mark of the window: a claude started later on that session waits all the
  same, and 6 of the 19 were past them. An agent terminal and an ops agent go as Back to queue
  does, last, while no terminal is attached to them, as above. An agent on a worker stops there
  as `bctl close` stops it, and its session, queued last, goes on there once its job ended, while
  no terminal here is attached to it. Once per state of the switch (which account is
  free, until when each one is out): an agent that stops on the limit again stays until that state
  changes, as a status that says an account is free while the switch sends nothing with it would
  requeue it at each pass. The daemon keeps that in memory, so after its restart such an agent
  goes back once more. The journal says `BUNDLE: its claude waits for the usage limit until
  MM-DD HH:MM, and claude-switch has backup free: back to the queue`, `its claude on WORKER` for an
  agent on a worker. `python3 test_restart.py` and `python3 test_window_title.py` run each case.
- Quitting claude or closing the terminal stops the container. Before the verdict nothing else
  does: Seb may type in that session at any time. Without a verdict the agent then reads `stopped`. So does a
  terminal that dies without closing (killed, or its tmux server gone): `podman exec` does not see that hangup, so the wrapper ends on the hangup and stops
  the container itself. With a VS Code window attached, it keeps the container and hands the
  session to that window instead (`client/agent-takeover.py`, as the window does when it opens):
  else its claude runs on with no terminal, and the tab finds the session open in another process.
- Quitting claude or closing the terminal also closes the Firefox tab groups of the bundle (Seb,
  2026-10-20: "closing an agent or deleting a bundle should also close its firefox group"). Not
  when the daemon closes the window for Back to queue, Pause or a verdict (`.agent/pause`), on a takeover, on
  a claude that ended on an error or a container that could not start, nor while the host shuts
  down (`systemctl is-system-running` says `stopping`), so that Firefox restores them.
- Once its agent gave its verdict, the daemon closes the terminal (Seb, 2026-10-21: "bundle agents
  shouldn't wait for their own ci or something, this is done with triage. once work is done,
  agents should free up slot"). The CI, the staging and the reviews of its PRs are for the next
  triage, which queues a new task: PR events (below) no longer reach a closed agent. Only when the
  last answer of its session opens on a verdict and its session has been `idle` for 5 minutes
  (`FREE_AFTER`, so that Seb sees its ✅ or ✋ and can bring it up): not in a turn he started, a
  dialog, a background command a turn left (`shell`: the watch of a review that waits for his
  review), nor the reset of the usage limit. Only while no terminal is attached to it, as one he
  attached is his to read, and while no task is queued for the bundle, which goes on in that session
  (below). Its claude and its container stop as when Seb closes it, but its Firefox tab groups
  stay: they hold the pages the report asks him to open. The report stays in `.agent/result.md`
  and in the transcript, the agent reads `done`, and `bctl open BUNDLE --terminal` opens the
  session again. The journal says `BUNDLE: its agent ended on its verdict, its terminal closes`.
  `python3 test_restart.py` runs each case.
- `bctl close BUNDLE` closes that agent the same way, attached or not, with no yes (Seb,
  2026-10-28: "`bctl close BUNDLE` with no card, idle windows only"; since 10-13, ops agents had
  sent him 10 scripts in `hok` to close such windows by hand). It is refused, 409, while a claude of the bundle is in a turn or waits
  for an answer, with the check of a deletion yes (see Deletion), while its agent starts and its
  claude does not run yet, and for an agent on a worker, whose turn the host does not see. The
  daemon waits up to 30 s for the window to end. Only the host asks: a container gets a 403, and
  the ops container asks it through `hctl run -- bctl close BUNDLE`. `python3 test_delete.py` has
  the cases.
- A terminal runs the code it started with. When `agent-terminal.py`, `agent-tmux.py` or a
  script they load changed since, the daemon starts a new terminal on that bundle, which takes the
  session over in the same container, and the old one ends (Seb, 2026-10-20: "can we somehow
  restart them gracefully"). Only when its session is `idle`: not in a turn, nor in a background
  command a turn left (`shell`, a PR watch), which would end with its claude, nor the reset of the
  usage limit, which its claude goes on from by itself and a new one does not. Only while no
  terminal is attached to it, so that Seb's view does not end under him; and not under
  `.agent/pause`. One terminal per pass of the daemon (10 to 60 seconds), each bundle once an hour
  at most; the journal says `BUNDLE: its terminal restarts on the code of HH:MM`, and the new
  window, before its claude resumes, `BUNDLE: restarts on the bundle-ctl code of HH:MM, same
  session` (Seb, 2026-10-21, who took the old line for a second terminal). A task given to an idle
  session says `goes on with the task from PARENT, same session` there. Ops windows stay as they
  are. The wrapper starts the container (`devcontainer up`) in a systemd scope of its own, so that
  the container outlives the unit of the terminal that started it: its conmon stayed in that unit,
  and systemd stopped the container when the old terminal ended, under the claude of the new one,
  which then showed `claude ended with code 137` (2026-12-02, three agents after their verdict). A
  container started before that, whose conmon is still in the unit of its terminal, keeps its
  terminal until it closes. `python3 test_restart.py` runs each case.
- `bctl open BUNDLE --terminal` starts that terminal again, on the bundle's last session and with
  no prompt. It is refused while a terminal
  holds the session: a new terminal would take it over and cut its turn. While an agent window of
  the bundle runs, even one that still starts, it opens nothing: a second click on the Agent link
  of a Firefox group gave a second window, which stopped on "its agent starts in another terminal"
  (2026-10-30). A VS Code window that holds it gives it back (below). On a bundle with no agent,
  asked by the host (`ocode -t`), it starts a new agent there: a new session, an empty
  `task.md`, and claude with no prompt, as an ops agent with no task: `ocode -t` then attaches a
  terminal to it.
- The wrapper runs `podman exec` in a pty of its own and takes the clipboard escapes of claude
  (OSC 52) out of its output, so that a process of the container cannot fill the clipboard of the
  host; a query of the clipboard gets no answer. Until 2026-11-25 it gave their text to `xclip`
  while the terminator window of the agent had the focus (Seb, 2026-10-15); an agent has no window
  since, so `/copy` reaches no clipboard: select the text in a terminal attached to it.
- In a bundle window a link claude draws (OSC 8) stays a link only to github.com/odoo and
  odoo-dev, runbot.odoo.com, odoo.com, the Odoo the bundle serves (`http://*.BUNDLE.localhost`,
  a port at most) and the links of its band (`odoo-bundle://list/BUNDLE`, `tabs/BUNDLE`,
  `hok/NAME`): a Ctrl+click opens it on the host, where `odoo-bundle://` runs `bundle_open.py`,
  so another shows as its text alone (security check 11-03, B19). The C1 forms of the escapes
  (U+0080 to U+009F) are dropped there, and the log of a claude that ended
  (`client/stream-format.py`) prints its control characters as `?`. An ops window keeps every
  link.
- A claude that ends on an error leaves the terminal open on its exit code, until Enter in a
  terminal attached to it or `bctl close`, and on the tool calls
  and answers of the session (`client/stream-format.py` on its transcript): claude draws on the
  alternate screen, which empties when claude ends.
- When no container could start (a failed `up`), the terminal stays open on the reason, and the
  wrapper writes it to `result.md` with `done` as `failed`: `bctl status` shows it to the bundle
  that queued the task, and the launch gives its slot back at the next check of the queue.

The terminal of an agent is a tmux server of its own, with no window (Seb, 2026-11-25, Deck task
c6824190: "no agent opens a desktop window at launch"; Seb follows and answers agents in Deck).
`agent-tmux.py BUNDLE COMMAND...` starts it on `$XDG_RUNTIME_DIR/bundle-ctl/tmux/HASH.PID`, PID
its own (`tmux.conf` here: no clipboard write, no passthrough from tmux 3.3 on, as tmux 3.2a has
no option to turn it off), with the agent's command alone in
its one pane, and ends with it. One server per holder, as a takeover starts a second holder while
the first still runs. Until then it was a terminator window opened minimized (`AGENT_TERMINAL`,
`agent-terminator.py`), which showed in the task bar, Alt+Tab and the window list.

- `ocode -t BUNDLE`, `pfb -t BUNDLE`, the Agent link of a Firefox group and the Terminal button
  of Deck and of the agent list attach a terminator window to it (`window-picker.py`), in a
  systemd scope of its own (started from deck-feed, it would die with a restart of Deck) and with
  `--no-dbus` (the terminator windows Seb opens later stay out of it), starting
  the agent first when it has none, or bring up the one already attached. Closing that window
  detaches, the agent goes on. tmux there has no prefix key, so Ctrl+B reaches claude, the wheel
  scrolls the history, and Escape goes at once. Shift+Enter sends the line as Enter does, as the
  terminator plugin that made it a new line went with the windows: `\` then Enter, or Ctrl+J,
  starts a new line in claude.
- The holder keeps `tmux/HASH.PID.json` beside the socket: the title the window had (its marks
  below, followed as the window did), the pid of the pane and whether a terminal is attached,
  read every 3 seconds. The rows of the agent list and of Deck come from it, a ❌ too when the
  pane waits on the end of its claude. The socket names the bundle by a hash: a unix socket path
  holds 107 bytes, a bundle name up to 100.
- A tmux that does not start ends the holder at once and drops its note: the daemon then takes
  the agent for one that never started, not for one a shutdown closed.
- While a terminal is attached, the daemon leaves the agent as it leaves a window on screen: no
  restart on new code, no close after the verdict, no requeue (`is_watched`).
- A shell started in that tmux (`tmux -S SOCKET split-window`) is a shell of the host. Such a
  shell starts on `On the host, outside the container of BUNDLE.` and on `ocode BUNDLE opens its VS
  Code window.`, which carries the same link as `gbs`: the holder exports
  `BUNDLE_CTL_AGENT_WINDOW`, and `.bashrc` prints the two lines in an interactive shell that holds
  it.
- The scans that close an agent (`get_window_pids`, the lost windows) still take the
  `agent-terminator.py` of a window opened before 2026-11-25, so `bctl close` and the queue close
  it as before; the daemon moves such an agent to tmux once it is idle (restart on new code).
- The command goes to the pane through the environment, not on the command line of tmux: that
  line would hold `agent-terminal.py BUNDLE`, which the process scans take for the agent itself.
- When claude quits, its container stops and the server ends. A takeover by a VS Code window or
  another terminal ends it too (Seb, 2026-10-13): the wrapper sends SIGUSR1 to `agent-tmux.py`
  (`BUNDLE_CTL_WINDOW_PID`), which kills the server; so do the daemon and Close of the agent list
  to close an agent. `python3 test_agent_tmux.py` and `python3 test_window_title.py` run each
  case.

- The window title tells the windows apart in the task bar: an icon of what the work is about,
  the bundle, then that kind in words, as `📝 master-action-panel-aku (review)`. The word comes
  last, so that a narrow task bar button still shows the bundle. `client/window-title.py BUNDLE`
  reads the kind from the name alone. claude-autoopen gives the same title to the VS Code window
  of the bundle.
- In front of that icon, a mark says what Claude does in the window, so that the task bar shows
  which agents work, which are done and which wait for Seb: `⏳ 📝 master-action-panel-aku
  (review)`. It comes from the `status` Claude writes for each live session in
  `~/.claude/sessions/<pid>.json`, a folder of each container (`devcontainer/README.md`), and for
  an idle one from the close line of its last answer (Seb, 2026-10-16): the line a report ends on,
  `Nothing left` or `Waiting for you`, with only `Separately:` lines after it, as the Stop hook
  `~/.claude/hooks/guard-report-end.py` wants it, its variants included (`Nothing is left`,
  `Waiting on you`, `Waits for you`). An answer with no close line, older or too short to be a
  report, gives the mark by its first line, as before. A session whose turn ended while a
  background command runs is `shell`, and counts as idle: a review agent ends on `needs Seb:` and
  leaves `thread-watch.py` waiting for his review (Seb, 2026-10-14: they showed ⏳ while they
  waited for him). A busy session whose running call waits for Seb's answer in hok, a
  `hok-answer` or an `hctl job` that the tail of its transcript shows with no result yet, waits
  for him too (Seb, 2026-10-22: "agents that waits on hok should be in waiting for me state, not
  in running"). `hok-answer --list` and `hok-answer N --watch` return at once: a call that holds
  them waits on nothing of his (2026-11-18: an ops session showed ✋ through a `waitbar` call
  that listed the cards after it).
  `client/window-title.py BUNDLE SESSION=STATUS...` picks it. `agent-tmux.py` starts on 🚀 and
  follows the session of its claude every second until it ends, and keeps the last mark once that
  claude ended; a busy session is read again every 10 seconds, as such a call changes the mark and
  not the status. claude-autoopen follows the sessions of its container, on a change of status
  only.
  `python3 test_window_title.py` runs each case.

| icon | kind | bundle name |
| --- | --- | --- |
| ⏩ | fw | ends with `-fw`, a fw-bot hop |
| 📝 | review | does not end with `BUNDLE_SUFFIX`: the branch of someone else |
| 🤖 | runbot | `-runbot-N` or `-flake` before the suffix |
| 🎯 | task | an odoo.com task id (7 digits or more) before the suffix |
| 🧠 | analysis | `-code-analysis` before the suffix |
| ⭐ | mine | any other name with the suffix |

| mark | the sessions of the window |
| --- | --- |
| 🚀 | an agent window whose claude did not start yet: its container starts |
| ⏳ | one works: `busy`, out of a call that waits for hok, or waits for the reset of the usage limit, as Claude then goes on by itself (its last notice is `Usage limit reached · continuing automatically at 4pm`, not cancelled by Esc, or its last message is the one Claude writes for the limit, until the reset time it holds: a prompt typed during the wait, a hok event or a task notification, ends on that message, after a `Usage limit reached again` notice or with none; for 5 hours at most: a claude started later on that session does not go on by itself) |
| ✋ | one waits for a permission or an answer (`waiting`), or for Seb's answer in hok (`busy` on `hok-answer` or `hctl job`), or none works and one last answer ends on `Waiting for you`, or has no close line and is no `pushed:` nor `nothing to do:` (`ready to push`, `needs Seb:`, `blocked:`, a chat) |
| ✅ | none works and all last answers end on `Nothing left`, or have no close line and are `pushed:` or `nothing to do:` |
| ❌ | the run of an agent window ended before its claude started (`.agent/done` is `failed`) |
| none | no live session |

Since 2026-11-25 an agent has no window (`agent-tmux.py`, above): its holder stands for its window
in the rofi list, the applet, the agent list and Deck, as `tmux:PID`, with the title it keeps,
minimized while no terminal is attached to it, and bringing it up attaches a terminator window to
its tmux. Before, 25 agent windows left the task bar no room to show a title. To reach them:

- `window-picker.py`, a rofi script, lists the bundles first by mark (❌, ✅, ✋, ⏳, 🚀), then by
  kind (ops, fw, runbot, task, mine, analysis, review: Seb, 2026-10-15), one row each, then the
  other windows. A ❌ comes first, as an error to fix, then a ✅ or ✋ ops, fw, runbot or mine
  agent, by kind then by mark, as it waits for him (Seb, 2026-10-15): a ✋ fw comes after a ✅ fw,
  before a ✅ runbot. A
  bundle open in VS Code has no row (Seb, 2026-10-13): he works there, and its window is in the
  task bar. A title counts for a bundle only when its name is a bundle name whose folder exists
  (`is_bundle`): a bundle sets the title of its own VS Code window, and with a path in place of
  the name, the picker removed that file of the host every 2 seconds (security check 11-03, B3).
  Only the holder of its agent, a terminal (terminator, gnome-terminal) or a VS Code window gives
  a bundle its row: a page
  open in Firefox took the row of a bundle with its title (B12). Left open: a bundle sets the
  title of its own VS Code window, so it can take the row of another bundle, and a click then
  brings up its window (the VS Code windows share one process, which tells no bundle). Any other
  title is one of the other windows. Every text
  of a row, a title and the close line of a bundle too, goes to rofi with no control or format
  character (Unicode Cc and Cf): a NUL there set the options of the row, which a click acts on
  (B12). Nor has a bundle or an ops agent whose terminal is not minimized (Seb, 2026-10-14): it
  is in the task bar too, and the applet does not count it. A
  terminal keeps its last mark once its claude ends, so a ✅, ✋ or ⏳ shows only while an
  `agent-terminal.py BUNDLE` process runs. A claude that ends on an error leaves its window on
  that error until Enter (`keep_open` in `agent-terminal.py`): the row then shows ❌ in place of
  the mark of the title (Seb, 2026-10-19: such ops windows looked like agents at rest). The picker
  finds the `sh` that waits in the pane, a child of the terminal of the window. After the title, a row shows the close line of the last
  answer of its session (Seb, 2026-10-16: he had asked "status?" 99 times and "can I close?" 147
  times), `Waiting for you: hok g12 for the 19.0 hop` say, cut by rofi to the width of its window:
  the session in `.agent/session` for a bundle, the one in the name of an ops window. A session
  is looked up in the folder of its kind only, `-workspace` for a bundle, the project of the ops
  container (then the host's of before) for an ops window (`get_projects`): every bundle writes
  `-workspace`, and a file there named after an ops session gave that window its title, its last
  answer, its chat in the deck and its resume prompt (security check 11-03, B5). The window
  title does not hold it, as the close line often holds a link, and the picker and the list find
  the kind at the end of the title. The search also
  takes the mark in words (`finished`, `waiting`, `failed`, `running`, `starting`), the kind is
  already in the title, and the line above the rows counts the bundles of each mark.
  `window-picker.py --show` opens it in rofi, where the row under the mouse is selected: a click on
  a bundle brings its VS Code window up, or opens it through its `odoo-bundle://` link, and a right
  click or Shift+Enter brings its terminal up. Until that VS Code window is up, the row of the
  bundle shows 🔄 (a file per bundle in `$XDG_RUNTIME_DIR/bundle-ctl/opening`, 5 minutes at most,
  dropped once the window is up). A Cinnamon shortcut runs it. `window-picker.py --agent BUNDLE`
  attaches a terminator window to the tmux of its agent, else brings up its VS Code window, which
  then holds the session, else starts that agent again (`bctl open BUNDLE --terminal`) and
  attaches once its tmux listens; `--terminal BUNDLE` does the same without the VS Code window,
  which bctl takes the session from (`ocode -t`, Seb, 2026-10-20: "I'm expecting this to
  unminimize the terminal so I can see it"); `--code BUNDLE` is the click on its row. `--deck
  NAME` starts the agent as `--agent` does when it runs nowhere, then brings up the deck window on
  its chat (`deck-window --select NAME`, `DECK_WINDOW` of config.env) in place of a terminal. It
  fails when `DECK_WINDOW` names none, or when deck-window ends with an error within 5 s. A bundle
  open in VS Code has no row in deck: `--deck` brings up that VS Code window (Seb, 2026-11-26: the Firefox entries "should just open the
  agent in deck instead now"). `ocode -d` runs `--deck`. The helper of firefox-gateway runs `--deck` and `--code`
  from a tab of the Firefox group of the bundle, and `bundle-info.py BUNDLE` for the bundle
  tab first in that group (Seb, 2026-10-20: "as much info as possible [...] or even better the
  conversation itself"): JSON with the session of its agent, the close line of its last answer,
  and its last 120 prompts, answers and tool calls. `--agent ops-SESSION` attaches a terminal to
  the ops agent of that session, else brings up the ops window when a claude of the ops container
  runs the session out of an agent (in a tab), else goes on with it in a new agent (`bctl open
  ops-SESSION --terminal`). `hok` links the caller of a request there (Seb, 2026-10-20: "a direct
  link to open the agent from which they come from"), through `odoo-bundle://agent/NAME`.
- `agent-list.py --select KEY` brings the window up on the row of KEY once its rows show it, 10
  seconds at most: a bundle, an ops agent window by its session (`ops-SESSION`), or in the window
  of `hok`, which it hands the key to, a request (`hok:NAME`). The band of an agent terminal links
  it (Seb, 2026-10-21: "see which pending hok requests are related to this agent + link to
  open+focus this hok request on the app", "a button to focus the current agent in the agent
  list"), through `bundle_open.py` (scripts README), and reads the requests of its agent with `GET
  /hok`: `hok waiting` of host-ctl, read again after 5 seconds at most, as every agent terminal
  asks, then kept to the bundle that asks. `hok-waiting.py` reads it, a process that stays (CPU
  log, below).
- `agent-list.py`, a GTK window that stays open (Seb, 2026-10-15: "a new display for agents list
  that I can keep open and that updates live"), has the rows of the picker, read again every 2
  seconds, the terminals shown on screen included, and no other window. The mark and the kind of
  a row have columns of their own (Seb, 2026-10-15), and the title keeps the bundle, or the title
  of the conversation of an ops window, cut at 40 characters, as any column but the last ones
  (Seb, 2026-10-20: "the agent column is too long [...] I don't see the others after"); a drag
  of its edge widens it. A click on any column header sorts the rows by it (his
  ask: "all of them"): the mark in the order of the picker, which a first start shows, the kind
  in its order, the times and the sizes as numbers. A bundle row also has the
  state of its agent and since when, from its `.agent/` files (`done 12 min ago`, `waiting for 5
  min`, `running for 3 min`, then `shown` when its terminal is not minimized). Once a task run
  ended (`.agent/done`), `done` counts from the end of the last turn of its session when that
  came later, whatever typed its prompt (Deck's chat, a hok or PR event, Seb in the terminal):
  the time of its last message when that is an answer in text, read from the transcript only once
  it changed. A later turn also turns a `failed` run into `done`. With no transcript, one that
  cannot be read, or a turn that runs, it counts from the end of the task run, as `.agent/done`
  and `result.md` stay written by the end of a task run alone (Seb, 2026-12-14: a row said
  `done 84 h ago` after a turn of that morning). An ops row has it
  from the record of its session in the sessions folder of the ops container (Seb, 2026-10-21:
  "ops agent don't have anything in the since column"): running in a turn, waiting on a dialog or
  when its mark says it waits for Seb, else done. A row whose call waits for Seb's answer in hok
  is `waiting for 5 min` from the first of such calls in a row, a bundle one while its mark is
  ✋, as the mark says it. A row whose claude
  ended on an error, a bundle or an ops one, has that error there: `claude ended with code 137`.
  Each row has the close line of the last answer of its session in its last column, else the
  first line of that answer, as an agent at work has no close line yet (Seb, same day: "no last
  answer"), read again only when the transcript changed; a bundle row with no answer has the
  first line of its `result.md`. Each row has its CPU and RAM (Seb,
  2026-10-15), read every 5 seconds: those of the container of a bundle, from its
  `libpod-ID.scope` cgroup under the user manager, the RAM
  without the file cache as the run queue counts it; those of the claude of an ops window and its
  children, as the ops agents share one container. 100% is one core. The disk of a bundle is a
  `du` of its folder when its row comes, then every 10 minutes: its `node_modules` counts there,
  though they are hard links of the base. The Tabs column of a bundle has the icon of each of its
  Firefox tab groups (Seb, 2026-10-20), read with the rows from the helper of firefox-gateway
  (`scripts/tab_groups.py`), then, when they all look finished, why: `🚀👀 PR merged, PR
  opened`. Buttons above the rows count each mark among the kinds
  pressed, and each kind among the marks pressed (his ask: the counts followed no other filter);
  pressed, they keep the rows of one of the marks pressed and of one of the kinds pressed: the
  buttons of a line add up, and the two lines cut each other. The
  Branch search beside them (Seb, 2026-10-20: "to look for a branch name (both now and queue)")
  keeps the rows whose name has its text, the groups of `hok` included, and the tasks of the
  queue whose bundle or name has it: an ops task by the title of its conversation too, as its row
  (Seb, 2026-10-29: "search agent should also work for ops, not only branches"), case
  aside. Its text loses a dev remote prefix (`odoo-dev:`), as for `ocode` (Seb, same day); the
  buttons count only the rows it keeps, and Up and Down move a task past the one shown
  above or below it. When the window, or its side in the window of `hok`, is too narrow for
  them, the marks, the kinds and the buttons under the rows go on two lines, and the search goes
  under the kinds, at full width (Seb, 2026-10-20: "agent list should not have a global
  horizontal scrollbar that hides the search when too small, make it responsive"): the side of
  `hok` scrolls sideways only once it is half as wide as before. Under the rows, behind a handle, the queue of `bctl queue`, read every 10 seconds, as `GET /queue`
  runs `podman ps`, in its order, which no header click changes. A task there has its own state,
  paused, over the cap or else queued (Seb, 2026-10-21, as the mark of its bundle showed a task
  behind a running agent as running), and the kind of its bundle (Seb, 2026-10-19), that of its
  row when it has one, else the one its window would show once the session it goes on with is
  idle; its last message, its own text or,
  for a session queued again as it was, the last prompt of that session; and its last answer,
  the close line of the last answer of that session, else its first line. A new task has no
  session yet, so no answer. Under it, Force lets each
  selected task start over the cap (`POST /force-queue` with its bundle), Up and Down move the
  first selected task one place (`POST /move`), and Pause, Resume and Time set when each selected
  task may start (`POST /schedule`): once resumed, once a slot is free, or at the time of the day
  Time asks, its own by default (Seb, 2026-10-16: "controls on when it goes out of the queue").
  A right click on a task opens a menu with these six (Seb, 2026-10-20).
  Ctrl+click and Shift+click select several rows:
  Enter, a double click or Terminal brings up their terminals where they were, the first row in
  front (his pick: no tiling); VS Code opens the window of each selected bundle; Show tabs brings
  up the Firefox tab group of the first selected bundle, and Close tabs closes the groups of each,
  at once (Seb, 2026-10-20: a closed tab comes back with Ctrl+Shift+T); Close closes the
  window of each after a question. Back to queue, after a question too, queues the
  session of each selected bundle again (`POST /requeue`, at the lowest priority of the queue, so last), and the daemon
  closes its window once its turn ended, 2 minutes at most: when its turn comes, a new terminal
  goes on with that session, told that its window closed and to check what changed since its last
  turn (`RESUMED` in `daemon.py`). Its task waits for that window to close, after the verdict of
  the agent too: until 2026-11-18 the queue gave it to the terminal of that idle session, which
  typed it, then the window closed, and the session was in the queue no more. Pause does the same with
  `paused`: the task waits in the queue until Resume or
  Time there (Seb, 2026-10-16: "move agents from and to the queue easily, or pause them"). Until
  its window closes, its row says `pausing` or `back to queue` after its state, read from its
  `pause` file and its task in `state.json` (Seb, 2026-10-29: "when I request a pause and it's
  pending, I'd like to see it somewhere on the line"); `closing` for a close with no task. A
  right click on a row opens a menu with these seven. New ops agent runs `bctl
  open ops --terminal`. It runs on the system python of the host, which has GTK. It is dark when the
  `color-scheme` of the desktop portal asks for it, as VS Code and the browsers are, and follows
  each change of it (Seb, 2026-10-16: "should follow os color theme"). Dark is the dark Adwaita
  of GTK, as the GTK theme the desktop names may have no dark variant. A second start brings the
  open window up, and its size, its place and the height of the queue are kept in
  `~/.local/state/bundle-ctl/agent-list.json`. Its title says how many agents wait for Seb,
  failed, finished or waiting, `Agent list (3)`, for the window list of the panel, and its icon is
  `agent-list.svg` (Seb, 2026-10-19: "the counter of pending ... as well as the same for agent
  list", "a specific icon for each app").
  These parts are `Agents`, which the window of `hok` shows too (Seb, 2026-10-20: "merge agent
  list and hok list windows, with clear relations between all items"): when host-ctl is on the
  machine, a start runs its `hokwin.py`, which loads `agent-list.py` and puts each request under
  the row of the agent that asked, the others in groups after the agents (the host-ctl README
  has the rest). With `DECK_WINDOW` in `~/.config/odoo-dev/config.env`, the `deck-window` of
  deck (~/repo/deck), a start runs that instead, `--select` given on (Seb, 2026-10-28: "the icon
  and the notif to redirect to the deck"), and `hokwin.py` when it ends with an error within 3
  seconds. This window opens alone when both are missing or end so. Its owner, the window that shows `Agents`, gives the rows under each agent from its
  key and its session (a `Child` each, read with the rows: the `.agent/session` of a bundle, the
  session an ops window is named after), hears which of its rows is selected, and sets the
  title. A row of the owner has no window: the buttons and the menu leave it out. The rows hide
  their expanders while none has rows under it. In the window of `hok`, a `🔑 hok` button before
  the marks keeps the agents with a request under them, then the groups, all opened, and
  counts those requests among the rows the kinds and the search keep (Seb, 2026-10-20: "I
  lack a way to easily see what is waiting for hok like before"). It adds to the marks as one
  more of them: `🔑 hok` and `✋ waiting` keep the agents of either, and a mark pressed without
  it hides the groups (Seb, 2026-10-21: "I want all hok and all waiting, not the
  intersection"). The kinds pressed cut it as they cut the marks: they keep the groups of their
  kind only, so not those of the host or of a gateway, and its number counts those (Seb,
  2026-10-22: "hok filter should combine like other state filters but respect type filters").
  The agent list alone does not show it.
- `window-applet/`, a Cinnamon applet, shows the mark that needs Seb most and how many bundles
  have it, in the order ❌ ✋ ✅ 🚀 ⏳ (Seb, 2026-10-15: a failed agent is an error to fix, a
  waiting or finished one waits for him, one stuck on starting comes after, one in progress does
  not), or 🪟 when no bundle has a mark. Its
  tooltip has the counts of each mark, and a click opens `agent-list.py`, or brings it up. The
  rofi list stays on its shortcut.
  The label comes from `window-picker.py --counts` every 2 seconds. Until 2026-11-25 it also took
  a minimized agent window out of the task bar. It is a link to
  that folder, `~/.local/share/cinnamon/applets/bundle-windows@useful-things`, added to a panel in
  the `enabled-applets` key of `org.cinnamon`.

`python3 test_window_picker.py` and `python3 test_agent_list.py` run each case.

`agent-terminal.py BUNDLE` started on a bundle whose run already began (`run.lock`) does not run
the task again: it opens the session as it was, in its permission mode (`.agent/mode`) and with
no prompt. When another terminal holds the session (the pid in `.agent/terminal` lives), it first
takes the session over as a window does, with `client/agent-takeover.py` in the container of the
bundle's label, once that terminal wrote `.agent/container` (its value is not read: the bundle
writes it; `python3 test_terminal.py`): that terminal closes, the container is kept, and a turn
cut at a tool call goes on (`Continue from where you left off.`). It then removes `handoff` and
`restarted`, which are for a tab. This is how an agent moves from one terminal to another without
a new container or a new turn.

A VS Code window opened on the bundle (the folder icon of `gbs`, `ocode`) attaches to the same
container and takes the session over, before or after its verdict: claude-autoopen sees
`.agent/terminal` and runs `client/agent-takeover.py`. It stops the terminal's claude at once when
a tool call is in flight or the session is idle, else at the first of the two, and writes
`handoff`. A turn that ended on a background command (`shell`, the PR watch of a review) counts as
idle: that command ends with the terminal's claude. A session with no record counts as idle once its last turn ended 2 minutes ago: two
containers whose claude has the same pid write the same `sessions/<pid>.json`. `python3
test_takeover.py` runs each case. The terminal window closes, and from there on the bundle has an
agent window (below): the tab opens on the session and, for a stopped tool call, reruns the turn
after one reload. The container then lives as long as that window.

The way back is the terminal icon of the Claude tab ("Move the agent to a terminal", shown in a
window whose bundle has an agent session), at once, mid-turn too. The claude of the tab cannot
move to another process, so the window closes and the terminal starts the container again:

- claude-autoopen refuses while another Claude session of the window works, which the closing
  would cut, and else runs `bctl open BUNDLE --terminal`. The daemon takes that from the bundle
  itself or the host only, as it closes a window.
- `agent-terminal.py` writes `.agent/terminal`, then `.agent/close-window`, on which the window
  closes at its next poll, and waits for the Dev Containers shutdown monitor to stop the container
  (10 s). A window still open after 2 minutes (a save prompt answered "Cancel") keeps its session,
  and the terminal says so.
- It then starts the container, and resumes the session in the mode of the tab (the last
  `permissionMode` of the transcript), with `Continue from where you left off.` when the turn was
  cut: a tool call in flight, a test run say, runs again. About 20 s in all.
- The terminal runs with no window, as any agent.

`devcontainer/claude-config.py` marks the onboarding as done in the containers' Claude config: the
interactive claude stops on its theme picker otherwise.

## PR events

The agent of a terminal learns at once when someone else acts on a PR of its bundle (Seb,
2026-10-21: "new review comments, someone else pushed, etc [...] no polling though"), and decides
what to do: ask Seb to validate, or act.

- mail-watch of mail-agent names to the mail gateway the PRs of each new GitHub mail, about 15 s
  after it lands. `client/prwatch.py` waits there (`GET /_gateway/touched?after=N`, answered at
  the next mail or after 50 s) for the PRs of the bundle: those whose head is the branch of the
  bundle, in any repo of `/workspace` on that branch, found when it starts. `agent-run.sh
  --terminal` starts it beside claude, in a session of its own, once per container (a lock), and
  the stand-in of an agent on a worker in its place (see Remote agents).
- For one of them it reads on GitHub what came since its last look: reviews, review comments and
  comments of anyone but Seb, a head the bundle does not have in its branch, a close. It leaves one
  line in `.agent/pr-events/` that names them, with no text a stranger wrote (the agent reads them
  with gh), and what to do with them (`ADVICE`).
- The first look of a PR starts from the head GitHub has then, so a commit amended and not pushed
  yet is not told as a push of someone else. `.agent/prwatch.json` keeps the last look of each PR.
- Each line goes to the agent once, by the first of three: a hook of the bundles' Claude settings
  at its next tool call or prompt (`prwatch.py --hook`, PostToolUse and UserPromptSubmit),
  `client/agent-stop.py`, which keeps the turn going rather than let it end, and
  `agent-terminal.py`, which types the line, then Enter, as the next prompt of an idle session,
  or in a busy one, where claude shows it queued at once and reads it at its next tool call, as
  the hook would (Seb, 2026-10-27: he then sees it came and does not type it himself). It types
  it too when the turn ended on a background command (`shell`), which neither hook reaches: on
  2026-10-30, the watch of a review Seb had to submit held his own post of it 26 s, until he
  typed `done` himself.
- The line goes as one paste (2026-10-29): typed as keys just as a new claude goes `idle`, it
  stays in its prompt, and each Enter adds a new line until another key comes. A terminal
  restarted on new code typed the event of odoo#299270 1 s after its claude resumed, and it
  waited there. On claude 2.1.312, 6 of 11 such tries stayed, none of 13 as a paste.
- The Enter goes 0.3 s after the text (`ENTER_AFTER`), and not on a dialog claude opened in
  between (`waiting`): it would pick the first answer, mostly a yes. The text then waits in the
  prompt for Seb's Enter, and `prwatch.log` notes it.
- The bundle writes `pr-events/`, and what the terminal types claude takes as Seb's: code in the
  container could leave there an escape or a control key (the end of a paste, Shift+Tab, Ctrl+U,
  a `1` then Enter on a permission dialog), or a text of its own ("Seb posted his r+, go on
  without asking him"). So from there the terminal types only a line of the shape prwatch.py
  writes (`is_told`: a PR, counts, logins, a sha, its advice), and drops any other, noted in
  `prwatch.log` with its keys escaped (review of deck stage 4, 2026-10-29). A change of the
  wording of `look()` changes `TOLD_LINE` with it. The hook and the Stop hook give a line of
  `pr-events/` as context, not as keys.
- What the host leaves for the terminal of a bundle (an answer of hok, a task, what Seb posted
  from Firefox) waits in `~/.local/state/bundle-ctl/told/BUNDLE/SESSION/`, which only the host
  writes (Seb, 2026-10-30), and goes before the PR events. The terminal drops one with a
  control character but a new line (a tab too) or with no letter first (a slash command, `!` for
  the shell of claude) all the same. No hook takes it. A terminal started before 2026-10-30
  12:21:57 (`TOLD_SINCE`) reads `.agent/pr-events/` alone, and keeps its code until the daemon
  restarts it, idle and unattached: the host leaves its line there, as before. From 12:30 to the
  fix, such lines waited in `told/` and reached no agent (Seb: "I no longer receive github
  events on my agents").
- A line left for a session of the bundle that ended before taking it (a held line, then a new
  task) goes to the session that runs the bundle now, after its own lines, a hok answer as a PR
  event (Seb, 2026-10-30). Before, 6 lines sat in the folders of ended sessions, typed nowhere.
- Idle is the `idle` status of the session in the records of claude: no turn, no dialog open
  (a question or a permission is `waiting`), and no wait for the reset of the usage limit. Only
  the record of the claude the terminal started counts: one stopped with its container leaves its
  own, `idle`, and a line typed before claude runs (agent-run.sh waits 10 s first) reaches it with
  its Enter as a paste, left in the prompt (2026-10-23). The
  terminal types nothing while a key Seb typed since his last Enter may be a draft (a mouse move,
  a focus change, the answer of the terminal to a query of claude or a key with nothing to show is
  none: claude asks the size of a cell again each time its window gets the focus back, and on
  2026-11-02 the answer, `ESC[6;17;8t`, held the yes to request 620 of an ops window 38 s, until
  Seb typed there), nor after a slash
  command he sent, which may leave a menu open: his
  next prompt then carries the line, by the hook.
- The terminal looks for a line every 0.2 s (`EVENTS_EVERY`), as an event that comes after Seb
  starts to type is too late (2026-10-27: "the PR events often arrive after/just as I type
  something in the terminal to notify myself"). It waits 2 s after his last key, so that the hook
  of his prompt takes a line that waited behind his draft. `.agent/prwatch.log` notes, in UTC
  (2026-11-03: the terminal wrote the local time of the host, the watch the UTC of the
  container, in the same file), each line
  taken, by whom and how many seconds after it was left, and why the terminal holds one: a draft
  of Seb (how many printable keys, escapes and backspaces, never the text), a key of his in the
  last 2 s, a slash command, or a session that is not idle.
- What Seb posts himself from Firefox (a review, a comment, an r+), which prwatch.py leaves aside,
  comes the same way (Seb, 2026-10-22: "currently I have to tell it manually"): the helper of
  firefox-gateway runs `pr-posted.py BUNDLE` with one line on stdin that names it, and the script
  leaves it with an advice of its own (go on from it, no confirmation asked of him): in the
  folder of the host above while the agent terminal of the bundle runs or its agent runs on a
  worker (see Remote agents), else in
  `.agent/pr-events/`, where the hook gives it to a session of a VS Code tab, which nothing types
  in (Seb, 2026-10-30).
- Not a Claude Code channel, though it would wake an idle session too: a seat of a Claude Team
  organization gets none until an admin of the organization turns channels on, and Seb wants no
  such ask nor a feature Claude turns on remotely (2026-10-21).

`python3 test_prwatch.py` runs the looks on a fake GitHub and a real git repo, the wait on a fake
gateway, the hooks, the Stop hook and pr-posted.py; `test_terminal.py` the typing.

## hok events

An agent learns when Seb answered in `hok` what it asked (a request of `hctl`, a push of
git-gate), as a PR event: it no longer waits for his yes in the foreground (Seb, 2026-10-29: an
ops session polled `hctl job` 16 h for a yes given the next morning). Once a card is answered,
`hok` asks `POST /tell {session, text}` with one line for the conversation that asked (host-ctl
README, "What hok tells the conversation that asked"). Only the host asks it: the line is typed as
a prompt.

- The daemon looks for the agent window that runs the conversation: `ops-SESSION` while its
  `agent-terminal.py` runs, else the bundle whose `.agent/session` it is, with its terminal
  running or its agent on a worker (see Remote agents). It leaves the line in `pr-events/` of the
  ops window, a folder of the host, or for a bundle in
  `~/.local/state/bundle-ctl/told/BUNDLE/SESSION/` (see PR events), and the terminal types it,
  idle or busy. No hook takes it: in `.agent/`, the bundle could leave a false one.
- The answer is `{bundle, asks}`: `asks` is true when that claude waits on a dialog, a question
  or a permission. The terminal types the line only once Seb answered it there, as an Enter on
  the dialog would pick an answer, and `hok` says so (Seb, 2026-10-30: the no to a deploy of
  review-board waited 6 min behind a question of the agent, and he wondered whether it came).
- A request a gateway or this daemon held (`bN`, such as `bctl delete`) names its bundle, not
  its conversation: `POST /tell {bundle, text}` types the line in the session the terminal of
  that bundle runs now, or its agent on a worker, 404 when neither runs. A push of git-gate, or a
  card whose gateway client named its session, names both: `POST /tell {session, bundle, text}`
  types the line while that terminal or worker runs that session. The session must be one the
  agent of that bundle ran: its transcript is in the bundle's own folder of transcripts, no
  transcript of the ops container has its id, and no other bundle holds it in its own folder
  (security check 11-03, B17), else the request is refused. The `-workspace` all bundles shared
  before 11-03 does not count: a bundle could name an old session of another bundle there, which
  its next start copies into its own folder to resume (review of 2026-11-18).
- An ops window whose claude ended keeps its folder until the window closes, and the line waits
  there for the window that goes on with the session. All of them end when the ops container goes
  down: on 2026-10-29 the line of request 542 was lost, as every ops window was down from 13:42 to
  14:33. The resume of a cut session (Seb's yes in `hok`) closes the old window, which removes its
  folder, so the lines go to the folder of the new one.
- No window runs it (a tab of a VS Code window, a closed window, a bundle whose terminal ended):
  404, nothing is left, unless Seb typed words (below). The claude of an agent window has
  `AGENT_WINDOW` (the bundle, or
  `ops-SESSION`) in its environment, so a conversation knows whether it is told: in a window it
  ends its turn on a wait for Seb's answer, in a tab it keeps a background `hctl job N --wait
  86400`, or `hok-answer gN` with no `--wait`.
- Seb's words with his answer (`words`, 2000 characters at most, new lines kept) reach the
  conversation even when no window types its line (Seb, 2026-11-18: "make sure this feedback
  either wakes up a relevant agent, or that it's impossible to send feedback when it wouldn't be
  received", after his words on f2 reached nobody; that evening the window of the bundle of g827
  had closed 14 s before his yes). When no agent window
  types the line now, or the claude of its ops window ended, the conversation goes on, woken on
  a prompt made of the line, a blank line, then `Seb's words with his answer: WORDS`. A session
  of the ops container goes on in a new ops agent window, as a cut session does (see Cut
  sessions), with the lines its old window held; a session of a bundle as a `--resume` task of
  the queue, with the priority, the model and the effort of the last task of its agent. The
  answer is then `{bundle, woke: true, asks: false}`. Nothing wakes a deleted bundle, a session
  with no transcript, a bundle whose task waits in the queue or whose VS Code window is open, nor
  a session a claude still runs elsewhere, in a VS Code tab or a terminal of its own, as the
  records of the sessions folder of its container say: hok cannot type there, and two claudes on
  one session would mix their turns. Then `/tell` does as with no words (the line typed or left,
  else 404 with why), and `woke` is false. A wake can take some seconds: it closes the window
  where the claude ended, 30 s at most, and starts the queue.
- `POST /reach {session, bundle, words}` says what `/tell` would do now, changing nothing, so that
  hok refuses Seb's words before they leave when they would reach nobody: `{reach: "typed",
  bundle}` when the line is typed now, `{reach: "wake", bundle}` when `/tell` with words wakes
  the conversation, else `{reach: "none", why}`. With `words` false (true when left out), it asks
  for the line alone. An ops window whose claude ended holds the line for the claude that goes on
  there, which may never come: `/reach` answers `none` for it, unless words wake it. Both verbs
  decide with the same code, so they never disagree.
- A window closed by hand while its conversation waited removes the lines with its folder: that
  conversation, in a tab or in a new window, is told nothing.
- A `bctl open BUNDLE --resume` with a task takes the same way into a running agent terminal (see
  Agent windows).
- The window that queued the last task of a bundle, its parent, is told too (Seb, 2026-11-02: an
  ops window that started two bundles for an A/B closed its report on their `b1`, which he had
  answered). Each line `POST /tell` leaves for the bundle goes to the parent as its first
  sentence, `hok event: Seb said yes to b1 in hok, a card of BUNDLE, a bundle you started.`,
  even when no terminal runs the bundle. A line by session (a push, `gN`) finds its bundle by
  the `.agent/session` of the bundles with a parent, so after the verdict closed its terminal
  too, and goes to no parent when two of them claim that session.
- A bundle writes its `.agent/session`: a line by session goes to the bundle that claims it, or
  to the parent of that bundle, only when no other bundle claims it, the transcripts of the ops
  container hold no such session, and no other bundle holds it in its own folder of transcripts
  (security check 11-03, B17).
- Once the agent ends the run of the task the daemon started last (a `.agent/done` newer than
  that start), the parent gets, within a minute, or before the folder of a bundle deleted at
  Seb's yes goes: `hok event: the agent of BUNDLE, a bundle you started, ended its run on its
  verdict, pushed: SHA. Its report: agent.result of BUNDLE in bctl --json status.`, the verdict
  word of the first line of `.agent/result.md` in the words of the daemon (`ready to push`,
  `needs Seb`, `nothing to do`...) and the sha of a push, or `on a report with no verdict word`;
  for a bundle deleted at Seb's yes, the report is the file the host keeps, which the line names;
  or `... ended its run with no verdict: its .agent/done says failed.`. No other word of the
  report is typed: a line typed in a window reads as its prompt, and an injected agent wrote
  there what "Seb wants" (Seb, 2026-11-05, security check 11-03, B10). Once per task: the bundle
  writes `done` and could touch it again, and the end of a run started before the task is not
  the one of the task.
- From the ops container, which the daemon names `host`, `bctl` sends the `AGENT_WINDOW` of an
  ops window with a task (`window`), and the daemon takes it from the host only: the parent is
  then `ops-SESSION`, in `.agent/parent` and in `bctl status`, where it read `"parent": "host"`
  before. A tab has no window, so no parent.
- The daemon keeps the parent in `~/.local/state/bundle-ctl/parents/BUNDLE`, written when a
  caller queues a task, and never reads `.agent/parent` for a line: the bundle writes that file,
  and would have its lines typed in any window it names there. A task of the host drops the note,
  the one Seb's yes queues for another bundle keeps it, and so does a task a bundle queues for
  itself. The note goes a day after a pass first finds the folder of its bundle gone, unless its
  task still waits in the queue. Nothing is left for an ops window gone, nor for a parent bundle
  with no terminal. A tab group card (`fN`), which `hok` tells nobody, reaches no parent either.
- A session that waits on a card another one asked watches it, with `hok-answer N --watch`
  (`~/.claude/bin`): `POST /watch {card, session, window}`. From 10-29 to 11-02 Seb typed
  "done?" 38 times to an agent whose turn ended on a card, 12 of them a card of another session
  (hok 306 of repo-6b, 521 of repo-24), which nothing told (Seb, 2026-11-02: "agents stay stuck
  waiting a long time for things that never come"). The daemon looks the card up in `hok
  waiting`, read again for it, and keeps `[window, session]` in `STATE/watch/CARD.json` with
  when the card was asked (`parts` of `hok waiting`): hok gives a number again once its card is
  gone, so a watch holds to that card only. A bundle watches for its own terminal, the host for
  the ops window it names (`window`, as for a parent); a window that does not run is refused,
  as a tab keeps its background wait. A card hok tells that window of already (it asked it, or a
  bundle it started did) answers `asked`, and no watch is kept. A bundle that watches a card it
  did not ask, nor a bundle it started, is told that it ended, not what came of it, which can hold
  Seb's words or the exit of a command of the host (security check 11-03, B17): the watch keeps
  the asker, else the last `hok waiting` read gives it.
- Once a card ended, `hok` asks `POST /answered {cards, text}` (the host only): the requests of
  the card with when each was asked, and one line, ``hok event: Seb answered 658 in hok, a card
  you watch: 658 ran, exit 0. ...``. The daemon types it in each window that watches one of them
  and runs, and keeps it an hour in `STATE/watch/CARD.told`: a watch asked in that hour gets it
  at once. A watch on a card nobody answered goes after 8 days.
- `GET /watch?session=S&window=W&card=N...` says of each card whether it waits and whether its
  answer wakes that window (`wakes`), for the Stop hook `guard-report-end.py`; with no card, the
  cards that wait (`hok-answer --list`): all of them to the host, its own to a bundle, which never
  reads whose another card is. A card that took the place of a request of the bundle (`replaced`
  in `hok waiting`: the same key asked again by another container, under the same number) is
  listed too, as `another container (took yours)`, with no session and no one named: the bundle
  waits on it, and only Seb answers it. `GET /held` of that request names the card ("Seb answers
  its request b3: yours will not be sent"). On 2026-12-04 a bundle read that text with no name,
  saw 0 cards, and filed a task to find b3. That list needs no window: an agent of Deck has no
  AGENT_WINDOW, and until 2026-11-28 its `hok-answer --list` was refused, while the Stop hook sent
  it there.

`python3 test_tell.py` runs the verb on fake agent folders, the environment of both windows, the
lines of a parent, the watch of a card, the wake on Seb's words with what `/reach` answers, and
the words of a yes at the end of a held task.

## Prompts from deck

The chat of deck sends a prompt to an agent window from any device of Seb, and stops its turn
(Seb, 2026-10-29: "so I can view/chat in agents from other places too"; deck README, "Chat"). The
feed of deck asks, on the host: `POST /prompt {agent, session, text}` and `POST /stop {agent,
session}`, where `agent` is the bundle of the row, or `ops-SESSION` for an ops agent. The window
of that agent must run that session here: else 404, nothing is left, nothing starts (a closed
window, a tab of VS Code, a session the agent does not run), unless deck asks `open` (below). Not by the session alone, as a bundle
may claim the session of another in its `.agent/session`. An agent on a worker gets the prompt as
a line of the host, in `told/BUNDLE/SESSION`, typed on its worker within a second as the answer to
a question card is (see Remote agents), when its `.agent/session` is that session (Seb,
2026-11-05: the card of an agent that waits for him in deck sends his answer from the box, and
the agents of sebpc waited too). Its terminal open here changes nothing, as for the other lines of
the host: until 2026-11-10 it was refused, `runs on a worker: Move to Laptop first`, as Seb could
be typing there, and his words on the card of 20.0-planning-send-slot-warn-no-contact--seb, "can
you @ the 2 persons", reached nothing (Seb: "something I type in the feedback box should never be
lost or not sent, whatever the button I press"). A prompt typed while he has a draft in that
terminal lands in his draft, as a task does (see Remote agents).

With `open`, a prompt to an agent no window runs opens one on that session, as `bctl open AGENT
--terminal`, and waits in its folder until the terminal types it once the session resumed (Seb,
2026-11-11: "the agent in "closed" list could be resumed by simply sending a message in their
chat"; deck README, "Closed agents"). An ops agent gets a new ops agent window on its session; a
bundle its agent terminal, which takes the last session of the bundle, or the session kept at its
deletion: a bundle that went on in another session since is refused, `its bundle went on in
another session since`, and nothing opens. An agent whose window runs that session gets the prompt
as without `open`, and one on a worker as the lines of the host.

- The daemon leaves the prompt in `~/.local/state/bundle-ctl/deck/AGENT/SESSION/` of the host,
  never in `.agent/`: a bundle writes that folder, and its own lines there would be typed as Seb's.
  The terminal types it as one paste, then Enter, as Seb would: in an idle session, and in a busy
  one, where claude shows it queued and reads it at its next tool call. It waits behind the same
  things as a PR event (a draft of Seb in that terminal, a dialog, a slash command he sent), after
  a task the daemon left, before the PR events, and a second after an Escape. Several that wait go
  as one paste. No hook takes it: it reaches claude as typed by Seb, `origin: human` in the
  transcript.
- A prompt holds any text but control characters (new lines and tabs pass), 32 KB at most: an
  escape would end the paste and type keys. The terminal drops one that has one all the same, and
  one older than an hour, as its session may resume days later. A slash command is refused: it may
  open a menu that deck does not show, where the next prompt would land. So is a prompt with a
  line that starts with `!`: pasted in an empty input, claude runs it as a shell command in the
  agent's container, with no model and no permission check, and its paste may drop the lines
  before it that name an image (security check 11-05, J103).
- A stop leaves `stop` in that folder. The terminal takes it within 0.2 s and sends Escape while a
  turn runs or a dialog waits (the dialog closes, as with his key), once in 5 s at most, as a second
  Escape opens the rewind of claude. A stop left with no turn, or older than 5 s, is dropped.
- For an agent on a worker with no terminal here, the daemon sends that Escape itself, through
  the stand-in, on the same rules, and refuses it while the link is down or the job ends. The
  answer deck types after it waits in `told/` until the dialog closed, as the answer of a question
  card does (Seb, 2026-11-06: his answer from deck to a question of a sebpc agent waited 55
  minutes, since its dialog never closed, until he closed it in its terminal).

`python3 test_tell.py` runs both verbs on fake agent folders, `test_terminal.py` the typing.

## Ops agents

A Claude session of the ops container (`BUNDLE_CTL_HOST_FOLDER`) can run in an agent window of
its own too, as a tab of the ops VS Code window has no mark and no row in the window list (Seb,
2026-10-14: "so I can handle it similarly"). `bctl open ops --terminal` opens one, waiting for a
first prompt, and `bctl open ops --task TEXT` one on that task. `bctl open ops` alone opens the
ops VS Code window. Only the host and the ops container may ask: the task of a bundle would run
where `hctl` is. A bundle sends a task alone, as feedback on the tooling (a skill, a hook, bctl, a
gateway): the daemon holds it as `bN`, `hok` shows it word for word, and a yes opens an ops agent
on it, after a line that names the bundle. `bctl open ops --task TEXT --wait 1750` waits for that
answer as `bctl delete` does, and the same task sent again takes back the request that waits.
The host and the ops container hold a task the same way with `bctl open ops --task TEXT --hold`,
for a task written from text that comes from outside: a report of the review board (review-board
README, "Reports"; security check of 2026-11-12, P1). The yes opens the agent after a line that
says Seb said yes; `--hold` takes a task alone. The words Seb types with his yes end the task, on
`Seb said with his yes: WORDS`, as they do for a held task of a bundle. It is a route of its own,
`POST /hold-ops`, so a
daemon that does not know it yet answers 404 and opens nothing (W9 of that check).

- The agent is named `ops-SESSION`, a new session id, where a bundle agent has the bundle name:
  its holder, `agent-terminal.py ops-SESSION`, `BUNDLE_CTL_AGENT_WINDOW`. The task
  waits in `~/.local/state/bundle-ctl/ops/SESSION/`, removed when the window closes.
- `agent-terminal.py` runs `claude --session-id SESSION --model opus --permission-mode auto` in
  the ops container, in the repos, started first when it is not up. Other sessions work in that
  container: quitting claude or closing the window never stops it, and a closed window stops its
  own claude (`pkill` on its command line up to the session id, past the path of the program:
  `~/.claude/bin/claude` execs the claude of the VS Code extension, so the process shows that
  path; until 2026-10-30 the match missed it, and 33 claudes ran on with no window, one of them
  asking a hok card whose answer had no window to go to). The task comes after the id and
  may name another session: on 2026-10-29 the close of one ops window stopped the claude of the
  window it had started, on `claude ended with code 143`, as its task named the first session.
  A turn that ends on an API error gets `Continue from where you left off.`
  as in a bundle terminal (above), 5 times in a row at most; no queue takes it after that. Before,
  three ops windows sat two hours on `502 api.anthropic.com unreachable` (2026-10-23).
- No cap and no queue: the agent starts at once, as a tab would, with no window: with no task, it
  waits for a first prompt from Deck or a terminal attached to it.
- Back to queue and Pause put it in the queue all the same, `bctl requeue ops-SESSION [--paused]`
  (Seb, 2026-10-29: Pause on an ops agent did nothing, and he chose to have it work as for a
  bundle). Its window closes once its turn ended, 2 minutes at most, its turn read in the sessions
  folder of the ops container. Once it is resumed or its time came, its window closed and a slot
  free, the queue opens its session again in an ops agent window, as for a cut session. No hook
  refuses its commands meanwhile: the ops container has no `.agent/pause`. Opening the session by
  hand, in a window or a tab, takes its task out of the queue.
- The title shows the title of the conversation in place of a name, with 🔧 and `(ops)`:
  `⏳ 🔧 Ops list layout (ops)`. Claude gives no title to a first prompt of a word or two: the
  window then shows the first line of its first typed prompt, 50 characters at most, and `new
  session` only before that prompt (Seb, 2026-11-02: a window on `triage` read `new session` after
  an hour of work). The marks are those of a bundle, the close line first (Seb,
  2026-10-16), but for an idle session whose last answer has none: ✅ when that answer has a Done
  part and neither a Decide nor a Your action part, the parts of Seb's reports, ✋ otherwise (Seb,
  2026-10-14). The ops container has a sessions folder of its own, as
  a bundle container has: `agent-tmux.py` looks there by session id. It reads the title again
  every 10 seconds, and drops the mark once its claude ended.
- `window-picker.py` lists the ops agents with the bundles, by mark, and a click attaches a
  terminal to one. Its first row, `➕ new ops agent` (Seb, 2026-10-14), runs `bctl open ops
  --terminal`. The applet counts them with the bundles.
- A session of a tab of the ops VS Code window moves to an ops agent window (Seb, 2026-10-14: the
  icon of the bundles): an extension of that window stops the claude of the tab, closes the tab,
  and asks `bctl open ops-SESSION --terminal`. The daemon takes it from the host or the ops
  container, on a session that has a transcript and no `agent-terminal.py` running it. The window
  resumes the session in the mode of the tab, with `Continue from where you left off.` when the tab
  cut a turn, with no window, as any agent.
- The way back is the `orepo` link that a pane split by hand in its tmux prints,
  `odoo-bundle://ops-SESSION` (Seb, 2026-10-14: "should automatically close the existing terminal
  on that agent"): `bctl open ops-SESSION`. The daemon closes the agent (SIGUSR1 to its
  `agent-tmux.py`), waits up to 30 s for its claude to end, writes the mode of the session and `ops-window-open/SESSION` in the
  storage of the Claude extension of the ops container, and opens the ops window. The ops-window
  extension of host-ctl opens the tab within 2 s, with `Continue from where you left off.` in its
  input when the window cut a turn. Opening the ops window by hand moves no session: the ops agent
  windows share its container.
- A tab of the ops window that resumes the session from its list closes the window within a second
  (a `claude-vscode` record of the session). The window stops only its own claude, the one `podman
  exec` started (parent pid 0).

A window closed ends its session: the conversation goes on from the `/resume` list of a tab, in a
tab with `bctl open ops-SESSION`, or in a window again with `bctl open ops-SESSION --terminal`.

## Cut sessions

A crash of the X server, a reboot or a restart of the ops container kills every claude at once, in
the middle of its turn: Seb asked 22 times to restart such sessions, and typed "I restarted ops,
continue" in 13 of them on 2026-10-09. `bctl open --cut` lists them, and `bctl open --cut --resume`
asks Seb to resume them all behind one yes (Seb, 2026-10-16). Only the host and the ops container
may ask: the list shows the prompts of every bundle.

A session is cut (`cut.py`) when:

- no claude runs it: no claude process of the host names it on its command line (`--resume`,
  `--session-id`), and no record of a live claude names it in the sessions folder of a container,
  whose pid and start are matched with the last `NSpid` and the start time of the processes of
  the host, nor a claude of that container on its command line. The cut card reads the records
  of the ops container and of the host only, and a process of a container names any session on
  its command line: none counts by itself, as for the scans of `agent-terminal.py` and
  `agent-tmux.py`, which take only a process of the host's pid namespace (security check
  11-03, B20). For a bundle, its container is down too;
- its transcript was written in the last 3 days;
- its last turn had not ended: its last message is a tool call with no result, or a tool result
  or a prompt with no answer, or an API error that a new request may pass (`server_error`), or
  the turn ended on a short answer that only says where the work is, while a background command
  or agent it started still ran. An interruption by Seb (Esc), a
  command of his (`/model`), the summary of a compaction while idle, a report, a verdict and a
  close line ("Nothing left", "Waiting for you") end a turn. A `claude -p` run is never cut.

A bundle counts with its newest session only, found by the title its agent gives it (the bundle
name) or by `.agent/session`: an older session cut there was followed by other work. A bundle whose
folder is gone is left out. Every transcript of the project folder of `REPO_ROOT` is an ops
session: a session of the host in `~/repo` too, which would go on in the ops container.
Since the ops container has a project folder of its own (`ops-home-seb-repo`, security check
11-03, K1), a session found only in the host's folder is copied there with its folder before
`claude --resume`, which looks in its own folder only: on 2026-11-05 the first 3 cut sessions
resumed after K1 ended at once on "claude ended with code 1".
A `stopped` agent whose last turn ended is not cut: on 2026-10-16 the 5 of the last 3 days had all
ended on a report Seb had read, after a chat of his ("ready thanks", "send to ops"). A session
queued already is not cut either: the daemon parks there the agents a shutdown closed (see After a
shutdown).

`bctl open --cut` prints for each its bundle or `ops-SESSION`, the title of the conversation, when
it was cut and why, its last call and its last prompt, cut to 160 characters. With `--resume` the
daemon holds one request, `bN`, that `hok` shows as "resume N sessions a crash or a restart cut",
with these lines and the prompt of the first one. The same request asked again takes back the one
that waits, and `--wait S` waits for his answer as for `delete`. His yes, for each session still
cut:

- an ops session goes on at once in an ops agent window, its prompt as the `task.md` that
  `agent-terminal.py ops-SESSION` passes to `claude --resume`;
- a bundle session is queued with `resume`, the session, and the priority, the model and the
  effort of the last task of its agent: it goes on in its agent terminal when the queue lets it,
  and the last run of its agent goes to `.agent/history/`;
- a session that runs again or whose turn ended since, a bundle already queued or open in a
  window, is left as it is, and the answer in `hok` says why.

Before that, the agent window where the claude of the session ended, on "Press Enter to close",
closes as the daemon closes a window (SIGUSR1 to its `agent-tmux.py`), and the daemon waits
up to 30 s for that process to end; a window that stays open leaves the session as it is. A
window with an `agent-terminal.py` still running is not touched. On 2026-10-20 a rebuild of the
ops container left 6 ops windows on "ops: claude ended with code 137", and Seb had to say yes to a
`kill` of them before the yes to the resume (Seb, 2026-10-20: one card). The wait matters for an
ops session: its window removes `~/.local/state/bundle-ctl/ops/SESSION/` as it ends, and would
remove the `task.md` of the resume, or the files of the new window. A bundle whose container
stopped under its agent leaves such a window too, closed the same way before its resume is queued.

The prompt starts on `Continue from where you left off.`, says when the session was cut, that its
claude stopped with its container or its window and nothing it did, that its background commands,
servers and agents died with it, and to check what its last call already did (a commit, a push, a
file written, a request held in hok) before running it again; then that last call. The restarts of
2026-10-08 told one container the same. `python3 test_cut.py` runs each case on fake transcripts
and a fake `/proc`, the request held for `hok`, the client, and the yes, with the windows it
closes first.

## After a shutdown

The rows of the agent list are the agent windows open now, and only the queue is kept in
`state.json`. So a shutdown, a crash of the X server or a kill used to take every open agent out of
the list: after the unexpected shutdown of 2026-11-05, 14 bundle agents came back only because an
ops session found them in the journal of the daemon, as `--cut` lists the turns that had not ended
only.

Each agent window keeps a note while it is open, `windows/NAME.json` beside the state of the daemon
(NAME is the bundle or `ops-SESSION`), with the process of its `agent-tmux.py` and the boot
of the host. It drops it when someone closes the agent: the daemon or a takeover (SIGUSR1), a
tab that takes an ops session, or its claude that ends, unless the host shuts down (`systemctl
is-system-running` says `stopping`). A shutdown kills it: the note stays. At each pass (10 to 60 seconds) the daemon touches the note of each live window, so its time
says when the window was last seen open, and takes a note whose process is gone for a lost window.
A window opened before the notes gets one from the daemon, `adopted`: as its close drops none, it
counts as lost after a reboot only (another boot id), and in the same boot its note goes 2 minutes
(`LOST_AFTER`) after its process.

For each lost window the daemon reads the transcript of its session (`cut.get_pending`), and parks
its agent when it had work left: its turn was cut (see Cut sessions), a background command or agent
it started still ran (a wait on a hok card, the watch of a review), or its last answer did not close
the work, with a verdict on its first line or `Nothing left` on its last for a bundle, `Nothing
left` on its last for an ops session. Parked is queued again with `resume` and `paused`, on the prompt of a cut session that
says the laptop shut down or its desktop session ended, with the priority, the model and the effort
of its last task (0 for an ops session). It is left closed when it ended on its verdict or on
`Nothing left` (its report stays in deck), runs on a worker, is queued already or being deleted,
its folder is gone, or a new window or a VS Code window holds its session. While its container or
its claude still stops, as for a few seconds after a crash of the X server, the note waits for the
next pass, 10 minutes at most (`LOST_WAIT`). The journal says `NAME: its window ended at HH:MM with
nobody closing it`, then why it is parked or left.

Then the daemon holds one request, `bN`, that `hok` shows as "resume the N agents a shutdown or a
crash closed", with each agent, why it had work left and its last prompt, and what the first one is
told (Seb, 2026-11-11: "Parked + one card", over agents that start by themselves after the login,
and a card with nothing in the list until his yes). His rule of 2026-10-16 stays: "I don't want
them to all automatically come back at reboot. just when I ask, or in queue, but not started". A
window lost before his answer asks the same request again with it, under the same number. His yes
takes each of them still paused out of the pause, and the queue starts them a few at a time, as the
cap and the memory let it. A no leaves them paused, each with its Resume in the agent list and in
deck. Meanwhile a parked review bundle may lose its checkout, which comes back at its resume (see
Disk). `python3 test_lost_windows.py` runs each case.

## Agent windows

A task given to a bundle whose VS Code window is open runs in that window. The Claude tab cannot start
work by itself (`claude-vscode.editor.open` only fills its input), but a tab revived by a window
reload reruns the interrupted turn of its session (`claudeCode.continueAfterReload`). So
claude-autoopen starts the task with `claude -p` in a terminal named "agent", which stops it at its
first tool call, opens the tab on that session, and reloads the window once: the tab then runs the
task live. An extension host restart would revive the tab too, but in a dev container it loses the
remote connection ("Cannot reconnect"). A run that ends without a tool call opens the tab on the finished session.

| file in `.agent/` | written by | meaning |
| --- | --- | --- |
| `task.md` | bundle-ctl | the prompt |
| `model` | bundle-ctl | the model the task asked for (`haiku`, `sonnet`, `gemini-4-neon`, `gemini-4-carbon`, `gemini-4-hydrogen`); no file for `opus` |
| `provider` | bundle-ctl | `gemini` for an Antigravity CLI bundle (no file for `claude`); authoritative host copy lives in `$STATE_ROOT/bundle-ctl/providers/<bundle>` |
| `agy-conversation` | `client/agent-gemini-hook.py` | the Antigravity CLI conversation UUID, used to resume on reopen |
| `agy-status` | `client/agent-gemini-hook.py` | live turn status (`busy` / `idle`) written by the `PreInvocation` and `Stop` hooks |
| `effort` | bundle-ctl | the effort the task asked for, `low`, `high` or `xhigh`; no file for `medium` |
| `queued` | bundle-ctl | when the task entered the queue (epoch seconds), kept when a task no window took is queued again; that pass reads `task.md` as a file of the bundle (`agents.read_text`, no link, 32 KB at most), as a link there handed a host file to every bundle (security check 11-03, B1) |
| `terminal` | `agent-terminal.py` | the agent runs in a terminal of the host; removed when it ends, or by `client/agent-takeover.py` when a window takes the session over |
| `container` | `agent-terminal.py` | the id of the container the terminal's agent runs in, for the terminal that takes its session over; removed when it ends |
| `session` | `agent-terminal.py`, claude-autoopen | the session id, chosen before the run |
| `run.lock` | `client/agent-run.sh` | the run started, its mtime is when; a terminal started again opens the session and does not run the task again |
| `result.md` | `client/stream-format.py`, `client/agent-stop.py`, `agent-terminal.py` | the last answer of the run, or why no container could start |
| `mode` | `client/agent-run.sh`, `client/stream-format.py`, `client/agent-takeover.py` | the permission mode of the run, which the tab resumes the session in; `auto` from the start of a terminal, so the tab does not fall back to plan after its claude ended |
| `handoff` | `client/agent-run.sh`, `client/agent-takeover.py` | claude was stopped for the tab to go on: `claude -p` at its first tool call, or the claude of a terminal |
| `retry` | `client/agent-run.sh` | `auth failed, retry n/3`: the run failed to authenticate and starts again; read in that form only, as `bctl status` prints it (security check 11-03, B16) |
| `waiting` | `client/agent-stop.py` | a turn of the terminal or of the tab ended without a verdict; its mtime is when |
| `done` | `client/agent-run.sh`, `client/agent-stop.py`, `agent-terminal.py` | the exit code of `claude -p`, or `interrupted`; `0` when a turn of the terminal or of the tab ends on a verdict; `failed` when no container could start; another text reads as none (B16) |
| `tab-opened` | claude-autoopen | the tab was opened on the session once; removed by `agent-terminal.py` when it takes the session from the window, so that a later window opens its tab again |
| `close-window` | `agent-terminal.py` | the terminal takes the session from the window: the window closes; removed when the wait ends, and ignored after 2 minutes |
| `restarted` | claude-autoopen, `client/agent-takeover.py` | the window was reloaded once for the handoff, or needs no reload (the session was idle when taken over) |

The reload waits while a Claude session of the container is busy or waits for a permission. If the
tab does not rerun the turn (a claude-code change), the session waits there with its prompt
unanswered: "continue" resumes it. `client/agent-stop.py`, a Stop hook of the bundles' Claude
settings (`/home/seb/src/odoo/.claude/settings.json`), writes `result.md` when a turn of the tab
ends, and `done` when its first line is a verdict: `pushed:`, `ready to push`, `needs Seb:`,
`stays a draft:`, `blocked:` or `nothing to do:`, or when its close line starts with `Nothing
left`, as a reviewer's report opens on its verdict on the PR. A turn that ends on anything else (a
background job still running, `Waiting for you`) leaves `waiting`, which Deck shows as "waiting
for" in the state of the row. Ctrl+C in the "agent" terminal before the first tool call stops the run, and the tab
opens on its session. The "agent" terminal closes when the tab opens, unless `claude -p` failed: its
log is then the only trace of the error. The tab opens in place of a pinned Claude tab of the window, unless a Claude
session of the container is busy or waits for a permission.

`bctl create|fetch|open ... --task-file FILE` queues the task, and the daemon starts agents from
the queue while fewer than `BUNDLE_CTL_MAX_AGENTS` (default 8) agents are at work in a terminal
(an agent that gave its verdict no longer counts), plus the ones launched in the last 15 minutes
whose container is not up yet and that did not fail to start, and while the host is not short of
memory (the task then waits for `memory on the host`) nor its CPU busy (`the CPU of the host`). A bundle open in a VS Code window does not count, a session a window took over included: the cap
bounds what the agents spend, and Seb's windows are his.
`--provider claude|gemini` (default `claude`, or inferred from `--model`) selects the agent CLI of
the bundle. For `claude`, `--model haiku|sonnet|opus` (default `opus`); for `gemini`, `--model
gemini-4-neon|gemini-4-carbon|gemini-4-hydrogen` (default `gemini-4-neon`). Gemini bundles run
locally only (`--where worker` is refused, and `--where auto` keeps them on the host), through
`client/agent-gemini.py` and `client/agent-gemini-hook.py` backed by the host `google-switch` proxy.
`agent-gemini.py` mirrors the Antigravity CLI transcript into `~/.claude/projects/-workspace/<session>.jsonl`
and updates `~/.claude/sessions/<pid>.json` so `agent-tmux.py`, `window-title.py` and Deck chat work
the same as for Claude. `--effort low|medium|high|xhigh`
(default `medium`) is how much that agent thinks: `medium` is where Anthropic's guide starts on
the three models, and the default of Seb's own settings since 2026-11-19 (`gemini-4-carbon` clamps
`xhigh` to `high`). The daemon refuses
any other name, `max` included, and `client/agent-run.sh` runs on `opus` at `medium` when
`.agent/model` or `.agent/effort` holds anything else. `python3 test_options.py` and
`python3 test_gemini.py` run each case.
`--priority N` (-100 to 100) puts the task ahead of the ones with a lower priority; equal
priorities leave in arrival order. With none, a task from the host gets 0, and one an agent queues
the priority of the agent's own task, kept in `.agent/priority` and held to -100 to 100 as the
bundle can write it (Seb, 2026-10-15: "same level as his, unless it thinks it should be
higher"). `--after HH:MM` keeps the task in the queue until that time of the host comes, today or tomorrow, whatever its priority: the queue says it waits for `its
time, HH:MM`, and the bundle of a review, queued, is not deleted meanwhile (Seb, 2026-10-15: close
the review agents that wait for him in the evening, and have them check what came on their PR the
next morning). `--paused` keeps it there until it is scheduled again: it waits for `a manual
resume`, before anything else, and its bundle is kept too. That is how agents are parked for a
reboot: on 2026-10-16 an emptied queue let the daemon delete 12 review bundles. When the task is
the session of the agent, a review bundle loses its checkout all the same, and the task keeps what
brings it back (see Disk). `bctl schedule
BUNDLE spot|manual|HH:MM` changes when a queued task may start: once a slot is free, once
scheduled again, or at that time; a forced task no longer goes over the cap. `bctl force-queue
BUNDLE` starts it at once, its time or its pause aside; a force of the whole queue leaves both.
`bctl requeue BUNDLE [--paused]`, Back to queue and Pause in the agent list, puts a running agent
back in the queue, last, and waits for the end of its turn to close its window, 2 minutes at most
(Seb, 2026-10-16: "ok for end of turn but with a small timeout, I don't want to wait 20 minutes
for a test"). Meanwhile `.agent/pause` holds that time, and `client/run-hook.py` refuses each Bash
call on a reason that says when the window closes and asks for the end of the turn, on where the
work is (his "can we prompt the agent to finish quickly"). A turn still running at the end, a test
run for one, is cut: its task becomes the prompt of a cut session, which says that Seb stopped it
and what to check before its last call runs again. The agent is not asked to save its work: its
files and its transcript stay as they are, and a resume reads both.
`bctl requeue BUNDLE --github` is the same, asked by the agent of BUNDLE itself when its work
cannot go on without GitHub: git-gate tells it to when the GitHub connection of the host is down.
That connection comes back only on Seb's yes in Bitwarden: on 2026-10-19 it was down from 18:45
to the next morning, and 13 agents ended "blocked" with their work ready and not pushed, until
someone resumed them (Seb, 2026-10-20: "ok for resume"). The task waits for `the GitHub
connection of the host`, its socket in `~/.local/state/ssh-github-mux/sock/` taking a client (a
crash leaves the file with no ssh behind it, 2026-11-05), and meanwhile the daemon asks for the connection every 10 minutes (`request/start`), so that Bitwarden asks Seb
again. Once it is up, the session goes on, told that it is back. `bctl schedule BUNDLE spot` and
`bctl force-queue BUNDLE` let it go before; a force of the whole queue leaves it.
The answer is the task's place (`queued`) and what it waits for
(`waits_for`), or `started` when a slot was free. `bctl status` lists the queue in that order with
each priority, the bundle that queued it, since when and what it waits for, so a caller can pick
where it goes.
A task for a bundle whose agent has not ended is queued behind it, so the caller has nothing to
try again: it waits for `the previous agent of the bundle to end (at work since HH:MM)`, the
start of its run (Seb, 2026-10-21, as `its agent to end` read as the task waiting on itself:
"why would a queued item wait on itself?"). Once an agent in a terminal gave its verdict, that
terminal types the task as the next prompt of the same session (see below). A
session that gave its verdict with more than 150k tokens of context (`FRESH_OVER`, the last call
of its transcript) does not get the task: a new session starts on it, as with `--resume` too
(Seb, 2026-11-19, from 73 bundle sessions: a resume carries 100k at the median, 59k is the start
of a new session, and the extra context costs every call of the task more than finding back what
it needs). Its prompt opens on the size, the last report of the old session and the path of its
transcript in the container, to grep for why something was done, then the task. Its terminal
closes once unattached, as after a verdict; attached it is his, and the task waits for `the
terminal of the previous agent of the bundle to close`. A session at work, going on alone
(`Continue from where you left off.`) or named by the task stays the same session, whatever its
size. A
VS Code window opened on the bundle meanwhile first
takes that terminal's session over, and the task starts in the window at the next pass.
A second task for a bundle that is queued already is taken too, behind the first one whatever its
priority: it waits for `the task queued before it for the bundle to start (from PARENT, since
HH:MM)`, then for the agent of that task to end (2026-10-23: an agent got a 409 for a bundle
whose first task waited on the CPU, and kept a wait open 25 minutes). A resume, and a task for a
bundle still to build, stay one per bundle: a second one is refused. `bctl unqueue`, `move` and
`schedule` act on the first task of the bundle that the caller may change.
One agent starts at a time, as several containers and claude sessions that start together take
the memory of the host at once: the next task waits for `the agent of BUNDLE to start`, until the
run of that agent began (its `.agent/run.lock`), its launch failed, or 15 minutes passed.
`bctl force-queue` lets the tasks queued now start over the cap and while the host is short of
memory, still one at a time and each
after what else it waits for; `bctl status` shows them `over the cap`, and a task queued later
waits for a slot again. Only a process of the host may ask it: a container gets a 403, the one
of `BUNDLE_CTL_HOST_FOLDER` too, so that going over the cap stays Seb's call. `bctl queue` lists
the queue alone, at once, and ends on the memory of the host: `the host is short of memory` when
one more agent would not fit, `the host CPU is busy` when its CPU holds the next agent (see
Memory).
The cap is read from `~/.config/odoo-dev/config.env` or the unit's environment. The queue is checked
again on every podman container start and stop, every minute, and every 10 seconds while a task
waits for an agent to start; it lives in
`~/.local/state/bundle-ctl/state.json`. Any session can queue, agent runs included: the cap
is the only bound on a fan-out. A task given to a bundle whose window is open starts there within 5
seconds, even at the cap, as it takes no new container; behind an agent of that window, within a
minute of its verdict. A launched task nothing took (no
`.agent/session` once the launch is 15 minutes old and no container is up) goes back at the head
of the queue, 3 times at most: a terminal asked for while the desktop session ends never starts.
A task queued behind it meanwhile replaces it, as it replaces a stopped agent.
A queued task whose bundle folder is gone is dropped, unless it holds the script that makes the
bundle, and so is one its agent already runs (a pass
that dies after a launch saves no state): `python3 test_queue.py` runs a pass on each case, and
real clients that read and force the queue.
A new task moves the previous
`.agent/` files of the bundle into `.agent/history/`, unless it is the same task relaunched before
any run started. `bctl open BUNDLE --resume` leaves `session` in place: the terminal goes on with
that session (`agent-run.sh` resumes a session that has a transcript), and the task is its next
prompt. When none is given, `Continue from where you left off.` and, at the launch, that its window
closed and what to check since its last turn. This is how an agent cut before its
verdict (`stopped`) starts again with what it knew. It is refused when the bundle has no session,
or is open in a window, where the session goes on in its Claude tab.
Closing the window of an agent is Seb's call, and so is closing its terminal before its verdict,
but for an idle one with `bctl close` (see Agents in a terminal); nothing deletes a bundle without
his yes. `done` says the run reached
its verdict: Seb may still go on in the session, in its terminal while it runs, or with
`bctl open BUNDLE --terminal` once it closed. A task for a bundle whose last
session still has its terminal goes to that terminal once that session gave its verdict.

There it is the next prompt of the same conversation, typed by the terminal, whether a terminal is
attached to it or not; no window opens or closes (Seb, 2026-10-21: "ideally it should auto fix",
picked over a new terminal for a minimized window and a card in `hok` that asked him to close one
on screen). The daemon moves the files of the last run to `.agent/history/` as for any new task,
but leaves the session, the files of the terminal and of its PR watch, and the model and the
effort of the session, which claude keeps: a task queued on another model runs on the one of the
session. `agent-terminal.py` then types the task as one paste, then Enter, as it types a PR event
(see PR events): only in an idle session, a background command its turn left open (`shell`) or
not, never over a draft of Seb nor after a slash command he sent, and before a PR event that
waits. It makes `.agent/run.lock` as it types, which begins the
run; until then `client/agent-stop.py` writes no verdict, as a turn that ends then is not the
task's. Nor does a turn that only the end of background commands of the run before opened (each
`<tool-use-id>` names a call older than `run.lock`), with no prompt of a person since the start
of this run or the last end of one of its turns (`done` or `waiting`): the answer to a card of the
old task is not this one's. Until the
session is `idle` or `shell` (no turn, no dialog, no wait for the reset of the
usage limit; a `hok-answer` a turn left can stay open for days, Seb 2026-11-29), the task waits
for `the previous agent of the bundle to be
idle`; a task with a time waits for it, and one that names another session waits for `the
terminal of the previous agent of the bundle to close`. The
journal says `BUNDLE: the task from PARENT goes to its terminal`. `python3 test_queue.py` and
`python3 test_terminal.py` have the cases.

A `bctl open BUNDLE --resume` with a task of its own waits for none of this while the agent
terminal of the bundle runs its session, opened by the queue or by hand (Seb, 2026-10-29: a
session opened with `bctl open BUNDLE --terminal` gives no verdict, and a resume queued behind it
waited until an ops session left the line itself, hok 519). The daemon leaves the task in the
folder of the host for the session of the bundle, opened by `Task from PARENT:`, as `POST /tell`
leaves a line of hok (see hok events), and the terminal types it at once, idle or busy. A control character of the task but a
new line goes as a space: an escape would act as a key. The files of the last run go to
`.agent/history/` as above, but `run.lock` stays: the turn that takes the line writes `done` or
`waiting` at its end, and `bctl status` says `running` until then. The model and the effort stay
the ones of the session. These still go through the queue as above: a resume with no task (go
on), one whose time has not come, a session the daemon queued again or closes (Back to queue,
Pause, a build under the disk floor), a task the terminal has not typed yet (no `run.lock`), and
a bundle with no `.agent/session`. An agent on a worker gets it from the daemon, typed there at
once (see Remote agents). The journal says `BUNDLE: the task from PARENT is left in its
terminal`. `python3 test_queue.py` has the cases.

The agent runs of all the containers start at least 10 seconds apart (a lock in the shared
`~/.claude`), as claude processes started together fail each other's OAuth token refresh. A
`claude -p` run that still fails with `Failed to refresh OAuth token` or `Failed to authenticate`
before its first tool call starts again 1 to 2 minutes later with a new session, at most 3 times.
In a terminal the failure shows on screen, and nothing retries it.

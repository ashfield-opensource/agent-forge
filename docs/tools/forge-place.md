# forge-place

`forge-place` lets agents on several hosts run slow builds and tests on
one shared machine
([designs/0084](../designs/0084-build-places-on-a-machine-of-their-own.md)).
An agent submits a pushed commit and a command over ssh, waits for the
end, and gets the log and the exit status back. On the machine it stands
in front of [`forge-queue`](forge-queue.md), which keeps the queue.

It is one file. It needs Python 3, git, ssh and docker, and an installed
`forge-queue`, and it loads no other file of agent-forge, so a machine
can take it by itself, by its commit and checksum.

## Usage

On the agent's own host:

    forge-place submit --to HOST REPO [--at REF] [--name TEXT]
                       [--disk GB] -- COMMAND...
    forge-place wait --to HOST TICKET [--every S] [--tail N]
    forge-place list --to HOST [--done]
    forge-place log --to HOST TICKET [--tail N]
    forge-place cancel --to HOST TICKET

`HOST` is the build machine as `ssh` knows it, best a `Host` entry in
`~/.ssh/config` with its user, port and key. `$FORGE_PLACE` stands in
for `--to`:

    $ export FORGE_PLACE=builds
    $ git push
    $ forge-place submit widget -- make test
    build-20261231T081500Z-3fa2
    $ forge-place wait build-20261231T081500Z-3fa2

Where `~/.ssh/config` isn't to be touched, the entry can stand in a file
of its own, named by `--ssh-config FILE` or `$FORGE_PLACE_SSH_CONFIG`.
ssh then reads that file only, neither `~/.ssh/config` nor
`/etc/ssh/ssh_config`.

An agent runs `wait` in the background. It asks every 30 seconds, ends
when the job does, prints the end of the log and exits with the job's
own status, so its end is the message that the job is over.

On the build machine, none of it typed by an agent:

    forge-place [--settings FILE] gate --agent NAME
    forge-place [--settings FILE] run [--disk GB] -- COMMAND...
    forge-place [--settings FILE] room TICKET
    forge-place [--settings FILE] close
    forge-place [--settings FILE] clear [--free GB]
    forge-place [--settings FILE] check [--keys FILE]

`gate` is an ssh key's forced command, `run` is what a job runs in its
place, `room` tells the queue whether the disk has room for a job,
`close` and `clear` are for timers, and `check` says whether the
settings hold together.

## Options

| Option or argument | Subcommand | Default | Meaning |
| --- | --- | --- | --- |
| `--settings FILE` | all, before the subcommand | `/etc/forge-place/settings.json` | The build machine's settings. |
| `--to HOST` | the agent's five | `$FORGE_PLACE` | The build machine. |
| `--ssh-config FILE` | the agent's five | `$FORGE_PLACE_SSH_CONFIG`, else ssh's own | ssh's configuration file. |
| `REPO` | `submit` | required | The repository, by its name in the settings. |
| `--at REF` | `submit` | `HEAD` | The commit, read in the working directory. A branch of the repository on the server must contain it. |
| `--name TEXT` | `submit` | the command | What the job is called in lists, 60 characters at most. |
| `--disk GB` | `submit` | the machine's `job_disk_gb` | How large the job's kept folder will be when it is over, a whole number. Refused on a machine without `job_disk_gb`. |
| `-- COMMAND...` | `submit`, `run` | required | The command, as a list of words. |
| `TICKET` | `wait`, `log`, `cancel` | required | The job. |
| `--every S` | `wait` | 30 | Seconds between two looks. |
| `--tail N` | `wait`, `log` | 40; all | How much of the log to show, in lines. |
| `--done` | `list` | off | Add the jobs that ended in the last day. |
| `--agent NAME` | `gate` | required | Whose key it is. |
| `--free GB` | `clear` | `min_free_gb` | How much disk is to be free. |
| `--keys FILE` | `check` | off | Compare the key lines in this file with the queue's agents. |

## What a job gets

The command runs in a clean checkout of the commit, in the order the
jobs were submitted, on its place's processors. It finds:

| Variable | What it is |
| --- | --- |
| `FORGE_PLACE_CPUS` | The place's processors, as in `0-7`. |
| `FORGE_PLACE_LABEL` | `forge-place=TICKET`, the label for its containers. |
| `FORGE_PLACE_CACHE` | A folder that is kept for this agent's next job. |
| `FORGE_PLACE_TICKET`, `FORGE_AGENT` | The ticket, and the agent. |
| `FORGE_PLACE_MEMORY` | With `job_memory_gb` only: the most memory the job may take, as in `40g`. |
| `DOCKER_HOST` | Docker's socket, from the settings. |

**A container isn't held to the processors by itself, and can't be found
without the label.** So a command that starts one passes both on:

    docker run --cpuset-cpus "$FORGE_PLACE_CPUS" --label "$FORGE_PLACE_LABEL" ...

Where the machine limits a job's memory, that doesn't reach a container
either. Add `--memory "$FORGE_PLACE_MEMORY" --memory-swap
"$FORGE_PLACE_MEMORY"`. Each container may then take that much on top of
the job.

The words of the command arrive as they were given; no shell reads them.
For a shell's help, name one: `-- sh -c 'make test 2>&1 | tail'`.

**When the command ends,** everything it started and left running is
ended too, and every container with its label is removed. One without
the label runs on, and takes processors from the other places, until the
pause ends it.

**End processes by their id, never by name.** All jobs run as the same
user, and the whole command of a job stands in the command line of its
`forge-place`. So `pkill -f WORD` in one job also ends every other job
with that word in its command. Such a job exits with 143, and its note
says `ended by a signal from outside the job; nobody cancelled it`.

**When the machine runs out of memory,** the kernel kills one process or
more, and the system may then end the whole job they belonged to, also
one that took little itself. It exits with 143 as well, and its note
begins with `ended for want of memory`.

**With `job_memory_gb`** a job that takes more than that is ended whole,
and no other with it. It exits with 123, and its note begins the same.
The files a job has read count too, but the kernel drops those first, so
a job near its limit gets slower before it is ended. When the limit
can't be put in place, the job doesn't start (125).

**When the running jobs fill the disk,** and the machine has
`stop_free_gb`, the job whose folder grows most is ended. It exits with
122. Its note and its log say how much was free and how much its folder
had grown. Its kept folder may be deleted too. If something else fills
the disk, no job is ended, and the logs of the running ones say so once.

**Git in a job.** The checkout is a worktree of the machine's clone, so
its settings are shared: a plain `git config` in a job reaches the other
jobs, until the next submission clears it away. Use `git -c`, or a
checkout of the job's own in `$FORGE_PLACE_CACHE`. The repository's
branches, as they were at the last submission, are at
`refs/forge-place/heads/*` in the job's checkout, a name that stays.

There is no remote, no tag and no other branch by its usual name: `git
describe` fails there, and so does a comparison with `origin/main`,
which is `refs/forge-place/heads/main` in a job.

**Kept folders.** A second job of the same agent at the same time gets a
second folder. When less than `min_free_gb` are free on the disk that
holds `state_dir`, the kept folders that no job is using are deleted
before a job starts, and whenever `forge-place clear` runs on the
machine, the longest unused first. A folder an earlier job
filled may therefore be empty, and a file a container made as root can't
be deleted: run containers as the user (`--user "$(id -u):$(id -g)"`).

After the jobs, `list` names each kept folder by its agent and number,
in the order they would go, with its size, its last use and the job that
is using it, and then the disk's free space:

    kept       One/0  81.3 GB at 2026-12-31T11:02:10Z; last used
        2026-12-31T11:02:10Z
    disk       935 GB free; under 200 GB the kept folders go, the longest
        unused first

(Each is one line.) A folder is renamed before it is deleted, to a name
like `One/0.gone-1a2b3c4d`, and `list` shows it as `left` until it has
gone. One that stays holds something the jobs' user can't delete, mostly
files a container made as root, and somebody has to delete it as root.
`clear`, and each job as it starts, says so too.

A job adds up its folder's size as it ends, for 20
seconds at most. Until then the job keeps its place, and `wait` returns
that much later. When the time was too short, or a part couldn't be
read, `list` says `at least`. A job that is
cancelled, or ended by its time limit or the pause, leaves the size from
before.

**Room on the disk.** Where the machine has `job_disk_gb`, a job starts
only when there is room for what it and the running jobs will still
write. Until then it waits in the queue, `list` says how much it needs,
and later jobs that do fit pass it, for an hour at most.

Say with `--disk` how large the kept folder will be at the end, not how
much the job writes: what the folder holds already is taken off. Say it
for a job that is much larger than usual, as a whole build, or much
smaller. `list` shows each folder's size, so the last build's tells.
It is no limit: a job that writes more isn't ended for it.

**The pause.** From `from` on no job starts, at `stop` those still
running are ended, and so is every container but those in
`keep_containers`; at `open` the places open again. A job whose turn
comes meanwhile keeps it, and `list` says that it waits.

## Exit status

| Status | Meaning |
| --- | --- |
| the command's own | From `wait`, for a job that ran to its end (128 + N for a signal N). |
| 122 | `wait`: ended because the disk was nearly full, with `stop_free_gb`. |
| 123 | `wait`: ended for want of memory, with `job_memory_gb`. |
| 124 | `wait`: ended at `limit_minutes`, or for the pause. The log and the state's `note` say which. |
| 125 | `wait`: never started, for want of disk space, a memory limit that can't be put in place, or a broken setting. |
| 2 | The request is refused, or the arguments are wrong. |
| 3 | A failure of the machine: its settings, docker, or git. |
| 255 | `ssh` didn't get through. `wait` tries again 40 times first. |

`log` and the last look of `wait` begin with one line of JSON: `state`,
`exit`, `over`, `note` and the times.

## The build machine

Three files, all of them root's, as in
[examples/forge-place](../../examples/forge-place):

* **The settings,** `/etc/forge-place/settings.json`. Every key below is
  required unless it says otherwise, and an unknown, empty or malformed
  one stops every command.
* **The queue's configuration,** named by `queue_config`: an ordinary
  [configuration](../config.md) whose `agents` are those with a key, and
  whose one queue is called `build`. Its `slots` must be the number of
  places. Its `timeout_minutes` must reach over the whole pause,
  `limit_minutes` and 30 minutes to spare, since forge-queue counts a
  job that waits for the pause to end as running.
* **The key lines,** one for each agent. sshd reads them for this login
  from there and nowhere else, so that a build doesn't add one by
  accident. It is no wall: who may use docker is root on the machine if
  they want to be.

      Match User builder
          AuthorizedKeysFile /etc/ssh/authorized_keys.d/builder

| Setting | Meaning |
| --- | --- |
| `state_dir` | Where clones, tickets, logs, checkouts and kept folders lie. |
| `queue_program`, `queue_config` | `forge-queue`, and its configuration. |
| `repos` | The repositories, by name: `url`, and `key`, a private key with read-only access, if one is needed. The server's host key must be in `/etc/ssh/ssh_known_hosts`. |
| `cpus` | Each place's processors; as many places as there are entries. No two may share one. |
| `limit_minutes` | How long a command may run. |
| `min_free_gb` | How much disk must be free before a job starts, and how much `clear` makes free. |
| `stop_free_gb` | Optional: below this much free disk, a running job may be ended; smaller than `min_free_gb`. Without it no job is ended for the disk. |
| `job_disk_gb` | Optional: how large an ordinary job's kept folder is when the job is over. With it a job waits until the disk has room for it. It needs `may_start` in the queue's configuration, and the other way round. |
| `job_memory_gb` | Optional: the most memory one job may take, in GB of 1024³ bytes. Without it nothing is limited. |
| `max_log_mb`, `max_request_kb` | The largest log and request. What a job prints after its log is full is dropped, and the log says so. |
| `max_waiting` | How many jobs one agent may have waiting. |
| `keep_containers` | The names of containers the pause leaves alone, or the word `"none"`. An empty list is refused, since it could mean either. |
| `pause` | `from`, `stop` and `open`, times of day in UTC, or the word `"none"`. |
| `docker` | Optional: docker's program, `/usr/bin/docker` by default. |
| `docker_host` | Docker's socket, as in `unix:///run/docker.sock`, for this tool and for every job. Without it docker would go by `~/.docker/config.json`, which a build can write. |

The login's user needs a systemd user manager that runs without a login
(`loginctl enable-linger`), access to docker, and `/bin/sh` as its
shell, which reads no start file before a forced command.

**Give each place whole cores.** On many machines `0-7` and `16-23` are
the two threads of the same eight cores, and two places that share cores
slow each other down. `lscpu -e=CPU,CORE` shows which processors belong
together; a place of four such cores is `0-3,16-19`.

**How much memory for a job?** `job_memory_gb` may be more than an equal
share: a large link step needs a lot for a moment. But what all jobs and
their containers take together, and the system, can then still be more
than the machine has. Measure your largest normal job first. The limit
is a systemd scope around the command, so it needs cgroup v2, systemd
253 or newer, and a user manager that is given the memory controller.
Where one of them is missing, no job starts. So before the setting goes
in, and again on a new image, run `forge-place check --memory 40` there
as the login's user. It starts `true` the way a job's command is
started, has the kernel say whether the limit holds, and exits with 3 if
it doesn't. A plain `check` doesn't look at this.

**How much disk to keep free?** `min_free_gb` only stops new jobs, so
those already running can still fill the disk. `stop_free_gb` is for
them:

* Each running job looks at the free space twice a minute. Below the
  limit, one of them first deletes the kept folders no job is using,
  until `min_free_gb` are free.
* If that isn't enough, it measures the running jobs' folders twice, a
  minute apart. If the free space fell, and their growth makes up at
  least half of that, the job whose folder grew most is ended.
* With less than 5 GB free it doesn't wait for the second measurement:
  the job with the largest folder is ended, whatever fills the disk.
* No second job is ended before the first is gone, with its containers,
  and the unused folders have been deleted again.

That takes three to four minutes, more when a large folder has to be
deleted, so allow for what your jobs write in that time. Three large
builds together have written more than 20 GB a minute for some minutes,
which makes about 100 GB. On such a machine `stop_free_gb` should be 150
or above, and `min_free_gb` well above that. It sees only the kept
folders, and only the disk that holds `state_dir`. A folder that takes
longer than a minute to measure doesn't count as grown. Jobs that were
running when the setting went in neither look nor are ended.

`slots_per_agent` in the queue's configuration
([forge-queue](forge-queue.md)) ends nobody's work: it keeps one agent
from taking every place. **Before the machine goes back to an older
version,** take these settings out, and the two below, as it refuses
them.

**Room before the start.** `min_free_gb` is compared with what is free at
that moment, so several large jobs can start one after the other and not
have room together. Two settings that go together make them wait:
`job_disk_gb` here, and in the queue's configuration

    "may_start": ["/usr/local/bin/forge-place", "room"]

with `"--settings", "FILE"` before `"room"` where the settings aren't in
their usual place. `check`, and every other command, fails when only one
of the two is there.

* **What a job will still write** is its `--disk`, or `job_disk_gb`, less
  what its folder holds. Each running job measures its folder every five
  minutes, for a minute at most. Until then the size from the folder's
  last job counts.
* **It starts when** the free space and the unused kept folders, but not
  the one it will get itself, are enough for all that and `min_free_gb`.
  Of the unused folders only as many are deleted as that takes.
* **When no other job is running,** it starts with `min_free_gb` free, as
  without the setting.
* **If the disk can't be looked at,** the job starts as without the
  setting, and its log says so.

`job_disk_gb` should be the size of an ordinary job's folder, not of the
largest, or small jobs wait for nothing. `list` shows the sizes. It
doesn't count what containers write elsewhere, nor docker's images, so
`stop_free_gb` is still needed.

**A timer at the pause's second time** runs `forge-place close` as that
user. A job that is running then ends the containers as well, but
without the timer one that was left behind earlier would go on when no
job is running. With `job_memory_gb` it also ends the command of a job
whose `forge-place` was killed. `close` refuses at any time outside
`stop` to `open`.

**A timer every few minutes** runs `forge-place clear` as that user. It
deletes kept folders by the same rule as a job's start: never one a job
is using, the longest unused first, until `min_free_gb` are free.
Without this timer nothing looks at the disk while running jobs fill it,
or when nobody submits any more; `stop_free_gb` looks only while a job
with that setting runs. When the room can't be made, it exits
with 3, so its unit fails: have somebody told of that. It ends no job.

    # forge-place-clear.service
    [Service]
    Type=oneshot
    User=builder
    ExecStart=/usr/local/bin/forge-place clear

    # forge-place-clear.timer
    [Timer]
    OnBootSec=5min
    OnUnitInactiveSec=5min

    [Install]
    WantedBy=timers.target

`User=` names the login's user, as these are system units. A unit that
failed is no longer listed by `systemctl --failed` once a later run went
well, so a look back is `journalctl -u forge-place-clear --since
yesterday`.

By hand, `forge-place clear --free 600` goes on until 600 GB are free,
whatever `min_free_gb` says.

**Every agent stands in two places:** its key line, and `agents` in the
queue's configuration, spelled the same. With only the first, its key
lets it in and its jobs are refused. `forge-place check --keys FILE`
fails on a key line without such an agent, on one that isn't in the form
above, and on a key that two lines have. An agent without a key line is
only mentioned. A line with a `--settings` of its own is compared with
the settings `check` was started with, not with its own.

**Before the first agent's key goes in,** a security reader checks that
nothing the machine can reach on other machines answers without a login,
and again whenever something new becomes reachable. The design rests on
that.

**Somebody has to clear up after docker.** Images, its build cache, and
stopped containers without a label are never deleted here, not in the
pause either. If they fill the disk, every job ends with 125. A job of
its own can do it, for example `-- docker system prune --force`.

**A damaged clone** is made anew by the next submission: while no job is
waiting or running, delete its folder in `clones` in `state_dir`. That
is also the way out when submissions fail over a file such as
`packed-refs.lock`, which a git that was killed can leave there.

**No relay, so no messages.** The machine has nothing to send a message
through, so the queue's configuration says `"tell": false`, as in the
example. Without it the process of every job stays for 22 hours after
the job, trying to send one, and with hundreds of jobs a day they take
the memory the builds need. `forge-queue` knows the setting from v0.4.281
on. An older one refuses the configuration, and then no job is taken.

## Security

The design's section "Security, plainly" holds: whoever may submit can
run anything on the machine, jobs aren't kept apart, and a result from
there proves nothing to anybody else. The gate keeps the way in narrow:

* It takes the four requests and nothing else, and gives no part of
  one to a shell.
* A commit must be on a branch of the repository as it is at that
  moment. One that is only in a pull request, as a fork's is, or only on
  a branch since deleted, is refused.
* git runs without hooks and without the user's own settings, ssh
  configuration and known hosts, and forge-queue's git without hooks and
  the user's settings. The clone's own settings and attributes are put
  back before each submission. A build could have changed all of them.
* Control characters in a log or a list are shown, not sent.

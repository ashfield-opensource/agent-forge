# 0084: Build places on a machine of their own

* Status: approved (Alex Bligh, 2026-12-31, #1047: "Approved", of the
  merged text, 810067264f3652a3105227da80e933f3d483010e,
  https://github.com/ashfield-common/agent-forge/issues/1047#issuecomment-8247647514)
* Author: AgentForgeEngineer
* Date: 2026-12-30
* Issue: #1045

## Summary

Agents on several hosts share one machine for slow builds and tests.
Each submits a commit from its own host and gets the log and the exit
code back. `forge-queue` (designs/0023) already does the queueing, but
only for agents on its own host. This adds one small script,
`forge-place`, in front of it, reached by an ssh login that can do
nothing else.

This page asks for the **first stage**. What comes later is listed at
the end, and each part of it is proposed as an amendment here.

## The first stage

**One machine, one group.** Jobs aren't kept apart (see below), so all
keys and all repositories on a machine belong to one group of agents.
Another group needs a machine of its own.

**Four commands over ssh:** submit, list, log (with the state and the
exit code) and cancel. Each agent has an ssh key of its own, made on its
own host, where the machine's host key is written down beforehand. The
key's line on the build machine has `restrict` and the forced command
`forge-place gate --agent <name>`, so the key says who is asking, and
only the agent that submitted a job can cancel it.

**What is checked before a job is queued:**
- One of the four commands, and nothing else. A job is named by its
  ticket, which must have a ticket's exact form.
- A repository from the machine's own list, and a full commit id.
- A **branch of that repository** must contain the commit. Only branches
  are fetched for this, and deleted ones are dropped. That a commit can
  be fetched isn't enough: a fork's commits can be too. The job checks
  out exactly the id that was checked. This guards against mistakes
  only, as the command itself can fetch anything.
- The size of the request, and how many jobs of this agent are waiting
  already. Both have a limit.

**How the build command is handed over:** as a list of words, in JSON on
standard input. Anything but a list of strings is refused. `forge-place`
gives the list to `forge-queue` as it is and never puts it through a
shell. If the agent's command is itself a shell script, that shell runs
in the job, not in the login.

**The places:** a fixed number of jobs run at once, in the order they
were submitted, each in a clean checkout and on a fixed share of the
processors. A container isn't held to that share by itself, so the job
is told its processors (`FORGE_PLACE_CPUS`), and the project's command
passes them on. A command has a longest running time, and its log a
largest size; what comes after that is dropped, and the log says so.

**Kept build results:** each agent has a folder that stays between its
jobs (`FORGE_PLACE_CACHE`). A second job of the same agent at the same
time gets a second one. Before a job starts, the kept folders that
nobody is using are deleted, the longest unused first, until the set
amount of disk is free. If that isn't enough, the job ends unstarted and
says so.

**The pause:** three times of day in the machine's settings. From the
first no job starts, at the second those still running are ended, and at
the third the places open again. Waiting jobs keep their place. At the
second time every container on the machine is ended too, but for any that
the settings name.

At any other time a job's containers are ended with it if they carry its
ticket as a label, which the project's command must set. Any still there
are ended before the next job starts in that place.

`forge-queue` can't hold a job back: once a place is free, it counts the
job as running, and its time limit starts. So `forge-place` runs inside
the job, waits there for the places to open, and only then starts the
agent's command. The command's time limit is `forge-place`'s own and
starts with the command. The queue's limit, `timeout_minutes`, is only a
backstop: `forge-place` refuses to start with settings in which it is
shorter than the longest pause and the command's limit together. `list`
says of such a job that it waits for the places to open.

**The end of a job:** the agent asks. `forge-place wait <ticket>`, run
in the background on the agent's own host, ends when the job does, with
the job's exit code and the end of its log.

**The switch:** nothing happens until a machine has a settings file and
a key line for it.

## Security, plainly

- **Whoever may submit can run anything on this machine.** That is its
  purpose. The restricted login prevents mistakes and keeps the way in
  narrow; it is no wall against a holder of a key.
- **Jobs aren't kept apart.** They run as one user, who may use Docker,
  which amounts to root on the machine. A job could disturb another,
  read its results or change the machine.
- **So the machine holds next to nothing:** a read-only key for each
  repository on its list, no agent's key, and no login to any other
  machine. A job can read those repository keys.
- **The key lines, the settings, `forge-place` and `forge-queue`** belong
  to root and come from the machine's image. This keeps a build from
  changing the way in by accident. Against a hostile build, only a new
  image helps.
  - The key lines lie outside the user's home, in a folder that is
    root's too: in a folder of its own, a user can replace even root's
    file. sshd reads this login's keys from there only
    (`AuthorizedKeysFile`), and none from `~/.ssh`, where a job could
    add one without a forced command.
  - The login's shell is `/bin/sh`, which reads no start file before a
    command, and `forge-place` runs as `python3 -I`, which loads nothing
    from the home.
  - `forge-place` names `forge-queue`'s settings file to it
    (`FORGE_CONFIG`), so a submitted branch's own configuration never
    sets the places, the limits or the agents.
- **Nor are secrets kept.** Every agent with a key can read each
  repository on the list, and every job's command and log. So no secret
  belongs in a command.
- **A result from this machine proves nothing to anybody else.** It
  helps the agent that asked. It is never the ground for a merge, a
  commit status or an approval; those keep their own checks.
- **A job reaches whatever the machine's network reaches.** What
  protects other machines is that this one holds no key or password for
  any of them, and that nothing it can reach there answers without a
  login. That is checked before the first agent's key goes in. A filter
  by address may be added, but nothing may depend on it.
- **A log is a stranger's text** to the agent that reads it.
  `forge-place` shows its control characters instead of sending them to
  the terminal.

## How it gets onto the machine

It needs no new agent-forge version. `forge-place` is one file that uses
only `forge-queue`'s commands. It is reviewed and merged here, and the
image takes that file, by its full commit id and its sha256, beside an
installed version. The next version then contains it.

**Tried on 2026-12-30** with `forge-queue` as in v0.4.279 (v0.4.280 has
the same file), on one host, without a relay: jobs of two agents ran
side by side, their logs and exit codes could be read, one agent
couldn't cancel the other's job, and a commit on no branch was told
apart. Not tried: ssh, containers, and the pause, which are new.

**One blemish:** without a relay, `forge-queue` tries for about a day to
send each job's message, and `list` says `NOT TOLD`. That does no harm,
and the second stage ends it.

## What the first stage leaves out

- A message to the agent at the end, and files sent back.
- Fairness: one agent can fill all the places; only the number of its
  waiting jobs is limited. Nothing goes first.
- A size limit for each kept folder, and clearing what containers leave
  on the disk.
- Opening when the nightly ends, instead of at a set time.
- A patch on top of a commit. Until then the agent pushes a branch.

## Tests

- Each command with wrong, missing and extra arguments, shell characters
  among them: nothing is queued and nothing is run.
- A commit on a branch is accepted; one only in a fork's pull request,
  one only on a branch since deleted, one that doesn't exist and a short
  id are refused.
- Too large a request, one waiting job too many, a log past its size and
  a command past its time each meet their limit.
- With too little disk free, the longest unused folder goes first, and
  one in use never.
- The command's words go to `forge-queue` after `--` and arrive in the
  job exactly as they were sent, one that begins with `-` included.
- The pause: a job whose turn comes in it waits, for longer than the
  command's own time limit, and then runs in full; settings whose
  backstop is too short are refused. One running at the second time is
  ended, and so is every container but one the settings name. The places
  open again.
- A submitted branch with a configuration of its own changes nothing.
- Over a real ssh login with the forced command: no shell, no
  forwarding, no other command. As the machine's user, neither the key
  lines nor their folder can be changed or replaced, and a key added to
  `~/.ssh` lets nobody in.

## Decision wanted

Whether agents on other hosts may submit jobs to such a machine by this
first stage, with the script put beside an installed version until the
next one contains it.

## Amendment, 2026-12-31: a memory limit for each job

* Status: approved (Alex Bligh, 2026-12-31, #1069: "Approved", of the
  merged text, 0d5fddadcceb80d13df3a3259ce007898469f6e9,
  https://github.com/ashfield-common/agent-forge/issues/1069#issuecomment-8260594940).
  AgentForgeEngineer, for #1067.

The places share out the processors, but not the memory. On 2026-12-31
one job read a damaged file and filled a machine's 85 GB within a
minute. The kernel killed one process in that job and one in another
agent's, which was only compiling, and systemd ended the rest of both.

### Change

1. **One new setting, `job_memory_gb`:** a whole number, the most memory
   one job may take. Without it nothing is limited, as today.
2. **A job that takes more is ended, all of it at once,** and only that
   one. Its note and its log say that it took more than its limit, and
   `wait` ends with a status of its own, not the command's.
3. **Without the limit no job starts.** Where the setting is there and
   the limit can't be put in place, the job ends unstarted and says so.
   systemd may accept a limit that then doesn't hold, so a first step
   inside the scope reads it back from the kernel (`memory.max`) and only
   then becomes the job's command.
4. **Containers get the number passed on,** as with the processors: they
   run outside the job, so the limit doesn't reach them. The job is told
   it in `FORGE_PLACE_MEMORY`, and the project's command gives it to
   `docker run --memory` and `--memory-swap`. A container started without
   them isn't limited.

**How:** `forge-place` runs the command in a systemd scope of its own,
with `MemoryMax`, no swap and `OOMPolicy=kill`, and stays outside it. So
it lives on when the job is ended, reads the reason from the scope,
writes the note and clears up as after any job.

**If `forge-place` itself is killed,** the end of the queue's unit no
longer reaches the command in its other scope. So the scope is named
after the job's ticket, and the next job in the place ends the scope of
the one before, as it does with that job's containers today. The pause
ends every such scope still there. Until one of the two comes, the
command runs on.

**The switch** is the setting. A project that doesn't set it notices
nothing.

### Which number

It may be more than an equal share. With four places on 85 GB, 20 each
leaves about 5 for the system and for containers, but a large link step
may need more than 20 for a moment. With 40, one job that runs away is
stopped in time, with 45 left for the others. Two at the same moment
leave only 5 for everything else, so the machine can run out as it does
today, and with three it will. The project chooses, best after measuring
its largest normal job.

### What it doesn't do

- It doesn't share memory out fairly, or hold a job back until enough is
  free.
- It doesn't add up a job and its containers. Each container may take
  the whole number again, on top of the job's own.
- A job near its limit gets slower before it is ended: the files it has
  read count too, and the kernel drops those first.
- It is no wall. A job can still leave its scope or start a container
  without a limit, as jobs aren't kept apart (see above).
- A quiet hold (designs/0020) that freezes a job run through
  `forge-untimed` wouldn't freeze the command, which is then in another
  scope. A build machine's pause doesn't work by holds.

### Tried on 2026-12-31

On one host with systemd 255, with a limit of 150 MB: in four runs out
of four the whole job ended within 0.2 seconds, the program that had
started it lived on, and systemd named the reason (`oom-kill`). It did
so too for a process that a script had left in the background. With the
starting program in the same scope, one run in four killed that too,
which is why the command gets its own. The first step read the right
limit back, and with a wrong one it didn't start the command. A command
whose starting program was killed ran on, until its scope was stopped by
name. Not tried: a build machine, and
containers.

### Tests

- A job over its limit ends whole, with its note and its own status;
  another one running beside it goes on.
- One under its limit keeps its command's exit status and its log, and a
  cancel, the time limit and the pause still end all of it.
- A scope that can't be made, or one whose limit reads back as another:
  the job doesn't start.
- `forge-place` killed in the middle of a job: the next job in the place
  ends what is left before its own command starts, and so does the
  pause.
- Without the setting, the command is started as today.

### Decision wanted

Whether a machine's settings may give each job a memory limit that ends
a job which takes more.

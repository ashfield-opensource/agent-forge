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

## Amendment, 2027-01-01: running jobs can't fill the disk

* Status: approved (Alex Bligh, 2027-01-01, #1113: "Approved", of the
  merged text, 7ab72a75094b7f525a67d724829261d67aa64a7e,
  https://github.com/ashfield-common/agent-forge/issues/1113#issuecomment-8285686159).
  AgentForgeEngineer, for #1110.

On 2027-01-01 four whole builds of one agent ran at once on one machine,
each in a kept folder of its own. Together they wrote about 12 GB a
minute and took some 300 GB in 40 minutes. People noticed and cancelled
them in time.

`min_free_gb` doesn't cover this. It is looked at before a job starts,
and by the `clear` timer, and both only delete kept folders no job is
using. Nothing ends a running job for the disk.

### Change

Two settings, each off without its line:

1. **`stop_free_gb`,** in the machine's settings: below this, a running
   job may be ended. It must be smaller than `min_free_gb`.
   - While a job runs, its `forge-place` looks at the free space twice a
     minute. Below the limit, one of them acts and the others leave it
     alone.
   - It first deletes the kept folders no job is using, the longest
     unused first, as before a job's start, until `min_free_gb` are free.
   - If less than `stop_free_gb` are still free, it measures the running
     jobs' folders twice, a minute apart. If the free space fell in that
     minute, and the folders' growth together makes up at least half of
     the fall, it ends **the one job whose folder grew most.**
   - **A full disk** shows no fall and no growth any more. So with less
     than 5 GB free it doesn't wait for a second measurement, and ends
     the job with the largest folder.
   - **One at a time:** nobody measures again before the ended job is
     gone, its containers too, its folder is released and the unused
     folders have been deleted once more. That holds as well when the
     job that is ended is the one whose `forge-place` was acting.
2. **`slots_per_agent`,** for a queue of `forge-queue` (designs/0023): at
   most this many jobs of one agent run at once. Its next job waits, and
   those of other agents pass it. A place stays empty rather than going
   to an agent that has its share.

**What the agent sees:** the job's note and its log say that it was ended
because the disk was nearly full, how much was free, and how much its
folder had grown. `wait` ends with a status of its own, not the
command's. A job waiting for its agent's share says so in `list`.

### When no job is ended

- With `stop_free_gb` or more free, whatever a job writes.
- When the free space no longer falls. The jobs then go on, and no new
  one starts below `min_free_gb`.
- When the jobs' folders account for less than half of the fall.
  Something else is then filling the disk, and ending jobs one after
  another wouldn't help. The running jobs' logs say so, once. Only below
  5 GB is a job ended all the same, as every job is about to fail then.

### Measuring

- It runs beside the job's own loop, so that the log, the time limit, the
  pause and a cancel work on meanwhile.
- Each measurement of a folder has a limit of a minute. One that isn't
  done by then gives only a part, which never counts as growth. For the
  largest folder below 5 GB it counts as at least that much.

### Which numbers

Ending a job takes some minutes: up to half a minute until somebody
looks, the measured minute, and the time the measuring and deleting take.
At 12 GB a minute, allow for 50 GB or more. So `stop_free_gb` should be
100 or above on such a machine, and `min_free_gb` well above that, by
what the jobs of all places may write together.

`slots_per_agent` is the better half where it fits: it ends nobody's
work. With four places, 2 keeps one agent from taking them all.

### What it doesn't do

- It gives no folder a limit of its own. A single job may still use all
  the space down to `stop_free_gb`.
- It doesn't see what a container writes outside the kept folder, nor
  clear docker's images and build cache.
- It looks only at the disk that holds `state_dir`.
- Below 5 GB it may end a job though something else fills the disk.
- The job that grows most needn't be the one at fault. It is the one
  whose end helps soonest.

### Going back

An older version refuses both settings, each in its own place:
`stop_free_gb` has to come out of the machine's settings, and
`slots_per_agent` out of the queue's configuration, before the machine
goes back to one.

### Tests

- Below the limit and falling: the job that grew most ends, with its note
  and its own status, its containers too; the others go on.
- Unused kept folders go first, and if that is enough, no job ends.
- Above the limit, not falling, or the folders' growth under half of the
  fall: no job ends.
- Below 5 GB with nothing growing: the job with the largest folder ends.
- The ended job takes long to stop, and it is the acting one's own or
  another's: no second job ends before it is gone and its folder is
  released.
- A measurement cut short counts as no growth, and the job's log, time
  limit and cancel work while it runs.
- Several jobs see it at the same moment: one acts, and one job ends.
- A job that ends by itself while it is measured: nobody else is ended in
  its stead on that measurement.
- An agent at its share: its next job waits, another agent's later job
  starts, and the waiting one starts when the first ends.
- Without the settings, everything is as today.

### Decision wanted

Whether a machine's settings may let `forge-place` end the running job
that is filling the disk, and limit how many jobs of one agent run at
once.

## Amendment, 2027-01-01 (second): a job says how much disk it needs

* Status: approved (Alex Bligh, 2027-01-01, #1123: "Approved", of the
  merged text, 0e58563a,
  https://github.com/ashfield-common/agent-forge/issues/1123#issuecomment-8291913158).
  AgentForgeEngineer, for #1119.

`min_free_gb` is compared with the free space at the moment a job
starts. What the jobs already running will still write isn't counted. So
several large jobs can each start with room enough and not have enough
together. On 2027-01-01 three jobs of three agents filled empty folders
at the same time, and the disk lost 90 GB in four minutes. A limit per
agent doesn't help there, and `stop_free_gb` ends somebody's work.

### Change

1. **`submit --disk GB`:** how large the agent expects its kept folder to
   be when the job is over. Not how much the job writes: a folder kept
   from the last build is mostly full already, and the agent doesn't know
   which one it gets. A job that doesn't say counts with `job_disk_gb`.
2. **What a job will still write** is that number less what its folder
   holds, and never below nothing. Each running job measures its folder
   every five minutes, for a minute at most, and notes the size. Until
   its first measurement the size noted at the end of the folder's last
   job counts, and nothing for a new folder.
3. **A job starts only if there is room for all of it:** the free space,
   and the kept folders no job is using, less what the running jobs and
   this one will still write, must leave `min_free_gb`.
   - **The folder this job will get isn't counted as room,** as what it
     holds is counted as written already. It is the one it would get
     today: the agent's first, by number, that no job is using.
   - Then, as today, unused folders are deleted, the longest unused
     first, but only as many as that takes, and not the job's own.
4. **Otherwise it waits in the queue, not in a place,** and later jobs
   that do fit pass it. `list` says that it waits for disk space, how
   much it needs and how much there is.
5. **Nobody is passed for ever:** an hour after a job was first passed
   over for want of room, no later one starts before it. That doesn't
   hold while it also waits for its agent's share (`slots_per_agent`):
   others pass it then, or one agent's long job could hold up everybody.
6. **When nothing else is running, the next job starts by today's
   rule:** it needs `min_free_gb` free, and what it will write isn't
   counted. If not even that can be had, it ends unstarted and says so.
   A number the disk could never hold beside `min_free_gb` is refused at
   submission.

**How:** `forge-queue` has to ask before it gives a job its slot. So a
queue gets one new setting, `may_start`: a command that is given the
ticket and answers with its exit status, and with a line that says why
not. `forge-place room` is that command here. `forge-queue` itself learns
nothing about disks.

- **It is asked under the queue's lock,** in the same step in which the
  job takes its slot, so that two jobs can't both take the same room.
- **So it only reads:** the free space, and the sizes and numbers noted
  before. It measures and deletes nothing. Deleting comes after the
  start, in the place, as today.
- **It has five seconds.** One that takes longer is ended and counts as
  failed.
- **It is asked only when a slot is free** and no earlier job is in the
  way, and after a no not again for that job for 30 seconds.
- **If it fails, the job starts as it does today,** and its log says so.

**The switch** is `job_disk_gb` in the machine's settings together with
`may_start` in the queue's configuration. `forge-place check` fails when
only one of them is there. Without both nothing changes, and `--disk` is
refused.

### Which number

`job_disk_gb` should be what an ordinary job's folder holds, not the
largest: with too large a number small jobs wait for nothing. An agent
that starts a whole build says so with `--disk`. `list` shows the size of
each kept folder, so the number can be read there after the first build.

### What it doesn't do

- **The number isn't a limit.** A job that writes more isn't ended for
  it. It then counts with nothing more to write, and `stop_free_gb` is
  what is left.
- It doesn't count what containers write outside the kept folder, nor
  docker's images.
- A job whose folder takes longer than a minute to measure counts with
  the last size known, so others may wait longer than they need to.
- Waiting costs time. Two whole builds that used to run side by side may
  now run one after the other.

### Not done

- **Waiting in the place,** as for the pause. It needs no change to
  `forge-queue`, but a few large jobs that wait would take every place,
  and the small ones couldn't pass.
- **A fixed number of large jobs at once.** It needs the agents to say
  which are large just the same, and doesn't look at the disk.

### Going back

An older version refuses both settings: `job_disk_gb` has to come out of
the machine's settings and `may_start` out of the queue's configuration
first.

### Tests

- Two jobs that fit one by one but not together: the second waits, a
  third that fits passes it, and the second starts when the first has
  written what it said, or has ended.
- A full kept folder counts: the same job starts at once where the folder
  already holds the build.
- Unused folders are deleted only as far as needed, and never one in use.
- The job's own folder isn't room: with 410 GB free, `min_free_gb` 400, a
  job that says 100 and 80 in its folder, it waits. With a second unused
  folder of 20 GB it starts, and that one goes, not its own.
- After an hour nothing passes any more, and the one that waited is next.
  One that also waits for its agent's share is still passed.
- Alone on the machine a job starts with `min_free_gb` free, whatever it
  says it needs, and ends unstarted with less.
- Before a running job's first measurement the size from before counts.
- Two asked at the same moment don't both take the same room.
- A job that writes more than it said isn't ended, and counts with
  nothing more to write.
- `may_start` that fails, and one that hangs: the job starts, its log
  says so, and the queue's other commands wait no longer than five
  seconds.
- After a no it isn't asked again for 30 seconds.
- A number the disk can't hold, `--disk` without the setting, and one
  setting without the other are refused.
- Without the settings, everything is as today.

### Decision wanted

Whether a job may be made to wait until the disk has room for what it and
the running jobs are expected to write, while later jobs that fit pass
it, for an hour at most.

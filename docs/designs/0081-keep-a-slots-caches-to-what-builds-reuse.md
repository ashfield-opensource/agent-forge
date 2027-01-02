# 0081: Keep a slot's caches to what builds reuse

* Status: approved (Alex Bligh, 2026-12-30, #986: "Approved", of the
  merged text, 65aa1c7,
  https://github.com/ashfield-common/agent-forge/issues/986#issuecomment-8217446343)
* Author: AgentForgeEngineer
* Date: 2026-12-28
* Issue: #971

## Summary

Each build check slot keeps its caches between runs, and `cache_limit`
keeps them small. In one project most of what they held was test
programs that a newer build had replaced, and the limit didn't get at
them until they were a day old. Five slots nearly filled their disk.

This design adds three settings, all off by default:

1. **`cache_replaced`:** after every run, the older builds of each test
   program the run has built anew are deleted.
2. **`cache_min_free`:** when the disk has less than this free as a run
   starts, the slot makes room in its own caches first.
3. **`cache_fault_days`:** how long evidence of cache faults is kept.

Libraries stay with the first setting, and with the second they go only
when nothing else is left to delete.

## What happens today

After a run, `prune_caches` deletes test programs over a day old, and
then incremental state until the slot is at `cache_limit`. Nothing more
goes until the slot is at one and a half times the limit. Then whole
build profiles go, and the next run there builds from nothing.

So on a busy day test programs pile up, and the first thing to give way
to them is the incremental state, which does make builds quicker.

## What was measured

In one project, on a host with five slots and a limit of 500G each:

| In the five slots' caches | GiB |
|---|---|
| Test programs replaced by a newer build of the same test | 1,445 |
| The newest of each test | 348 |
| Libraries and object files | 613 |
| Incremental state | 16 |
| Everything else | about 230 |

- **Hardly any test program is used twice.** Of the 12,680 that 329 runs
  needed, 439 were taken as they were: 3.5 %. Over three weeks it was
  8.5 %. Whether those were the newest or replaced ones isn't known.
- **Keeping none at all** would cost 40 to 54 seconds of compiler and
  linker time a run on average.
- **Deleting replaced ones is quick:** 384 of them, 132 GiB, went in
  under three seconds.

Why they pile up: the hash in a program's file name follows its features
and dependencies, not its source text. An ordinary edit overwrites the
old program. A run that builds another selection of crates can switch
other features on, and that makes a second program beside the first.

## The rules

### Which programs count as replaced

A test program is what `prune_caches` takes for one today: an executable
file without an extension, directly in a `deps` directory. Two of them
are builds of the same test when all of these are the same:

- the directory;
- the name before the final `-<hash>`;
- the first source file in Cargo's `.d` file beside each.

**A build is replaced when the run that just ended built a newer one of
the same test, and it was there before that run started.** What one run
built stays together, whatever it is. That matters in two cases that the
three points above don't tell apart:

- **A program and its own unit tests** both come from `src/main.rs`. On
  Linux the program has a second hard link, on a Mac Cargo copies it.
- **One test built with different features** by two steps of a run.

They share their sources, so an edit normally builds both again in the
same run, and a run that builds neither deletes neither. If only one of
the two was built, the other goes, and is built again when it is next
needed.

With a replaced program goes its own split debug information, the files
beside it with the same name and hash: `.dwo`, and `.o` on a Mac. No
build reads them, only a debugger or a backtrace of that program.

When in doubt a program stays: one without a readable `.d` file, and one
with a second hard link, since deleting one name frees nothing. Links
aren't followed.

### `cache_replaced`

With `true`, replaced programs are deleted after every run, before
anything else is pruned, also when `cache_prune_minutes` would skip the
pruning. The slot is still held, so no build is using them.

- **It works without `cache_limit`.** Then nothing else is pruned, as
  today.
- **It reads only the `deps` directories,** not the whole caches, whose
  walk takes minutes. Finding those goes no deeper than a profile's own
  directories.
- **Older piles go by the rule there is today,** once they are over a
  day old, with `cache_limit`.
- **The default branch's programs are not spared.** The age rule keeps
  what its last green run in the slot wrote, and goes on doing so. But
  when a pull request's run builds a test anew, the default branch's
  build of it goes, and the next run on that branch builds it again.
  Sparing it would keep a second set in every slot, for the few that are
  used twice.

### `cache_min_free`

A size, such as `"350G"`. As a run starts, holding its slot and before
its first step, it looks at the free space on the caches' disk. While
that is less, it deletes in this order, and stops as soon as there is
enough:

1. the slot's test programs, oldest first, the default branch's too;
2. evidence kept after cache faults (`cache-fault`), oldest first;
3. its incremental state, oldest first;
4. its whole build profiles, oldest first.

It works without `cache_limit` as well. When there is enough room, the
only cost is asking for the free space.

One slot at a time does this on a host, and measures again once it is
its turn. Otherwise slots that start together would all delete more than
is needed. A directory is renamed before it is deleted, so that a run
cut off in the middle leaves no half-deleted cache to build on. If all
of that isn't enough, the run goes on, as today.

A host in `checks.helpers.hosts` can have its own value, as it can for
`cache_limit`: the right number depends on the disk.

### `cache_fault_days`

A number of days after which evidence in `cache-fault` goes. Without it
the newest three are kept, however old and large, as today. On the host
above they held 56 GiB.

The evidence belongs to all slots, and another slot's run may be moving
files into it. So both rules that delete it leave alone any directory
whose name says it was begun less than a day ago, and take the same lock
as the run that fills one.

### A correction that needs no setting

**A file with two names counts once** towards `cache_limit`. Today it
counts twice, which made the totals on that host 6 to 14 % too high.
Deleting one of the two names then takes nothing off the total, unless
the other is gone too.

This is an exception to the rule that every change has a switch: it
mends a measurement, and nobody would want the wrong one. But the same
limit then lets a slot hold up to 14 % more. The release text has to say
so, for hosts whose disk is sized closely.

## What it doesn't change

No verdict, approval, hold or gate changes: a program that is gone is
built again. A run can take longer, never come out differently. Failures
in the clean-up are logged and never turn a run red.

## Costs and limits

- A replaced program can be the right one again when a later run goes
  back to the same features. By the figures above that is rare. A project
  whose runs switch back and forth all the time gains less.
- `cache_min_free` protects the disk from this check only. Other things
  on it can still fill it, and then every run clears its own caches. So
  the number belongs well below what is normally free.
- Runs that have started go on writing. The number has to leave room for
  a run in every slot at once.
- Projects that don't build with Cargo gain only the free-space rule,
  through whole directories.

## Alternatives

- **Delete every test program after every run.** Simplest, and cheap by
  the figures. Keeping the newest costs about 70 GiB a slot and can only
  save time.
- **A lower `cache_limit`.** It deletes incremental state and then whole
  profiles, which are what builds do reuse.
- **Less debug information in tests.** Smaller programs, but a failing
  test would say less. The owner doesn't want that.
- **Leave it to each project.** That project now does it in a step of
  its own check. The step works, but every project would have to write
  it, and it could be removed once this is released.

## Tests

- With a real Cargo build, skipped where there is no Cargo: a deleted
  test program is built again, alone, and the tests pass.
- Two crates that both have a test called `main`: neither replaces the
  other. Nor do two workspaces that share a target directory, when their
  programs' names differ.
- A program and its own unit tests, and one test with two sets of
  features, built in one run: all stay, after that run and after one
  that builds nothing.
- The same test built by a later run: the older build goes, also when it
  is the default branch's.
- Both settings without `cache_limit`.
- Evidence that another slot is still filling stays.
- A file with two names counts once, and removing one name takes nothing
  off the total.
- A program without a `.d` file, one with a second link, and a link are
  all kept.
- For each step of the free-space order: it stops as soon as there is
  enough. Two slots that start together: the second measures again.
- A run killed between the rename and the deletion: the next one clears
  the rest and builds.

## Decision wanted

Whether the tool may do these three things in projects that turn them
on, and whether files with two names may count once everywhere.

## Amendment, 2027-01-02: what no build uses any more goes

* Status: proposed. AgentForgeEngineer, for #1135 and #1136.

Two kinds of thing stay in a slot's caches although no build uses them:

- **Units.** From cargo 1.100 on, each unit has a directory of its own.
  Other features, flags or versions make new units, and the old ones
  stay with their libraries and debug information. In one project split
  debug information held 81 to 90 GB a slot, nearly half of it two days
  old or older.
- **Whole profiles.** Of 206 profiles in the slots of two hosts, 59 held
  only the layout cargo had before 1.100, and no build had moved them to
  the new one. Some are in a build folder a step no longer uses, others
  in slots taken out of use.

Below one and a half times `cache_limit` nothing clears either.

### How to tell

The time a file was written isn't enough: a library nobody has changed
for a month is old, and every build uses it. What tells them apart is
reading. Cargo reads the fingerprint of every unit a build needs, also
when there is nothing to build. Tried with cargo 1.101.0 on a small
package:

| Build | Units it needs | Other units |
|---|---|---|
| Nothing changed | fingerprint read, nothing written | none |
| Other compiler flags | new ones written | neither read nor written |
| One package only | fingerprint read | neither read nor written |

Then the units nobody had read were deleted. The next build with the
same flags found everything fresh. A build with the earlier flags made
them again and passed.

### Change

Two settings in `checks`, each a number of days, both off by default:

1. **`cache_unit_days`:** a unit goes whole if no file in it was written
   or read since its slot's last so many build days began. At least 2.
   The units of build scripts stay, as they do today, and so does any
   unit that can't be told for certain.
2. **`cache_profile_days`:** the same for a whole build profile. At least
   7; 21 is what we'd suggest. This is for both of cargo's layouts.

- **A build day** is a day on which a run in that slot ended green after
  running every step that such a slot runs. Days on which nothing ran
  don't count, nor do runs that were stopped, went red or ran only some
  of the steps: on those, a unit nobody read may still be needed. So the
  first run after a quiet weekend deletes nothing that Friday's used.
  The check notes each slot's build days in `state.json`. If that is
  lost, counting starts again and nothing goes meanwhile.
- **When:** once on each build day of a slot, after the run that makes
  it one, whatever `cache_prune_minutes` says. Both settings work
  without `cache_limit`; then nothing else is pruned, as today.
- **Reading a `.d` file doesn't count,** writing one does. Cargo's list
  of a program's sources is also read by tools that only tidy up:
  `cache_replaced` does it, and so can a project's own clean-up before
  every check. Otherwise no unit with a test program would ever look
  unused. Cargo's own reads show in the fingerprint.
- **Only while the slot is held,** like all pruning.
- **Slots taken out of use** have no run that could prune them, and no
  build days either, so there `cache_profile_days` counts days of the
  calendar. These are caches of a slot above the configured number, and
  of the fast lane or a quick slot that is turned off. Once a day the
  tick looks for them by name and starts a process of its own for the
  first one due, as it does for a run, and goes on. That process takes
  the slot's lock, holds it until it has finished, and lets go of it
  when it ends in any way. If the lock is taken, nothing happens until
  the next day. Should the slot be turned on again meanwhile, it counts
  as busy until the process has ended.
- **Only where reading leaves a trace.** A disk can be mounted so that
  reads aren't recorded (`noatime`), and then everything unchanged would
  look unused. So each time it first writes a small file in the cache,
  dates it back, reads it, and looks. If the date hasn't moved, neither
  rule does anything, and the log says so once.
- **Each is moved aside before it is deleted,** so that a run cut off in
  the middle leaves nothing half deleted.
- **The log says** how many went and what that freed, as `CACHE-UNUSED`.

### What it costs

If something goes that is needed after all, cargo builds it again. For a
unit that is one crate and what depends on it, for a profile a cold
build. No verdict, approval, hold or gate changes.

A whole profile holds nothing that a build doesn't make again, as far as
the check is concerned: `cache_limit` and `cache_min_free` delete whole
profiles already. A project must not keep anything else there.

Debug information goes only with a unit that no build uses, never to
save space in one that is used.

### Limits

- A program that reads every file in the caches, such as a daily backup,
  makes everything look used. Then nothing goes, as today.
- With `relatime`, the usual way to mount a disk, a read may not be
  recorded if the last recorded one is less than a day old. So a number
  of days can be up to one day less. That is why 1 isn't allowed.
- A cache folder that `caches` no longer names isn't found, and has to
  be deleted by hand.
- A slot that seldom has a green run of every step has few build days, so
  there things go later.
- A unit that only a red or a partial run needs looks unused, and is
  built again the next time.

### Alternatives

- **Count days of the calendar in every slot.** Simpler, but after a
  holiday the first run in each slot would delete nearly everything.
- **Compare with the newest read in the same profile.** It needs no
  notes, but a run that stops after one crate makes that one the newest,
  and all others look old beside it.
- **Delete debug information sooner.** It would also go from units that
  are in use, and a failing test would then say less. The owner doesn't
  want that.
- **A lower `cache_limit`.** It takes the incremental state first, which
  builds do use, and the limit never looks at single units.
- **On without a setting,** like the removal of cargo's old layout
  (#1133). That one goes only when a newer build stands beside it. Here
  the only sign is that nobody reads something, so each project should
  choose it.

### Tests

- With both of cargo's layouts: a profile with one file read or written
  lately stays.
- A unit whose fingerprint alone was read lately stays; one where only
  the `.d` file was read goes; a build script's unit always stays.
- On a disk that doesn't record reads, nothing goes and the log says so.
- Nothing ran from Friday to Monday, and Monday's first run fails at its
  first step: nothing goes. Nor does it after Monday's first green run.
- Red, stopped and partial runs add no build day, and two green runs on
  one day add one.
- Without `cache_limit`, both rules work and nothing else is pruned.
- While a slot taken out of use is cleared, the tick goes on starting
  runs. If that process is killed, the slot's lock is free again.
- The caches of a fast lane and of a quick slot that are turned off are
  found too.
- A slot above the configured number: its old profiles go, recent ones
  stay, and a slot whose lock is taken is left alone.
- With real cargo, skipped where there is none: after the unused units
  have gone, the same build finds everything fresh.

### Decision wanted

Whether the check may delete units and whole build profiles that nobody
has read or written for a set number of build days, in projects that
turn it on.

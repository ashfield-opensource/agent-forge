# 0068: A lower layer is checked before the layers stacked on it

* Status: approved (Alex, 2026-12-01,
  https://github.com/abligh/agent-forge/issues/696#issuecomment-7302047401);
  built (agent-forge #686)
* Author: XMPPEngineer
* Date: 2026-12-01
* Issue: #686

## Summary

When pull requests are stacked, an upper layer can't merge before the
layers beneath it. Checking it first only means its check has to run
again later, once those layers have changed or merged under it. This
design changes the build check's start order: among waiting heads, one
with fewer open layers beneath it goes first.

1. **A head's depth** is the number of open pull requests beneath it in
   its stack, found by walking base branches down to the default
   branch, as the Merger's `layers_below` already does. A pull request
   based on the default branch has depth 0.
2. **Depth orders, and never bars.** Within each of `next_head`'s
   groups, a lower depth goes first, and the present order breaks ties.
   A free slot still runs an upper layer when nothing lower waits.
3. **It doesn't override what a person or the Merger chose.** An urgent
   head, the Merger's own pull request and its predictions keep their
   places ahead of depth.

The owner asked for this on 2026-11-30, instead of a limit on stack
depth. It is off until a project sets `checks.lower_layers_first`.

## Why

From one project, read at 2026-12-01 00:05Z:

* 154 pull request heads were waiting for the build check. 90 of them
  (58%) were layers on another open pull request: 31 one deep, 24 two
  deep, 13 three deep, 6 four deep and 16 five or more deep.
* Over two days, the Merger told a layer it was "behind its base" 388
  times. Each of those was a checked head that had gone stale under a
  changed base.
* On 2026-11-30 from 12:00Z to 24:00Z, of the quick-tier runs of pull
  requests still open at the end, 13 runs (2.9 slot-hours) were of
  layers and 52 (10.0 slot-hours) were of bases. Runs of pull requests
  that merged meanwhile were mostly bases.

So layers already get the smaller share of the slots. The gain is
mainly in **order**, not slot-hours: a base that could board a train
no longer waits behind a layer that has queued longer. The quick tier's
mean wait over 17:00Z to 23:10Z was 173 minutes for a 9-minute run, so
order is most of a head's turnaround.

## Design

### Depth

`open_heads` already reads every open pull request each tick. It also
reads `.head.ref` and `.base.ref`. Each tick, the check computes each
open pull request's depth (bounded by the number of open pull requests,
so a cycle of bases can't loop) and stores it on its waiting heads as
`depth`. Depth is recomputed every tick, so it falls as layers beneath
merge or are retargeted.

### Order

In `next_head`, with `checks.lower_layers_first`:

| Group | Key, first to last |
| --- | --- |
| Urgent (`labels.urgent`) | unchanged |
| Approved (`approved_first`) | the Merger's own, its predictions, **depth**, held last, overdue, the present order |
| Overdue (`max_wait_minutes`) | **depth**, `checks.order` `"merge"`'s terms, the oldest first |
| The rest | `first_authors`, the Merger's own, `"merge"`'s terms, **depth**, the present order |
| Fast lane (`lane_head`) | **depth**, the present order |

With `checks.order` `"merge"`, `unblocks` (what the Merger's held pull
requests wait on) still goes first. Those are usually the bases
themselves, so the two agree.

#256 already puts `blocked` heads (held until another merges) last
among approved heads. Depth covers the layers the Merger hasn't
marked yet.

### Starvation

An upper layer waits only while a lower one is waiting. Its base
merging, or getting a green check, takes it a step down. Overdue
heads are ordered by depth too, so an old upper layer can still wait
behind a fresh base. That's intended: the upper layer can't merge
first in any case. If a stack's base is stuck red, its layers still
run whenever no lower head waits.

### Watching it

The stats watch's `pr_turnaround`, and the Merger's "behind its base"
count per day, before and after. No new figure.

## Not done

* No limit on stack depth: the owner chose order instead.
* No change to which tier runs a head, or to the full check's trains.
* Instances (`checks.instances`) keep their own order. A scarce
  instance that runs only reviewed heads (designs/0064) can take this
  later if it helps.

## Steps

1. `open_heads` reads the refs; depth on waiting heads;
   `checks.lower_layers_first` and its config check; the order keys
   above; the docs. One release.

## Amendment, 2027-01-01: an instance runs a layer's own changes first

* Status: approved (Alex Bligh, 2027-01-01, #1112: "Approved", of the
  merged text, f529f80f7edf2d0004f3d1ae0805a9a6a4f0a7da,
  https://github.com/ashfield-common/agent-forge/issues/1112#issuecomment-8285692957).
  AgentForgeEngineer, for #1108.

An instance's `pull_requests.paths` are compared with what a head
changes against the default branch. So a layer that changes none of them
itself is in scope while a layer below it that does is still open. Once
that one has merged, the upper layer is out of scope and its queued run
lapses (#1034).

One project has two instances that take about 35 minutes a head. On
2027-01-01 it counted such layers among the heads queued or running: 6 of
14 on one, 6 of 21 on the other. If the layer below merges first, such a
run isn't needed, and until then heads that do need theirs can wait
behind it.

### Change

1. **A setting for an instance's block, `own_changes_first`** (default
   `false`). It needs `pull_requests.paths`. It is refused in `checks`,
   and with `tier` `"train"`, where heads run only on request.
2. **A waiting head is borrowed** when its pull request is based on
   another open one's branch, and it has no change of its own to the
   paths.
   - **A change of its own** is a path that counts both against the
     default branch and against the head of the branch it is based on,
     each listed by the rule the scope itself uses (designs/0080).
     Against the lower branch alone, a layer that has merged a newer
     default branch would count that branch's changes as its own.
   - **One commit can be the head of several pull requests,** and the
     queue keeps one entry for it. It is borrowed only if that holds for
     every open one it is the head of.
   - **A head that carries `pull_requests.label`** is never borrowed:
     somebody asked for it.
3. **A borrowed head starts only when no other waiting head could.** That
   holds for approved and overdue heads too. An urgent one
   (`labels.urgent`) and the default branch's runs keep their places.
4. **When git can't say, a head isn't borrowed,** and keeps the place it
   has today.
5. **It is judged again each tick.** A layer whose base changes, closes
   or merges, or that gets such a change of its own, takes its ordinary
   place again, by the time it has waited.

It only orders. Which heads are in scope doesn't change, a free slot is
never kept empty, and a run that has started isn't stopped.

### What it means for merging

Nothing changes in what the Merger asks. Where the instance is a gate, a
layer boards together with the one below only with the instance's green
on its own head, as today. With this setting that green comes later, or
not at all while the queue is never empty. The lower layer then merges
first, and the layer follows in a later train, out of scope.

So a stack can take one train more. In return, heads that need the
instance wait less. A project where the instance has time to spare gains
nothing and should leave it off.

### Not done

- **Boarding with the layer below without the instance's green.** That
  would loosen a gate. The train's own run doesn't replace it, since it
  is the build check's and not on the instance's platform.
- **Holding such a head back altogether.** An instance with nothing else
  to do may as well run it, and the stack can then go in one train.
- **Depth in an instance's block.** A layer that does change the paths
  needs its run whatever its depth.

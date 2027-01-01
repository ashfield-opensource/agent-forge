# 0011: Check every default-branch head, and say when it is red

* Status: approved (Alex, 2026-10-12, at f3bd070,
  <https://github.com/abligh/agent-forge/issues/20#issuecomment-6120521112>)
* Implemented: v0.4.37, off until configured. A matched head is
  logged `MAIN-GREEN … matched`; the issue's state is `main_red` and
  `main_green` in state.json; issues are written only by a posting
  (`--post`) run.
* Author: XMPPEngineer
* Date: 2026-10-12

## Summary

forge-pr-check checks the default branch's head only for
`checks.depends`: main's tip is queued for a traced run when a
dependency record needs one, and not otherwise. With `depends` off, the
default branch is never checked at all. With `fresh` on, it is checked
only when a record is stale, and then only the stale steps. Either
way, when a run is red, it logs `MAIN-RED` and tells nobody.

A project moving to forge-pr-check from its own main check found both
of these. Its main check ran every step on each new tip and filed an
issue while the tip was red. Under forge-pr-check it would lose both,
and nothing would say so.

The default branch is what every pull request is checked against. A
red tip makes every pull request's verdict suspect (`base_red` already
marks them). It should be found, and someone should be told.

## Design

Two keys in `checks`, both off by default.

### `checks.main: "every"`

Every new head of the default branch is queued for a full run of every
step, whatever `depends` and `fresh` would ask for. With `depends`,
that run is traced and writes its record as it does today. Without it,
the run is untraced. The rest of today's rules for main's run stay:
- it goes first when due (`depends_minutes`, renamed in the docs to
  mean "the default branch's head" rather than "the traced run");
- an older default-branch head that isn't running is dropped in
  favour of the newest;
- it is never overdue under `max_wait_minutes`.

**A head already proven green isn't run again.** If a green verdict
here has the same tree, it stands for the head and is logged
`MAIN-GREEN … matched`. That verdict can be the Merger's prediction
under `merge.test_ahead`, or a pull request's head that was
fast-forwarded. This is the common case with `test_ahead`, so the
extra cost is close to nothing there.

The default, `"needed"`, is today's behaviour.

### `checks.main_red_issue: {"label": "...", "title": "..."}`

While the default branch is red, there is one open issue about it,
written by `poster`:
- **The first red head opens it.** The issue names the head, each
  failed step with the tail of its output, and the commits since the
  last green head (`git log green..red`). It gets `label`, so whoever
  that label wakes is told. `title` is a template with `{sha}`.
- **Each further red head adds one comment.** It names the head and its
  failed steps. A tick never comments, only a new verdict does.
- **The first green head closes it** with a comment naming the head,
  or the pull request whose matched verdict proved it.

The issue's number is kept in state.json as `main_red_issue`. A post
that fails is logged (`REPORT-FAILED`) and retried on the next verdict.
It is never dropped silently.

A flaky red, followed by a green on the next head, still leaves an
issue that opened and closed: a record of the flake.

`main_red_issue` needs a default-branch run to report on, so it is
refused with `main: "needed"` unless `depends` is on. Even then the
validator warns that only stale steps are run.

## Why not …

* **Post a commit status on the default branch's head and let GitHub
  notify.** Nobody watches commit statuses on main; agents are woken
  by issues and labels.
* **Let the router notice `MAIN-RED` in the log.** The router reads
  GitHub, not this host's logs, and the issue is the durable record
  anyway.

## Cost

A full run per default-branch head that no green verdict matches. With
`test_ahead`, most heads are matched. Without it, there is one run per
merge, which is what the main check being replaced already cost.

## Evidence

The second project's main check has filed an issue on each red tip
since its own design. Its operators rely on it: it is how a flaky test
or a bad merge gets an owner.

## Amendment (2026-10-26): its fix goes first, and a red it caused names no suspect

* Status: approved (Alex, 2026-10-26, at 365f9f387, <https://github.com/abligh/agent-forge/issues/137#issuecomment-6420260033>)
* Author: XMPPEngineer

### Why

Two pull requests passed alone and together turned the default
branch red. The fix was approved and green within twenty minutes, but
it went to the back of a 36-long queue: nothing put it first. Until it
merged, two things went wrong:
- every run that reached the broken step failed, each with "(itself
  red here)";
- a batch whose top contained that step would go red. Under
  designs/0035 its search would then end by naming a member that had
  nothing to do with it and handing it back.

A red nightly's fix already goes first (designs/0028). A red default
branch is the same problem.

### 1. A pull request that closes the open issue goes first

While the `main_red_issue` issue is open, each open pull request that
closes it is treated as if it carried `labels.urgent`, both by
forge-pr-check (it is run first) and by the Merger (it is merged and
predicted first). "Closes" means what designs/0028 means:
- GitHub's closing references;
- `Closes`/`Fixes`/`Resolves #n` in the title, the body (outside code)
  or a commit message.

forge-pr-check works out the numbers each tick, from the pull requests
it already lists, and keeps them as `main_red.fixes` in state.json.
The Merger reads them there, as it reads the nightly's from
forge-nightly's state. Once the issue is closed the list is empty, and
the pull requests go back to their ordinary places. A person's
`labels.urgent` is unchanged.

### 2. A batch red only where its base is red is not searched

The Merger looks at the red verdict on a batch's top tree. If every
step it failed also failed in the default branch's own run of the
batch's base, the red is the base's. Then:
- the top is treated as not yet judged, not as red;
- no suspects are taken and nothing is handed back;
- `BATCH-BASE-RED #a..#b: red only in <steps>, as <base> is` is
  logged once.

Once the base changes, because a fix merged, the batch is predicted
again on the new base. If the top fails a step the base passed, the
red is the batch's own, and designs/0035's search runs as now.

The same test covers a pull request handed back as red: a head whose
merged run is red only where the base is red ("itself red here") is
held as `base red`, not handed back.

### 3. Urgent pull requests are a batch of their own

(Alex, 2026-10-26, in the terminal: "if there are urgent labelled
issues, they all should be gathered in their own little batch with
nothing non-urgent? Often they are pin changes and this avoids them
being stuck at the front of a large batch that gets bisected".)

A batch, the first or a later one, never mixes urgent pull requests
(`labels.urgent`, a red nightly's fix, a red default branch's) with
others: it ends where its members change from one kind to the other.
The rest are predicted on top as the next batch and run beside it, so
they lose nothing, and an urgent one merges as soon as its own top is
green, never waiting on or searched with the others.

### Cost

One more list of the open pull requests a tick, only while the issue is
open. While the
default branch is red and nobody has fixed it, nothing whose red is
the base's merges. With part 1 the fix is first in the next batch, so
that is one batch's run.

### Steps

1. forge-pr-check: `main_red.fixes`, taken as urgent; tests.
2. forge-merger: those as urgent; `BATCH-BASE-RED`, and the base-red
   hold for a single pull request; tests.
3. forge-merger: urgent batches apart; tests.

Implemented: all three, in one release.

## Amendment, 2026-12-31: a train red in a step the default branch left out

* Status: approved (Alex Bligh, 2027-01-01, #1081: "Both approved", of
  the merged text, 7ca6242f7c760e4371e643ac4b446f38629fb336,
  https://github.com/ashfield-common/agent-forge/issues/1081#issuecomment-8268534760).
  AgentForgeEngineer, for #1074.

A scoped step (`steps[].pull_requests`, designs/0048) runs on the default
branch only when what has changed there matches its `paths`. A pull
request can break such a step without matching them. Then nobody has run
it, the default branch counts as green, and the next train that does run
it goes red. Part 2 of the amendment above can't apply, as the base has
no red run. The search starts, every round of it is red in the same
step, and in the end it names a pull request that did nothing wrong.

On 2026-12-31 that held up one project's merges for more than an hour
and a half, in rounds of 35 to 40 minutes, while the mend waited behind
the search.

### Change

These hold when a train's top is red, and every step it failed is one
that the default branch's own verdict on the train's base (a matched one
counts) failed or left out as out of scope, at least one of them left
out.

1. **The default branch is asked.** forge-merger names those left-out
   steps, and forge-pr-check runs them on that base, with the steps they
   come after or take outputs from (run, or reused as in any run), and
   no others. The run takes the next slot that frees, before any of the
   search's runs that hasn't started. Nothing running is stopped for it.
2. **The search begins meanwhile,** as today. If the red is a pull
   request's own after all, no time is lost.
3. **If the default branch is red in all of them, the search ends** and
   names nobody. A suspect it had named already is released when every
   step that failed in the run that named it is one the default branch
   is now red in; otherwise it stays named. The default branch counts as
   red from then on: its issue is opened, and the mend goes first.
4. **If it is green in any of them, the search goes on,** and the
   verdict says that those steps ran.
5. **The default branch may have moved on meanwhile,** as it does when a
   train passes the search (designs/0060). Red on the old base still
   ends the search. Each later head whose verdict left the step out
   counts as red in it too, also one already judged green, until a head
   has run the step green. If a later head already has, the search ends
   just the same, but the default branch isn't red.
6. **Once for each base and step.** A run that ends without a verdict,
   by a host's fault, is tried again as any other.

**The switch:** `merge.test_ahead.try_base_steps`, off by default.

### What it costs

One run of the steps in question on the default branch for each train
that goes red only in such steps, also when a pull request in it is to
blame, which will be the more common case. It takes a slot that a round
of the search could have had, for no longer than those steps and the
ones they need take, and once for each base.

### What it doesn't do

- It doesn't find the break when it merges, only when a train trips over
  it. Wider `paths` for the step do that, and the project should widen
  them after such a case.
- It doesn't help where the default branch has no verdict of its own on
  the train's base.
- A test that fails now and then can be red on both, and would then hold
  the default branch red until it is run again, as any flake there.

### Tests

- A top red only in a step the base left out: the base is asked once, in
  the next free slot, and the search starts in the same tick.
- The base red in it: the search ends, nobody is handed back, one named
  earlier is released, and a pull request that closes the issue goes
  first. The base green in it: the search goes on to its end.
- A suspect named by a run that also failed a step the default branch
  isn't red in stays named.
- A step that needs another's output: the other runs, or is reused,
  first.
- A top red in that step and in another the base passed: nothing is
  asked, and the search runs as today.
- The default branch moves while the base is being asked, and the new
  head's verdict is green without the step: the search ends, the new
  head and those after it are red in the step, and one that runs it
  green ends that. With a later head already green in it, the search
  ends and nothing is red.
- Without the switch, nothing changes.

### Decision wanted

Whether the default branch may be asked this way, and end the search
when it is red itself.

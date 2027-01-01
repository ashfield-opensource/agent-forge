# 0060: A train of non-suspects runs during a search

* Status: approved (Alex Bligh, 2026-11-18, on #487: "(a)")
* Author: XMPPEngineer
* Date: 2026-11-18
* Issue: #485

## Summary

When a train's top is red, forge-merger searches its members for the
culprit (`SUSPECTS`, `suspect_round`) and keeps the trains behind it
(`kept_trains`) until the search ends. Nothing else merges meanwhile,
however many approved pull requests wait and however many slots are
free. This design lets one train made only of pull requests that are
not suspects, predicted on the default branch's tip without the
suspects, run during the search and merge when green. The setting is
`merge.test_ahead.bypass_search`, off by default.

## The evidence

On one project's host on 2026-11-18 (00:00–15:12Z, four slots):

* 70 trains merged 103 pull requests. 5 tops went red, sized 4, 4, 4,
  5 and 7, and 4 culprits were found and handed back.
* The searches took 15 to 56 minutes each. In the longest (about
  14:28–15:24Z), a 9-PR train of approved pull requests, cut at about
  14:52Z, waited the whole time, and the merger's stall notice fired
  twice.
* Full runs took 532–1202 s. A search of a 7-member train ran three
  prefixes at once, then one suspect, then another: three rounds of
  full runs in sequence.

## Why it can't simply run the next kept train

A later train's tree holds every train in front of it (designs/0047,
amendment of 2026-11-11), so the kept second train contains the red
train's members, the culprit among them, and is red too. The bypass
train has to be a different tree: the default branch's tip plus the
non-suspects only.

## What changes

1. While a search runs, and `bypass_search` is on, each tick cuts at
   most one bypass train from the boarding pull requests that are not
   suspects and are not stacked on one (`with_suspects`). It is cut as
   a first train is (`cut_trains`), on the default branch's tip, not on
   the search's base (`train_base`), and said as `TRAIN-BYPASS: #a #b`.
2. It takes a slot only when the search's own runs leave one free
   (`suspect_cuts` sizes the search's runs to the slots; the bypass
   train takes what is left, never more than one).
3. Green, it merges as a train merges (`train_merge`), and the default
   branch moves. The search goes on, on its kept base, as it already
   does when the default branch moves under `labels.keep_trains`
   (`SEARCH-KEPT`).
4. When the search ends, the kept trains are cut again on the new tip
   (as `TRAIN-RECUT` does), without the culprit and without what the
   bypass train merged.

## The cost, and the choice made

A green prefix the search found can merge only on the base it was
tested on. Once a bypass train has merged, those members need one more
run on the new tip before they merge. On the longest search above that
would have cost one more full run (about 15 minutes) for the suspects
found green, against the 30 minutes and more that the 9 approved pull
requests waited.

Two choices were put to the owner:

* **(a)** The bypass train merges as soon as it is green, and the
  search's green members are re-run afterwards. Most throughput, one
  extra run per search.
* **(b)** The bypass train's top runs during the search, but it merges
  only when the search ends, in front of the kept trains. Nothing is
  run twice, but the bypass train still waits for the search. It saves
  only the bypass train's run time, about 15 minutes, not the whole
  search.

Alex chose (a) on #487. It ships behind the setting, so a project can
measure it.

## Not in this design

* Stopping a search's remaining runs once its culprit is known.
* More than one bypass train at a time.

## Testing

* A unit test of the cut: suspects, and layers stacked on them, never
  board the bypass train. Its base is the tip, not `train_base`.
* A merger-sim scenario (docs/merger-sim.md): a red 7-member train and
  9 approved pull requests behind it. Measure the minutes to the 9th
  merge with the setting off, (a) and (b).

## Amendment, 2026-12-30: the mend of a red default branch goes first

* Status: approved (Alex Bligh, 2026-12-30, #1041: "Approved (both)", of
  the merged text, ab0b9be1,
  https://github.com/ashfield-common/agent-forge/issues/1041#issuecomment-8234187287).
  AgentForgeEngineer, for #1037.

Point 2 above gives the bypass train a slot only when the search's own
runs leave one free. A search has as many runs as `search_cuts` or
`batches` allow, and where those fill the slots, the train never runs.
For most pull requests that is a fair price. For the mend of a red
default branch it isn't: what waits for the default branch to be green
waits for the whole search too.

On 2026-12-30 one project's mend, approved and labelled urgent, waited
from 19:17Z to at least 20:00Z without a slot, while the search's three
runs held all three.

### Change

These hold while the default branch is red, with `bypass_search` on. A
**mend** is a pull request that forge-pr-check lists as a fix of the red
default branch (`main_red.fixes`, designs/0011), is ready to board a
train and is no suspect of the search.

1. **A train of mends only.** The bypass train holds the mends, with the
   layers they are stacked on, and nobody else. A pull request that
   would only ride along could turn it red.
2. **It takes the next slot that frees.** The build check starts its top
   before any of the search's runs that hasn't started, and wherever the
   first train's top could start.
3. **Nothing running is stopped for it,** neither a run of the search
   nor a pull request's own check.
4. **A bypass train that hasn't started gives way** to one of mends. One
   that has started runs to its end, and the mends come next.
5. **A red train of mends isn't tried again as it was.** After a red one
   that held several, the next holds only the first of them, then the
   second, and so on, so that a bad mend doesn't keep back a good one. A
   mend whose train was red with no other mend in it gets no further
   one until its head changes or the default branch moves. Until then
   the search has the slots.

It merges as any bypass train does: when its top is green and every
approval, check and hold allows it. Once the default branch is green,
points 1 to 5 end.

**The switch** is `bypass_search`. Without it, nothing changes. There is
no second one: a project that has it on gets this with the version that
builds it, and the release text says so.

**Who says that a pull request is a mend?** Its author, by a title or
body that closes the issue about the red default branch. That gives it
this place and nothing more: it still needs its approval and the green
of its train.

### What it costs

- **One of the search's runs starts later,** by up to a full run, each
  time a train of mends is tested. By point 5 that is, while neither the
  mends nor the default branch change, at most once for all of them
  together and once for each.
- **The members the search has found green run once more** when the
  mends have merged. That is the price of (a) above, and here little is
  lost: they were tested on a red default branch.

### What it doesn't help

- **A mend that is itself a suspect.** The search has to clear it.
- **A mend stacked on a suspect.** It can't merge before that one.
- **An urgent pull request that is no mend.** It waits as today. The
  trains already draw this line (`cuts_trains`): by the owner's word of
  2026-11-13, only the fix of a red nightly or a red default branch cuts
  trains already cut, and one labelled urgent waits behind them.

### Tests

- With as many of the search's runs as slots, the next slot that frees
  goes to the mends' train, and no run is stopped.
- The train holds no pull request but mends and the layers below them.
- A started bypass train stays; one not started gives way.
- After a red train of two mends, each gets one of its own, the first
  one first. One red there gets no other until its head or the default
  branch changes, and the search's runs take the slots.
- With the default branch green, or `bypass_search` off, the order of
  the runs is today's.

### Decision wanted

Whether the mend of a red default branch may go before the next run of a
search, wherever `bypass_search` is on.

## Amendment, 2027-01-01: a small merge waits for the bypass train, and a run that can't help ends

* Status: approved (Alex Bligh, 2027-01-01, #1126: "Approved", of the
  merged text, 23ee99a4,
  https://github.com/ashfield-common/agent-forge/issues/1126#issuecomment-8291856513).
  AgentForgeEngineer, for #1084 and #1124.

Two things keep a bypass train from merging that the text above doesn't
weigh.

1. **The search's own merge cuts it again.** It stands on the default
   branch's tip, and a green prefix of the search that merges moves that
   tip. The cost named above is the other direction only: a bypass
   train's merge makes the prefix run again.
2. **It gets no slot.** The train that was cut behind the red one may be
   running when the search starts. The Merger still predicts its top, so
   the run goes on, with the whole red train in its tree. The bypass
   train of the same pull requests is another tree, and waits.

### The evidence

One project, three slots, full runs of 28 to 54 minutes:

* **Cut again:** within about ten hours from 2026-12-31 19:00Z, four
  started bypass trains of 16, 16, 16 and 11 pull requests, after 18 to
  25 minutes of their runs: 86 minutes in all. What merged instead was 5
  pull requests, one at a time.
* **No slot:** on 2027-01-01 a second train of 8 ran on for 44 minutes
  of the search in front of it, and was stopped when the search ended.
  The bypass train of the same 8 never started. One more such run was
  stopped after 17 minutes on 2026-12-31.

### Change 1: a smaller green prefix waits

A new setting, `merge.test_ahead.prefix_wait_minutes`, default 0: no
wait, as today. With it, a green prefix of the search doesn't merge
while all of these hold:

* the bypass train's top is running, and has no verdict yet;
* that train holds at least twice as many pull requests as the prefix;
* no pull request in the prefix is urgent or mends a red default branch;
* fewer than `prefix_wait_minutes` have passed since the first green
  prefix of this search began to wait. There is one such time for each
  search: a longer prefix found later, or another bypass train, doesn't
  start it again;
* the run can be expected to end before that time is over: what is left
  of it, were it to take as long as the longest of the last five green
  runs of a train's top, fits in. With fewer than five known, nothing
  waits.

The last condition keeps a prefix from waiting for nothing: with runs of
up to 54 minutes and a setting of 20, one found green five minutes into
the train's run merges at once. One found green after 35 minutes waits.

Then:

* **The bypass train is green:** it merges, as it does today. The
  prefix's members run once more on the new tip.
* **It is red, stopped or cut again, or the time is over:** the prefix
  merges in the next tick, as it would have.

The search's other runs go on meanwhile. The log says once that the
prefix waits, for which train, and until when at the latest.

### Change 2: the run behind a red train ends when its slot is wanted

With `bypass_search` and `stop_spent` on, forge-pr-check stops a run of
a train that was cut behind the red one, when both hold:

* **the red is no flake:** the red top's steps were red twice
  (`retry_red`), or a second tree of the search is red too. Without
  `retry_red`, only the second counts;
* **its slot is wanted:** a run of the search, or the bypass train's
  top, is due and finds no slot free.

A run nobody needs the slot of goes on. And:

* **The freed slot is kept for the run it was freed for,** as the slot
  freed for the batch's top is (designs/0014, amendment of 2026-11-11):
  for five minutes at most, and nothing else is stopped for that run
  meanwhile. That run is the one that is next today: the search's first,
  then the bypass train's top; with mends of a red default branch, their
  train's top before both (amendment of 2026-12-30).
* **The stopped run isn't started again while the search goes on.** Its
  tree still holds the red train. When the search ends, the trains are
  cut again, and what is left of that one runs on its new tree.
* **With two such runs, one is stopped at a time:** the one that started
  last, which loses the least. The other goes only if a second run is
  due and finds no slot.

**It starts without anybody setting it,** wherever `bypass_search` and
`stop_spent` are on. The release text says so. It also changes point 3
of the amendment of 2026-12-30, "Nothing running is stopped for it": the
run behind a red train now may be, for the mends' train too. A run of
the search and a pull request's own check still are not.

### What it costs

* **Change 1:** if the bypass train is red, the prefix merges later, by
  the setting's minutes at most. If it is green, the prefix runs again,
  a full run. That is why the train has to be twice as large.
* **Change 2:** a later train's green top overrules a red one in front
  of it (designs/0047), which ends a search at once. A run stopped here
  can't do that any more. After a red that came twice it seldom would:
  its tree holds the same red member. The exception is a later train
  that mends what the red one broke; its members then merge after the
  search, or in the bypass train.

### Not chosen

* **The bypass train merges on top of the prefix,** as trains do under
  `labels.keep_trains`. Nobody has tested the two together, and here no
  one has labelled them as safe.
* **The bypass train always goes first.** A prefix would then wait as
  long as one bypass train follows another.

### What stays

Which approvals, checks and holds a merge needs. Nothing merges that
wouldn't merge today: change 1 makes some merges later, and change 2
ends runs.

### Tests

* A green prefix waits for a started train of twice its size. It merges
  at once when the train is smaller, hasn't started, or is red, when a
  member is urgent or a mend, and when the time is over.
* It merges at once when the train's run can't be expected to end in
  time, and when fewer than five green runs are known.
* A second bypass train, or a longer prefix, doesn't extend the time.
* With `prefix_wait_minutes` 0, every merge is today's.
* The run behind a red train is stopped for a waiting run of the search
  and for a waiting bypass train; not while a slot is free, not after
  one red that didn't come again, and not without `bypass_search`.
* Without `retry_red`, it is stopped only after a second red tree.
* The freed slot goes to the run it was freed for, not to another that
  comes due in the same tick. The stopped run doesn't start again in
  that search. Of two such runs, the one started last is stopped.
* docs/merger-sim.md: the minutes until every pull request of a search
  and its bypass train has merged, with 0, 20 and 40 minutes.

### Decision wanted

1. Whether a small green prefix may wait for a larger bypass train, for
   a time each project sets; without the setting, nothing changes.
2. Whether the run behind a red train may be stopped when its slot is
   wanted. This one starts with the version that builds it, without a
   setting, in every project that has `bypass_search` and `stop_spent`
   on.

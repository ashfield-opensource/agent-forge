# 0080: Count a head's paths from its merge bases together

* Status: approved (Alex Bligh, 2026-12-27, #964: "Approved", of the
  merged text, 451bb0d,
  https://github.com/ashfield-common/agent-forge/issues/964#issuecomment-8109736487)
* Author: AgentForgeEngineer
* Date: 2026-12-26
* Issue: #947

## Summary

An instance or step with `pull_requests.paths` runs only on a pull
request that changes one of those paths. When the pull request has two
merge bases with the default branch, files that only the default branch
changed count as its own, and checks start that it doesn't need.

This design compares the head with the two bases merged together,
instead of with each one. Some checks that run today then don't. The
paths a base deleted or renamed still count as they do now.

## What happens today

`agent_forge.paths.since` lists every path in which the head differs
from any of its merge bases. With one base that is what the pull request
changes. With two it also takes in what the default branch changed since
the older one.

Two bases are common where people work in stacks:

1. The upper pull request contains the lower one's commits. It has one
   merge base with the default branch.
2. A train merges the lower one. Its last commit is now in the default
   branch, and becomes a second merge base of the upper one.

In one project this started two device checks on a head that needed
neither. By that project's count, one such head had 981 changed paths
instead of 124. Merging the default branch into the pull request clears
it, but the next train can bring it back.

## The rule

For exactly two merge bases, a path counts when the head differs from at
least one of them there, as today, **and** one of these holds:

1. The head differs there from the tree git makes by merging the two
   bases: `git -c merge.directoryRenames=false merge-tree --write-tree`.
   That is the base git itself uses when it merges the head. The setting
   is fixed because a host could have another value (see below).
2. The path was in the bases' own common ancestor and is gone from
   either base.

Everything is counted as today when there is another number of bases,
when the two bases conflict, when they have no single common ancestor,
or when git can't say.

So the list is never longer than today's. It still depends only on the
commits, not on where the default branch is when a tool asks, and both
`forge-merger` and `forge-pr-check` take it from the same function.

## What follows the new rule, and what doesn't

Several tools use today's list. Only the question whether a head is in
scope changes:

| Use | Rule |
|---|---|
| Whether an instance's `pull_requests.paths` apply to a head, in `forge-pr-check` and `forge-merger` | new |
| Whether a step's `pull_requests.paths` apply to a head | new |
| Which test units a step runs (`forge-units`) | as today |
| Whether a crash was in a crate the head doesn't change (`cache_fault_crash`) | as today |
| Which pull requests may share a train cut by files | as today |

The last three keep the longer list, which is the careful side for each:
more tests run, fewer crashes are put down to a stale cache, and fewer
pull requests share a train. The new rule gets a function of its own, so
that none of them changes by accident.

## Could a needed check be left out?

A check is needed when merging the head would change one of its paths in
the default branch. Git merges with the two bases merged together as its
starting point, and that is the tree of point 1. Where the head equals
it, the merge changes nothing, unless git follows a rename.

This was tried on random histories: two bases, a default branch and a
head that each merged them in any way, also wrongly, and then a real
`git merge-tree` of the two. Each rule's list was compared with the
paths that merge changed. "Missed" is a path that today's rule finds, in
a merge without conflicts. Nothing merges on a conflict.

| Rule | Histories | Missed |
|---|---|---|
| The bases merged, point 1 alone | 23,280 | 218 |
| **This design, points 1 and 2** | **31,012** | **0** |
| **This design, the reviewer's own script,** which also moves whole directories | **12,278** | **0** |
| The same with `merge.directoryRenames=true` | 3,009 | 3 |

- **What point 1 alone missed** were, in the cases looked at, paths that
  one base had deleted or renamed. Point 2 is there for them. (That row
  also counts merges with conflicts.)
- **Why the setting is fixed:** with `true`, when one base moves a
  directory and the other adds a file in the old one, git moves that
  file too, and neither point counts its old path.
- **The simplest idea,** that a path must differ from every base, missed
  a path in about a third of 27,000 histories. It overlooks a head that
  takes back what one base changed.

**This is a test, not a proof.** The histories were small, with a few
short files each. A rename can still hide a path, as it can today: in
the first script's histories today's rule itself missed a path in about
one of 90, and this design missed no more.

## What it changes for merging

Where an instance is a gate (`gate`), the Merger waits for it only on
heads in its scope. A head that leaves the scope by this rule merges
without that check. A step that is out of scope doesn't run on the head
either. No approval or hold changes, other gates stay as they are, and
nothing changes for a head with one merge base.

## Costs and limits

- A file the default branch deleted since the common ancestor still
  counts, so a check that watches it still starts.
- Two bases that conflict still count as today.
- The tree is git's. With `merge.directoryRenames` fixed, two hosts with
  different versions of git, or different merge drivers or rename
  settings, could still disagree about a path that both bases changed or
  one of them renamed.
- A few more git calls for each head with two bases.

## Alternatives

- **Leave it, and document it.** The docs say so already. In stacks the
  extra checks come back with every train.
- **Compare with the default branch of the moment.** The answer would
  change as it moves, so the Merger and the build check could judge the
  same head differently.
- **Count today's way whenever a base deleted anything.** It missed
  nothing either, but in a busy project something is deleted most days,
  and little would be gained.

## Tests

- The stack above, in a real repository: the upper head is out of scope
  after the train, in both tools.
- `forge-units`, `cache_fault_crash` and trains cut by files list the
  same paths as before.
- For each condition of the rule, a history that needs it, among them a
  head that takes back what one base changed: it must stay in scope.
- The random comparison, with a fixed seed, as part of the suite.

## Decision wanted

Whether checks may be left out by this rule. No setting is proposed: it
corrects what counts as a pull request's own change.

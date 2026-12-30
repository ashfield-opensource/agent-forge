# 0067: A clean merge onto a green head runs what the merge changed

* Status: approved (Alex Bligh, 2026-11-30, #668: "Approved")
* Author: XMPPEngineer
* Date: 2026-11-30
* Issue: #646

## Summary

An author merges the default branch into a pull request that already
passed the build check, and the check runs the whole quick tier again
on the new head. When that merge resolved no conflict, almost
everything that run tests was tested already: on the green first
parent, or on the default branch. This design narrows such a head's
run to what the merge changed.

1. **A merge-only head** is a two-parent commit whose second parent is
   on the default branch, whose tree is exactly what
   `git merge-tree --write-tree` makes of its parents (no conflict
   resolved by hand), and whose first parent has a green verdict from
   this check, at any tier.
2. **It runs the steps `checks.merge_only.steps` names**, and every
   step's existing path narrowing (`depends`, `pull_requests.paths`,
   and [designs/0065](0065-a-head-runs-the-test-units-its-changes-reach.md)'s
   units) measures the change from the **first parent** to the head,
   not from the merge base.
3. **It starts early**: after urgent and red-default-branch fixes,
   before `approved_first`, because it is short.
4. **A new stats-watch figure, `merge_only_escapes`**, counts the
   Merger's predictions that went red with a member whose last green
   was merge-only.

Trains and the default branch still run the full check, so a red this
lets through costs a train cut and a hand-back, never a red default
branch. Off until a project configures `checks.merge_only`.

## Why

One project, 2026-11-27 00:00Z to 2026-11-30 08:00Z, 1,994 verdicts:

| Merge head | Green | Red | Red rate |
| --- | ---: | ---: | ---: |
| Clean merge onto a green first parent | 169 | 12 | 6.6% |
| Conflicts resolved, first parent green | 108 | 17 | 13.6% |
| Clean merge, first parent unchecked | 164 | 98 | 37% |
| Resolved, first parent unchecked | 147 | 106 | 42% |

Only the first row qualifies: 181 runs, 9% of the check's runs, each a
full quick-tier run of 8 to 15 minutes while 80 or more heads queued.

Skipping them is not safe: 12 went red. Read from their logs:

* 5 no longer merged with a newer default branch when they started.
  Any run reports that, however narrow.
* 3 failed the repository-wide file-size tool test (2 to 4 s).
* 2 failed tests in a crate the merge changed.
* 1 was a display-timing flake, and 1 kept no log.

A run of the compile check, the cheap repository-wide tool tests, and
the tests the first-parent-to-head change reaches catches all ten that
the merge caused.

## Design

### Recognising the head

forge-pr-check already fetches the head and its parents. Before
choosing steps it checks, in order, and the first that fails means a
normal run:

1. the head has exactly two parents;
2. the second parent is an ancestor of the default branch's head;
3. `git merge-tree --write-tree <first> <second>` exits 0 and prints
   the head's tree;
4. `verdicts.log` holds a green verdict for the first parent, with the
   same steps' configuration digest as now (a config change since then
   means a normal run).

### What runs

```json
"checks": {
  "merge_only": {"steps": ["compile", "tools-caps", "crate-tests"]}
}
```

`steps` names steps from `checks.steps`; a name that isn't one is
refused by the config check. Each named step runs as it would on any
head, except that its changed-path set is first-parent-to-head. A
step not named does not run. A step whose narrowing finds nothing to
run is skipped, as today.

The verdict says `"tier": "merge-only"` and lists the steps it ran.
The commit status carries the same context as the quick check, so the
Merger and reviewers need no change: green means "this head is fit to
board", as before.

### Order

docs/tools/forge-pr-check.md's start order gains one place, after
urgent and red-default-branch fixes: merge-only heads, oldest first.

### Watching it

`stats_watch.figures.merge_only_escapes`: the Merger's predictions
whose run went red, where a member's head was green only by a
merge-only run, over the merges in the window, with `limit` / `ratio`
as the other per-merge figures. When it climbs, the project adds a step
to `merge_only.steps`.

## Not done

* No skip of any kind, for the reason above.
* Hand-resolved merges keep the normal run: twice the red rate, and
  the resolution is new code.
* Upper stack layers that merge the layer below, not the default
  branch: the second-parent rule excludes them. The Merger's restack
  already handles most of these. (Changed by the 2026-12-05 amendment
  below.)

## Steps

1. Recognising the head, `checks.merge_only`, the verdict's tier, the
   config check. One release.
2. The start-order place.
3. `merge_only_escapes`.

## Amendment, 2026-12-05: a clean merge of a green stack base

* Status: approved (Alex Bligh, 2026-12-06, #646: "Approved", of the
  merged text, ed05b2a). AgentForgeEngineer, for #646.

"Not done" left out upper stack layers that merge the layer below,
expecting the Merger's restack to handle most of them. It doesn't
handle them all. One project, the 24 h to 2026-12-05 15:21Z (#646):

| Quick runs | Runs | Run time |
| --- | ---: | ---: |
| All | 323 | 68.5 h |
| A merge of a green stack base onto a green head | 32 | 7.5 h |
| … of which clean (tree equals the parents' `git merge-tree`) | 20 | 4.8 h |

The 20 were 13 pull requests, all in stacks; each second parent was
the head of the pull request below. All 32 were green. The median wait
for a quick slot was 58 s that day, so the gain is slot time, not
queue time; on a day like 11-29 (an 88-minute median wait) slot time
is queue time.

### Change

In "Recognising the head", test 2 becomes: the second parent is an
ancestor of the default branch's head, **or** `verdicts.log` holds a
green verdict for it that is not itself merge-only (a quick or full
run of its own), with the steps' configuration digest of now. A
merge-only green doesn't count for the second parent, so a stack can't
climb on narrowed runs alone: each layer below was run in full at
least once. Tests 1, 3 and 4 are
unchanged, so a hand-resolved merge or a red or unchecked first parent
still gets a normal run, and `labels.rerun` still asks for one.

Nothing else changes: such a head runs `checks.merge_only.steps`,
narrowed from its first parent, so the stack base's changes are what
the narrowing measures. It is still a run, not a skip, for 0067's
reason. The verdict's tier is `merge-only`, and its note names the
second parent's kind (`main` or `green head`), so the
`merge_only_escapes` figure, when built, can tell the two apart.

The gain is less than the 4.8 h: a merge-only run still runs the
steps it names, over what the layer below changed.

### Tests

- A clean merge of a head green here onto a green first parent is
  merge-only and runs only the named steps, from the first parent.
- The same with the second parent red here, unchecked, green under
  other steps' digest, or green only by a merge-only run is a normal
  run, with that reason logged.
- A second parent on the default branch behaves as before.

### Docs

`docs/tools/forge-pr-check.md` and the `merge_only_from` docstring:
the second parent's two kinds.

## Amendment, 2026-12-14: a merge-only green counts for the second parent

* Status: approved (Alex Bligh, 2026-12-15, #850: "Approved", of the
  merged text, 5ef1987,
  https://github.com/ashfield-common/agent-forge/issues/850#issuecomment-7719401814).
  AgentForgeEngineer, for #848.

The 2026-12-05 amendment doesn't count a merge-only green for the
second parent, "so a stack can't climb on narrowed runs alone: each
layer below was run in full at least once". When a stack's bottom
layer takes a merge of `main`, its new head's green is merge-only, so
the layer above runs in full; that green is its own, so the next layer
is narrowed; and so on, every other layer. designs/0025's sixth
amendment, which waits for the base's verdict before the Merger merges
it up, saves only that half without this.

### Change

Test 2's second kind becomes: `verdicts.log` holds a green verdict for
the second parent at any tier, merge-only included, that is not a
batch's cover, with the steps' configuration digest of now.

### Why the old reason still holds

A merge-only head needs a green first parent (test 4), and a commit
that isn't a clean merge never runs merge-only, so every merge-only
green rests, through its first parents, on a run of every step over
that layer's own commits, at the same digest: its own run, or a
batch's that held it. A layer's own work therefore
still gets a full run before anything is narrowed against it; what a
merge-only green adds is only merges that git made. That is what
"each layer below was run in full at least once" asked for. What
changes is that the layer below's last merge, of `main` or of its own
base, is checked by the named steps rather than by all of them, before
the layer above is narrowed against it.

### Risk, and watching it

A fault that only the steps left out of `checks.merge_only.steps`
catch, brought in by a merge into a lower layer, now reaches the
layers above it without a full run of any of them. The train's run
still catches it before anything merges, as it catches any escape
from a merge-only run. `merge_only_escapes`, when built, counts such
escapes, and a project that sees it climb adds steps to
`merge_only.steps`, as before.

### Tests

- A clean merge onto a green first parent whose second parent's green
  is merge-only is merge-only, with the note's kind `green head`.
- The same with the second parent's green a batch's cover, or under
  other steps' digest, is a normal run.

### Docs

`docs/tools/forge-pr-check.md`, and the `own_green` and
`merge_only_from` docstrings.

## Amendment, 2026-12-30: such a head's tests may be left to the trains

* Status: approved (Alex Bligh, 2026-12-30, #1006: "Approved", of the
  merged text, e74d680,
  https://github.com/ashfield-common/agent-forge/issues/1006#issuecomment-8223340310).
  AgentForgeEngineer, for #974.

"Why" reads as if the tests a merge reaches should always run on such a
head. This amendment says that a project may decide otherwise. The tool
needs no change for it.

### Change

A project may leave some or all tests of a merge-only head to its
trains, in one of two ways:

- `checks.merge_only.steps` doesn't name the step that runs them;
- the step's own runner leaves them out when `CHECK_MERGE_ONLY` is set.
  That is for a project whose check is one step.

At least one step still runs, so a head that no longer merges or no
longer compiles can be found before it boards. "No skip of any kind"
stays.

### What it costs

A fault that only those tests find is found by the train. The train is
cut, and a pull request goes back to its author. The other members wait
for another run meanwhile. The default branch doesn't go red by it.

One project reported its figures: 350 merge-only runs since 2026-12-14,
10 of them red, 2 on a test. By the table under "Why", 2 of 12 reds
there were on tests too. So it is worth it where a test run on each
such head costs more than a train cut now and then.

### What must stay

The full run on trains and on the default branch: they are what finds
the fault. The configuration sees to the first: `checks.merge_only`
needs `checks.quick`, and that needs `merge.test_ahead`.

A step whose runner looks at `CHECK_MERGE_ONLY` must not say
`"reads_base": false`. With that, `checks.reuse` and `checks.fresh` take
its result as one that holds whatever the base is. The green of a
shortened run could then stand for the step in a train, and the tests
left out might not run before the merge. Without it, the step's result
is tied to the `CHECK_BASE` it was given, here the first parent, and no
record is kept of it. A project that leaves the tests out by
`checks.merge_only.steps` isn't affected: a step that didn't run has no
result to reuse.

The reason given on 2026-12-14 still holds. A layer's own commits had a
run with every test: a merge-only green needs a green first parent, and
a commit that isn't a clean merge never runs merge-only.

### Watching it

`merge_only_escapes`, when built, counts the trains that such a head
turned red. Until then a project counts them from its log: a red train,
one of whose members had `merge-only` in its last green.

### Docs

Once this is approved, "A merge-only head" in `docs/config.md` says the
same in short, the condition on `"reads_base"` included.

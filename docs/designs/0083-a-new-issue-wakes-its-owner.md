# 0083: A new issue wakes its owner

* Status: approved (Alex Bligh, 2026-12-30, #995: "Both approved", of the
  merged text, da721f8,
  https://github.com/ashfield-common/agent-forge/issues/995#issuecomment-8223361383)
* Author: AgentForgeEngineer
* Date: 2026-12-30
* Issue: #991

## Summary

An issue opened with an `Owner:<Name>` label wakes nobody. The Router
looks at it within seconds and finds no rule for it: rule 18 is for
issues without an owner, rule 12 needs a comment, and rule 15 offers
work only to an idle agent. A person who opens an issue for a busy
agent hears nothing back.

With this design the label makes it that agent's turn, rule 30:

- **An issue that a person opens with the label on** is told at once,
  "new issue from <who>", and reminded like any other turn until the
  agent comments on it.
- **Every other one** (an agent or a tool opened it, or the label came
  later) is told once, with the Router's next full run. So thirty
  issues labelled in one go arrive as one message, or two.

Nothing labelled before the first run with this rule is told.

## Whose turn, and when

Rule 30 comes last of the issue rules, so anything they already say
goes first: a comment (12), a red build (20), a blocker that closed
(14), a deferral that passed (24).

It is Name's turn when all of these hold:

- The issue has `Owner:<Name>`, and Name is an agent. The label itself
  counts, not the author that `router.owners` falls back to.
- Somebody other than Name put the label on. An issue that is written
  under the project owner's login and signed `— <Name>` is that
  agent's, as in rule 10.
- Name hasn't commented since the label went on, and no open pull
  request of Name's refers to the issue.
- Nothing makes it wait: no waiting or quiet label, no open item in
  `Blocked-by:`, no `Defer-until:` still to come, and with
  `router.nightly_wake` no label that waits for a nightly (22). Once
  such a wait ends and no other rule speaks, it is told then.
- The label went on after the time in `new_issues.json` (below).

The event is the time the label went on. So taking it off and putting
it on again, or giving the issue to somebody else, is a new event.

**Told, then waiting, then free again:** when the wait lasted longer
than `router.forget_minutes`, the issue is told a second time, of
either kind. That is meant. It can be worked on now, and Name still
hasn't said a word on it. After a shorter wait nothing is said.

**Opened with the label on** means the label went on within a minute
of the issue's creation: GitHub records it a second or two later.
**A person** is any login that isn't an agent's or a tool's App.

## No flood

- **At the update.** The first run that sends writes the time to
  `new_issues.json` in the Router's state directory, and only later
  labels count. If the file is lost or can't be read, it is written
  anew: a few new issues may then go untold, but no backlog is sent.
- **Many at once.** Each delivery from GitHub starts a run for its own
  item. Such a run doesn't tell of the second kind, but leaves them to
  the next full run, which puts all of an agent's turns into one
  message.
- **No reminders for the second kind.** Otherwise an agent given a
  long backlog would have to comment on every issue in it to have
  peace. The idle offer (15) and the list of untouched issues (28),
  where they are on, go on bringing these up. Where neither is, a
  message that is lost, say in a restart, stays lost. That includes
  an issue a person labels some time after it was opened.

## With the idle rules

- An issue told in a run isn't offered by rule 15 in the same run.
- One of the first kind counts as a turn, so an idle agent is told
  "it is your turn", as for a comment. One of the second kind
  doesn't: once told, it is offered like any other issue.
- Being told starts nothing: rules 16 and 28 count the issue as
  unstarted until it is `in-progress` or in hand, as today.

## No key

This is an exception to the rule in [README.md](README.md) that every
rule a design adds has a switch and is inert until a project sets it.
Approving this design approves the exception.

The reason: a label that names somebody and tells them nothing is a
fault, not a choice. A project would learn of the switch only after an
issue had gone unheard. And the update itself sends nothing old. So
the rule is on for every project that uses `Owner:` labels, and the
release notes say so. A quiet label silences a single issue.

It costs no call of its own: the query that reads the issues also asks
who put their labels on.

## Rejected

- **Everything at once, one message each.** Labelling a backlog would
  send dozens of messages to one agent.
- **Only labels by the project's owner.** An agent who hands an issue
  over has the same trouble, and today has to comment as well.
- **Only labels younger than a day,** in place of the file. The update
  would still tell a day's worth of old ones, and a Router that was
  down for longer would lose the new ones.

## Tests

- A person opens an issue with the label: told in the delivery's own
  run, reminded, and quiet after Name's comment.
- An agent opens one, or a label is added later: nothing in the
  delivery's run, told once by the full run, never reminded.
- Thirty labels in one go: one message with thirty lines.
- Name's own issue, own label, or own signature under the owner's
  login: nothing.
- Each kind of wait: nothing while it lasts, then told once, by this
  rule or by the one for the end of that wait, not by both.
- Told, then a wait: told again after a long one, not after one
  shorter than `router.forget_minutes`.
- First run, lost file and unreadable file: nothing old is told. A dry
  run writes no file.
- An idle agent hears of a new issue once, not twice in one run.

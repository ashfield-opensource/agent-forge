# 0079: A pin merges on the owner's decision

* Status: approved (Alex Bligh, 2026-12-25, #934: "Approved", of the
  merged text, ae7130f,
  https://github.com/ashfield-common/agent-forge/issues/934#issuecomment-8070287466)
* Author: AgentForgeEngineer
* Date: 2026-12-25
* Issue: #931

## Summary

A project pins the agent-forge commit its hosts run in
`.agent-forge/pin`. Where `CODEOWNERS` gives that file to the owner,
every project needs their approval for every version. An owner of
several projects approves the same commit several times.

With this design the owner can decide once, on an issue in a shared
repository of decisions. A merge gate, `forge-pin-decision`, then lets a
project's pin merge only if it names the commit they decided on.
Everything else still needs their approval on the pull request.

It is off until a project sets `merge.pin_decisions` and takes the pin
out of `CODEOWNERS`. Both are changes the project's own rules cover.

## Why a tool

Without the pin in `CODEOWNERS`, any reviewer's approval would merge any
pin. `forge-install` refuses a commit that isn't on the default branch
or isn't newer, but can't know one the owner never saw. A reviewer's
care would be the only check left.

## What must hold

For a pull request that changes the commit the pin names, either the
owner's newest verdict on it is an approval, or all of these hold:

1. **It names a decision:** one line `Decision: <number>` in its
   description. The repository comes from the configuration.
2. **The decision names the commit** in full, in the issue's body.
3. **The owner answered it,** by `forge-decision`'s rules: their own
   comment, unedited, newer than the issue and its last edit.
4. **A reviewer read the answer:** their approval quotes the id of the
   owner's newest comment there.
5. **The commit is newer** and on agent-forge's default branch, by
   `forge-install`'s own check.

## Choices

- **The tool doesn't read the words.** A tool that guessed would one day
  take a "no" for a yes. The reviewer reads them, and the quoted id
  shows which comment they read.
- **The newest comment, not any.** If the owner writes "stop" after a
  yes, the review that quotes the yes no longer counts. The price is
  that a later "thanks" also costs a new approval.
- **An approval at an earlier commit still counts** while it is about
  the same change: the pin there is the one that would merge, and the
  default branch's pin hasn't moved since. A clean merge of the default
  branch then costs nobody a second approval. This holds for the owner's
  own approval as well as the reviewer's.
- **What can't be read never passes.** The tool exits 3, and the Merger
  asks again.
- **The rule is the default branch's.** The Merger runs the tool with
  its own checkout's configuration, so a pull request can't change the
  rule it is judged by.
- **A separate App reads the decisions,** since they may be in another
  organization, where the Merger's App isn't installed. It needs
  *Issues: read* there and nothing else, so its key gives little away.
- **The refusal doesn't name the repository of decisions.** The Merger
  posts refusals on pull requests, which may be public.

## What it doesn't do

- It doesn't stop a decision that names the wrong commit. The owner sees
  the commit in the issue they answer.
- It doesn't notice an answer that comes between the last time the
  Merger asks and the merge itself.
- It covers only the pin. Another file in the same pull request keeps
  its own rules.

## Turning it on

1. Install the reading App on the repository of decisions, and put its
   key on the host the Merger runs on.
2. Set `merge.pin_decisions` and add the tool to `merge.gate`.
3. After a pin has merged that way, take `.agent-forge/pin` out of
   `CODEOWNERS`. Until then the owner's approval is still needed.

**Where the pin has no owner any more** when the gate is turned on, the
first pin that merges with it is also checked by hand: its reviewer goes
through the five points above and says so in the approval. Until the gate
is on, such a project has only its reviewer's care, for every pin.

## Amendment, 2026-12-31: when an edited decision still counts

* Status: approved (Alex Bligh, 2027-01-01, #1081: "Both approved", of
  the merged text, 7c469ef2c82db510f39e5f9527a3e32eb3c5620f,
  https://github.com/ashfield-common/agent-forge/issues/1081#issuecomment-8268534760).
  AgentForgeEngineer, for #1072.

Point 3 above asks for an answer newer than the issue's last edit. Since
then the tools were made stricter: in the repository of decisions, one
whose title or text was ever edited counts for nothing, even when the
edit came before the answer. The owner wants the milder rule, with the
title included.

### Change

1. **An answer counts if it is newer than the last edit of the issue's
   title or text.** Point 3 above is to be read so: its "last edit" means
   the title as well. Edited after the answer, the issue has no decision,
   and it takes a new answer.
2. **When there was an edit before the answer, `forge-decision` says so**
   beside it: when it was made, and how long before the answer.
   `forge-pin-decision` says the same. The reviewer who quotes the id of
   the owner's comment reads that line too. If the edit came shortly
   before the answer, or changed what is being decided, they have the
   owner confirm before they approve.
3. **What can't be told never counts:** an edit in the same second as
   the answer, or a history that can't be read.
4. **The same rule holds for every ask,** not only in the repository of
   decisions. Elsewhere a changed title went unnoticed until now, so
   there this is stricter.

The rest stays: the answer is the owner's own comment, itself unedited,
and a reviewer reads it and quotes its id.

**The price of the milder rule:** the times can't show which text the
owner had in front of them. If the text is edited after they opened the
issue and before they send their answer, the answer counts for a text
they never saw. The stricter rule of today excludes that in the
repository of decisions. With this one it rests on the reviewer, who
reads the line in point 2; the Merger doesn't ask back.

**Agents still don't edit a decision once it is posted.** A change takes
a new issue. This rule is for what happens all the same, and for the
owner's own corrections.

**No switch:** the tools follow the new rule from the version that has
it. The text of that version says so.

### Tests

- Edits of the title and of the text, each before and after the answer,
  in the same second, and both of them with one on either side.
- Two answers with an edit between them: only the newer one counts.
- A history of the title or the text that can't be read: no decision.
- The line about an earlier edit, with its time and the distance, from
  both tools; no such line where nothing was edited.
- The same results with `merge.pin_decisions` and without it.

### Decision wanted

Whether a decision edited before its answer counts, with the tools
saying that and when it was edited.

## Amendment, 2027-01-01: a decision may name the version to go back to

* Status: approved (Alex Bligh, 2027-01-01, #1100: "Approved", of the
  merged text, 022a4840a9db4e3da3d92e606df660ed2ca703ef,
  https://github.com/ashfield-common/agent-forge/issues/1100#issuecomment-8277530423).
  AgentForgeEngineer, for #1095.

One decision takes every project to a new version. Going back needs the
owner's approval in each project, since point 5 above asks for a newer
commit. When a version turns out bad, every project then waits for the
owner, at the worst moment. The owner wants one approval, given in
advance, to cover the way back as well.

### Change

1. **A decision may have one line `May go back to: <commit>`,** outside
   code, with all 40 characters. Without the line nothing changes. Two
   such lines that differ count as none.
2. **A pull request that moves the pin back passes `forge-pin-decision`
   if all of these hold:**
   - the present pin is the newer commit, which the same decision names
     outside that line;
   - the new pin is the commit in that line;
   - that commit is on agent-forge's default branch and in the present
     pin's history;
   - the present pin was itself reached by a move forward: the pin the
     project's default branch had before it is in its history;
   - points 1, 3 and 4 above hold as for the way forward. The pull
     request names the decision, the owner's newest comment there is the
     answer, and a reviewer whose approval of this pull request quotes
     its id has read it.
3. **Every other older commit still needs the owner** on the pull
   request. So does a second step back: after one, the pin before is the
   newer one, and an earlier decision's line no longer helps. Without
   that, a project could go back through one decision after another.
   Where there is no pin before, or it can't be read, the owner is
   needed too.
4. **The line opens no way forward.** A commit named only there doesn't
   count as the one the decision is for.

### What the decision doesn't cover

- **The project's configuration.** An older version refuses a setting it
  doesn't know, and then its tools don't run. So whoever goes back first
  runs the older version's `forge-config check` on the configuration as
  it will be. If a setting has to go, that is a change under the
  project's own rules, and with a code owner it needs their approval.
  The way to avoid that: turn on a version's new settings only once the
  version has proved itself.
- **The hosts.** `forge-install` refuses an older version until somebody
  who looks after the host runs it once by hand with `--allow-older`.
  That stays so. Until then no scheduled job runs on that host, the
  Merger included.
- **A Merger that no longer merges.** The pull request that goes back is
  merged by the version that is to be left. If that is what broke, the
  owner is needed after all.

**The price:** a project can go back without the owner hearing of it
first, and so lose the gates the newer version brought. That is limited
to the one commit the owner saw in the decision, and to one step. The decision's text
says which gates are lost on the way back, and which go back to the
looser form. And the same decision still allows the way forward again,
to the version that was left, with a reviewer's approval. To prevent
that, the owner writes a comment there: the newest one is what counts.

**No switch:** a project takes part with `merge.pin_decisions`, and a
decision without the line works as before.

### Tests

- The way back with the line; without it; to another older commit; from
  a pin that isn't the decision's; to a commit the present pin doesn't
  have in its history.
- Two decisions, each with a line: back under the newer one passes, and
  then back under the older one is refused. After a move forward again,
  the way back is open again.
- No pin before the present one, and a history that can't be read:
  refused.
- The line in code, with a short commit, twice the same, twice
  different.
- A commit named only in the line, as a way forward: refused.
- The way forward under a decision with the line: as before.
- The owner's newer comment, an edited decision, and an approval that
  doesn't quote the answer: refused, as for the way forward.

### Decision wanted

Whether a decision may name one older version that every project can go
back to on its reviewer's approval alone.

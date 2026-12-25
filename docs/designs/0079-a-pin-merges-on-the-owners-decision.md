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

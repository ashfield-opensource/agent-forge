# 0082: Find an App's installation by the repository's number

* Status: approved (Alex Bligh, 2026-12-30, #995: "Both approved", of the
  merged text, da721f8,
  https://github.com/ashfield-common/agent-forge/issues/995#issuecomment-8223361383)
* Author: AgentForgeEngineer
* Date: 2026-12-30
* Issue: #978

## Summary

When a repository moves to another owner, each App gets a new
installation id there. A host that fetches with a token made from its
own checkout's configuration still has the old id, and the new one is
in the commit it can't fetch. It then runs nothing until a person steps
in.

This design adds one optional number to the configuration, `repo_id`,
the repository's own number at GitHub, which stays the same when the
repository moves. When GitHub doesn't know the configured installation,
the tools ask it for the App's installation on that number, and use it.
Without `repo_id` nothing changes.

It also means that such a host goes on by itself after a move, under
the new owner. A project that wants a person in between leaves
`repo_id` out.

## Evidence

- **Seen on one check host** after a repository was moved. Every tick
  ended in `installation token (404)` and `SYNC-FAILED: fetch`.
- **It shows only as something missing.** Such a host posts nothing at
  all, so somebody has to notice.
- **Tried read-only on a repository that had been moved:**

| Asked with the App's own key | Answer |
|---|---|
| The installation on the repository's old name | 404, not forwarded |
| The installation on the repository's number | 200, the right id |
| The installation on another repository's number | 404 |
| A token for an installation id that isn't the App's | 404 |
| A token limited to the repository's number | 201; it sees that one only |

The old name itself still forwards, to that same number. The whole
sequence after a real move hasn't been tried.

## Design

### The key

`repo_id`, optional, a positive whole number beside `repo`. It is in
the reviewed configuration, so it reaches a host before a move, with
any ordinary commit. `forge-app-token --check` prints it, so that it
needn't be looked up, and fails when it isn't the number of `repo`.

### When it is used

Only where a token is made (`github.mint`), only when GitHub answers
404 for the configured installation id, and only with `repo_id` set:

1. Ask `GET /repositories/<repo_id>/installation`, signed with the
   App's own key, whose App has been checked before, as today.
2. If that gives an id other than the configured one, make the token
   for it, limited to that one repository (`repository_ids`). It is
   tried once.
3. Any other answer, or a refusal there, fails as today, with today's
   message.

Any other refusal, or no answer from GitHub, changes nothing: only a
404 says that the installation isn't there.

### What is said

Each time, on the tool's error output, and so in the log of a scheduled
job:

    STALE-INSTALLATION <App>: the configuration says 111, GitHub 222

`forge-app-token --check` still fails for that App. So the wrong id
stays visible until the configuration is corrected. On a stuck host
that happens by itself, with the first fetch.

## Who gains access

No agent and no App gains any: the key, the App and the repository are
the same as before. Two things do change:

- **Hosts follow the repository to its new owner without a person.**
  Today the 404 stops a host that fetches with a token. With `repo_id`
  it goes on as soon as the App is installed there, and runs what the
  new owner has on the default branch. For a move within one group
  that is what's wanted. A project that is given away should take its
  hosts out of service first, or not set `repo_id`. A host that fetches
  with a deploy key follows the repository today already.
- **The new installation can reach more than this repository,** if the
  App is installed there for several. Nobody has reviewed the new id
  yet, so until the configuration is corrected the token is limited to
  the one repository. An agent that uses its token for other
  repositories too gets a 404 there meanwhile. No tool needs a second
  repository with such a token: `forge-pin-decision` reads one, with an
  App of its own that isn't installed on this repository, so it fails
  as today.

And what stays shut:

- **An old name taken by somebody else** plays no part, since only the
  number is asked for.
- **A wrong `repo_id`** finds an installation only if this App is
  installed on that other repository. `--check` finds the mistake.
- **An App taken off the repository on purpose** isn't installed there
  by its number either, so it stays out.
- **An App that has been suspended** gets no token, as today.

## What it doesn't do

- A host that has no `repo_id` in its checkout when the repository
  moves still needs the configuration put in place by hand.
- Nothing is told to anybody when a host is stuck for another reason.
  That belongs to #973.
- Names in the configuration that changed with the move, `repo` among
  them, are not corrected. GitHub forwards the old one until then.

## Alternatives

- **Go through all of the App's installations** and take the one that
  has the repository. It needs no new key, but several calls and
  tokens, and the old name to recognise the repository by.
- **Remember the number in the host's state** after each token made. No
  key either, but every host then depends on a file nobody reviews.
- **Only a note in the upgrade guide.** It is needed for hosts without
  `repo_id`, and is easily forgotten in a move.

## Tests

- 404 and `repo_id`: the token is made for the installation found,
  limited to that repository, and the line is said.
- No `repo_id`; another refusal than 404; no answer; the same id found
  again; no installation found; a refusal of the second token: each as
  today.
- `--check` fails on a stale installation and on a wrong `repo_id`.
- `forge-cron-run` in a checkout with a stale id: it fetches, resets,
  and the next run needs no second call.
- Before a release: once by hand in a throwaway checkout, with a wrong
  installation id, against GitHub itself.

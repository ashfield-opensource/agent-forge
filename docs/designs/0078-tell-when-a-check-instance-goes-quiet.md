# 0078: Tell when a check instance goes quiet

* Status: approved (Alex Bligh, 2026-12-25, #923: "Approved", of the
  merged text, b860b6b,
  https://github.com/ashfield-common/agent-forge/issues/923#issuecomment-8060854426)
* Author: AgentForgeEngineer
* Date: 2026-12-25
* Issue: #921

## Summary

A check instance (designs/0021) runs on a host of its own and posts to
GitHub only when it has work. When its host stops starting it, that
looks just like having nothing to do, and nobody is told.

This design lets an instance leave a sign of life on GitHub every few
minutes, as a commit status, and lets the build check on the first host
read it. When the sign is older than allowed, the first host tells
whoever the project names, once and then at intervals, and once more
when the instance is back. It is off by default.

## Evidence

- **Seen once, on one macOS host.** Its scheduled jobs stopped being
  started, the check instance's two among them, as far as its own
  records show. Each job's last exit code was 0. Nothing on GitHub or
  on the project's other hosts showed a difference. It came to light
  only because another job on that host is watched from elsewhere.
- **An idle instance writes nothing.** With no head waiting, a tick
  prints `IDLE` to its own log and posts nothing.
- **The alerts there are don't cover it.** `merge.stall_alert` speaks
  once a pull request has waited, so only after the instance was
  needed. `checks.write_refused_alert` is sent by the instance itself,
  which here isn't running.

## Design

### The sign of life

With `alive` in its block, a posting tick of the instance posts a
commit status after it has read the open pull requests, if its last one
is at least `every_minutes` old:

- **State** `success`, and **context** the block's `context` with
  `-alive` added, for example `ci/mac-alive`. It gates nothing: neither
  the Merger nor a branch rule asks for that context. `forge-receiver`
  leaves out contexts it wasn't given, so a sign starts no tick.
- **Description**: the host, for example `mac-1 is being started`.
- **When it was made** is GitHub's `created_at`. The instance's own
  clock decides only which day it is.

So it shows that the host starts the tool, and that the tool can read
GitHub and write to it. It needs only the commit-statuses permission
the instance's App has already, and no new key on that host.

### On which commit

Both hosts must find the same commit without speaking to each other,
and GitHub takes at most 1000 statuses for one commit and context. So:

- **The day's commit** is found from the default branch's newest
  first-parent commit made before the day began (UTC). Pushes during
  the day don't move it.
- **In a quiet repository** that would be the same commit for weeks. So
  it is taken `9 - (d mod 10)` first parents further back, `d` being
  the number of the day, or the oldest there is. Within ten days it
  then moves forward every day, whatever is merged, so a commit is the
  day's at most once in them. With a sign every 15 minutes, the least
  allowed, that is 96, and in simulations of many patterns of merges
  no commit reached 1000 in the first 90 days. (Going `d mod 10` back
  would stand still through ten days of one merge each, and reach it on
  the 21st day.)
- **With fewer than ten commits,** the oldest is the day's more often:
  with only one, it reaches 1000 on the 11th day. GitHub then refuses
  the sign, so a repository that new should wait with `alive`.

The reader takes the newest sign on either today's commit or
yesterday's, or the last one it has seen, if that is newer. Today's
alone isn't enough: just after midnight it can hold only signs from ten
days before. The last one seen also covers a day's commit that moves,
when a commit made before midnight is pushed after it.

### Who notices, and who is told

The first host's build check (`forge-pr-check` with no instance) reads
the signs, as it runs on another host, already has the relay, and is
itself missed soon: without it no pull request merges, and
`merge.stall_alert` says so where the project has set it. Without that
setting nobody watches the reader, so `forge-config check` warns of
`alive` without `merge.stall_alert`.

Every `every_minutes`, for each block with `alive`, it reads the
statuses of the two commits, and takes the newest one with the
instance's `-alive` context that the block's `poster` made.

- **Older than `quiet_minutes`, or none:** it messages each agent in
  `tell` through the relay, as `write_refused_alert` does, naming the
  instance, its host, and when the last sign came. Its log says
  `INSTANCE-QUIET <name> since <time>`. It says so again every
  `retell_minutes`.
- **A sign again:** it says so once (`INSTANCE-BACK <name>`).
- **GitHub can't be read:** nothing is concluded, and nobody is told.
- **Just turned on:** where no sign was ever seen, `quiet_minutes` runs
  from the first read, so the instance's host has time to get the new
  configuration.

What it last saw and told is kept in `instance-alive.json` in its state
directory.

### Settings

In a block of `checks.instances`:

```json
"alive": {"tell": ["LeadDev"], "every_minutes": 15,
          "quiet_minutes": 60, "retell_minutes": 240}
```

| Key | Default | What it is |
| --- | --- | --- |
| `tell` | required | The agents messaged. `[]` only logs. |
| `every_minutes` | `15` | How often the sign is posted and read. At least 15. |
| `quiet_minutes` | `60` | How old the newest sign may be. At least twice `every_minutes`. |
| `retell_minutes` | `240` | How often the message is sent again while it stays quiet. |

Without `alive`, nothing is posted, read or told, as today. A host that
is switched off on purpose is left out by taking `alive` from its
block. A block whose `host` is the first host's own is refused with
`alive`: it would be watched by the host it runs on.

## What it doesn't do

- **It doesn't say why** a host is quiet, and starts nothing there.
- **It doesn't watch other jobs** on the host, such as
  `forge-install`. If the scheduler stops for all of them, the
  instance's own sign stops too.
- **It doesn't change what the Merger waits for.** A pull request that
  needs the quiet instance goes on waiting.

## Alternatives

- **Notice only when work waits:** a head in the instance's scope with
  no status from it for some time. It needs no sign, but it speaks only
  once a pull request is already held, and it would need every rule for
  what an instance leaves out (`paths`, `reviewed_heads`, `tier`, the
  label) a second time, on another host.
- **A message through the relay from the instance's host.** That puts
  the relay's token on a host 0021 wants to keep nearly keyless.
- **A push to a branch, or an issue comment.** Both need permissions
  the instance's App shouldn't have.
- **The sign on the default branch's tip.** It moves with every merge,
  so the reader would have to search back through commits for it.

## Tests

- The day's commit is the same from both hosts' checkouts, at any time
  of the day, after a merge during it, and in a repository with fewer
  than ten commits.
- An idle tick posts one sign per `every_minutes`; a tick without
  `--post`, or that couldn't read the pull requests, posts none.
- Just after midnight, yesterday's sign still counts, also on the 11th
  day without a merge, when today's commit holds signs ten days old.
- The last sign seen counts when the day's commit has moved.
- One merge a day for ten days, then none: no commit passes 1000 signs
  within 90 days.
- Quiet: told once, then every `retell_minutes`; back: told once.
- A sign by another App, or of another context, doesn't count.
- An unreadable GitHub tells nobody.
- The Merger's decisions are the same with and without the signs.
- Without `alive`, no request and no log line differs from today's.

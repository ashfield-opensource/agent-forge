# forge-pin-decision

`forge-pin-decision` is a [`merge.gate`](../config.md#keys) tool. It
lets a pull request that changes `.agent-forge/pin` merge only when the
owner has decided on that very commit. A project wants it when its owner
approves a new agent-forge version once, in a shared repository of
decisions, rather than on each project's pull request
([designs/0079](../designs/0079-a-pin-merges-on-the-owners-decision.md)).

## Usage

    forge-pin-decision --pr N --base SHA --head SHA

The Merger runs it for every pull request, from `merge.gate`. An agent
can run it by hand to see what is missing.

**The author** opens an issue in the repository of decisions whose body
names the new commit in full. Once the owner has answered, the author
puts one line in the pull request's description:

    Decision: 12

**The reviewer** reads the owner's answer, and approves with the id of
the owner's newest comment on that issue in the review's text.

## Options

| Option | Default | Meaning |
| --- | --- | --- |
| `--pr N` | required | The pull request. |
| `--base SHA` | required | The default branch's tip. |
| `--head SHA` | required | The pull request's head. |
| `-h`, `--help` | | Print the usage and exit. |

## Environment

| Variable | Meaning |
| --- | --- |
| `GH_TOKEN` | Reads the pull request and its reviews; the Merger sets it. |
| `FORGE_AGENT` | If set, and its App's token mints, that App reads them instead. |
| `FORGE_CONFIG`, `FORGE_CRON_CHECKOUT` | Where the configuration is: the first if set, else the default branch's checkout. |
| `FORGE_GITHUB_API` | The GitHub API base URL. Default `https://api.github.com`. |

## Configuration

[`merge.pin_decisions`](../config.md#mergepin_decisions) names the
repository of decisions and the App that reads it, and `owner` who
decides. Without `merge.pin_decisions`, only the owner's approval on the
pull request lets a changed pin merge.

## What it does

**A pull request that leaves the pinned commit alone passes** at once,
without asking GitHub anything.

**The owner's approval on the pull request is enough.** That is the way
to a commit no decision names, and to any older version but the one in
[Going back](#going-back).

**Otherwise all of these must hold:**

1. The description has one `Decision: <number>` line, outside code.
2. That issue's body names the new commit, all 40 characters of it.
3. The owner answered, by [forge-decision](forge-decision.md)'s rules: a
   comment of their own, not edited, newer than the issue and than the
   last edit of its title and body.
4. A reviewer whose newest verdict approves the change quotes the id of
   the owner's **newest** such comment in that review. A later "stop"
   thus undoes an earlier yes, and after any later comment the reviewer
   approves again. The tool never reads the words: whether they are a
   yes is the reviewer's to say.
5. The new commit is on agent-forge's default branch and has the present
   one in its history, checked by [forge-install](forge-install.md)'s
   own code. The installation is only read.

**An approval at an earlier commit still counts** while the pin there is
the head's and the default branch's pin hasn't moved since, so a clean
merge of the default branch needs no new one.

### Going back

A decision may name one older version that a project can go back to
without asking the owner again. Its issue then has one line, by itself
and outside code:

    May go back to: 0123456789abcdef0123456789abcdef01234567

A pull request that pins that commit passes with points 1, 3 and 4 as
above, for the same decision, if all of these hold as well:

* **The present pin is the commit the decision is for:** the issue's body
  names it in full outside that line.
* **The commit it goes back to is in the present pin's history,** and the
  present pin is on agent-forge's default branch.
* **It's the first step back.** The pin the default branch had before the
  present one is in the present pin's history too. After a step back it
  isn't, so an earlier decision's line doesn't open another one. A change
  of the other words in the pin file isn't a step. With no pin before, or
  one that names no commit, the owner is needed.

**The line must be one the owner could see and read:** one in code, in an
HTML comment, in a quotation, with a short commit, or with anything else
on it doesn't count, and neither do two that differ. A commit named only
on a line that speaks of going back is never the one the decision is for.

**What else going back takes:**

* Run the older version's `forge-config check` on the configuration
  first. It refuses a setting it doesn't know, and taking that out is a
  change under the project's own rules.
* After the merge, each host needs one run by hand with `--allow-older`
  ([forge-install](forge-install.md#going-back)). Until then none of its
  jobs run, the Merger included.
* The pull request is merged by the version that is to be left. If its
  Merger doesn't merge any more, this way is closed.

The same decision still allows the way forward again. If that isn't
wanted, the owner says so in a comment on it, as the newest one counts.

**Other files keep their own rules:** the tool looks only at the pin.

**What it prints never names the repository of decisions, the `url`
agent-forge is fetched from, or a path on the host**, since the Merger
may post it on the pull request. When it
says no token could be minted, `forge-app-token --token <app>`, run on
that host with its output thrown away, says why.

**When the pin may merge,** the line it prints also carries what
forge-decision says beside its answer: `UNVERIFIED-ORG-ROLE` when the
App can't read whether the owner is an admin of the organization,
`BEFORE-THE-ASK-WAS-EDITED` when an older answer was left out, and
`EDITED-BEFORE-THE-ANSWER` when the issue's title or body was edited
before the answer that counts. The refusal for want of a reviewer's
approval (4) carries them too, since the last one is the reviewer's to
weigh: if the edit came shortly before the answer, or changed what is
being decided, they have the owner confirm before they approve.

## For the reviewer, before you quote an answer

Quoting the id is what lets the pin merge, so read these first. Once an
approval quotes it, nobody is shown the line any more: this tool still
prints it, but the Merger shows a gate's words only when it refuses.

1. Run `forge-decision --repo <decisions> --issue <number> --answering
   body`, and read all it prints, not only the comment.
2. With `EDITED-BEFORE-THE-ANSWER`, the owner may have answered a text
   they never saw: whoever opened the page before the edit sees the old
   one. If the edit came shortly before the answer, or changed what is
   being decided, don't quote the id. Have the owner confirm the text as
   it stands, in a new comment on the same issue, and quote that one. If
   the text has to change, it takes a new issue.
3. Read the text as it stands now, and whether the owner's words are a
   yes to it.

## What it doesn't do

* **It doesn't notice a deleted comment.** If the owner's newest comment
  is deleted, by them or by an App that may write issues there, the one
  before it is the newest again, and an approval that quotes it counts
  again. The issue's timeline on GitHub shows the deletion.
* **It doesn't judge the words.** Whether the owner's comment is a yes is
  the reviewer's to read.

## Exit status

| Status | Meaning |
| --- | --- |
| 0 | The pin may merge, or isn't changed. |
| 1 | It may not; the line says what is missing. |
| 2 | The arguments or the configuration can't be used. |
| 3 | It can't tell for now: GitHub or git didn't answer, or the head moved. The Merger asks again. |

## Related

* [forge-decision](forge-decision.md), whose rules it uses.
* [forge-install](forge-install.md), which installs the pinned commit.
* [forge-merger](forge-merger.md), which runs the gates.

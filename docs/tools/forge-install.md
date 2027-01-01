# forge-install

`forge-install` keeps a host's agent-forge installation at the commit
the project pins in `.agent-forge/pin`. `forge-cron-run` refuses to run
any tool from an installation at another commit (`PIN-MISMATCH`), so
after a pin bump every scheduled job on the host waits, up to
`FORGE_CRON_PIN_WAIT_S` (10 minutes by default), and then stops, until
the installation moves. This tool moves it, between jobs or beside them, so
nobody has to log in to each host and check out the new release by
hand.

## Usage

    forge-install [--checkout DIR] [--install DIR] [--url URL]
                  [--wait SECONDS] [--versions] [--allow-older]
                  [--bin DIR] [--dry-run]

Run it from cron every minute or every few minutes. Run it directly,
**not** through `forge-cron-run`: that wrapper refuses to start anything
while the installation is off the pin, which is exactly the state this
tool is there to end.

    * * * * * FORGE_CRON_CHECKOUT=$HOME/widget-cron \
        $HOME/.local/share/agent-forge/bin/forge-install --versions \
        --url https://github.com/ashfield-opensource/agent-forge.git

Call it by the installation's own path, not through a link in
`~/.local/bin`, so the crontab still works on the first install. A run
with nothing to do reads only the pin and the installation, so running
it every minute is cheap. To see what it would do, run it by hand with
`--dry-run`.

## Options

| Option | Default | Meaning |
| --- | --- | --- |
| `--checkout DIR` | `$FORGE_CRON_CHECKOUT` | The project's cron checkout, whose `.agent-forge/pin` is followed. With neither, the tool exits 2. |
| `--install DIR` | this installation | The installation to move. When the tool runs from a release inside `<install>.d`, the default is the `<install>` symlink, not the release. |
| `--url URL` | the public repository, `https://github.com/ashfield-opensource/agent-forge.git` (`DEFAULT_URL` in the tool) | Where agent-forge is cloned from. An installation whose `origin` is anything else is refused, except one cloned from an earlier address of agent-forge (`MOVED` in the tool): its `origin` is re-pointed to `--url`, a `MOVED:` line says so, and the install goes on. A trailing `/` or `.git` doesn't count as a difference. Passing the default explicitly, as the README's cron lines do, changes nothing. |
| `--wait SECONDS` | `240` | How long to wait for running jobs to finish before moving the installation in place. Not used by `--versions`, except on its first run (see below). |
| `--versions` | off | Install each release beside the running one, in `<install>.d/<sha>`, and switch a symlink. Nothing waits for jobs ([designs/0015](../designs/0015-install-beside-never-under.md)). |
| `--allow-older` | off | Install the pin even when it isn't newer than what is installed. For one run by hand ([Going back](#going-back)), never in a crontab. |
| `--bin DIR` | `~/.local/bin` | Where the host links the tools. New tools get a link here (see below). |
| `--dry-run` | off | Say what would be done, or refused, and change nothing. |

## Environment

| Variable | Meaning |
| --- | --- |
| `FORGE_CRON_CHECKOUT` | The default for `--checkout`. |
| `HOME` | The home directory `--bin` defaults under. |
| `FORGE_QUIET_DIR` | The quiet directory, instead of `quiet.dir`. |

## Configuration

Of `.agent-forge/config.json` it reads one key, `quiet.dir`, and only
when it is about to [clear up](#clearing-up-in-the-checkout). It reads
one other file in the checkout: `.agent-forge/pin`
([config.md, The pin](../config.md#the-pin)). Its first word must be a
full 40-character commit SHA. Anything after it, such as the tag, is
for readers. A checkout with no pin file means nothing is installed.

The pin is read from the checkout as it is on disk. This tool doesn't
sync the checkout; the jobs that `forge-cron-run` runs from it do.

## What it does

Each run reads the pin, takes the installer lock, and then does one of
the following. It prints one line saying what it did.

**No pin.** It prints `NO-PIN` and exits 0.

**Another installer is running** for the same installation: it prints
`BUSY` and exits 0. So cron can start it every minute while an earlier
run still waits for jobs.

**It refuses rather than guesses.** It exits 2 and touches nothing when:

* the pin isn't a full SHA, or isn't on the default branch of `--url`
  (`BAD-PIN`);
* the pin's history doesn't have the installed commit (`NOT-NEWER`),
  without `--allow-older`;
* the installation's `origin` isn't `--url`, nor an earlier address of
  it (`FOREIGN`);
* the installation has local changes (`DIRTY`);
* without `--versions`, the installation is a symlink (`VERSIONED`:
  run with `--versions`);
* with `--versions`, the symlink points at nothing (`BROKEN`).

**Only the pinned commit is checked out**, detached, never a tag or a
branch, since a tag can move. And only one on the default branch of
`--url`: whenever the installation is to move, however it is laid out,
that branch is fetched afresh, and the pin must be its tip or a commit
in its history. Nothing is fetched by SHA. A pin that branch doesn't
hold is refused; a branch that can't be fetched leaves the installation
unchanged and exits 1. A host already at its pin fetches nothing.

**A `--dry-run` makes the same checks**, with the same refusals and exit
statuses. It fetches the default branch into a temporary directory, so
the installation isn't touched.

### Going back

The installation only moves forward: the pin must have the installed
commit in its history. The usual way to undo a release is a newer one
without the change. To go back to an older release at once, both of
these are needed, since `forge-cron-run` runs nothing while the
installation isn't at the pin:

1. Move `.agent-forge/pin` back to the older commit (where
   [forge-pin-decision](forge-pin-decision.md#going-back) is a gate, it
   says what that needs), and have each host's cron checkout at that
   change. Until step 2 is done on a host, the cron line's own runs
   there exit 2 with `NOT-NEWER`, and its jobs stop with `PIN-MISMATCH`.
2. On every host, run the cron line's command once by hand with
   `--allow-older`:

       FORGE_CRON_CHECKOUT=$HOME/widget-cron \
           $HOME/.local/share/agent-forge/bin/forge-install --versions \
           --url https://github.com/ashfield-opensource/agent-forge.git \
           --allow-older

   It prints `INSTALLED`. On `BUSY`, the cron line's own run was under
   way: run it again.

`--allow-older` lifts only this rule. The pin must still be on the
default branch of `--url`.

The pin file can't ask for `--allow-older`, nor for another `--url`:
both come only from the command line. That protects a host only as far
as its crontab is protected. Where the crontab is installed from a file
in the project's checkout, a change to that file can add either option,
so give that file a code owner, as for who may approve.

An installation cloned from another copy of agent-forge, such as the
source repository a public one is mirrored from, has a history of its
own. Its commit can't be compared with a pin from `--url`, so the move
is refused with `NOT-NEWER`, which says that the installed commit isn't
on that default branch. The command in step 2 moves it, once, and later
pins are compared as usual.

### In place (without `--versions`)

* **Already at the pin**: it prints `AT-PIN`.
* **No installation yet**: it clones into `<install>.new`, checks out
  the pin, and renames it into place, so a half-made clone is never the
  installation. It prints `INSTALLED`.
* **At another commit**: it fetches the pin while jobs go on running.
  Then it leaves the marker `<install>.install-wanted`, which makes
  `forge-cron-run` start no new job (`INSTALL-PENDING`). It takes the
  installation's lock, `<install>.lock`, exclusively. Each job
  `forge-cron-run` starts holds that lock shared for its whole run, and
  hands it on to what it starts, such as a build-check worker. So the
  exclusive lock means every job has finished. It then checks out the
  pin and removes the marker.
* **Jobs don't finish within `--wait` seconds**: it says which job it
  waits for (`WAITING: forge-pr-check --worker … still runs on the
  release installed now`), exits 1 and leaves the marker, so new jobs
  stay held off and the next run waits again. Nothing has failed. A host
  whose jobs run for long is better off with `--versions`, where nothing
  waits.
  A marker more than an hour old was left by an installer that died,
  and `forge-cron-run` ignores it.

### Beside (with `--versions`)

The installation is a symlink to `<install>.d/<sha>`, one clean clone
per release.

* **First run on a plain directory**: it moves the directory into the
  layout once, the in-place way (the marker, then the wait for jobs, up
  to `--wait`). The directory becomes `<install>.d/<its HEAD>` and the
  symlink replaces it.
* **Already at the pin**: it prints `AT-PIN`, and deletes old releases
  that are due (see below).
* **At another commit**: it clones the current release into
  `<install>.d/<pin>.new`, so its objects are hard links, points its
  `origin` at `--url`, fetches the default branch, checks out the pin,
  and renames it
  to `<install>.d/<pin>`. Then it renames a new symlink over the old
  one, so a job always sees one release or the other. It prints
  `INSTALLED ... beside it`.
* Jobs that start afterwards run the new release. A running job keeps
  its own: each holds `<release>.lock` shared. `forge-cron-run` puts
  the job's own release first in `PATH`, so what the job runs by name
  comes from that release too.
* **Old releases.** The release that stopped being current is marked
  with `<release>.retired` (a timestamp). Once it has been retired for
  ten minutes and no job holds its lock, it is deleted. A release that
  isn't current and has no marker (left by a run that died before
  switching) is marked now. Deleted releases are named on the output
  line.
* A failed clone leaves the symlink where it was.

### New tools get links

When the `--bin` directory already links at least one tool into the
installation, every executable `forge-*` tool the installation has and
the directory lacks gets a symlink there. These are printed as
`LINKED`. Nothing already in the directory is replaced, and a directory
that links nothing into the installation is left alone. So a host set
up as the README says can run a new tool by name from its first
release.

### Clearing up in the checkout

The Merger's trial merges leave objects in the cron checkout that
nothing refers to. Once there are too many of them as single files,
git's automatic clean-up can't get rid of them, says so in
`.git/gc.log`, and stops. So when its own work is done, or there is no
pin, this tool runs `git gc` in the checkout if

* there are more loose objects than `gc.auto` allows (6700, by git's own
  estimate), or `.git/gc.log` exists,
* it hasn't done so within a day,
* no [quiet hold](forge-quiet.md) is live, and
* git is 2.41 or newer; an older one would write more such files.

It needs as much free disk as the checkout's packs take, and 2 GB to
spare, since git writes the new pack before it deletes the old ones. With
less it prints `TIDY-SKIPPED` and looks again in a day. Otherwise it
prints `TIDIED`, or `TIDY-FAILED` with git's last word; the exit
status stays that of the installation. A dry run, a run that finds
another one busy, and one that fails or is refused don't clear up.

`git gc` packs the objects and deletes only those that nothing has
referred to for two weeks, as the automatic clean-up would. It runs at
the lowest priority, for two hours at most, and after the installer's
lock is let go, so an installation doesn't wait for it. A quiet hold
taken while it runs doesn't stop it. To switch it off
for a checkout, set git's own `gc.auto` to 0 there.

What to expect, measured with git 2.43 on a checkout of 12 million
objects (6.9 GB) with 30,000 loose ones: about two minutes and 2.5 GB of
memory. Trial merges beside it took at most a tenth longer, and one
fetch out of fourteen took 15 seconds instead of half a second.

## State and logs

All beside the installation path `<install>`:

| Path | What it is |
| --- | --- |
| `<install>.installer.lock` | One installer at a time. |
| `<install>.lock` | Held shared by every job, exclusively while moving in place. |
| `<install>.install-wanted` | Asks `forge-cron-run` to start no new job. Removed once moved; ignored after an hour. |
| `<install>.new` | A first clone being made, in place mode. |
| `<install>.d/<sha>` | One release, with `--versions`. |
| `<install>.d/<sha>.new` | A release being cloned. |
| `<install>.d/<sha>.lock` | Held shared by each job running that release. |
| `<install>.d/<sha>.retired` | When the release stopped being current. |
| `<install>.new-link` | The symlink being renamed into place. |

And in the checkout's `.git`: `forge-install-gc`, whose time says when it
was last cleared up.

It writes no log of its own: output goes to stdout and errors to
stderr, so cron mails them or the crontab redirects them.

## Exit status

| Status | Meaning |
| --- | --- |
| 0 | At the pin, now installed, no pin, or busy. A dry run that would install exits 0 too. |
| 1 | A step failed (a fetch, a clone, a checkout), or the jobs didn't drain in `--wait` seconds. The installation is unchanged. |
| 2 | Refused: no checkout, a bad pin (not a full SHA, or not on the default branch), a pin that isn't newer, a foreign or dirty installation, a symlink without `--versions`, or a broken symlink. Nothing was touched. |

## See also

* [config.md, The pin](../config.md#the-pin)
* [designs/0015](../designs/0015-install-beside-never-under.md),
  installing beside the running release
* [forge-config](forge-config.md)

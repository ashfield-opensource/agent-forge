"""checks.host_fault_alert (agent-forge #973): what forge-pr-check keeps
of the runs that failed for the host, not for the change, and whom it
tells. Such a run records no verdict, so when the host itself is broken
no check goes red and nothing but the log says so.

Each worker notes its own end in one file (`note_fault`,
`note_finished`, `note_gave_up`); the tick sends what is due (`tell`).
The file is the host's own: a helper and an instance each have a state
directory, so each counts for itself.

    {"streak": {"first", "count", "at_once", "run", "step", "why",
                "at", "told"},
     "ended": {"at", "first", "count"},
     "gave_up": [{"run", "why", "at", "again"}]}
"""

import contextlib
import copy
import datetime
import json
import os
import tempfile

from agent_forge import locks

NAME = "host-faults.json"
STAMP = "%Y-%m-%dT%H:%M:%SZ"
DEFAULT_RUNS = 3
# The most given-up predictions one message names; older ones are
# counted.
GAVE_UP_NAMED = 10


def stamp(when):
    return when.astimezone(datetime.timezone.utc).strftime(STAMP)


def parse(text):
    return datetime.datetime.strptime(text, STAMP).replace(
        tzinfo=datetime.timezone.utc)


def load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            got = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(got, dict):
        return {}
    kinds = {"streak": dict, "ended": dict, "gave_up": list}
    return {k: v for k, v in got.items() if isinstance(v, kinds.get(k, ()))}


def save(path, record):
    """Written whole and renamed into place; an empty one is no file."""
    record = {k: v for k, v in record.items() if v}
    if not record:
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)
        return
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path),
                               prefix=".host-faults.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=1, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


@contextlib.contextmanager
def changing(path):
    """The record in `path`, saved again when the block changed it."""
    with locks.locked(path + ".lock"):
        record = load(path)
        before = json.dumps(record, sort_keys=True)
        yield record
        if json.dumps(record, sort_keys=True) != before:
            save(path, record)


def note_fault(path, run, step, why, when, at_once=False):
    """`run` (its name and commit) failed for the host in `step`.
    `at_once`: the project listed what it said as a fault to tell of
    without waiting for more."""
    with changing(path) as record:
        streak = record.setdefault("streak", {})
        streak.setdefault("first", stamp(when))
        streak["count"] = int(streak.get("count") or 0) + 1
        streak["at_once"] = bool(at_once or streak.get("at_once"))
        streak.update(run=run, step=step, why=why, at=stamp(when))


def note_finished(path, when):
    """A run finished, green or red: the host works. Agents who were
    told are told that too."""
    if not os.path.exists(path):
        return
    with changing(path) as record:
        streak = record.pop("streak", None)
        if streak and streak.get("told"):
            record["ended"] = {"at": stamp(when),
                               "first": streak.get("first"),
                               "count": streak.get("count")}


def note_gave_up(path, run, why, when, again=None):
    """The prediction `run` isn't run again, or not before `again`."""
    with changing(path) as record:
        record.setdefault("gave_up", []).append(
            {"run": run, "why": why, "at": stamp(when), "again": again})


def due(streak, alert, when):
    """Whether to tell of `streak` now: it is long enough or has a text
    listed for telling at once, and either nobody has been told, or
    `retell` is set and has passed since."""
    if not streak.get("at_once") \
            and int(streak.get("count") or 0) < alert["runs"]:
        return False
    if not streak.get("told"):
        return True
    return alert["retell"] is not None \
        and when - parse(streak["told"]) >= alert["retell"]


def streak_text(who, streak):
    count = int(streak.get("count") or 0)
    return ("%s: %s failed for the host, not for the change, since %s, and "
            "no run has finished there in between. The latest: %s, step %s: "
            "%s. Such a run records no verdict, so no check goes red: "
            "somebody has to look at the host."
            % (who, "a run has" if count == 1 else "%d runs have" % count,
               streak.get("first"), streak.get("run"), streak.get("step"),
               streak.get("why")))


def ended_text(who, ended):
    return ("%s: a run has finished again, at %s. %s run(s) had failed for "
            "the host since %s." % (who, ended.get("at"), ended.get("count"),
                                    ended.get("first")))


def gave_up_text(who, given):
    named = "; ".join("%s at %s (%s): %s" % (
        g.get("run"), g.get("at"), g.get("why"),
        "one more try from %s" % g["again"] if g.get("again")
        else "not run again by itself") for g in given[-GAVE_UP_NAMED:])
    more = len(given) - GAVE_UP_NAMED
    return ("%s: gave up on %d of the Merger's predictions, which its queue "
            "may wait for: %s%s." % (
                who, len(given), named,
                "; and %d before them" % more if more > 0 else ""))


def offer(record, change, write, send):
    """Send a message once: `change` marks it as told in `record`, which
    `write` saves, before `send` sends it. Were it saved afterwards, a
    disk with no room for it would have the same message sent at every
    tick. When nobody took it (`send` is false, or raises) `record` is
    put back and saved again."""
    before = copy.deepcopy(record)
    taken = False
    change()
    write()
    try:
        taken = send()
    finally:
        if not taken:
            record.clear()
            record.update(before)
            write()


def tell(path, alert, who, when, send):
    """Send what is due, once a tick. `send(text, what)` says whether
    anybody took it; what nobody took is tried again next time. `alert`:
    {"runs", "retell"}, a number and a timedelta or None."""
    if not os.path.exists(path):
        return
    with locks.locked(path + ".lock"):
        record = load(path)

        def told(change, text, what):
            offer(record, change, lambda: save(path, record),
                  lambda: send(text, what))

        if record.get("ended"):
            told(lambda: record.pop("ended"),
                 ended_text(who, record["ended"]), "HOST-WORKS-TOLD")
        streak = record.get("streak")
        if streak and due(streak, alert, when):
            told(lambda: streak.update(told=stamp(when)),
                 streak_text(who, streak), "HOST-FAULTS-TOLD")
        if record.get("gave_up"):
            told(lambda: record.pop("gave_up"),
                 gave_up_text(who, record["gave_up"]), "GAVE-UP-TOLD")

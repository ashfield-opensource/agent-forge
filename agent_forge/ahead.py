"""When the build check gives up on one of the Merger's predictions.

forge-pr-check decides whether to run a prediction, and forge-merger
whether to wait for it. Both ask `given_up`, of the build check's
state.json, so they can't disagree.

`ahead_errors` {sha: count} counts the runs that ended without a
verdict: the prediction couldn't be prepared, or the host failed. At
MAX_ERRORS it is given up on. A prediction's commit is made only from
its inputs, so the same train gives the same commit tick after tick, and
its count stays: a train given up on in half an hour of host faults
stayed so once the host was well (agent-forge #958).

So when the last failure was the host's, `ahead_retry` {sha: {"at",
"due"}} says when it failed and when one more try is due: FIRST_WAIT
later, twice as long after each further one, up to LONGEST_WAIT, or as
soon as the host has started again since (`host_started`). A prediction
whose last failure was to prepare it has no such entry, and stays given
up on."""
import datetime

MAX_ERRORS = 3
FIRST_WAIT = datetime.timedelta(minutes=15)
LONGEST_WAIT = datetime.timedelta(hours=4)


def parse(stamp):
    return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=datetime.timezone.utc)


def iso(when):
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def given_up(state, sha, when):
    """Whether the build check, whose state.json is `state`, has given
    up on the prediction `sha` and no further try is due at `when`."""
    errors = (state or {}).get("ahead_errors")
    count = errors.get(sha, 0) if isinstance(errors, dict) else 0
    if not isinstance(count, int) or count < MAX_ERRORS:
        return False
    retry = state.get("ahead_retry")
    try:
        return when < parse(retry[sha]["due"])
    except (KeyError, TypeError, ValueError):
        return True


def count_error(state, sha, when, host):
    """Count in `state` one more failure of the prediction `sha`, the
    host's or not (`host`). (count, when the next try is due or None)."""
    counts = state.setdefault("ahead_errors", {})
    count = counts[sha] = counts.get(sha, 0) + 1
    retries = state.setdefault("ahead_retry", {})
    retries.pop(sha, None)
    due = None
    if host and count >= MAX_ERRORS:
        # The exponent is capped: a power that no date can hold.
        due = when + min(FIRST_WAIT * 2 ** min(count - MAX_ERRORS, 10),
                         LONGEST_WAIT)
        retries[sha] = {"at": iso(when), "due": iso(due)}
    if not retries:
        del state["ahead_retry"]
    return count, due


def host_started(state, started, when):
    """The host, or this container, started at `started` (None: not
    known): every prediction whose last host fault was before that is
    due now. Those it made due sooner."""
    retries = state.get("ahead_retry")
    found = []
    for sha, entry in sorted((retries if isinstance(retries, dict)
                              else {}).items()):
        try:
            if started is None or parse(entry["at"]) >= started \
                    or parse(entry["due"]) <= when:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        entry["due"] = iso(when)
        found.append(sha)
    return found

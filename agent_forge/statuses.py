"""What a commit's statuses say, read in one way. forge-merger and
forge-arm both ask here: were they to differ, an approval armed on a
check could be posted while the Merger still waits for that check."""
from agent_forge import paths


def not_run(status):
    """Whether `status` is the green that says the commit wasn't run
    there (agent_forge.paths.NOT_RUN)."""
    return (status.get("state") == "success"
            and (status.get("description") or "").startswith(paths.NOT_RUN))


def newest_status(statuses, context, creator):
    """(state, description) of the newest status named `context` that
    `creator` created in `statuses` (REST's list, newest first), or
    (None, ""). With `creator` None, whoever created it. A green that
    says the commit wasn't run there (`not_run`) is no verdict: it is
    passed over, with the pending status it ended, so a real verdict
    before it still counts (agent-forge #947)."""
    passed_over = False
    for status in statuses or []:
        if (status.get("context") == context
                and (creator is None
                     or (status.get("creator") or {}).get("login")
                     == creator)):
            state = status.get("state") or "unknown"
            if not_run(status):
                passed_over = True
            elif not (passed_over and state == "pending"):
                return state, status.get("description") or ""
    return None, ""

"""Which of a repository's own issues a text or a pull request names.

Another repository's issue is written with its full address, and its
number means nothing here: read as this repository's, it made an issue
look taken, or fixed, by a pull request about something else
(agent-forge #893)."""

import re

# `#N`, but not `owner/repo#N`, `x#N` or the entity `&#N;`.
BARE_RE = re.compile(r"(?<![\w/&])#(\d+)\b")
# A markdown link to an issue or pull request: its address decides whose
# it is, whatever number its text shows.
LINK_RE = re.compile(
    r"\[[^\[\]]*\]\(\s*<?https?://(?:www\.)?github\.com/"
    r"([\w.-]+/[\w.-]+)/(?:issues|pull)/\d+[^)]*\)", re.IGNORECASE)


def without_others(text, repo):
    """`text` without its markdown links to another repository's items,
    whose text names nothing here: `[#7](...)`, `[issue 7](...)`."""
    return LINK_RE.sub(
        lambda m: m.group(0) if m.group(1).lower() == repo.lower() else " ",
        text or "")


def named(text, repo):
    """The numbers `text` names as `repo`'s own: every `#N`, and every
    issue address of `repo`, in any case. A link to another repository's
    item names nothing, its text included."""
    text = without_others(text, repo)
    address = re.compile(r"(?<![\w.-])%s/issues/(\d+)\b" % re.escape(repo),
                         re.IGNORECASE)
    return {int(n) for pattern in (BARE_RE, address)
            for n in pattern.findall(text)}


def closing(pr, repo):
    """The numbers of `repo`'s own issues among the pull request's
    `closingIssuesReferences` (GraphQL), which can name another
    repository's. A node that doesn't say whose it is counts."""
    refs = pr.get("closingIssuesReferences") or {}
    nodes = refs.get("nodes") if isinstance(refs, dict) else refs
    return {n["number"] for n in nodes or ()
            if isinstance(n, dict) and n.get("number") is not None
            and own(n, repo)}


def own(node, repo):
    """Whether a GraphQL issue or pull request is `repo`'s, by its
    `repository`; one that doesn't say counts."""
    home = (node.get("repository") or {}).get("nameWithOwner")
    return home is None or home.lower() == repo.lower()

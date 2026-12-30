"""Which paths a commit changes, as git lists them. forge-merger and
forge-pr-check both ask here whether a pull request is in an instance's
scope: were they to differ, the Merger would wait for a check that
never runs."""

import tempfile

# The green forge-pr-check ends a head's pending status with when the
# head has left an instance's scope. Nothing ran, so forge-merger
# doesn't count it as the instance's verdict (agent-forge #947).
NOT_RUN = "not run: this pull request changes no path this check runs"


def unescaped(text):
    """A path as git quotes it or strace prints it, its backslash escapes
    undone: both write a byte outside ASCII in octal (`a/\\303\\251`)."""
    return text.encode("utf-8").decode("unicode_escape", "replace").encode(
        "latin-1", "replace").decode("utf-8", "replace")


def unquoted(name):
    """A path as git prints it, without its quoting: git quotes a name
    with a quote, a control character or, by default, a byte outside
    ASCII (`"a/\\303\\251"`)."""
    if len(name) < 2 or not (name[0] == name[-1] == '"'):
        return name
    return unescaped(name[1:-1])


def listed(output):
    """The paths in git's `--name-only` output, one a line."""
    return [unquoted(line) for line in output.split("\n") if line]


def between(git, old, new):
    """The paths that differ between two commits or trees, a rename
    under both its names; None when git can't say. `git` runs git with
    its arguments and returns the completed process."""
    got = git("diff", "--name-only", "--no-renames", old, new)
    return listed(got.stdout or "") if got.returncode == 0 else None


def bases(git, ref, head):
    """The merge bases of `ref` and `head`, sorted, or None when git
    can't say or there is none. There can be several, after a branch
    merged `ref` when one of its own commits had already reached it."""
    got = git("merge-base", "--all", ref, head)
    found = sorted((got.stdout or "").split()) if got.returncode == 0 else []
    return found or None


def since(git, commits, head):
    """The paths in which `head` differs from any of `commits` (its
    `bases`), sorted; None when git can't say. That takes in every path
    a merge of `head` would change, and depends on nothing but the
    commits, so two tools asking at different times agree while the
    bases are the same. With several bases it can also take in what the
    other side changed, so it may be too many, never too few."""
    paths = set()
    for commit in commits or ():
        found = between(git, commit, head)
        if found is None:
            return None
        paths.update(found)
    return sorted(paths) if commits else None


def scope(git, commits, head):
    """designs/0080: the paths `head` itself changes, of those `since`
    lists, sorted: what a check's `pull_requests.paths` are matched
    with. None when git can't say.

    With several merge bases, `since` also lists what the default branch
    alone changed, as in a stack whose lower layer has merged. Here a
    path of those counts only when `head` differs in it from the bases
    merged, or when it went away on the way there (`own`). Where that
    can't be told, all of `since`'s count."""
    paths = since(git, commits, head)
    if not paths or len(commits) < 2:
        return paths
    mine = own(git, commits, head)
    return paths if mine is None else [p for p in paths if p in mine]


def own(git, commits, head):
    """designs/0080: the paths in which `head` differs from the tree git
    makes by merging `commits` one after another, in the order of their
    ids, and those which a side of one of these merges no longer has and
    their common ancestor had: they may have been renamed there. None
    when a merge conflicts, its sides have no single common ancestor, or
    git can't say. merge.directoryRenames is git's own for merging
    bases: with another value the tree could have a file elsewhere."""
    first, *others = sorted(commits)
    merged, tree, mine = first, None, set()
    for other in others:
        if tree is not None:
            merged = joined(git, tree, merged, before)
        ancestor = bases(git, merged, other) if merged else None
        if ancestor is None or len(ancestor) != 1:
            return None
        got = git("-c", "merge.directoryRenames=false", "merge-tree",
                  "--write-tree", "--no-messages", merged, other)
        if got.returncode != 0:
            return None
        tree, before = (got.stdout or "").strip(), other
        for side in (merged, other):
            gone = git("diff", "--name-only", "--no-renames",
                       "--diff-filter=D", ancestor[0], side)
            if gone.returncode != 0:
                return None
            mine.update(listed(gone.stdout or ""))
    paths = between(git, tree, head)
    return None if paths is None else mine.union(paths)


def joined(git, tree, *parents):
    """The commit of `tree` with `parents`, which no branch points to,
    so that git can find its common ancestor with the next merge base;
    None when it can't be written. Everything in it is given, whatever
    the host's git is set to, so the same bases always make the same
    commit, and asking again adds none."""
    who = "agent-forge <agent-forge@localhost> 0 +0000"
    text = "tree %s\n%sauthor %s\ncommitter %s\n\nMerge bases, merged " \
        "(designs/0080)\n" % (
            tree, "".join("parent %s\n" % p for p in parents), who, who)
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".commit") as handle:
            handle.write(text)
            handle.flush()
            got = git("hash-object", "-t", "commit", "-w", handle.name)
    except OSError:                     # no room for the file, say
        return None
    return (got.stdout or "").strip() if got.returncode == 0 else None

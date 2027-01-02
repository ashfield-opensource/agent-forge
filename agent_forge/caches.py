"""What a build check slot's caches hold that builds don't reuse, and
making room on their disk (designs/0081): the test programs a newer
build has replaced, the evidence kept after cache faults, and what goes,
in which order, when the disk is short of space.

It knows cargo's two layouts (agent_forge/cargo.py). A test program is an
executable file without an extension, directly in a `deps` directory, or
in the `out` of a unit that cargo makes again when it is gone. When in
doubt a file stays.
"""

import contextlib
import datetime
import os
import re
import shutil
import stat

from agent_forge import cargo, locks

HASHED = re.compile(r"(.+)-[0-9a-f]{16}")
# How far below a cache's root a profile can be: a target directory, a
# target's triple, the profile.
DEEPEST = 3
# In a profile, in either layout, and in no other directory of a target.
PROFILE = {"deps", ".fingerprint", "incremental"}
# Seconds: a file system that keeps whole seconds, or whose clock lags,
# can date a file this run wrote to before the run.
SLACK = 2.0
# Where a directory goes, in its own cache, before it is deleted, so
# that a run cut off in the middle leaves no half a cache to build on.
GONE = ".forge-gone"
# How long nothing may have used the layout cargo had before 1.100 in a
# profile built in the new one, before it goes.
OLD_LAYOUT_STAYS = datetime.timedelta(days=2)
EVIDENCE = re.compile(r"(\d{8}T\d{6}Z)-.")
EVIDENCE_STAYS = datetime.timedelta(days=1)


class Program:
    """One test program: its path, what goes with it (its unit in the
    new layout, else its split debug information), and which test it
    is, but for its source: its directory (the package's, in the new
    layout) and its name before the hash."""

    def __init__(self, path, st, test, unit=None, beside=()):
        self.path, self.test, self.unit = path, test, unit
        self.beside = tuple(beside)
        self.mtime, self.links = st.st_mtime, st.st_nlink

    def source(self):
        """The first source file its `.d` names, or None."""
        return first_source(self.path + ".d")

    def drop(self):
        """Delete it. The bytes that freed; 0 when it is still there."""
        paths = [self.path, *self.beside]
        if self.unit is not None:
            paths = [os.path.join(top, name)
                     for top, _, names in os.walk(self.unit)
                     for name in names]
        size = sum(freed_by(path) for path in paths)
        if self.unit is not None:
            cargo.forget(self.unit)
            return size if not os.path.exists(self.unit) else 0
        try:
            os.unlink(self.path)
        except OSError:
            return 0
        for path in self.beside:
            with contextlib.suppress(OSError):
                os.unlink(path)
        return size


def freed_by(path):
    """The bytes that deleting the file `path` gives back: none while it
    has another name."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    return st.st_size if st.st_nlink == 1 else 0


def first_source(path):
    """The first file that the dependency file `path` (cargo's `.d`, in
    make's form) names as an input of anything, or None."""
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                _, colon, inputs = line.rstrip("\n").partition(": ")
                # A space in a name is written "\\ ".
                got = re.match(r"\s*((?:\\.|[^\\\s])+)", inputs)
                if colon and got:
                    return got.group(1)
    except (OSError, ValueError):
        pass
    return None


def profiles(root, deepest=DEEPEST):
    """The build profiles in the cache `root`, itself included, no link
    followed and nothing in a profile looked at."""
    try:
        with os.scandir(root) as entries:
            inside = {e.name for e in entries
                      if e.is_dir(follow_symlinks=False)}
    except OSError:
        return
    if inside & PROFILE:
        yield root
    elif deepest:
        for name in sorted(inside - {GONE}):
            yield from profiles(os.path.join(root, name), deepest - 1)


def is_program(name, st):
    return "." not in name and stat.S_ISREG(st.st_mode) \
        and bool(st.st_mode & 0o111)


def programs(profile):
    """The test programs in `profile`, in both layouts."""
    found = in_deps(os.path.join(profile, "deps"))
    build = os.path.join(profile, "build")
    try:
        dirs = [] if os.path.islink(build) else os.listdir(build)
    except OSError:
        dirs = []
    for package, units in cargo.take_packages(build, dirs).items():
        for unit in units:
            if cargo.rebuilt_when_missing(unit):
                found += in_deps(os.path.join(unit, "out"), package, unit)
    return found


def in_deps(top, package=None, unit=None):
    """The programs directly in `top`, a `deps` directory, or the `out`
    of `package`'s `unit`."""
    try:
        names = [] if os.path.islink(top) else os.listdir(top)
    except OSError:
        return []
    beside, found = {}, []
    for name in names:
        if name.endswith((".dwo", ".o")):
            beside.setdefault(name.split(".", 1)[0], []).append(
                os.path.join(top, name))
    for name in names:
        if "." in name:
            continue
        path = os.path.join(top, name)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if is_program(name, st):
            got = HASHED.fullmatch(name)
            found.append(Program(
                path, st, (package or top, got.group(1) if got else name),
                unit, beside.get(name, ())))
    return found


def drop_replaced(roots, started):
    """Delete each test program under `roots` of which the run begun at
    `started` (epoch seconds) built a newer one, and that was there
    before (`cache_replaced`). How many went and the bytes freed."""
    count = freed = 0
    for root in roots:
        for profile in profiles(root):
            tests = {}
            for program in programs(profile):
                tests.setdefault(program.test, []).append(program)
            for same in tests.values():
                if len(same) < 2 or max(p.mtime for p in same) < started:
                    continue
                built = {p.source() for p in same if p.mtime >= started}
                for program in same:
                    if program.mtime >= started - SLACK \
                            or program.links != 1:
                        continue
                    source = program.source()
                    if source is None or source not in built:
                        continue
                    freed += program.drop()
                    count += not os.path.exists(program.path)
    return count, freed


def free_bytes(path):
    """What an ordinary user can still write on `path`'s disk."""
    fs = os.statvfs(path)
    return fs.f_bavail * fs.f_frsize


def put_aside(root, path):
    """Move the directory `path`, in the cache `root`, to where it can be
    deleted. Its new path, or None when it can't be moved."""
    gone = os.path.join(root, GONE)
    try:
        os.makedirs(gone, exist_ok=True)
        taken = {int(n) for n in os.listdir(gone) if n.isdigit()}
        target = os.path.join(gone, str(max(taken, default=0) + 1))
        os.rename(path, target)
    except OSError:
        return None
    return target


def clear_aside(roots):
    """Delete what an earlier run put aside and didn't get to delete."""
    for root in roots:
        gone = os.path.join(root, GONE)
        if not os.path.islink(gone):
            shutil.rmtree(gone, ignore_errors=True)


def built_since(profile, when):
    """Whether cargo wrote a unit of the new layout in `profile` after
    `when` (epoch seconds), by the units' fingerprints."""
    build = os.path.join(profile, "build")
    try:
        dirs = [] if os.path.islink(build) else os.listdir(build)
    except OSError:
        return False
    for units in cargo.take_packages(build, dirs).values():
        for unit in units:
            names = os.path.join(unit, "fingerprint")
            if os.path.islink(names):
                continue
            with contextlib.suppress(OSError), os.scandir(names) as entries:
                if any(e.stat(follow_symlinks=False).st_mtime > when
                       for e in entries):
                    return True
    return False


def unused_layout(profile, now):
    """The directories of `profile` that only cargo before 1.100 uses, in
    the order they may go, when it is certain that no build does any
    more; else none. Certain is: none of their files was written for
    OLD_LAYOUT_STAYS before `now` (epoch seconds), no fingerprint was
    read either, and units in the new layout were written since the last
    of them. An old cargo that finds nothing to build writes nothing, but
    reads every fingerprint; the new one touches neither directory."""
    found = [os.path.join(profile, name) for name in (".fingerprint", "deps")]
    found = [path for path in found if os.path.lexists(path)]
    if not found or any(os.path.islink(p) or not os.path.isdir(p)
                        for p in found):
        return []
    limit = now - OLD_LAYOUT_STAYS.total_seconds()
    # Before the walk, which can be of a million files.
    if not built_since(profile, 0):
        return []
    last = None
    for path in found:
        for top, _, names in os.walk(path):
            for name in names:
                try:
                    st = os.lstat(os.path.join(top, name))
                except OSError:
                    return []
                last = max(last or 0.0, st.st_mtime)
                used = st.st_mtime
                if os.path.basename(path) == ".fingerprint":
                    used = max(used, st.st_atime)
                if used > limit:
                    return []
    if last is None:
        return []  # no file there: nothing to free, and nothing to log
    return found if built_since(profile, last) else []


def drop_old_layout(root, now):
    """Delete from the cache `root` what cargo before 1.100 left in the
    profiles that only a newer one builds in (agent-forge #1133). How
    many profiles it went from and the bytes that freed. Only while the
    cache's slot is held."""
    count = freed = 0
    for profile in list(profiles(root)):
        went = False
        for path in unused_layout(profile, now):
            # The fingerprints first, and each moved before it is
            # deleted: cut off at any point, this leaves nothing that an
            # old cargo would take for fresh.
            aside = put_aside(root, path)
            if aside is None:
                break
            size = alone(aside)
            shutil.rmtree(aside, ignore_errors=True)
            freed += size - alone(aside)
            went = True
        count += went
    clear_aside([root])
    return count, freed


def alone(path):
    """The bytes that deleting the directory `path` gives back: those of
    its files that have no name outside it."""
    total, names = 0, {}
    for top, _, files in os.walk(path):
        for name in files:
            try:
                st = os.lstat(os.path.join(top, name))
            except OSError:
                continue
            seen = 1
            if st.st_nlink > 1:
                key = (st.st_dev, st.st_ino)
                seen = names[key] = names.get(key, 0) + 1
            if seen == st.st_nlink and not stat.S_ISLNK(st.st_mode):
                total += st.st_size
    return total


def make_room(roots, need, evidence, now, sessions, free=free_bytes):
    """Delete from the caches `roots`, all on one disk, until `need`
    bytes are free there (`cache_min_free`), measured by `free` after
    each deletion: test programs, evidence in the directory `evidence`,
    incremental state, whole profiles, each oldest first. `now` is a
    datetime, and `sessions` gives the caches' incremental directories.
    {what: how many went}, with "free", the bytes free at the end."""
    gone = {"programs": 0, "evidence": 0, "incremental": 0, "profiles": 0}
    if not roots:
        return gone
    clear_aside(roots)

    def enough():
        gone["free"] = free(roots[0])
        return gone["free"] >= need

    if enough():
        return gone
    every = [p for root in roots for profile in profiles(root)
             for p in programs(profile) if p.links == 1]
    for program in sorted(every, key=lambda p: p.mtime):
        program.drop()
        gone["programs"] += not os.path.exists(program.path)
        if enough():
            return gone
    with evidence_lock(evidence):
        for path, _ in old_evidence(evidence, now, EVIDENCE_STAYS):
            shutil.rmtree(path, ignore_errors=True)
            gone["evidence"] += not os.path.exists(path)
            if enough():
                return gone

    def whole(kind, paths):
        for path in sorted(paths, key=newest):
            root = next(r for r in roots if path.startswith(r + os.sep))
            aside = put_aside(root, path)
            if aside is None:
                continue
            shutil.rmtree(aside, ignore_errors=True)
            gone[kind] += 1
            if enough():
                return True
        return False

    if not whole("incremental", sessions(roots)):
        whole("profiles", [p for root in roots for p in tops(root)])
    clear_aside(roots)
    return gone


def tops(root):
    """The directories directly in the cache `root`."""
    try:
        with os.scandir(root) as entries:
            return [e.path for e in entries if e.name != GONE
                    and e.is_dir(follow_symlinks=False)]
    except OSError:
        return []


def newest(path):
    """The newest mtime of `path` and of anything in it."""
    last = 0.0
    for top, _, names in os.walk(path):
        for each in [top] + [os.path.join(top, name) for name in names]:
            with contextlib.suppress(OSError):
                last = max(last, os.lstat(each).st_mtime)
    return last


def evidence_lock(evidence):
    """Held while evidence of a cache fault is put into the directory
    `evidence` or deleted there: it belongs to every slot."""
    return locks.locked(evidence.rstrip(os.sep) + ".lock")


def old_evidence(evidence, now, age):
    """[(path, when)] of the evidence begun more than `age`, and never
    less than EVIDENCE_STAYS, before `now`, oldest first. What its name
    doesn't date is left out."""
    try:
        with os.scandir(evidence) as entries:
            names = [e.name for e in entries
                     if e.is_dir(follow_symlinks=False)]
    except OSError:
        return []
    found = []
    for name in sorted(names):
        got = EVIDENCE.match(name)
        try:
            when = datetime.datetime.strptime(
                got.group(1) if got else "", "%Y%m%dT%H%M%SZ").replace(
                    tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
        if now - when > max(age, EVIDENCE_STAYS):
            found.append((os.path.join(evidence, name), when))
    return found


def drop_evidence(evidence, now, days):
    """Delete the evidence older than `days` days (`cache_fault_days`).
    How many went."""
    if not old_evidence(evidence, now, datetime.timedelta(days=days)):
        return 0
    count = 0
    with evidence_lock(evidence):
        for path, _ in old_evidence(evidence, now,
                                    datetime.timedelta(days=days)):
            shutil.rmtree(path, ignore_errors=True)
            count += not os.path.exists(path)
    return count


class Sizes:
    """The bytes the files of some caches hold, one with several names
    counted once, for as long as any name that was added is there."""

    def __init__(self):
        self.total = 0
        self.names = {}

    def add(self, st):
        self.add_file(st.st_size, st.st_nlink, st.st_dev, st.st_ino)

    def add_file(self, size, links, device, inode):
        if links > 1:
            key = (device, inode)
            self.names[key] = self.names.get(key, 0) + 1
            if self.names[key] > 1:
                return
        self.total += size

    @staticmethod
    def holding(stats):
        """What `remove` needs of the files whose lstats `stats` gives,
        read before they are deleted: millions of them, so only those
        with several names are kept one by one."""
        single, several = 0, []
        for st in stats:
            if st.st_nlink > 1:
                several.append((st.st_dev, st.st_ino, st.st_size))
            else:
                single += st.st_size
        return single, several

    def remove(self, held):
        """Take off what `holding` said. The bytes that took off."""
        before = self.total
        single, several = held
        self.total -= single
        for dev, ino, size in several:
            left = self.names.get((dev, ino), 0) - 1
            if left > 0:
                self.names[dev, ino] = left
            elif left == 0:
                del self.names[dev, ino]
                self.total -= size
        return before - self.total

"""Cargo's build units in the layout it uses from 1.100 on (agent-forge
#975).

Up to 1.99 a profile (`debug`, `release`) keeps every unit's output side
by side in `deps/`, its fingerprints in `.fingerprint/<package>-<hash>/`
and its build scripts in `build/<package>-<hash>/`. From 1.100 on each
unit has a directory of its own, `build/<package>/<hash>/`:

    fingerprint/  what cargo recorded about the unit; the files' names
                  say what it is (`lib-<name>`, `test-integration-test-
                  <name>`, `build-script-build-script-build`, ...)
    out/          what rustc wrote, or a build script's OUT_DIR
    run/          only where a build script was run

`incremental/` and the lock files are where they were. Both layouts can
stand side by side in one profile, when two cargo versions built there.
Cargo calls its layout an implementation detail: what isn't recognised
here for certain is left alone.
"""

import os
import re
import shutil

UNIT = re.compile(r"[0-9a-f]{16}")
PARTS = ("fingerprint", "out", "run")


def _directories(path):
    """The names of the directories directly in `path`, links left out."""
    try:
        with os.scandir(path) as entries:
            return sorted(e.name for e in entries
                          if e.is_dir(follow_symlinks=False))
    except OSError:
        return []


def units(package):
    """The unit directories in `package`, a directory directly in a
    profile's `build`; none in the old layout's `<package>-<hash>`."""
    return [os.path.join(package, name) for name in _directories(package)
            if UNIT.fullmatch(name)
            and any(part in PARTS
                    for part in _directories(os.path.join(package, name)))]


def take_packages(top, dirs):
    """{package directory: its units} for the new layout's packages among
    `dirs`, the directories os.walk found in `top`, taken out of `dirs`
    so that the walk doesn't enter them: a package may be called `deps`
    or `incremental`, and a build script's `out/` hold anything."""
    if os.path.basename(top) != "build":
        return {}
    found = {}
    for name in list(dirs):
        path = os.path.join(top, name)
        inside = [] if os.path.islink(path) else units(path)
        if inside:
            found[path] = inside
            dirs.remove(name)
    return found


def rebuilt_when_missing(unit):
    """Whether cargo makes `unit` again when it is gone, for certain: its
    fingerprint says what it is, and it is neither a build script nor a
    run of one, whose `out/` other units read without cargo noticing
    what is missing there."""
    names = os.path.join(unit, "fingerprint")
    if os.path.islink(names) or os.path.lexists(os.path.join(unit, "run")):
        return False
    try:
        kinds = os.listdir(names)
    except OSError:
        return False
    return bool(kinds) and not any("build-script" in k for k in kinds)


def forget(unit):
    """Make cargo build `unit` again: all of it goes, or, where that
    isn't safe (`rebuilt_when_missing`), its fingerprint alone, as in the
    old layout. Whether there was a fingerprint and it went."""
    names = os.path.join(unit, "fingerprint")
    if os.path.islink(names) or not os.path.isdir(names):
        return False
    whole = rebuilt_when_missing(unit)
    try:
        # First: should the rest fail, cargo doesn't take what is left
        # of the unit for fresh.
        shutil.rmtree(names)
        if whole:
            shutil.rmtree(unit)
    except OSError:
        return not os.path.exists(names)
    return True

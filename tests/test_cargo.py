"""Cargo's build directory from 1.100 on (agent-forge #975): pruning, a
cache fault's clearing and forge-prune-builds' live trim, on the tree
cargo 1.101.0 writes for a small package, alone and beside the old one."""

import os
import pathlib
import tempfile
import unittest
from unittest import mock

from agent_forge import caches, cargo, config
from tests import test_forge_pr_check as base
from tests import test_forge_prune_builds as pruning
from tests.helpers import example
from tests.test_forge_pr_check import pc
from tests.test_forge_pr_check_cache_fault import (WASM, Quarantine, configured,
                                                   keeping)

NOW = 1_800_000_000
DAY = 86400
# name: (hash, {file: executable})
UNITS = {
    "run": ("3b4798b826da094c", {
        "fingerprint/run-build-script-build-script-build": False,
        "out/made.txt": False, "out/helper": True, "run/stdout": False}),
    "script": ("3cc1c1df4879cf8f", {
        "fingerprint/build-script-build-script-build": False,
        "out/build_script_build": True}),
    "bin": ("744427da1ba2f0c9", {
        "fingerprint/bin-small-thing": False,
        "out/small_thing": True, "out/small_thing.d": False}),
    "empty": ("8d776ff57f1df2ee", {}),
    "lib": ("c7673919f98e4e6b", {
        "fingerprint/lib-small_thing": False,
        "out/libsmall_thing-c7673919f98e4e6b.rlib": False,
        "out/libsmall_thing-c7673919f98e4e6b.rmeta": False}),
    "test": ("f4ee7224711ee39f", {
        "fingerprint/test-integration-test-whole": False,
        "fingerprint/dep-test-integration-test-whole": False,
        "out/whole-f4ee7224711ee39f": True,
        "out/whole-f4ee7224711ee39f.d": False,
        "out/whole-f4ee7224711ee39f.a.rcgu.dwo": False}),
}
SCRIPTS = {"run", "script", "empty"}


def write(path, age, executable=False, size=10):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pathlib.Path(path).write_bytes(b"x" * size)
    os.chmod(path, 0o755 if executable else 0o644)
    os.utime(path, (NOW - age, NOW - age))
    return path


def build(profile, age, package="small-thing"):
    """The units of `package` in `profile`, by name."""
    made = {}
    for name, (unit, files) in UNITS.items():
        made[name] = os.path.join(profile, "build", package, unit)
        os.makedirs(os.path.join(made[name], "out"), exist_ok=True)
        for file, executable in files.items():
            write(os.path.join(made[name], file), age, executable)
    return made


def left(made):
    return {name for name, path in made.items() if os.path.exists(path)}


class Units(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.profile = os.path.join(tmp.name, "debug")
        self.build = os.path.join(self.profile, "build")

    def test_only_packages_with_units_are_taken(self):
        made = build(self.profile, 0)
        write(os.path.join(self.build, "small-thing-" + "a" * 16, "out",
                           "made.txt"), 0)
        os.symlink(os.path.join(self.build, "small-thing"),
                   os.path.join(self.build, "link"))
        dirs = os.listdir(self.build)
        found = cargo.take_packages(self.build, dirs)
        self.assertEqual({p: set(u) for p, u in found.items()},
                         {os.path.join(self.build, "small-thing"):
                          set(made.values())})
        self.assertEqual(sorted(dirs), ["link", "small-thing-" + "a" * 16])
        self.assertEqual(cargo.take_packages(self.profile, ["build"]), {})

    def test_what_cargo_makes_again(self):
        made = build(self.profile, 0)
        self.assertEqual({n for n, p in made.items()
                          if cargo.rebuilt_when_missing(p)},
                         {"bin", "lib", "test"})

    def test_a_run_is_told_by_its_directory_too(self):
        made = build(self.profile, 0)
        os.makedirs(os.path.join(made["lib"], "run"))
        self.assertFalse(cargo.rebuilt_when_missing(made["lib"]))

    def test_an_empty_fingerprint_tells_nothing(self):
        made = build(self.profile, 0)
        os.makedirs(os.path.join(made["empty"], "fingerprint"))
        self.assertFalse(cargo.rebuilt_when_missing(made["empty"]))


class Prune(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "cargo-target")
        self.profile = os.path.join(self.root, "debug")

    def test_old_programs_go_whole_and_the_rest_stays(self):
        made = build(self.profile, 3 * DAY)
        size = sum(st.st_size for _, st in pc.files_under(self.root))
        gone = pc.prune_caches([self.root], None, NOW)
        self.assertEqual(left(made), SCRIPTS | {"lib"})
        self.assertTrue(os.path.exists(made["run"] + "/out/helper"))
        self.assertEqual((gone["executables"], gone["dwo"]), (2, 1))
        self.assertEqual(gone["freed"], 80)
        self.assertEqual(gone["left"], size - 80)

    def test_recent_ones_and_the_default_branchs_stay(self):
        made = build(self.profile, 3600)
        pc.prune_caches([self.root], None, NOW)
        self.assertEqual(left(made), set(UNITS))
        made = build(self.profile, 3 * DAY)
        pc.prune_caches([self.root], None, NOW, main_since=NOW - 4 * DAY,
                        main_until=NOW - 2 * DAY)
        self.assertEqual(left(made), set(UNITS))

    def test_a_librarys_old_split_debug_info_goes(self):
        made = build(self.profile, 3 * DAY)
        old = write(made["lib"] + "/out/small_thing-c7673919f98e4e6b"
                    ".a.rcgu.o", 3 * DAY)
        script = write(made["script"] + "/out/build_script_build.a.rcgu.o",
                       3 * DAY)
        gone = pc.prune_caches([self.root], None, NOW)
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(script))
        self.assertEqual(gone["objects"], 1)

    def test_both_layouts_in_one_profile(self):
        made = build(self.profile, 3 * DAY)
        old = write(self.profile + "/deps/whole-" + "b" * 16, 3 * DAY, True)
        script = write(self.profile + "/build/small-thing-" + "b" * 16
                       + "/build-script-build", 3 * DAY, True)
        gone = pc.prune_caches([self.root], None, NOW)
        self.assertEqual(left(made), SCRIPTS | {"lib"})
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(script))
        self.assertEqual(gone["executables"], 3)

    def test_a_package_named_like_cargos_directories(self):
        for name in ("incremental", "deps", "build"):
            made = build(self.profile, 30 * DAY, name)
            pc.prune_caches([self.root], None, NOW)
            self.assertEqual(left(made), SCRIPTS | {"lib"}, name)
            self.assertEqual(pc.incremental_sessions([self.root]), [], name)


class OldLayout(unittest.TestCase):
    """What cargo before 1.100 left in a profile goes once only a newer
    one builds there (agent-forge #1133)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "cargo-target")
        self.profile = os.path.join(self.root, "debug")

    def old(self, age, read=None, profile=None):
        """The old layout, written `age` and read `read` seconds ago."""
        profile = profile or self.profile
        unit = "small-thing-" + "b" * 16
        made = [write(os.path.join(profile, *path), age) for path in (
            (".fingerprint", unit, "lib-small_thing"),
            ("deps", "libsmall_thing-" + "b" * 16 + ".rlib"))]
        write(os.path.join(profile, "build", unit, "out", "made.txt"), age)
        if read is not None:
            os.utime(made[0], (NOW - read, NOW - age))
        return made

    def drop(self):
        return caches.drop_old_layout(self.root, NOW)

    def there(self, *names, profile=None):
        return [os.path.exists(os.path.join(profile or self.profile, name))
                for name in names]

    def test_it_goes_and_the_new_layout_stays(self):
        made = build(self.profile, 0)
        self.old(3 * DAY)
        session = write(os.path.join(self.profile, "incremental", "x-1",
                                     "s", "a"), 3 * DAY)
        self.assertEqual(self.drop(), (1, 20))
        self.assertEqual(self.there(".fingerprint", "deps"), [False] * 2)
        self.assertEqual(left(made), set(UNITS))
        self.assertTrue(os.path.exists(session))
        self.assertEqual(self.there("build/small-thing-" + "b" * 16), [True])
        self.assertEqual(os.listdir(self.root), ["debug"])
        self.assertEqual(self.drop(), (0, 0))

    def test_one_written_or_read_lately_stays(self):
        build(self.profile, 0)
        for age, read in ((DAY, None), (9 * DAY, DAY)):
            self.old(age, read)
            self.assertEqual(self.drop(), (0, 0), (age, read))
            self.assertEqual(self.there(".fingerprint", "deps"), [True] * 2)

    def test_deps_written_lately_alone_keep_both(self):
        build(self.profile, 0)
        _, lib = self.old(9 * DAY)
        os.utime(lib, (NOW - DAY, NOW - DAY))
        self.assertEqual(self.drop(), (0, 0))

    def test_deps_only_read_lately_go(self):
        # Our own tools read the `.d` there.
        build(self.profile, 0)
        _, lib = self.old(9 * DAY)
        os.utime(lib, (NOW, NOW - 9 * DAY))
        self.assertEqual(self.drop()[0], 1)

    def test_a_profile_without_newer_units_keeps_it(self):
        self.old(9 * DAY)
        self.assertEqual(self.drop(), (0, 0))
        build(self.profile, 10 * DAY)
        self.assertEqual(self.drop(), (0, 0))
        self.assertEqual(self.there(".fingerprint", "deps"), [True] * 2)

    def test_units_older_than_the_last_fingerprint_keep_it(self):
        # Though they are newer than what was looked at last, `deps`.
        build(self.profile, 5 * DAY)
        _, lib = self.old(3 * DAY)
        os.utime(lib, (NOW - 9 * DAY, NOW - 9 * DAY))
        self.assertEqual(self.drop(), (0, 0))

    def test_empty_directories_are_not_reported(self):
        build(self.profile, 0)
        os.makedirs(os.path.join(self.profile, "deps"))
        self.assertEqual(self.drop(), (0, 0))

    def test_what_could_not_be_deleted_is_not_counted(self):
        build(self.profile, 0)
        self.old(9 * DAY)

        def half(path, **_):
            for name in os.listdir(path):
                if name.startswith("small-thing"):
                    for top, _, names in os.walk(path):
                        for each in names:
                            os.unlink(os.path.join(top, each))
        with mock.patch.object(caches.shutil, "rmtree", half):
            self.assertEqual(self.drop(), (1, 10))

    def test_each_profile_by_itself(self):
        build(self.profile, 0)
        self.old(9 * DAY)
        wasm = os.path.join(self.root, "wasm32-unknown-unknown", "release")
        self.old(9 * DAY, profile=wasm)
        self.assertEqual(self.drop(), (1, 20))
        self.assertEqual(self.there(".fingerprint", "deps", profile=wasm),
                         [True] * 2)

    def test_links_are_left_alone(self):
        build(self.profile, 0)
        self.old(9 * DAY)
        away = os.path.join(os.path.dirname(self.root), "away")
        os.rename(os.path.join(self.profile, "deps"), away)
        os.symlink(away, os.path.join(self.profile, "deps"))
        self.assertEqual(self.drop(), (0, 0))
        self.assertEqual(self.there(".fingerprint", "deps"), [True] * 2)

    def test_the_fingerprints_go_first(self):
        build(self.profile, 0)
        self.old(9 * DAY)
        real, moved = caches.put_aside, []

        def cut_off(root, path):
            moved.append(os.path.basename(path))
            if len(moved) == 2:
                raise KeyboardInterrupt
            return real(root, path)
        with mock.patch.object(caches, "put_aside", cut_off), \
                self.assertRaises(KeyboardInterrupt):
            self.drop()
        self.assertEqual(moved, [".fingerprint", "deps"])
        self.assertEqual(self.there(".fingerprint", "deps"), [False, True])
        # The next run takes the rest.
        self.assertEqual(self.drop(), (1, 10))
        self.assertEqual(self.there("deps"), [False])

    def test_deps_stay_when_the_fingerprints_cannot_move(self):
        build(self.profile, 0)
        self.old(9 * DAY)
        real = caches.put_aside

        def stuck(root, path):
            return None if path.endswith("fingerprint") else real(root, path)
        with mock.patch.object(caches, "put_aside", stuck):
            self.assertEqual(self.drop(), (0, 0))
        self.assertEqual(self.there(".fingerprint", "deps"), [True] * 2)

    def test_what_a_run_cut_off_had_put_aside_goes(self):
        write(os.path.join(self.root, caches.GONE, "1", "a"), 0)
        self.drop()
        self.assertFalse(os.path.exists(os.path.join(self.root, caches.GONE)))

    def test_a_file_with_a_name_elsewhere_frees_nothing(self):
        build(self.profile, 0)
        _, lib = self.old(9 * DAY)
        os.link(lib, os.path.join(self.profile, "libsmall_thing.rlib"))
        twice = write(os.path.join(self.profile, "deps", "two"), 9 * DAY)
        os.link(twice, twice + "-again")
        self.assertEqual(self.drop(), (1, 20))

    def test_a_prune_does_it_and_counts_it(self):
        build(self.profile, 0)
        self.old(9 * DAY)
        gone = pc.prune_caches([self.root], None, NOW)
        self.assertEqual((gone["old_layout"], gone["freed"]), ((1, 20), 20))
        self.assertEqual(gone["left"], sum(
            st.st_size for _, st in pc.files_under(self.root)))


class OldLayoutLogged(base.StateCase):

    def test_the_log_says_so(self):
        for name, value in (("CACHE_LIMIT", 1000),
                            ("CACHES", {"CARGO_TARGET_DIR": "target"})):
            patch = mock.patch.object(pc, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        with mock.patch.object(pc, "prune_caches", return_value={
                "freed": 0, "over": 0, "left": 0, "old_layout": (2, 30)}):
            pc.prune_slot_caches(self.state_dir, 1, self.lines.append)
        self.assertIn("CACHE-OLD-LAYOUT slot 1: 2 profiles", self.lines[-1])
        self.assertIn("freed 30 bytes", self.lines[-1])


class Clear(base.StateCase):

    def setUp(self):
        super().setUp()
        configured()
        self.addCleanup(pc.configure, config.Project(example(), None))
        self.target = os.path.join(self.state_dir, "cargo-target")

    def test_the_crates_units_go_and_its_scripts_are_run_again(self):
        profile = os.path.join(self.target, "debug")
        made = build(profile, 0)
        other = build(profile, 0, "small-thing-extra")
        self.assertEqual(
            pc.clear_fingerprints(self.state_dir, 1, {"small_thing"}), 5)
        self.assertEqual(left(made), SCRIPTS)
        self.assertEqual(left(other), set(UNITS))
        for name in ("run", "script"):
            self.assertFalse(os.path.exists(made[name] + "/fingerprint"))
        self.assertTrue(os.path.exists(made["run"] + "/out/made.txt"))

    def test_the_kept_sessions_fingerprints_move(self):
        keeping()
        profile = os.path.join(self.target, os.path.dirname(WASM))
        made = build(profile, 0)
        native = build(os.path.join(self.target, "debug"), 0)
        write(os.path.join(profile, "incremental", "small_thing-1a", "s-1",
                           "q"), 0)
        dest, moved = pc.quarantine_sessions(
            self.state_dir, 1, set(), "abc-1", Quarantine.when(self),
            paths=(WASM,), kept=set())
        self.assertEqual(moved, 1)
        self.assertEqual(left(made), SCRIPTS)
        self.assertEqual(left(native), set(UNITS))
        for name in ("lib", "run"):
            self.assertTrue(os.listdir(os.path.join(dest, os.path.relpath(
                made[name], self.state_dir), "fingerprint")))


class Trim(unittest.TestCase):

    file = pruning.LiveTrim.file
    run_it = pruning.LiveTrim.run_it

    def setUp(self):
        pruning.LiveTrim.setUp(self)
        self.profile = os.path.join(self.cache, "debug")

    def units(self, age_hours):
        made = build(self.profile, 0)
        for path in made.values():
            for file, _ in pc.files_under(path):
                self.file(os.path.relpath(file, self.cache), age_hours)
        return made

    def test_stale_units_go_but_never_a_build_scripts(self):
        made = self.units(100)
        self.run_it()
        self.assertEqual(left(made), SCRIPTS)

    def test_one_file_read_lately_or_open_keeps_a_unit(self):
        made = self.units(100)
        self.file(os.path.relpath(made["lib"], self.cache)
                  + "/fingerprint/lib-small_thing", 1)
        self.run_it(busy=[os.path.realpath(
            made["test"] + "/out/whole-f4ee7224711ee39f")])
        self.assertEqual(left(made), SCRIPTS | {"lib", "test"})


class Profile(unittest.TestCase):

    def test_a_build_dir_apart_is_told_by_its_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "debug")
            os.makedirs(path)
            self.assertFalse(pruning.prune.is_cargo_profile(path))
            write(os.path.join(path, ".cargo-build-lock"), pruning.HOUR)
            self.assertTrue(pruning.prune.is_cargo_profile(path))


if __name__ == "__main__":
    unittest.main()

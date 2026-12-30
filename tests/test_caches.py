"""What goes from a slot's caches because no build reuses it, and what
goes to make room on their disk (agent_forge/caches.py, designs/0081)."""

import datetime
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from agent_forge import caches, config, locks
from tests import test_forge_pr_check as base
from tests.helpers import example
from tests.test_forge_pr_check import SHA_A, T0, pc

NOW = 1_800_000_000
START = NOW - 600          # when the run that just ended began
DAY = 86400
WHEN = datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc)
OLD, NEWER, NEWEST = ("%016x" % n for n in (0xa1, 0xb2, 0xc3))


def write(path, at, size=10, executable=False, text=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = b"x" * size if text is None else text.encode()
    pathlib.Path(path).write_bytes(data)
    os.chmod(path, 0o755 if executable else 0o644)
    os.utime(path, (at, at))
    return path


def there(*paths):
    return [os.path.exists(p) for p in paths]


class Tree(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.root = os.path.join(self.tmp, "cargo-target")
        self.deps = os.path.join(self.root, "debug", "deps")
        os.makedirs(self.deps)

    def program(self, name, unit, at, source="tests/%s.rs", deps=None,
                size=10):
        """A test program of the old layout, its `.d` and its `.dwo`."""
        path = os.path.join(deps or self.deps, "%s-%s" % (name, unit))
        write(path, at, size, executable=True)
        write(path + ".a1.rcgu.dwo", at, size)
        if source:
            source = source % name if "%s" in source else source
            write(path + ".d", at, text="%s: %s src/lib.rs\n\n%s.d: %s\n" % (
                path, source, path, source))
        return path

    def unit(self, package, name, unit, at, source="tests/whole.rs"):
        """The same in the layout of cargo 1.100 on: its unit."""
        top = os.path.join(self.root, "debug", "build", package, unit)
        path = self.program(name, unit, at, source, os.path.join(top, "out"))
        write(os.path.join(top, "fingerprint", "test-integration-test-"
                           + name), at)
        return top, path

    def replaced(self):
        return caches.drop_replaced([self.root], START)


class Replaced(Tree):

    def test_the_older_build_goes_with_its_debug_information(self):
        old = self.program("whole", OLD, START - DAY)
        new = self.program("whole", NEWER, START + 5)
        self.assertEqual(self.replaced(), (1, 20))
        self.assertEqual(there(old, old + ".a1.rcgu.dwo"), [False, False])
        self.assertEqual(there(new, new + ".a1.rcgu.dwo", new + ".d"),
                         [True] * 3)

    def test_every_older_build_goes_however_many(self):
        old = [self.program("whole", "%016x" % n, START - n * DAY)
               for n in range(1, 5)]
        self.program("whole", NEWER, START + 5)
        self.assertEqual(self.replaced()[0], 4)
        self.assertEqual(there(*old), [False] * 4)

    def test_a_macs_object_files_go_too(self):
        old = self.program("whole", OLD, START - DAY)
        part = write(old + ".a1.rcgu.o", START - DAY)
        self.program("whole", NEWER, START + 5)
        self.assertEqual(self.replaced(), (1, 30))
        self.assertFalse(os.path.exists(part))

    def test_nothing_goes_when_the_run_built_none_of_it(self):
        paths = [self.program("whole", OLD, START - 2 * DAY),
                 self.program("whole", NEWER, START - DAY)]
        self.assertEqual(self.replaced(), (0, 0))
        self.assertEqual(there(*paths), [True, True])

    def test_what_one_run_built_stays_together(self):
        # A program and its unit tests, and one test with two feature
        # sets: also after a later run that builds nothing.
        paths = [self.program("tool", OLD, START + 1, "src/main.rs"),
                 self.program("tool", NEWER, START + 2, "src/main.rs"),
                 self.program("whole", OLD, START + 1),
                 self.program("whole", NEWER, START + 3)]
        self.assertEqual(self.replaced(), (0, 0))
        self.assertEqual(caches.drop_replaced([self.root], START + 600),
                         (0, 0))
        self.assertEqual(there(*paths), [True] * 4)

    def test_tests_of_one_name_from_two_crates_are_two(self):
        # Two workspaces, or two crates, with one target directory.
        paths = [self.program("main", OLD, START - DAY, "one/tests/main.rs"),
                 self.program("main", NEWER, START + 5, "two/tests/main.rs")]
        self.assertEqual(self.replaced(), (0, 0))
        self.assertEqual(there(*paths), [True, True])

    def test_another_directory_is_another_test(self):
        old = self.program("whole", OLD, START - DAY)
        other = os.path.join(self.root, "wasm", "debug", "deps")
        self.program("whole", NEWER, START + 5, deps=other)
        self.assertEqual(self.replaced(), (0, 0))
        self.assertTrue(os.path.exists(old))

    def test_a_target_triples_profile_is_found(self):
        deps = os.path.join(self.root, "wasm", "debug", "deps")
        old = self.program("whole", OLD, START - DAY, deps=deps)
        self.program("whole", NEWER, START + 5, deps=deps)
        self.assertEqual(self.replaced()[0], 1)
        self.assertFalse(os.path.exists(old))

    def test_no_readable_d_stays(self):
        old = self.program("whole", OLD, START - DAY, source=None)
        empty = self.program("whole", NEWEST, START - DAY, source=None)
        write(empty + ".d", START - DAY, text="")
        self.program("whole", NEWER, START + 5)
        self.assertEqual(self.replaced(), (0, 0))
        self.assertEqual(there(old, empty), [True, True])

    def test_two_without_a_d_are_not_the_same_test(self):
        old = self.program("whole", OLD, START - DAY, source=None)
        self.program("whole", NEWER, START + 5, source=None)
        self.assertEqual(self.replaced(), (0, 0))
        self.assertTrue(os.path.exists(old))

    def test_a_second_name_or_a_link_stays(self):
        old = self.program("whole", OLD, START - DAY)
        os.link(old, os.path.join(self.root, "debug", "whole"))
        link = os.path.join(self.deps, "whole-" + NEWEST)
        os.symlink(old, link)
        self.program("whole", NEWER, START + 5)
        self.assertEqual(self.replaced(), (0, 0))
        self.assertEqual(there(old, link), [True, True])

    def test_a_linked_program_counts_as_the_newer_one(self):
        old = self.program("tool", OLD, START - DAY)
        new = self.program("tool", NEWER, START + 5)
        os.link(new, os.path.join(self.root, "debug", "tool"))
        self.assertEqual(self.replaced()[0], 1)
        self.assertEqual(there(old, new), [False, True])

    def test_a_date_just_before_the_run_is_not_before_it(self):
        old = self.program("whole", OLD, START - 1)
        self.program("whole", NEWER, START + 5)
        self.assertEqual(self.replaced(), (0, 0))
        self.assertTrue(os.path.exists(old))

    def test_libraries_and_plain_files_stay(self):
        paths = [write(os.path.join(self.deps, name), START - DAY,
                       executable=x) for name, x in (
            ("libx-%s.so" % OLD, True), ("whole-" + OLD, False))]
        self.program("whole", NEWER, START + 5)
        self.assertEqual(self.replaced(), (0, 0))
        self.assertEqual(there(*paths), [True, True])

    def test_the_new_layouts_whole_unit_goes(self):
        old, _ = self.unit("small", "whole", OLD, START - DAY)
        new, _ = self.unit("small", "whole", NEWER, START + 5)
        count, freed = self.replaced()
        self.assertEqual(count, 1)
        self.assertGreater(freed, 20)
        self.assertEqual(there(old, new), [False, True])

    def test_the_new_layouts_packages_are_apart(self):
        paths = [self.unit("one", "main", OLD, START - DAY)[0],
                 self.unit("two", "main", NEWER, START + 5)[0]]
        self.assertEqual(self.replaced(), (0, 0))
        self.assertEqual(there(*paths), [True, True])

    def test_a_build_scripts_unit_stays(self):
        top = os.path.join(self.root, "debug", "build", "small", OLD)
        path = self.program("build", OLD, START - DAY, "build.rs",
                            os.path.join(top, "out"))
        mark = write(os.path.join(top, "fingerprint",
                                  "build-script-build-script-build"),
                     START - DAY)
        self.unit("small", "build", NEWER, START + 5, "build.rs")
        self.assertEqual(self.replaced(), (0, 0))
        self.assertEqual(there(path, mark), [True, True])

    def test_a_missing_cache_is_nothing(self):
        self.assertEqual(caches.drop_replaced(["/nowhere/at/all"], START),
                         (0, 0))


class FirstSource(Tree):

    def source(self, text):
        return caches.first_source(write(os.path.join(self.tmp, "x.d"), NOW,
                                         text=text))

    def test_the_first_input(self):
        self.assertEqual(self.source("/t/a-1: src/lib.rs src/b.rs\n"),
                         "src/lib.rs")

    def test_a_space_in_a_name(self):
        self.assertEqual(self.source("/my\\ t/a-1: my\\ src/lib.rs b.rs\n"),
                         "my\\ src/lib.rs")

    def test_none_without_one(self):
        self.assertIsNone(self.source("src/lib.rs:\n"))
        self.assertIsNone(self.source(""))
        self.assertIsNone(caches.first_source(self.tmp + "/none"))


class Room(Tree):
    """`cache_min_free`'s order, on a disk of 1000 bytes that holds what
    is under the test's directory and nothing else."""

    def setUp(self):
        super().setUp()
        self.evidence = os.path.join(self.tmp, "cache-fault")
        self.old = self.program("whole", OLD, NOW - 2 * DAY, size=100)
        self.new = self.program("whole", NEWER, NOW - DAY, size=100)
        self.fault = os.path.join(self.evidence, "%s-slot" % (
            WHEN - datetime.timedelta(days=3)).strftime("%Y%m%dT%H%M%SZ"))
        self.filling = os.path.join(self.evidence, "%s-slot-2" % (
            WHEN - datetime.timedelta(hours=1)).strftime("%Y%m%dT%H%M%SZ"))
        write(os.path.join(self.fault, "a"), NOW - 3 * DAY, 100)
        write(os.path.join(self.filling, "a"), NOW, 100)
        self.inc = [os.path.join(self.root, "debug", "incremental", n)
                    for n in ("older", "newer")]
        for n, path in enumerate(self.inc):
            write(os.path.join(path, "s", "a.bin"), NOW - (9 - n) * DAY, 50)
        self.lib = write(os.path.join(self.deps, "libx.rlib"), NOW, 40)
        self.other = write(os.path.join(self.root, "release", "deps",
                                        "liby.rlib"), NOW - 5 * DAY, 30)

    def used(self):
        return sum(os.lstat(os.path.join(top, n)).st_size
                   for top, _, names in os.walk(self.tmp) for n in names
                   if not n.endswith(".d"))

    def free(self, _):
        return 1000 - self.used()

    def room(self, more):
        """Ask for `more` bytes than are free now."""
        return caches.make_room([self.root], self.free(None) + more,
                                self.evidence, WHEN,
                                pc.incremental_sessions, self.free)

    def left(self):
        return there(self.old, self.new, self.fault, *self.inc, self.other,
                     self.lib)

    def test_nothing_goes_while_enough_is_free(self):
        gone = self.room(0)
        self.assertEqual(sum(v for k, v in gone.items() if k != "free"), 0)
        self.assertEqual(self.left(), [True] * 7)

    def test_each_step_stops_when_there_is_enough(self):
        for more, left in ((200, 6), (1, 5), (100, 4), (50, 3), (1, 2),
                           (30, 1), (40, 0)):
            self.room(more)
            self.assertEqual(self.left(), [False] * (7 - left) + [True] * left,
                             more)

    def test_the_oldest_goes_first_whatever_its_name_or_cache(self):
        other = os.path.join(self.tmp, "another-cache")
        first = self.program("zeta", OLD, NOW - 9 * DAY, size=100,
                             deps=os.path.join(other, "debug", "deps"))
        need = self.free(None) + 1
        caches.make_room([self.root, other], need, self.evidence, WHEN,
                         pc.incremental_sessions, self.free)
        self.assertEqual(there(first, self.old, self.new),
                         [False, True, True])

    def test_the_oldest_directory_goes_first_by_its_newest_file(self):
        # `older` was written to again: `newer` is now the older one.
        write(os.path.join(self.inc[0], "s", "b.bin"), NOW, 1)
        self.room(501)
        self.assertEqual(there(*self.inc), [True, False])

    def test_what_a_killed_run_left_goes_before_anything_is_measured(self):
        write(os.path.join(self.root, caches.GONE, "1", "a"), NOW, 500)
        gone = self.room(500)
        self.assertEqual(gone["programs"], 0)
        self.assertTrue(os.path.exists(self.old))

    def test_it_waits_for_a_run_that_fills_evidence(self):
        with caches.evidence_lock(self.evidence):
            other = threading.Thread(target=self.room, args=(500,))
            other.start()
            other.join(0.3)
            self.assertTrue(other.is_alive())
            self.assertEqual(there(self.old, self.fault), [False, True])
        other.join(10)
        self.assertFalse(os.path.exists(self.fault))

    def test_evidence_being_filled_stays_whatever_is_wanted(self):
        gone = self.room(10_000)
        self.assertEqual(self.left(), [False] * 7)
        self.assertTrue(os.path.exists(self.filling))
        self.assertEqual({k: gone[k] for k in gone if k != "free"}, {
            "programs": 2, "evidence": 1, "incremental": 2, "profiles": 2})
        self.assertEqual(os.listdir(self.root), [])

    def test_a_program_with_a_second_name_frees_nothing_and_stays(self):
        kept = os.path.join(self.tmp, "kept")
        os.link(self.old, kept)
        self.room(1)
        self.assertEqual(there(self.old, self.new), [True, False])

    def test_a_run_killed_before_the_deletion_leaves_no_half_a_cache(self):
        def killed(path, **_):
            if os.path.exists(path):
                raise KeyboardInterrupt
        with mock.patch.object(caches.shutil, "rmtree", killed), \
                self.assertRaises(KeyboardInterrupt):
            caches.make_room([self.root], 10_000, self.evidence + ".none",
                             WHEN, pc.incremental_sessions, self.free)
        gone = os.path.join(self.root, caches.GONE)
        self.assertEqual(there(self.inc[0], gone), [False, True])
        self.assertTrue(os.path.exists(self.inc[1]))
        self.room(0)
        self.assertEqual(there(gone, self.inc[1]), [False, True])

    def test_what_cannot_be_moved_stays(self):
        with mock.patch.object(caches.os, "rename", side_effect=OSError):
            gone = self.room(10_000)
        self.assertEqual((gone["incremental"], gone["profiles"]), (0, 0))
        self.assertTrue(os.path.exists(self.lib))

    def test_no_cache_is_nothing(self):
        self.assertNotIn("free", caches.make_room([], 1, self.evidence, WHEN,
                                                  pc.incremental_sessions))


class Evidence(Tree):

    def setUp(self):
        super().setUp()
        self.top = os.path.join(self.tmp, "cache-fault")

    def fault(self, name):
        path = os.path.join(self.top, name)
        write(os.path.join(path, "a"), NOW)
        return path

    def aged(self, **age):
        return self.fault((WHEN - datetime.timedelta(**age)).strftime(
            "%Y%m%dT%H%M%SZ") + "-slot")

    def test_only_what_is_older_goes(self):
        paths = [self.aged(days=8), self.aged(days=6)]
        self.assertEqual(caches.drop_evidence(self.top, WHEN, 7), 1)
        self.assertEqual(there(*paths), [False, True])

    def test_less_than_a_day_old_stays_whatever_is_set(self):
        path = self.aged(hours=23)
        self.assertEqual(caches.drop_evidence(self.top, WHEN, 0), 0)
        self.assertTrue(os.path.exists(path))

    def test_a_name_without_a_date_stays(self):
        paths = [self.fault("by-hand"), self.fault("20269999T000000Z-slot")]
        self.assertEqual(caches.drop_evidence(self.top, WHEN, 1), 0)
        self.assertEqual(there(*paths), [True, True])

    def test_it_waits_for_the_run_that_fills_one(self):
        path = self.aged(days=8)
        with caches.evidence_lock(self.top):
            other = threading.Thread(target=caches.drop_evidence,
                                     args=(self.top, WHEN, 7))
            other.start()
            other.join(0.2)
            self.assertTrue(other.is_alive())
            self.assertTrue(os.path.exists(path))
        other.join(10)
        self.assertFalse(os.path.exists(path))

    def test_none_is_nothing(self):
        self.assertEqual(caches.drop_evidence(self.top, WHEN, 7), 0)
        self.assertFalse(os.path.exists(self.top + ".lock"))


class Counting(Tree):
    """`cache_limit`'s total: a file with two names counts once."""

    def setUp(self):
        super().setUp()
        self.inc = os.path.join(self.root, "debug", "incremental", "x")
        self.a = write(os.path.join(self.inc, "s", "a.o"), NOW, 100)
        self.b = os.path.join(self.deps, "x-1.a.rcgu.o")
        os.link(self.a, self.b)

    def test_once_in_the_total(self):
        self.assertEqual(pc.prune_caches([self.root], None, NOW)["left"], 100)

    def test_one_name_gone_takes_nothing_off(self):
        write(os.path.join(self.root, "debug", "incremental", "y", "s", "b"),
              NOW + 9, 30)
        gone = pc.prune_caches([self.root], 110, NOW)
        # The older directory went, and freed nothing; so the next did.
        self.assertEqual((gone["units"], gone["freed"], gone["left"]),
                         (2, 30, 100))
        self.assertTrue(os.path.exists(self.b))

    def test_freed_counts_no_file_that_has_another_name(self):
        path = write(os.path.join(self.deps, "whole-1"), NOW - 9 * DAY, 70,
                     executable=True)
        os.link(path, os.path.join(self.tmp, "kept"))
        gone = pc.prune_caches([self.root], None, NOW)
        self.assertEqual((gone["executables"], gone["freed"]), (1, 0))

    def test_both_names_in_one_directory_that_goes(self):
        os.link(self.a, os.path.join(self.inc, "s", "again.o"))
        os.unlink(self.b)
        gone = pc.prune_caches([self.root], 10, NOW)
        self.assertEqual((gone["units"], gone["freed"], gone["left"]),
                         (1, 100, 0))

    def test_both_names_gone_take_it_off_once(self):
        gone = pc.prune_caches([self.root], 10, NOW)
        self.assertEqual((gone["freed"], gone["left"]), (100, 0))


class Slots(base.Worker):
    """The settings in forge-pr-check, without `cache_limit`."""

    def setUp(self):
        super().setUp()
        self.addCleanup(pc.configure, config.Project(example(), None))
        self.addCleanup(setattr, pc, "HELPER", pc.HELPER)
        patch = mock.patch.dict(os.environ, FORGE_STATE_DIR=os.path.join(
            self.state_dir, "all"))
        patch.start()
        self.addCleanup(patch.stop)
        self.root = os.path.join(self.state_dir, "cargo-target")
        self.now = pc.time.time()

    def configure(self, **checks):
        data = example()
        data["checks"].pop("cache_limit", None)
        data["checks"]["caches"] = {"CARGO_TARGET_DIR": "cargo-target"}
        data["checks"].update(checks)
        self.assertEqual(config.check(data), [])
        pc.configure(config.Project(data, None))

    def program(self, unit, at):
        path = os.path.join(self.root, "debug", "deps", "whole-" + unit)
        write(path, at, executable=True)
        write(path + ".d", at, text="%s: tests/whole.rs\n" % path)
        return path

    def test_off_without_the_settings(self):
        self.configure()
        old = self.program(OLD, self.now - DAY)
        self.program(NEWER, self.now)
        pc.drop_replaced(self.state_dir, 1, self.now - 60, self.lines.append)
        pc.drop_evidence(self.state_dir, self.lines.append)
        pc.make_room(self.state_dir, 1, self.lines.append, lambda _: 0)
        self.assertTrue(os.path.exists(old))
        self.assertEqual(self.lines, [])

    def test_a_run_drops_what_it_replaced(self):
        # Also the default branch's, and though no prune is due.
        self.configure(cache_replaced=True)
        old = self.program(OLD, self.now - DAY)
        self.queue()
        plain = self.run_for()

        def run(args, **kwargs):
            if args[0] in ("make", "npm"):
                self.program(NEWER, pc.time.time() + 1)
            return plain(args, **kwargs)
        self.assertEqual(self.work(run), 0)
        self.assertFalse(os.path.exists(old))
        self.assertIn("CACHE-REPLACED slot 1: 1 test programs",
                      "\n".join(self.lines))

    def test_a_run_that_never_got_to_its_steps_drops_nothing(self):
        self.configure(cache_replaced=True)
        old = self.program(OLD, self.now - DAY)
        self.program(NEWER, self.now + DAY)
        self.queue()
        self.work(self.run_for(fetched="b" * 40, here=False))
        self.assertTrue(os.path.exists(old))
        self.assertNotIn("CACHE-REPLACED", "\n".join(self.lines))

    def test_filling_evidence_waits_for_whoever_deletes_it(self):
        self.configure()
        write(os.path.join(self.root, "debug", "incremental", "one-1", "s",
                           "a"), self.now)
        top = os.path.join(self.state_dir, "cache-fault")
        with caches.evidence_lock(top):
            other = threading.Thread(target=pc.quarantine_sessions, args=(
                self.state_dir, 1, ["one"], "slot", T0))
            other.start()
            other.join(0.3)
            self.assertTrue(other.is_alive())
        other.join(10)
        self.assertEqual(len(os.listdir(top)), 1)

    def test_each_disk_is_measured_for_itself(self):
        self.configure(cache_min_free="1G")
        data = {"A": "cargo-target", "B": "second"}
        mine = self.program(OLD, self.now)
        theirs = write(os.path.join(self.state_dir, "second", "debug", "deps",
                                    "whole-" + OLD), self.now,
                       executable=True)
        real = os.stat

        def stat(path, *args, **kwargs):
            got = real(path, *args, **kwargs)
            if os.path.basename(str(path)) == "second":
                got = os.stat_result(
                    got[:2] + (got.st_dev + 1,) + got[3:])
            return got
        with mock.patch.object(pc, "CACHES", data), \
                mock.patch.object(pc.os, "stat", stat):
            pc.make_room(self.state_dir, 1, self.lines.append, lambda root:
                         0 if root.endswith("second") else 1 << 40)
        self.assertEqual(there(mine, theirs), [True, False])

    def test_room_is_made_before_the_first_step(self):
        self.configure(cache_min_free="1T")
        old = self.program(OLD, self.now - DAY)
        self.queue()
        plain, seen = self.run_for(), []

        def run(args, **kwargs):
            if args[0] in ("make", "npm"):
                seen.append(os.path.exists(old))
            return plain(args, **kwargs)
        with mock.patch.object(caches, "free_bytes", return_value=0), \
                mock.patch.object(pc.make_room, "__defaults__",
                                  (print, lambda _: 0)):
            self.assertEqual(self.work(run), 0)
        self.assertTrue(seen)
        self.assertNotIn(True, seen)
        self.assertIn("the run goes on", "\n".join(self.lines))

    def test_with_days_the_newest_three_are_no_limit(self):
        for days, left in ((None, 3), (7, 5)):
            top = os.path.join(self.state_dir, "cache-fault")
            shutil.rmtree(top, ignore_errors=True)
            self.configure(**({"cache_fault_days": days} if days else {}))
            for n in range(1, 5):
                write(os.path.join(top, "2026010%dT000000Z-x" % n, "a"),
                      self.now)
            write(os.path.join(self.root, "debug", "incremental", "one-1",
                               "s", "a"), self.now)
            pc.quarantine_sessions(self.state_dir, 1, ["one"], "slot", T0)
            self.assertEqual(len(os.listdir(top)), left, days)

    def test_a_failure_is_logged_and_nothing_more(self):
        self.configure(cache_replaced=True, cache_min_free="1G",
                       cache_fault_days=7)
        self.program(OLD, self.now)
        for name, call in (
                ("drop_replaced", lambda: pc.drop_replaced(
                    self.state_dir, 1, 0, self.lines.append)),
                ("drop_evidence", lambda: pc.drop_evidence(
                    self.state_dir, self.lines.append)),
                ("make_room", lambda: pc.make_room(
                    self.state_dir, 1, self.lines.append, lambda _: 0))):
            with mock.patch.object(caches, name, side_effect=OSError("no")):
                call()
            self.assertIn("-FAILED", self.lines[-1])
            self.assertIn("OSError: no", self.lines[-1])

    def test_the_second_slot_measures_again(self):
        # Both find the disk short; the first makes enough room for both.
        self.configure(cache_min_free="1G")
        mine = self.program(OLD, self.now)
        theirs = mine.replace("cargo-target", "cargo-target-2")
        write(theirs, self.now, executable=True)
        free = [0]
        lock = os.path.join(locks.root_dir(), "cache-room.lock")
        with locks.locked(lock):
            other = threading.Thread(target=pc.make_room, args=(
                self.state_dir, 2, self.lines.append, lambda _: free[0]))
            other.start()
            other.join(0.2)
            self.assertTrue(other.is_alive())
            free[0] = 1 << 30
        other.join(10)
        self.assertTrue(os.path.exists(theirs))
        self.assertEqual(self.lines, [])

    def test_a_helper_has_its_own_minimum(self):
        self.configure(cache_min_free="1G", host="home", helpers={
            "hosts": {"h2": {"cache_min_free": "2G"}, "h3": {}}})
        for host, size in (("h3", 1), ("h2", 2)):
            pc.become_helper(host)
            self.assertEqual(pc.CACHE_MIN_FREE, size << 30)


class Settings(unittest.TestCase):

    def problems(self, **checks):
        data = example()
        data["checks"].update(checks)
        return "\n".join(config.check(data))

    def test_what_each_takes(self):
        self.assertEqual(self.problems(
            cache_replaced=True, cache_min_free="200G", cache_fault_days=7),
            "")
        self.assertIn("cache_min_free must be a size",
                      self.problems(cache_min_free="much"))
        self.assertIn("cache_fault_days", self.problems(cache_fault_days=0))
        self.assertIn("cache_replaced", self.problems(cache_replaced="yes"))


CARGO = os.environ.get("CARGO") or shutil.which("cargo")


@unittest.skipUnless(CARGO, "no cargo here")
class RealCargo(Tree):
    """What the module relies on in cargo itself: a test program that was
    deleted is built again, alone, and nothing else notices."""

    def setUp(self):
        super().setUp()
        self.src = os.path.join(self.tmp, "src")
        for name, text in (
                ("Cargo.toml", '[workspace]\nmembers = ["one", "two"]\n'
                               'resolver = "2"\n'),
                ("one/Cargo.toml", '[package]\nname = "one"\n'
                 'version = "0.1.0"\nedition = "2021"\n[features]\nf = []\n'),
                ("two/Cargo.toml", '[package]\nname = "two"\n'
                                   'version = "0.1.0"\nedition = "2021"\n'),
                ("one/src/lib.rs", "pub fn n() -> u32 { 1 }\n"),
                ("one/src/main.rs", "fn main() {}\n#[test]\nfn t() {}\n"),
                ("two/src/lib.rs", ""),
                ("one/tests/main.rs", "#[test]\nfn t() "
                                      "{ assert_eq!(one::n(), 1) }\n"),
                ("two/tests/main.rs", "#[test]\nfn t() {}\n")):
            write(os.path.join(self.src, name), NOW - 300 * DAY, text=text)

    def cargo(self, *args):
        """Run its tests; how many units it compiled, and test programs
        it ran."""
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("CARGO_", "RUST"))}
        env.update(CARGO_TARGET_DIR=self.root, CARGO_NET_OFFLINE="true",
                   PATH=os.path.dirname(CARGO) + os.pathsep + env["PATH"],
                   CARGO_PROFILE_DEV_SPLIT_DEBUGINFO="unpacked")
        done = subprocess.run([CARGO, "test", "-v", *args], cwd=self.src,
                              env=env, capture_output=True, text=True,
                              timeout=300)
        self.assertEqual(done.returncode, 0, done.stderr)
        return (len(re.findall(r"^ +Running `.*rustc ", done.stderr, re.M)),
                done.stdout.count("test result: ok"))

    def programs(self):
        return {p.path: p for d in caches.profiles(self.root)
                for p in caches.programs(d)}

    def test_a_deleted_program_is_built_again_alone(self):
        self.cargo()
        # The two called `main`, the unit tests of each crate and binary.
        paths = self.programs()
        self.assertGreaterEqual(len(paths), 5)
        self.assertEqual(self.cargo()[0], 0)
        found = [p for p in paths.values()
                 if (p.source() or "").endswith("one/tests/main.rs")]
        self.assertEqual(len(found), 1)
        self.assertGreater(found[0].drop(), 0)
        built, ran = self.cargo()
        self.assertEqual(built, 1)
        self.assertGreaterEqual(ran, 5)
        self.assertEqual(set(self.programs()), set(paths))

    def test_what_a_run_built_stays_and_a_later_build_replaces_it(self):
        start = pc.time.time()
        self.cargo()
        self.cargo("--features", "one/f")
        both = set(self.programs())
        self.assertEqual(caches.drop_replaced([self.root], start), (0, 0))
        self.assertEqual(caches.drop_replaced([self.root], NOW * 2), (0, 0))
        self.assertEqual(set(self.programs()), both)
        self.assertEqual(self.cargo()[0], 0)
        # Another version of the crate gives its programs another hash.
        for path in both:
            os.utime(path, (start - DAY, start - DAY))
        manifest = pathlib.Path(self.src, "one", "Cargo.toml")
        manifest.write_text(manifest.read_text().replace("0.1.0", "0.2.0"))
        begun = pc.time.time()
        self.cargo()
        count, _ = caches.drop_replaced([self.root], begun)
        self.assertGreater(count, 0)
        after = self.programs()
        self.assertTrue(any(p.source().endswith("two/tests/main.rs")
                            for p in after.values() if p.source()))
        self.assertEqual(self.cargo()[0], 0)


if __name__ == "__main__":
    unittest.main()

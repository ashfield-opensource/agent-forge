"""Tests for bin/forge-install, with real git: an upstream standing in
for agent-forge, a project checkout with a pin, and an installation."""
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from agent_forge import locks
from tests.helpers import Repo, load_tool

tool = load_tool("forge-install")
REAL_TIDY = tool.tidy


class Install(unittest.TestCase):

    def setUp(self):
        self.r = Repo(self)
        self.upstream = os.path.join(self.r.dir, "upstream")
        self.r.git(self.r.dir, "init", "-q", "-b", "main", self.upstream)
        self.v1 = self.commit("v1")
        self.v2 = self.commit("v2")
        self.url = "file://" + self.upstream
        self.checkout = os.path.join(self.r.dir, "project")
        os.makedirs(os.path.join(self.checkout, ".agent-forge"))
        self.install = os.path.join(self.r.dir, "agent-forge")
        self.out, self.err = [], []
        self.naps = []
        # git as the tests' git: the user's own configuration kept out.
        self.git = lambda args, cwd=None: subprocess.run(
            ["git"] + args, cwd=cwd, capture_output=True, text=True,
            env=self.r.env)

    def commit(self, message):
        self.r.git(self.upstream, "-c", "user.name=t", "-c",
                   "user.email=t@t", "commit", "-q", "--allow-empty",
                   "-m", message)
        return self.r.git(self.upstream, "rev-parse",
                          "HEAD").stdout.strip()

    def pin(self, text):
        with open(os.path.join(self.checkout, ".agent-forge", "pin"),
                  "w") as handle:
            handle.write(text)

    def main(self, *argv, wait="0"):
        self.out, self.err = [], []
        return tool.main(["--checkout", self.checkout, "--install",
                          self.install, "--url", self.url, "--wait", wait]
                         + list(argv), self.git, self.out.append,
                         self.err.append, {}, nap=self.naps.append)

    def head(self):
        return self.r.git(self.install, "rev-parse", "HEAD").stdout.strip()

    def test_no_pin_installs_nothing(self):
        self.assertEqual(self.main(), 0)
        self.assertIn("NO-PIN", self.out[0])
        self.assertFalse(os.path.exists(self.install))

    def test_a_first_install_is_cloned_at_the_pin(self):
        self.pin("%s v1\n" % self.v1)
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.head(), self.v1)
        self.assertIn("INSTALLED", self.out[0])
        self.assertFalse(os.path.exists(self.install + ".new"))

    def test_a_new_pin_is_installed_and_then_left_alone(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        self.pin("%s v2\n" % self.v2)
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.head(), self.v2)
        self.assertEqual(self.main(), 0)
        self.assertIn("AT-PIN", self.out[0])
        self.assertFalse(os.path.exists(
            locks.install_wanted_path(self.install)))

    def test_only_the_pinned_sha_never_a_moved_tag(self):
        self.r.git(self.upstream, "tag", "v1", self.v1)
        self.pin("%s v1\n" % self.v1)
        self.main()
        v3 = self.commit("v3")
        self.r.git(self.upstream, "tag", "-f", "v1", v3)
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.head(), self.v1)

    def test_a_pin_that_isnt_a_full_sha_is_refused(self):
        self.pin("v1\n")
        self.assertEqual(self.main(), 2)
        self.assertIn("BAD-PIN", self.err[0])

    def test_a_pin_upstream_doesnt_have_changes_nothing(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        self.pin("%s v9\n" % ("1" * 40))
        self.assertEqual(self.main(), 2)
        self.assertIn("BAD-PIN", self.err[0])
        self.assertEqual(self.head(), self.v1)

    def off_main(self, branch=None):
        """A commit upstream serves by its SHA, on `branch` or on no
        branch at all, but not on its default branch."""
        self.r.git(self.upstream, "checkout", "-q", "--detach", self.v1)
        sha = self.commit("elsewhere")
        if branch:
            self.r.git(self.upstream, "branch", branch, sha)
        self.r.git(self.upstream, "checkout", "-q", "main")
        # The premise: a fetch by SHA would get it.
        probe = os.path.join(self.r.dir, "probe-" + sha[:12])
        self.r.git(self.r.dir, "init", "-q", probe)
        self.r.git(probe, "fetch", "-q", self.url, sha)
        self.r.git(probe, "cat-file", "-e", sha + "^{commit}")
        return sha

    def test_a_pin_off_the_default_branch_is_never_cloned(self):
        for sha in (self.off_main(), self.off_main("side")):
            self.pin("%s v3\n" % sha)
            self.assertEqual(self.main(), 2)
            self.assertIn("BAD-PIN: %s isn't on the default branch" % sha,
                          self.err[0])
            self.assertFalse(os.path.lexists(self.install))
            self.assertFalse(os.path.exists(self.install + ".new"))

    def test_a_pin_off_the_default_branch_moves_nothing(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        was = os.path.realpath(self.install)
        for sha in (self.off_main(), self.off_main("side")):
            self.pin("%s v3\n" % sha)
            self.assertEqual(self.main(), 2)
            self.assertIn("BAD-PIN", self.err[0])
            self.assertEqual(self.head(), self.v1)
            self.assertEqual(os.path.realpath(self.install), was)
            self.assertFalse(locks.install_wanted(self.install))

    def test_the_default_branch_is_whatever_upstream_says(self):
        side = self.off_main("side")
        self.r.git(self.upstream, "symbolic-ref", "HEAD", "refs/heads/side")
        self.pin("%s v3\n" % side)
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.head(), side)
        self.pin("%s v2\n" % self.v2)
        self.assertEqual(self.main(), 2)
        self.assertIn("BAD-PIN", self.err[0])
        self.assertEqual(self.head(), side)

    def test_an_older_pin_takes_the_option(self):
        self.pin("%s v2\n" % self.v2)
        self.main()
        self.pin("%s v1 --allow-older\n" % self.v1)
        self.assertEqual(self.main(), 2)
        self.assertIn("NOT-NEWER: the pin is %s, but %s is installed and "
                      "isn't in its history" % (self.v1[:12], self.v2[:12]),
                      self.err[0])
        self.assertIn("--allow-older", self.err[0])
        self.assertEqual(self.head(), self.v2)
        self.assertFalse(locks.install_wanted(self.install))
        self.assertEqual(self.main("--allow-older"), 0)
        self.assertEqual(self.head(), self.v1)
        # Forward again, as usual.
        self.assertEqual(self.main(), 0)
        self.assertIn("AT-PIN", self.out[0])
        self.pin("%s v2\n" % self.v2)
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.head(), self.v2)

    def test_the_option_does_not_lift_the_default_branch(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        self.pin("%s v3\n" % self.off_main())
        self.assertEqual(self.main("--allow-older"), 2)
        self.assertIn("BAD-PIN", self.err[0])
        self.assertEqual(self.head(), self.v1)

    def test_an_installation_with_another_history_says_so(self):
        # Cloned from a copy whose commits aren't this one's.
        self.pin("%s v1\n" % self.v1)
        self.main()
        other = self.r.git(self.install, "-c", "user.name=t", "-c",
                           "user.email=t@t", "commit-tree", "-m", "other",
                           "HEAD^{tree}").stdout.strip()
        self.r.git(self.install, "checkout", "-q", "--detach", other)
        self.pin("%s v2\n" % self.v2)
        self.assertEqual(self.main(), 2)
        self.assertIn("%s is installed, which isn't on the default branch"
                      % other[:12], self.err[0])
        self.assertEqual(self.head(), other)
        self.assertEqual(self.main("--allow-older"), 0)
        self.assertEqual(self.head(), self.v2)

    def test_a_default_branch_that_cannot_be_fetched_is_a_failure(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        # v2 is in the installation already: having it is not enough.
        self.assertEqual(self.git(["-C", self.install, "cat-file", "-e",
                                   self.v2]).returncode, 0)
        self.pin("%s v2\n" % self.v2)
        os.rename(self.upstream, self.upstream + ".away")
        self.assertEqual(self.main(), 1)
        self.assertRegex(self.err[0], "^forge-install: FAILED: .*can't fetch "
                         "the default branch")
        self.assertEqual(self.head(), self.v1)

    def test_a_host_at_its_pin_needs_no_network(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        os.rename(self.upstream, self.upstream + ".away")
        self.assertEqual(self.main(), 0)
        self.assertIn("AT-PIN", self.out[0])

    def test_a_dirty_or_foreign_installation_is_refused(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        self.pin("%s v2\n" % self.v2)
        with open(os.path.join(self.install, "local"), "w") as handle:
            handle.write("x")
        self.assertEqual(self.main(), 2)
        self.assertIn("DIRTY", self.err[0])
        os.unlink(os.path.join(self.install, "local"))
        self.r.git(self.install, "remote", "set-url", "origin",
                   "file:///elsewhere")
        self.assertEqual(self.main(), 2)
        self.assertIn("FOREIGN", self.err[0])
        self.assertEqual(self.head(), self.v1)

    def test_an_installation_from_an_old_address_is_moved_to_the_new(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        self.pin("%s v2\n" % self.v2)
        old = "https://github.com/abligh/agent-forge.git"
        self.r.git(self.install, "remote", "set-url", "origin", old)
        with mock.patch.dict(tool.MOVED, {old: self.url}, clear=True):
            self.assertEqual(self.main(), 0)
        self.assertIn("MOVED", self.out[0])
        self.assertIn(self.url, self.out[0])
        self.assertEqual(self.head(), self.v2)
        self.assertEqual(self.r.git(self.install, "remote", "get-url",
                                    "origin").stdout.strip(), self.url)
        # Only to the address it moved to: another --url is still foreign.
        self.r.git(self.install, "remote", "set-url", "origin", old)
        with mock.patch.dict(tool.MOVED, {old: "file:///elsewhere"},
                             clear=True):
            self.assertEqual(self.main(), 2)
        self.assertIn("FOREIGN", self.err[0])

    def test_the_old_addresses_move_to_the_default(self):
        for old in tool.MOVED:
            self.assertTrue(tool.moved(old + ".git", tool.DEFAULT_URL))
            self.assertFalse(tool.moved(old, "https://example.com/x"))
        self.assertFalse(tool.moved(tool.DEFAULT_URL, tool.DEFAULT_URL))

    def test_a_running_job_is_waited_for_and_new_ones_are_held_off(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        self.pin("%s v2\n" % self.v2)
        with open(locks.install_lock_path(self.install), "a") as job:
            fcntl.flock(job, fcntl.LOCK_SH)
            self.assertEqual(self.main(), 1)
            self.assertRegex(self.err[0], "^forge-install: WAITING: .*a job still "
                             "runs on the release installed now")
            self.assertEqual(self.head(), self.v1)
            # forge-cron-run starts nothing new meanwhile.
            self.assertTrue(locks.install_wanted(self.install))
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.head(), self.v2)
        self.assertFalse(locks.install_wanted(self.install))

    def test_dry_run_changes_nothing(self):
        self.pin("%s v1\n" % self.v1)
        self.assertEqual(self.main("--dry-run"), 0)
        self.assertIn("WOULD-CLONE", self.out[0])
        self.assertFalse(os.path.exists(self.install))
        self.main()
        self.pin("%s v2\n" % self.v2)
        self.assertEqual(self.main("--dry-run"), 0)
        self.assertIn("WOULD-INSTALL", self.out[0])
        self.assertEqual(self.head(), self.v1)

    def snapshot(self):
        """Every path under the test's directory that an installation
        could be made of, with each file's bytes."""
        found = {}
        for top, dirs, files in os.walk(self.r.dir):
            for name in dirs + files:
                path = os.path.join(top, name)
                if not path.startswith(self.install) \
                        or path.endswith(".installer.lock"):
                    continue
                if os.path.islink(path):
                    found[path] = os.readlink(path)
                elif os.path.isfile(path):
                    with open(path, "rb") as handle:
                        found[path] = handle.read()
                else:
                    found[path] = None
        return found

    def test_a_dry_run_refuses_what_a_real_run_would(self):
        # agent-forge #912.
        side = self.off_main()
        self.pin("%s v3\n" % side)
        self.assertEqual(self.main("--dry-run"), 2)
        self.assertIn("BAD-PIN", self.err[0])
        self.assertEqual(self.out, [])
        self.pin("%s v2\n" % self.v2)
        self.main()
        v3 = self.commit("v3")          # not in the installation yet
        # A marker a run left for the jobs: a dry run leaves it too.
        with open(locks.install_wanted_path(self.install), "w"):
            pass
        before = self.snapshot()
        for pin, argv, code, said in (
                (side, (), 2, "BAD-PIN"),
                (side, ("--allow-older",), 2, "BAD-PIN"),
                (self.v1, (), 2, "NOT-NEWER"),
                (self.v1, ("--allow-older",), 0, "WOULD-INSTALL"),
                (self.v2, (), 0, "AT-PIN"),
                (v3, (), 0, "WOULD-INSTALL")):
            self.pin("%s x\n" % pin)
            self.assertEqual(self.main("--dry-run", *argv), code, said)
            self.assertIn(said, (self.out + self.err)[0])
            self.assertEqual(self.snapshot(), before)
        os.rename(self.upstream, self.upstream + ".away")
        self.assertEqual(self.main("--dry-run"), 1)
        self.assertEqual(self.snapshot(), before)

    def test_a_dry_run_leaves_an_old_address(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        self.pin("%s v2\n" % self.v2)
        old = "https://example.com/old/agent-forge.git"
        self.r.git(self.install, "remote", "set-url", "origin", old)
        with mock.patch.dict(tool.MOVED, {old: self.url}, clear=True):
            self.assertEqual(self.main("--dry-run"), 0)
        self.assertIn("WOULD-RE-POINT", self.out[0])
        self.assertIn("WOULD-INSTALL", self.out[1])
        self.assertEqual(self.r.git(self.install, "remote", "get-url",
                                    "origin").stdout.strip(), old)

    def test_no_checkout_is_2(self):
        self.assertEqual(tool.main(["--install", self.install], self.git,
                                   self.out.append, self.err.append, {}), 2)



class Versions(Install):
    """--versions (designs/0015): each release beside the last, and the
    installation a symlink that moves between them."""

    def main(self, *argv, wait="0"):
        return super().main("--versions", *argv, wait=wait)

    def release(self, sha):
        return os.path.join(self.install + ".d", sha)

    def test_a_new_pin_goes_beside_and_the_link_moves(self):
        self.pin("%s v1\n" % self.v1)
        self.assertEqual(self.main(), 0)
        self.assertTrue(os.path.islink(self.install))
        self.assertEqual(os.path.realpath(self.install),
                         self.release(self.v1))
        self.pin("%s v2\n" % self.v2)
        self.assertEqual(self.main(), 0)
        self.assertIn("INSTALLED", self.out[0])
        self.assertEqual(os.path.realpath(self.install),
                         self.release(self.v2))
        self.assertEqual(self.head(), self.v2)
        # The release a job may still run is left as it was.
        self.assertEqual(self.r.git(self.release(self.v1), "rev-parse",
                                    "HEAD").stdout.strip(), self.v1)
        self.assertEqual(self.r.git(self.release(self.v2), "remote",
                                    "get-url", "origin").stdout.strip(),
                         self.url)
        self.assertEqual(self.main(), 0)
        self.assertIn("AT-PIN", self.out[0])

    def test_a_dry_run_refuses_a_dirty_plain_directory(self):
        # One not yet moved into its versions directory: at its pin, so
        # nothing but the check of the clone could refuse it.
        self.pin("%s v1\n" % self.v1)
        Install.main(self)
        self.assertFalse(os.path.islink(self.install))
        self.assertEqual(self.main("--dry-run"), 0)
        self.assertIn("WOULD-MOVE", self.out[0])
        with open(os.path.join(self.install, "local"), "w") as handle:
            handle.write("x")
        before = self.snapshot()
        self.assertEqual(self.main("--dry-run"), 2)
        self.assertIn("DIRTY", self.err[0])
        self.assertEqual(self.snapshot(), before)

    def test_a_running_job_is_not_waited_for(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        self.pin("%s v2\n" % self.v2)
        old = self.release(self.v1)
        with open(locks.install_lock_path(old), "a") as job:
            fcntl.flock(job, fcntl.LOCK_SH)
            self.assertEqual(self.main(), 0)
            self.assertEqual(self.head(), self.v2)
            self.assertEqual(self.naps, [])
            # Nothing is held off: there is no marker in this layout.
            self.assertFalse(locks.install_wanted(self.install))
            self.assertFalse(locks.install_wanted(old))
            with mock.patch.object(tool, "RETIRE_AFTER_S", 0):
                self.main()
            self.assertTrue(os.path.isdir(old), "pruned under its job")
        with mock.patch.object(tool, "RETIRE_AFTER_S", 0):
            self.assertEqual(self.main(), 0)
        self.assertIn("deleted %s" % self.v1[:12], self.out[0])
        self.assertFalse(os.path.exists(old))
        self.assertFalse(os.path.exists(old + ".retired"))
        self.assertTrue(os.path.isdir(self.release(self.v2)))

    def test_a_retired_release_is_kept_for_a_while(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        self.pin("%s v2\n" % self.v2)
        self.main()
        self.main()
        self.assertTrue(os.path.isdir(self.release(self.v1)))

    def test_a_directory_is_moved_once_the_old_way(self):
        self.pin("%s v1\n" % self.v1)
        self.assertEqual(super().main(), 0)
        self.assertFalse(os.path.islink(self.install))
        self.pin("%s v2\n" % self.v2)
        with open(locks.install_lock_path(self.install), "a") as job:
            fcntl.flock(job, fcntl.LOCK_SH)
            self.assertEqual(self.main(), 1)
            self.assertTrue(locks.install_wanted(self.install))
            self.assertFalse(os.path.islink(self.install))
        self.assertEqual(self.main(), 0)
        self.assertIn("moved into", self.out[0])
        self.assertTrue(os.path.islink(self.install))
        self.assertEqual(self.head(), self.v2)
        self.assertTrue(os.path.isdir(self.release(self.v1)))
        self.assertFalse(locks.install_wanted(self.install))

    def test_without_versions_a_symlink_is_refused(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        self.pin("%s v2\n" % self.v2)
        self.assertEqual(super().main(), 2)
        self.assertIn("VERSIONED", self.err[0])
        self.assertEqual(self.head(), self.v1)

    def test_a_failed_clone_leaves_the_link_where_it_was(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        self.pin("%s v2\n" % self.v2)
        real = self.git
        self.git = lambda args, cwd=None: subprocess.CompletedProcess(
            args, 128, "", "no") if "clone" in args else real(args, cwd)
        self.assertEqual(self.main(), 1)
        self.assertEqual(os.path.realpath(self.install),
                         self.release(self.v1))
        self.assertFalse(os.path.exists(self.release(self.v2) + ".new"))

    def test_a_refused_pin_leaves_a_directory_as_it_was(self):
        self.pin("%s v1\n" % self.v1)
        super().main()
        self.pin("%s v3\n" % self.off_main())
        self.assertEqual(self.main(), 2)
        self.assertIn("BAD-PIN", self.err[0])
        self.assertFalse(os.path.islink(self.install))
        self.assertEqual(self.head(), self.v1)

    def test_an_older_pin_leaves_a_directory_as_it_was(self):
        self.pin("%s v2\n" % self.v2)
        super().main()
        self.pin("%s v1\n" % self.v1)
        self.assertEqual(self.main(), 2)
        self.assertIn("NOT-NEWER", self.err[0])
        self.assertFalse(os.path.islink(self.install))
        before = self.snapshot()
        self.assertEqual(self.main("--dry-run"), 2)
        self.assertIn("NOT-NEWER", self.err[0])
        self.assertEqual(self.main("--dry-run", "--allow-older"), 0)
        self.assertIn("WOULD-MOVE", self.out[0])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.main("--allow-older"), 0)
        self.assertEqual(self.head(), self.v1)

    def test_a_release_already_there_is_checked_too(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        side = self.off_main()
        left = self.release(side)
        self.r.git(self.r.dir, "clone", "-q", "--no-checkout", self.url, left)
        self.r.git(left, "fetch", "-q", "origin", side)
        self.r.git(left, "checkout", "-q", "--detach", side)
        self.pin("%s v3\n" % side)
        self.assertEqual(self.main(), 2)
        self.assertIn("BAD-PIN", self.err[0])
        self.assertEqual(self.head(), self.v1)
        # And when there is no installation to compare it with.
        os.unlink(self.install)
        self.assertEqual(self.main(), 2)
        self.assertIn("BAD-PIN", self.err[0])
        self.assertFalse(os.path.lexists(self.install))

    def test_the_installation_is_the_link_from_inside_a_release(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        here = os.path.join(self.release(self.v1), "bin")
        with mock.patch.object(tool, "HERE", here):
            self.assertEqual(tool.default_install(), self.install)
        with mock.patch.object(tool, "HERE", os.path.join(self.r.dir, "x",
                                                          "bin")):
            self.assertEqual(tool.default_install(),
                             os.path.join(self.r.dir, "x"))

    def test_one_installer_at_a_time(self):
        self.pin("%s v1\n" % self.v1)
        self.main()
        self.pin("%s v2\n" % self.v2)
        with open(self.install + ".installer.lock", "a") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            self.assertEqual(self.main(), 0)
            self.assertIn("BUSY", self.out[0])
            self.assertEqual(self.head(), self.v1)
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.head(), self.v2)

    def test_a_move_done_meanwhile_is_not_done_again(self):
        # Another run moved the installation while this one waited for
        # the jobs: the release it made must survive.
        self.pin("%s v1\n" % self.v1)
        super().main()
        real = tool.drained
        moved = []

        def drained(install, *args):
            if not moved:
                moved.append(True)
                tool.move_into_versions(install, self.url, 0, self.git)
            return real(install, *args)
        with mock.patch.object(tool, "drained", drained):
            release = tool.move_into_versions(self.install, self.url, 0,
                                              self.git)
        self.assertTrue(os.path.islink(self.install))
        self.assertEqual(os.path.realpath(self.install), release)
        self.assertEqual(self.head(), self.v1)
        self.assertFalse(locks.install_wanted(self.install))

    # Inherited tests that describe the in-place layout.
    test_a_running_job_is_waited_for_and_new_ones_are_held_off = None

    def test_dry_run_changes_nothing(self):
        self.pin("%s v1\n" % self.v1)
        self.assertEqual(self.main("--dry-run"), 0)
        self.assertFalse(os.path.lexists(self.install))
        self.main()
        self.pin("%s v2\n" % self.v2)
        self.assertEqual(self.main("--dry-run"), 0)
        self.assertIn("WOULD-INSTALL", self.out[0])
        self.assertEqual(self.head(), self.v1)


if __name__ == "__main__":
    unittest.main()


class Tidy(Install):
    """Clearing up in the checkout: with real git, but for its time."""

    def setUp(self):
        super().setUp()
        self.r.git(self.r.dir, "init", "-q", "-b", "main", self.checkout)
        self.r.git(self.checkout, "config", "gc.auto", "200")
        self.now, self.ran, self.fails = 2e9, [], None
        self.environ = {"FORGE_QUIET_DIR": os.path.join(self.r.dir, "quiet")}
        self.git_said, self.free = {}, 1 << 40

    def main(self, *argv, wait="0"):
        self.out, self.err = [], []
        with mock.patch.object(tool.time, "time", lambda: self.now), \
                mock.patch.object(tool, "tidy", self.tidy):
            return tool.main(
                ["--checkout", self.checkout, "--install", self.install,
                 "--url", self.url, "--wait", wait] + list(argv), self.said,
                self.out.append, self.err.append, self.environ,
                nap=self.naps.append, gc=self.gc)

    def tidy(self, *args):
        return REAL_TIDY(*args, now=lambda: self.now,
                         free=lambda folder: self.free)

    def said(self, args, cwd=None):
        if args[0] in self.git_said:
            return subprocess.CompletedProcess(args, 0,
                                               self.git_said[args[0]], "")
        return self.git(args, cwd)

    def gc(self, checkout):
        # The installer's lock is free by now.
        with open(self.install + ".installer.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.ran.append(checkout)
        if self.fails:
            return subprocess.CompletedProcess([], 128, "", self.fails)
        with mock.patch.dict(os.environ, self.r.env):
            return tool.run_gc(checkout)

    def loose(self):
        """An object nothing refers to, in the folder git looks into."""
        for number in range(100000):
            text = "object %d" % number
            if hashlib.sha1(("blob %d\0%s" % (len(text), text)).encode()
                            ).hexdigest().startswith("17"):
                break
        path = os.path.join(self.r.dir, "text")
        with open(path, "w") as handle:
            handle.write(text)
        return self.r.git(self.checkout, "hash-object", "-w",
                          path).stdout.strip()

    def test_too_many_loose_objects_are_packed_and_none_is_lost(self):
        self.pin(self.v1)
        name = self.loose()
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.ran, [self.checkout])
        self.assertIn("INSTALLED", self.out[0])
        self.assertRegex(self.out[-1], "^TIDIED: git gc in .*, 0 s; it had "
                         "about 256 loose objects$")
        self.assertEqual(os.listdir(os.path.join(
            self.checkout, ".git", "objects")).count("17"), 0)
        self.assertEqual(self.r.git(self.checkout, "cat-file", "-t",
                                    name).stdout.strip(), "blob")

    def test_a_checkout_without_a_pin_is_cleared_up_too(self):
        self.loose()
        self.assertEqual(self.main(), 0)
        self.assertEqual(len(self.ran), 1)

    def test_few_objects_are_left_alone(self):
        self.main()
        self.r.git(self.checkout, "config", "gc.auto", "256")
        self.loose()
        self.main()
        # And 0 is how a checkout says: never.
        self.r.git(self.checkout, "config", "gc.auto", "0")
        self.main()
        self.assertEqual(self.ran, [])

    def test_a_failure_git_noted_is_enough(self):
        with open(os.path.join(self.checkout, ".git", "gc.log"),
                  "w") as handle:
            handle.write("warning: too many unreachable loose objects\n")
        self.main()
        self.assertEqual(len(self.ran), 1)
        self.assertFalse(os.path.exists(os.path.join(
            self.checkout, ".git", "gc.log")))

    def test_once_a_day_even_when_it_fails(self):
        self.loose()
        self.fails = "fatal: gc is already running on machine 'x'\n"
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.out[-1], "TIDY-FAILED: git gc in %s: fatal: gc "
                         "is already running on machine 'x'; again in a day"
                         % self.checkout)
        self.now += tool.TIDY_EVERY_S - 1
        self.main()
        self.assertEqual(len(self.ran), 1)
        self.now += 1
        self.main()
        self.assertEqual(len(self.ran), 2)

    def test_not_during_a_quiet_hold(self):
        self.loose()
        os.makedirs(self.environ["FORGE_QUIET_DIR"])
        with open(os.path.join(self.environ["FORGE_QUIET_DIR"], "Tester"),
                  "w") as handle:
            handle.write("until 2033-05-18T03:40:00Z timing\n")
        self.now = 2e9  # 2033-05-18T03:33:20Z
        self.main()
        self.assertEqual(self.ran, [])
        self.now += 401
        self.main()
        self.assertEqual(len(self.ran), 1)

    def test_a_configuration_nobody_can_read_may_hide_a_hold(self):
        self.loose()
        self.environ = {}
        path = os.path.join(self.checkout, ".agent-forge", "config.json")
        for text, runs in (("{", 0), (json.dumps({
                "project": "widget", "repo": "example/widget",
                "owner": "owner", "agents": {"One": {"slug": "one"}}}), 1)):
            with open(path, "w") as handle:
                handle.write(text)
            self.main()
            self.assertEqual(len(self.ran), runs, self.out)

    def test_not_with_a_git_that_would_make_more_of_them(self):
        self.loose()
        for said, runs in (("git version 2.40.1", 0), ("odd", 0),
                           ("git version 2.41.0", 1)):
            self.git_said = {"--version": said}
            self.main()
            self.assertEqual(len(self.ran), runs, said)

    def test_a_dry_run_and_a_busy_one_leave_it(self):
        self.pin(self.v1)
        self.loose()
        self.main("--dry-run")
        with open(self.install + ".installer.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.main()
            self.assertIn("BUSY", self.out[0])
        self.assertEqual(self.ran, [])

    def test_a_worktree_is_its_repositorys(self):
        self.r.git(self.checkout, "-c", "user.name=t", "-c", "user.email=t@t",
                   "commit", "-q", "--allow-empty", "-m", "x")
        self.loose()
        tree = os.path.join(self.r.dir, "tree")
        self.r.git(self.checkout, "worktree", "add", "-q", tree)
        self.checkout = tree
        self.main()
        self.assertEqual(self.ran, [tree])

    def test_not_without_room_for_a_second_pack(self):
        self.r.git(self.checkout, "-c", "user.name=t", "-c", "user.email=t@t",
                   "commit", "-q", "--allow-empty", "-m", "x")
        self.r.git(self.checkout, "repack", "-q", "-a", "-d")
        self.loose()
        pack = os.path.join(self.checkout, ".git", "objects", "pack")
        need = tool.TIDY_SPARE + sum(
            os.path.getsize(os.path.join(pack, n)) for n in os.listdir(pack))
        self.assertGreater(need, tool.TIDY_SPARE)
        self.free = need - 1
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.ran, [])
        self.assertRegex(self.out[-1], "^TIDY-SKIPPED: .* needs 2.0 GB free")
        # Said once a day, not at every run.
        self.main()
        self.assertNotIn("TIDY", "".join(self.out))
        self.now += tool.TIDY_EVERY_S
        self.free = need
        self.main()
        self.assertEqual(len(self.ran), 1)
        self.assertGreater(tool.free_space(self.checkout), 0)

    def stand_in(self, trap):
        """A `git` that does its work in a child, as git gc does."""
        folder = os.path.join(self.r.dir, "bin")
        os.makedirs(folder)
        path = os.path.join(folder, "git")
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\nsh -c 'trap \"%s\" TERM; echo $$ > "
                         "%s/pid; while :; do sleep 0.1; done' &\nwait\n"
                         % (trap % {"dir": self.r.dir}, self.r.dir))
        os.chmod(path, 0o755)
        return mock.patch.dict(os.environ, {
            "PATH": folder + os.pathsep + os.environ["PATH"]})

    def lives(self):
        with open(os.path.join(self.r.dir, "pid")) as handle:
            pid = int(handle.read())
        try:
            with open("/proc/%d/stat" % pid) as handle:
                return handle.read().rpartition(")")[2].split()[0] != "Z"
        except OSError:
            return False

    def seen(self):
        """What /proc says of the child: it was once still there after it
        had been killed, and nobody could say why (agent-forge #1079)."""
        with open(os.path.join(self.r.dir, "pid")) as handle:
            pid = handle.read().strip()
        said = []
        for name in ("stat", "cmdline", "wchan"):
            try:
                with open("/proc/%s/%s" % (pid, name)) as handle:
                    said.append("%s: %s" % (
                        name, handle.read().replace("\0", " ").strip()))
            except OSError as err:
                said.append("%s: %s" % (name, err))
        return "; ".join(said)

    def test_one_that_takes_too_long_is_stopped_with_all_it_started(self):
        with self.stand_in("rm %(dir)s/pid.tmp; exit"):
            with open(os.path.join(self.r.dir, "pid.tmp"), "w"):
                pass
            got = tool.run_gc(self.checkout, timeout=1)
        self.assertEqual((got.returncode, got.stderr),
                         (124, "stopped after 1 s"))
        self.assertFalse(self.lives())
        # It had the time to clear up after itself.
        self.assertFalse(os.path.exists(os.path.join(self.r.dir, "pid.tmp")))

    def test_one_that_wont_stop_is_killed(self):
        with self.stand_in(""):
            tool.run_gc(self.checkout, timeout=1, grace=0.5)
        # A killed process is gone a moment later, not at once.
        until = time.monotonic() + 10
        while self.lives() and time.monotonic() < until:
            time.sleep(0.05)
        self.assertFalse(self.lives(), self.seen())


class Holders(unittest.TestCase):
    """agent-forge #1011: a wait names the jobs it is for."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.lock = tmp.name, os.path.join(tmp.name, "x.lock")
        open(self.lock, "w").close()

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "needs /proc")
    def test_a_real_process(self):
        path = os.path.join(self.dir, "forge-nap")
        with open(path, "w") as handle:
            handle.write("print(flush=True)\nimport time\ntime.sleep(60)\n")
        self.assertEqual(tool.holders(self.lock), [])
        with open(self.lock) as held:
            job = subprocess.Popen([sys.executable, path, "--worker", "abc"],
                                   pass_fds=(held.fileno(),),
                                   stdout=subprocess.PIPE)
        try:
            job.stdout.readline()
            self.assertEqual(tool.holders(self.lock),
                             ["forge-nap --worker abc"])
            # Also by a path through a symlink, as an installation's may be.
            os.symlink(self.dir, self.dir + ".link")
            self.addCleanup(os.unlink, self.dir + ".link")
            self.assertEqual(tool.holders(os.path.join(
                self.dir + ".link", "x.lock")), ["forge-nap --worker abc"])
        finally:
            job.kill()
            job.communicate()

    def named(self, commands, pids="11\n12\n", **more):
        self.asked = []

        def call(args, **kw):
            self.asked.append(args)
            return subprocess.CompletedProcess(
                args, 0, pids if args[0] == "lsof" else commands, "")
        return tool.holders(self.lock, call, find=lambda path: None, **more)

    def test_by_lsof_where_there_is_no_proc(self):
        self.assertEqual(self.named(
            "python3 /x/bin/forge-cron-run forge-pr-check --tick\n"
            "python3 /x/bin/forge-pr-check --worker abc --pr 7\n"
            "sh -c something\n"),
            ["forge-pr-check --tick", "forge-pr-check --worker abc --pr 7"])
        self.assertEqual(self.asked[1][-1], "11,12")

    def test_many_and_long_ones_are_cut(self):
        got = self.named("".join("/b/forge-x --n %d %s\n" % (n, "y" * 200)
                                 for n in range(5)))
        self.assertEqual(len(got), 4)
        self.assertEqual(got[-1], "and 2 more")
        self.assertEqual(len(got[0]), 100)

    def test_nobody_can_say(self):
        def broken(args, **kw):
            raise FileNotFoundError(args[0])
        self.assertEqual(tool.holders(self.lock, broken,
                                      find=lambda path: None), [])
        self.assertEqual(self.named("", pids=""), [])
        with self.subTest("the message then"), \
                unittest.mock.patch.object(tool, "holders", lambda lock: []):
            self.assertTrue(str(tool.Waiting("/x/af", 240)).startswith(
                "a job still runs on the release installed now, after 240s"))


class LinkNewTools(unittest.TestCase):
    """A tool added in a release gets a link where the host keeps its
    links, so it runs by name (forge-quiet, v0.4.78, had none)."""

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.install = os.path.join(self._tmp.name, "agent-forge")
        self.tools = os.path.join(self.install, "bin")
        self.bin = os.path.join(self._tmp.name, "local-bin")
        os.makedirs(self.tools)
        os.makedirs(self.bin)
        for name in ("forge-old", "forge-new", "forge-also-new"):
            self.tool(name)

    def tearDown(self):
        self._tmp.cleanup()

    def tool(self, name, mode=0o755):
        path = os.path.join(self.tools, name)
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\n")
        os.chmod(path, mode)

    def link(self, name, target=None):
        os.symlink(target or os.path.join(self.tools, name),
                   os.path.join(self.bin, name))

    def test_new_tools_get_a_link_beside_the_old_ones(self):
        self.link("forge-old")
        self.assertEqual(tool.link_new_tools(self.install, self.bin),
                         ["forge-also-new", "forge-new"])
        self.assertEqual(os.readlink(os.path.join(self.bin, "forge-new")),
                         os.path.join(self.tools, "forge-new"))
        self.assertEqual(tool.link_new_tools(self.install, self.bin), [])

    def test_a_directory_linking_nothing_here_is_left_alone(self):
        self.link("forge-old", "/somewhere/else/forge-old")
        self.assertEqual(tool.link_new_tools(self.install, self.bin), [])
        self.assertEqual(os.listdir(self.bin), ["forge-old"])

    def test_nothing_already_there_is_replaced(self):
        self.link("forge-old")
        with open(os.path.join(self.bin, "forge-new"), "w") as handle:
            handle.write("mine\n")
        self.assertEqual(tool.link_new_tools(self.install, self.bin),
                         ["forge-also-new"])
        self.assertFalse(os.path.islink(os.path.join(self.bin, "forge-new")))

    def test_only_executable_forge_tools(self):
        self.link("forge-old")
        self.tool("forge-notes.md", 0o644)
        self.tool("helper")
        self.assertNotIn("forge-notes.md",
                         tool.link_new_tools(self.install, self.bin))
        self.assertFalse(os.path.lexists(os.path.join(self.bin, "helper")))

    def test_dry_run_links_nothing(self):
        self.link("forge-old")
        self.assertEqual(
            tool.link_new_tools(self.install, self.bin, dry_run=True),
            ["forge-also-new", "forge-new"])
        self.assertEqual(os.listdir(self.bin), ["forge-old"])

    def test_no_directory_is_fine(self):
        self.assertEqual(tool.link_new_tools(
            self.install, os.path.join(self._tmp.name, "none")), [])

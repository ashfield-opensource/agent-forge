"""Tests for checks.instances (designs/0021): a second instance of the
build check, on another host, with its own context, steps, poster,
resources and state directory."""

import datetime
import json
import os
import unittest
from unittest import mock

from agent_forge import config, markers
from tests.helpers import example
from tests import test_forge_pr_check as base
from tests.test_forge_pr_check import T0, StateCase, is_mint, pc

MAC_STEPS = [{"name": "mac", "run": ["make", "mac"]}]


def with_mac(**block):
    """The example configuration with a `mac` instance and an App of its
    own to post as."""
    data = example()
    data["machinery"]["MacChecker"] = {"app_id": None,
                                       "installation_id": None}
    data["checks"].update({"depends": True, "fast_lane": {"max_seconds": 60},
                           "cpu_weight": 50, "drop_env": ["SECRET_*"]})
    entry = {"host": "mac-1", "context": "ci/mac", "steps": MAC_STEPS,
             "poster": "MacChecker"}
    entry.update(block)
    data["checks"]["instances"] = {"mac": entry}
    return data


class Validation(unittest.TestCase):

    def test_a_block_is_accepted(self):
        self.assertEqual(config.check(with_mac(slots=1, memory_max=None)), [])

    def test_memory_max_may_be_null(self):
        data = example()
        data["checks"]["memory_max"] = None
        self.assertEqual(config.check(data), [])

    def test_context_and_steps_are_required(self):
        data = with_mac()
        del data["checks"]["instances"]["mac"]["context"]
        del data["checks"]["instances"]["mac"]["steps"]
        self.assertEqual(config.check(data), [
            "checks.instances.mac: missing 'context'",
            "checks.instances.mac: missing 'steps'"])

    def test_the_mergers_keys_are_refused(self):
        problems = config.check(with_mac(
            merger_first=True, first_authors=["LeadDev"]))
        self.assertEqual(sorted(problems), sorted(
            "checks.instances.mac.%s: only checks may set it, since it "
            "belongs to the context the Merger requires" % key
            for key in ("merger_first", "first_authors")))

    def test_approved_first_is_allowed_in_a_block_and_in_checks(self):
        data = with_mac(approved_first=True)
        data["checks"]["approved_first"] = False
        self.assertEqual(config.check(data), [])
        data["checks"]["instances"]["mac"]["approved_first"] = "yes"
        self.assertTrue(any("approved_first" in p
                            for p in config.check(data)))

    def test_an_unknown_key_is_refused(self):
        self.assertEqual(config.check(with_mac(slot=2)), [
            "checks.instances.mac: unknown key 'slot'"])

    def test_a_host_lock_is_checked(self):
        # agent-forge issue 54: the host's own `mkdir` lock.
        self.assertEqual(config.check(with_mac(
            lock={"dir": "~/.machine.lock", "wait_minutes": 60})), [])
        self.assertEqual(config.check(with_mac(
            lock={"wait_minutes": 0, "path": "x"})), [
            "checks.instances.mac.lock: unknown key 'path'",
            "checks.instances.mac.lock: missing 'dir'",
            "checks.instances.mac.lock.wait_minutes must be at least 1"])

    def test_a_blocks_own_keys_are_checked_under_its_name(self):
        self.assertEqual(config.check(with_mac(
            slots=0, poster="Nobody", host=7,
            steps=[{"run": ["x"]}])), [
            "checks.instances.mac.host must be a string",
            "checks.instances.mac.slots must be at least 1",
            "checks.instances.mac.steps[0]: missing 'name'",
            "checks.instances.mac.poster 'Nobody' is no App in the "
            "configuration"])

    def test_a_blocks_fast_lane_needs_no_depends(self):
        # agent-forge #261: without depends a head's chosen steps are
        # every step that applies, so a block's lane needs none either.
        self.assertEqual(config.check(with_mac(fast_lane={"max_seconds": 9})),
                         [])
        self.assertEqual(config.check(with_mac(
            depends=True, fast_lane={"max_seconds": 9})), [])

    def test_the_tracers_keys_need_the_blocks_own_depends(self):
        # checks.depends is true, but a block doesn't inherit it.
        self.assertEqual(config.check(with_mac(reuse={"max_age_days": 7})),
                         ["checks.instances.mac.reuse needs "
                          "checks.instances.mac.depends: a step's inputs are "
                          "what its dependency record says it read"])

    def test_a_name_fit_for_a_directory(self):
        data = with_mac()
        data["checks"]["instances"]["Mac/1"] = \
            data["checks"]["instances"].pop("mac")
        self.assertEqual(config.check(data), [
            "checks.instances.Mac/1: an instance's name is lower-case "
            "letters, digits and hyphens"])


class Resolve(unittest.TestCase):

    def test_the_block_overrides_and_inherits(self):
        section, host = config.instance_checks(with_mac(slots=1), "mac")
        self.assertEqual(host, "mac-1")
        self.assertEqual(section["context"], "ci/mac")
        self.assertEqual(section["steps"], MAC_STEPS)
        self.assertEqual(section["poster"], "MacChecker")
        self.assertEqual(section["slots"], 1)
        # Inherited from checks:
        self.assertEqual(section["memory_max"], "16G")
        self.assertEqual(section["cpu_weight"], 50)
        self.assertEqual(section["drop_env"], ["SECRET_*"])
        self.assertEqual(section["caches"], {"CARGO_TARGET_DIR":
                                             "cargo-target"})

    def test_the_tracers_and_the_mergers_keys_are_not_inherited(self):
        section, _ = config.instance_checks(with_mac(), "mac")
        for key in config.INSTANCE_BLOCK_ONLY + config.INSTANCE_CHECKS_ONLY:
            self.assertNotIn(key, section)

    def test_host_and_poster_fall_back(self):
        data = with_mac()
        del data["checks"]["instances"]["mac"]["host"]
        del data["checks"]["instances"]["mac"]["poster"]
        section, host = config.instance_checks(data, "mac")
        self.assertEqual(host, "build.example.org")
        self.assertEqual(section["poster"], "Merger")

    def test_an_unknown_name_lists_the_names(self):
        with self.assertRaises(KeyError) as err:
            config.instance_checks(with_mac(), "win")
        self.assertIn("instances: mac", str(err.exception))


class Configure(StateCase):

    def tearDown(self):
        pc.configure(config.Project(example(), None))
        super().tearDown()

    SETTINGS = ("STATUS_CONTEXT", "POSTER", "HOST", "STEPS", "CACHES",
                "SLOTS", "MEMORY_MAX", "CPU_WEIGHT", "STEP_TIMEOUT_S",
                "MERGER_FIRST", "TEST_AHEAD", "DEPENDS", "TRACER",
                "FAST_LANE_S", "FIRST_AUTHORS", "MAIN_EVERY",
                "MAIN_RED_ISSUE", "DROP_PREFIXES", "INSTANCE")

    def settings(self):
        return {name: getattr(pc, name) for name in self.SETTINGS}

    def test_without_an_instance_a_block_changes_nothing(self):
        data = with_mac()
        plain = with_mac()
        del plain["checks"]["instances"]
        pc.configure(config.Project(plain, None))
        before = self.settings()
        pc.configure(config.Project(data, None))
        self.assertEqual(self.settings(), before)
        self.assertIsNone(pc.INSTANCE)

    def test_an_instance_runs_its_own_block(self):
        pc.configure(config.Project(with_mac(memory_max=None), None), "mac")
        self.assertEqual(pc.STATUS_CONTEXT, "ci/mac")
        self.assertEqual(pc.POSTER, "MacChecker")
        self.assertEqual(pc.HOST, "mac-1")
        self.assertEqual(pc.STEPS, [("mac", ["make", "mac"], None)])
        self.assertEqual(pc.CPU_WEIGHT, 50)
        self.assertIsNone(pc.MEMORY_MAX)
        # Not the first host's tracer, nor the Merger's keys.
        self.assertFalse(pc.DEPENDS)
        self.assertIsNone(pc.FAST_LANE_S)
        self.assertFalse(pc.MERGER_FIRST)
        self.assertFalse(pc.TEST_AHEAD)

    def test_approved_first_and_the_reviewers_are_read(self):
        data = with_mac(approved_first=True)
        pc.configure(config.Project(data, None), "mac")
        self.assertTrue(pc.APPROVED_FIRST)
        project = config.Project(data, None)
        self.assertEqual(pc.REVIEWER_LOGINS, frozenset(
            project.bot_login(n).lower() for n in project.reviewers()))
        pc.configure(config.Project(with_mac(), None), "mac")
        self.assertFalse(pc.APPROVED_FIRST)

    def test_memory_max_null_starts_no_scope_and_says_nothing(self):
        pc.configure(config.Project(with_mac(memory_max=None), None), "mac")
        self.assertIsNone(pc.memory_max_from_env({}))
        said = []
        self.assertEqual(pc.memory_cap(None, {}, run=None, out=said.append),
                         [])
        self.assertEqual(said, [])

    def test_log_lines_carry_the_instances_name(self):
        pc.configure(config.Project(with_mac(), None), "mac")
        pc.log(self.state_dir, "GREEN #7 abc on mac-1", T0,
               self.lines.append)
        pc.log(self.state_dir, "IDLE", T0, self.lines.append)
        self.assertEqual([l.split(" ", 1)[1] for l in self.lines],
                         ["GREEN mac #7 abc on mac-1", "IDLE mac"])

    def test_without_an_instance_log_lines_are_as_before(self):
        pc.log(self.state_dir, "GREEN #7 abc", T0, self.lines.append)
        self.assertEqual(self.lines[0].split(" ", 1)[1], "GREEN #7 abc")


class InstanceMain(base.Main):
    """forge-pr-check's main() with an instance (and Main's own tests,
    which must still pass with a block present)."""

    def setUp(self):
        super().setUp()
        with open(os.path.join(self.checkout, config.CONFIG_NAME), "w") as f:
            json.dump(with_mac(), f)

    def test_an_unknown_instance_is_refused_with_the_names(self):
        rc, _ = self.main("--instance", "win")
        self.assertEqual(rc, 2)
        self.assertEqual(self.lines, ["NO-INSTANCE: no checks.instances.win "
                                      "(instances: mac)"])

    def test_the_environment_selects_it(self):
        rc, _ = self.main(environ={"FORGE_PR_CHECK_INSTANCE": "win"})
        self.assertEqual(rc, 2)
        self.assertTrue(self.lines[0].startswith("NO-INSTANCE"))

    def test_it_mints_as_its_poster(self):
        rc, run = self.main("--instance", "mac")
        self.assertEqual(rc, 0)
        mint = [c for c in run.calls if is_mint(c["args"])][0]
        self.assertEqual(mint["args"][1:], ["--token", "MacChecker"])

    def test_its_own_state_directory(self):
        rc, _ = self.main("--instance", "mac", state=False)
        self.assertEqual(rc, 0)
        root = os.path.join(self._tmp.name, ".local", "state", "agent-forge",
                            example()["project"])
        self.assertTrue(os.path.isdir(os.path.join(root, "pr-check-mac")))
        self.assertFalse(os.path.exists(os.path.join(root, "pr-check")))

    def test_without_one_the_state_directory_is_as_before(self):
        with open(os.path.join(self.checkout, config.CONFIG_NAME), "w") as f:
            json.dump(example(), f)
        rc, _ = self.main(state=False)
        self.assertEqual(rc, 0)
        root = os.path.join(self._tmp.name, ".local", "state", "agent-forge",
                            example()["project"])
        self.assertIn("pr-check", os.listdir(root))
        self.assertFalse([d for d in os.listdir(root)
                          if d.startswith("pr-check-")])


if __name__ == "__main__":
    unittest.main()


SCOPE = {"paths": ["desktop/mac/*", "crates/*/src/mac/*"], "label": "Check:mac"}


class PullRequestsValidation(unittest.TestCase):
    """designs/0034: a block's pull_requests."""

    def test_a_block_may_set_it(self):
        self.assertEqual(config.check(with_mac(pull_requests=SCOPE)), [])
        self.assertEqual(config.check(with_mac(
            pull_requests={"label": "Check:mac"})), [])

    def test_checks_itself_may_not(self):
        data = example()
        data["checks"]["pull_requests"] = SCOPE
        self.assertEqual(config.check(data), [
            "checks.pull_requests: only an instance may set it, since the "
            "Merger requires checks.context on every head"])

    def test_it_needs_paths_or_a_label(self):
        self.assertEqual(config.check(with_mac(pull_requests={})), [
            "checks.instances.mac.pull_requests needs paths or a label: "
            "otherwise no pull request is run"])
        self.assertEqual(config.check(with_mac(pull_requests={
            "paths": ["", 3], "label": " ", "path": []})), [
            "checks.instances.mac.pull_requests: unknown key 'path'",
            "checks.instances.mac.pull_requests.paths: each must be a "
            "non-empty string",
            "checks.instances.mac.pull_requests.label must not be empty"])

    def test_configure_reads_it_for_the_instance_only(self):
        self.addCleanup(pc.configure, config.Project(example(), None))
        pc.configure(config.Project(with_mac(pull_requests=SCOPE), None),
                     "mac")
        self.assertEqual(pc.PULL_REQUESTS, (tuple(SCOPE["paths"]),
                                            "Check:mac"))
        pc.configure(config.Project(with_mac(pull_requests=SCOPE), None))
        self.assertIsNone(pc.PULL_REQUESTS)


def is_files(args):
    return args[:2] == ["gh", "api"] and any("/files?" in a for a in args)


class PullRequests(StateCase):
    """designs/0034: an instance with pull_requests runs only the heads
    whose pull requests change its paths or carry its label."""

    def setUp(self):
        super().setUp()
        pc.configure(config.Project(with_mac(pull_requests=SCOPE), None),
                     "mac")
        self.addCleanup(pc.configure, config.Project(example(), None))
        self.files = {7: "desktop/mac/App.swift\nREADME.md\n",
                      8: "web/src/app.ts\n", 9: "docs/x.md\n"}

    def tick(self, heads, post=None, files_rc=0):
        rows = "".join("%d\t%s\t%s\t%s\t\t%s\n" % (pr, sha, base.REPO, draft,
                                                    json.dumps(labels))
                       for pr, sha, draft, labels in heads)

        def files(args):
            pr = int([a for a in args if "/files?" in a][0]
                     .split("/pulls/")[1].split("/")[0])
            return base.done(args, files_rc, self.files.get(pr, ""))
        self.run = base.FakeRun((base.is_pulls, base.done([], 0, rows)),
                                (is_files, files))
        self.spawned = []
        return pc.tick(self.state_dir, "tok", self.run,
                       lambda *a: self.spawned.append(a), self.lines.append,
                       when=T0, post=post, slots=1)

    def file_calls(self):
        return [c for c in self.run.calls if is_files(c["args"])]

    def test_only_a_head_that_changes_its_paths_is_queued(self):
        posts = []
        self.tick([(7, base.SHA_A, "false", []), (8, base.SHA_B, "false", [])],
                  post=lambda *a: posts.append(a) or True)
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_A])
        self.assertEqual([p[0] for p in posts], [base.SHA_A])
        self.assertIn("OUT-OF-SCOPE mac #8 bbbbbbbbbb: changes no path this "
                      "instance runs, and has no Check:mac label",
                      [l.split(" ", 1)[1] for l in self.lines])

    def test_a_star_crosses_directories(self):
        self.assertTrue(pc.touches(["desktop/mac/Sub/App.swift"],
                                   ["desktop/mac/*"]))
        self.assertTrue(pc.touches(["crates/widget-native/src/mac/a.rs"],
                                   ["crates/*/src/mac/*"]))
        self.assertFalse(pc.touches(["desktop/macos.md"], ["desktop/mac/*"]))

    def test_the_label_runs_any_head_without_reading_its_files(self):
        self.tick([(8, base.SHA_B, "false", ["Check:mac"])])
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_B])
        self.assertEqual(self.file_calls(), [])

    def test_a_label_added_later_queues_the_head(self):
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(self.state()["waiting"], {})
        self.tick([(8, base.SHA_B, "false", ["Check:mac"])])
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_B])

    def test_files_are_read_once_a_head_and_said_once(self):
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(len(self.file_calls()), 1)
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(self.file_calls(), [])
        self.assertEqual(sum("OUT-OF-SCOPE" in l for l in self.lines), 1)

    def rescope(self, paths):
        pc.configure(config.Project(with_mac(pull_requests=dict(
            SCOPE, paths=paths)), None), "mac")

    def test_widened_paths_judge_an_out_of_scope_head_again(self):
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(self.state()["waiting"], {})
        self.rescope(list(SCOPE["paths"]) + ["web/*"])
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_B])
        self.assertEqual(len(self.file_calls()), 1)

    def test_still_out_after_a_change_is_not_said_again(self):
        self.tick([(8, base.SHA_B, "false", [])])
        self.rescope(list(SCOPE["paths"]) + ["other/*"])
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(self.state()["waiting"], {})
        self.assertEqual(sum("OUT-OF-SCOPE" in l for l in self.lines), 1)
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(self.file_calls(), [])

    def test_narrowing_or_a_label_change_queues_nothing(self):
        self.tick([(8, base.SHA_B, "false", [])])
        pc.configure(config.Project(with_mac(pull_requests=dict(
            SCOPE, label="Check:other")), None), "mac")
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(self.file_calls(), [])
        self.rescope(["desktop/mac/*"])
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(self.state()["waiting"], {})

    def test_a_head_whose_files_cant_be_read_waits_for_them(self):
        self.tick([(7, base.SHA_A, "false", [])], files_rc=1)
        self.assertEqual(self.state()["waiting"], {})
        self.assertIn("SCOPE-UNKNOWN #7 aaaaaaaaaa: could not list its "
                      "files; asked again next tick", self.lines)
        self.tick([(7, base.SHA_A, "false", [])])
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_A])

    def test_a_queued_head_left_out_is_posted_not_run(self):
        # Queued before the block had pull_requests, or while labelled.
        self.tick([(8, base.SHA_B, "false", ["Check:mac"])])
        posts = []
        self.tick([(8, base.SHA_B, "false", [])],
                  post=lambda *a: posts.append(a) or True)
        self.assertEqual(self.state()["waiting"], {})
        self.assertEqual(posts, [(base.SHA_B, "success",
                                  pc.OUT_OF_SCOPE_TEXT)])

    def test_drafts_are_not_read(self):
        self.tick([(8, base.SHA_B, "true", [])])
        self.assertEqual(self.file_calls(), [])

    def test_without_it_every_head_runs(self):
        pc.configure(config.Project(with_mac(), None), "mac")
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_B])
        self.assertEqual(self.file_calls(), [])


class PullRequestsFromGit(PullRequests):
    """agent-forge #598: with the cron checkout, a head's paths are
    git's, as the Merger reads them, not GitHub's files list."""

    main_tip, bases = "d" * 40, ("e" * 40,)

    def tick(self, heads, post=None, files_rc=0, diff=None, diff_rc=0,
             have=True):
        rows = "".join("%d\t%s\t%s\t%s\t\t%s\n" % (pr, sha, base.REPO,
                                                    draft,
                                                    json.dumps(labels))
                       for pr, sha, draft, labels in heads)
        diff = self.files if diff is None else diff
        by_sha = {sha: pr for pr, sha, _, _ in heads}

        def files(args):
            pr = int([a for a in args if "/files?" in a][0]
                     .split("/pulls/")[1].split("/")[0])
            return base.done(args, files_rc, self.files.get(pr, ""))

        def git_diff(args):
            return base.done(args, diff_rc,
                             diff.get(by_sha.get(args[-1]), ""))
        self.run = base.FakeRun(
            (base.is_pulls, base.done([], 0, rows)), (is_files, files),
            (lambda a: a[:1] == ["git"] and "cat-file" in a,
             base.done([], 0 if have else 1)),
            (lambda a: a[:1] == ["git"] and "rev-parse" in a,
             base.done([], 0, self.main_tip + "\n")),
            (lambda a: a[:1] == ["git"] and "merge-base" in a,
             base.done([], 0, "\n".join(self.bases) + "\n")),
            (lambda a: a[:1] == ["git"] and "diff" in a, git_diff))
        self.spawned = []
        return pc.tick(self.state_dir, "tok", self.run,
                       lambda *a: self.spawned.append(a), self.lines.append,
                       when=T0, post=post, slots=1, checkout="/repo")

    def git_calls(self, what):
        return [c for c in self.run.calls
                if c["args"][:1] == ["git"] and what in c["args"]]

    def test_files_are_read_once_a_head_and_said_once(self):
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(len(self.git_calls("diff")), 1)
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(self.git_calls("diff"), [])
        self.assertEqual(sum("OUT-OF-SCOPE" in l for l in self.lines), 1)

    def test_widened_paths_judge_an_out_of_scope_head_again(self):
        self.tick([(8, base.SHA_B, "false", [])])
        self.rescope(list(SCOPE["paths"]) + ["web/*"])
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_B])

    def test_a_head_whose_files_cant_be_read_waits_for_them(self):
        self.tick([(7, base.SHA_A, "false", [])], files_rc=1, diff_rc=1)
        self.assertEqual(self.state()["waiting"], {})
        self.tick([(7, base.SHA_A, "false", [])])
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_A])

    def test_gits_paths_win_over_a_short_list_from_github(self):
        # The case seen: GitHub, just after the push, listed a path
        # outside the instance's; git's diff has the one inside.
        self.files = {7: "README.md\n"}
        self.tick([(7, base.SHA_A, "false", [])],
                  diff={7: "desktop/mac/App.swift\nREADME.md\n"})
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_A])
        self.assertEqual(self.file_calls(), [])
        diff = self.git_calls("diff")[0]["args"]
        self.assertEqual(diff[-2:], ["e" * 40, base.SHA_A])
        self.assertIn("--no-renames", diff)

    def test_a_head_left_out_is_judged_again_when_its_bases_change(self):
        # The Merger asks every tick; were this answer kept for good, it
        # would wait for a run that never came.
        head = [(8, base.SHA_B, "false", [])]
        self.tick(head)
        self.main_tip = "f" * 40
        self.tick(head)
        self.assertEqual(len(self.git_calls("merge-base")), 1)
        self.assertEqual(self.git_calls("diff"), [])
        self.tick(head)
        self.assertEqual(self.git_calls("merge-base"), [])
        self.main_tip, self.bases = "a" * 40, ("e" * 40, "c" * 40)
        self.tick(head, diff={8: "desktop/mac/App.swift\n"})
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_B])

    LOWER = {8: "desktop/mac/App.swift\nweb/src/app.ts\n"}

    def lower_merges(self):
        self.main_tip, self.bases = "a" * 40, ("c" * 40,)

    def test_a_head_in_scope_only_by_a_merged_layer_is_left_out(self):
        # agent-forge #1034.
        head, posts = [(8, base.SHA_B, "false", [])], []
        with mock.patch.object(pc.quiet, "live", lambda *a: ["hold"]), \
                mock.patch.object(pc.quiet, "describe", lambda h: h), \
                mock.patch.object(pc, "QUIET_DIR", "/quiet"):
            # Queued, not started: a hold on the host.
            self.tick(head, diff=self.LOWER)
            self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_B])
            self.main_tip = "f" * 40
            self.tick(head, diff=self.LOWER)
            self.assertEqual(self.git_calls("diff"), [])
            self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_B])
            self.lower_merges()
            self.tick(head, post=lambda *a: posts.append(a) or True)
        self.assertEqual(self.state()["waiting"], {})
        self.assertEqual(posts, [(base.SHA_B, "success",
                                  pc.OUT_OF_SCOPE_TEXT)])
        self.assertEqual(sum("OUT-OF-SCOPE" in l for l in self.lines), 1)

    def unstarted(self, sha, **marks):
        """The head waits still, with `marks` on its entry."""
        state = self.state()
        state["waiting"][sha].pop("started", None)
        state["waiting"][sha].update(marks)
        self.write_state(state)

    def test_a_head_in_scope_by_its_own_files_stays(self):
        head = [(7, base.SHA_A, "false", [])]
        self.tick(head)
        self.unstarted(base.SHA_A)
        self.lower_merges()
        self.tick(head)
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_A])
        self.assertEqual(len(self.git_calls("diff")), 1)
        self.unstarted(base.SHA_A)
        # Judged by the new bases now, and not asked again under them.
        self.tick(head)
        self.assertEqual(self.git_calls("merge-base"), [])

    def test_one_whose_run_has_started_is_left_alone(self):
        head = [(8, base.SHA_B, "false", [])]
        stopped = []
        line = "#8 %s %s pid=4242" % (base.SHA_B, pc.iso(T0))
        mark = {"until": pc.iso(T0 + datetime.timedelta(minutes=5)),
                "host": "other"}
        for how in ("a slot", "just started", "a helper"):
            with self.subTest(how=how):
                self.main_tip, self.bases = "d" * 40, ("e" * 40,)
                path = os.path.join(self.state_dir, pc.SCOPE_FILE)
                if os.path.exists(path):
                    os.unlink(path)
                self.tick(head, diff=self.LOWER)
                self.unstarted(base.SHA_B, **{
                    "just started": {"started": pc.iso(T0)},
                    "a helper": {"claimed": mark}}.get(how, {}))
                self.lower_merges()
                with mock.patch.object(
                        pc, "running", lambda d, slot=1: line
                        if how == "a slot" else None), \
                        mock.patch.object(pc.os, "killpg",
                                          lambda *a: stopped.append(a)):
                    self.tick(head)
                self.assertIn(base.SHA_B, self.state()["waiting"])
        self.assertEqual(stopped, [])
        self.assertFalse(any("OUT-OF-SCOPE" in l or "SUPERSEDED" in l
                             for l in self.lines))

    def test_an_answer_from_an_older_version_is_judged_again(self):
        self.tick([(8, base.SHA_B, "false", [])])
        path = os.path.join(self.state_dir, pc.SCOPE_FILE)
        with open(path) as handle:
            known = json.load(handle)
        del known[base.SHA_B]["bases"], known[base.SHA_B]["tip"]
        with open(path, "w") as handle:
            json.dump(known, handle)
        self.tick([(8, base.SHA_B, "false", [])],
                  diff={8: '"desktop/mac/\\303\\251.swift"\n'})
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_B])

    def test_an_empty_diff_is_final_and_out(self):
        self.tick([(7, base.SHA_A, "false", [])], diff={7: ""})
        self.assertEqual(self.state()["waiting"], {})
        self.assertEqual(self.file_calls(), [])

    def test_a_head_git_cant_fetch_falls_back_to_github(self):
        self.tick([(7, base.SHA_A, "false", [])], have=False)
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_A])
        self.assertEqual(len(self.git_calls("fetch")), 1)
        self.assertEqual(len(self.file_calls()), 1)


class MainNewest(StateCase):
    """designs/0034: an instance checks the default branch's newest tip
    first, and keeps its own red-default-branch issue."""

    def tearDown(self):
        pc.configure(config.Project(example(), None))
        super().tearDown()

    def test_a_block_may_set_main_newest_and_its_own_red_issue(self):
        self.assertEqual(config.check(with_mac(
            main="newest", main_red_issue={"label": "mac-red"})), [])
        self.assertEqual(config.check(with_mac(
            main_red_issue={"label": "mac-red"})), [
            "checks.instances.mac.main_red_issue needs "
            "checks.instances.mac.main \"every\" or \"newest\" (or "
            "checks.instances.mac.depends): otherwise the default branch "
            "is never checked"])

    def test_the_red_issue_is_not_inherited(self):
        data = with_mac(main="newest")
        data["checks"].update(main="every", main_red_issue={"label": "red"})
        pc.configure(config.Project(data, None), "mac")
        self.assertIsNone(pc.MAIN_RED_ISSUE)
        data["checks"]["instances"]["mac"]["main_red_issue"] = {
            "label": "mac-red"}
        pc.configure(config.Project(data, None), "mac")
        self.assertEqual(pc.MAIN_RED_ISSUE, {"label": "mac-red"})
        self.assertTrue(pc.MAIN_EVERY)
        self.assertTrue(pc.MAIN_NEWEST)

    def waiting(self, since_main):
        return {"waiting": {
            base.SHA_A: {"pr": 7, "since": pc.iso(T0 - datetime.timedelta(
                hours=2))},
            base.SHA_B: {"pr": 0, "main": True, "since": pc.iso(since_main)}},
            "results": {}, "refused": {}}

    def test_the_newest_tip_goes_before_any_pull_request_at_once(self):
        pc.configure(config.Project(with_mac(main="newest"), None), "mac")
        self.assertEqual(pc.next_head(self.waiting(T0), when=T0),
                         (base.SHA_B, 0))

    def test_with_every_it_still_waits_its_turn(self):
        pc.configure(config.Project(with_mac(main="every"), None), "mac")
        self.assertEqual(pc.next_head(self.waiting(T0), when=T0),
                         (base.SHA_A, 7))

    def test_a_tip_overtaken_while_waiting_is_dropped(self):
        pc.configure(config.Project(with_mac(main="newest"), None), "mac")
        state = self.waiting(T0)
        self.assertTrue(pc.queue_main(state, (base.SHA_C, "t"), T0,
                                      self.state_dir))
        self.assertEqual(sorted(s for s, w in state["waiting"].items()
                                if w.get("main")), [base.SHA_C])

    def test_its_issue_names_its_context(self):
        pc.configure(config.Project(with_mac(
            main="newest", main_red_issue={"label": "mac-red"}), None), "mac")
        text = pc.red_text(base.SHA_C, [("test-ios", "boom")], [], None)
        self.assertTrue(text.startswith("`main` is red for `ci/mac` at "
                                        "cccccccccc on mac-1: test-ios."))
        self.assertIn("closed when a later tip is green for `ci/mac`", text)


class GateValidation(unittest.TestCase):
    """checks.instances.<name>.gate: the Merger waits for the context."""

    def test_a_block_may_set_it(self):
        self.assertEqual(config.check(with_mac(gate=True,
                                               pull_requests=SCOPE)), [])
        self.assertEqual(config.gated_instances(with_mac(
            gate=True, pull_requests=SCOPE)),
            [("mac", "ci/mac", "MacChecker", SCOPE)])
        self.assertEqual(config.gated_instances(with_mac()), [])

    def test_it_is_a_boolean(self):
        self.assertEqual(config.check(with_mac(gate="yes")), [
            "checks.instances.mac.gate must be true or false"])

    def test_checks_itself_may_not(self):
        data = example()
        data["checks"]["gate"] = True
        self.assertEqual(config.check(data), [
            "checks.gate: only an instance may set it; the Merger always "
            "requires checks.context"])



def reviewed_mac(reviewed=True, armed="Review:armed", **block):
    """with_mac, with reviewed_heads (designs/0064) and labels.armed."""
    data = with_mac(reviewed_heads=reviewed, **block)
    if armed:
        data["labels"]["armed"] = armed
    return data


class ReviewedHeadsValidation(unittest.TestCase):
    """designs/0064: checks.instances.<name>.reviewed_heads."""

    def test_a_block_may_set_it(self):
        for value in (True, False, {}, {"early_label": "run-early"}):
            self.assertEqual(config.check(reviewed_mac(value)), [], value)

    def test_checks_itself_may_not(self):
        data = example()
        data["checks"]["reviewed_heads"] = True
        self.assertEqual(config.check(data), [
            "checks.reviewed_heads: only an instance may set it, since the "
            "Merger requires checks.context on every head, and the "
            "reviewers read it"])

    def test_its_shape(self):
        self.assertEqual(config.check(reviewed_mac("yes")), [
            "checks.instances.mac.reviewed_heads must be true or false or "
            "an object"])
        self.assertEqual(config.check(reviewed_mac(
            {"early_label": " ", "label": "x"})), [
            "checks.instances.mac.reviewed_heads: unknown key 'label'",
            "checks.instances.mac.reviewed_heads.early_label must not be "
            "empty"])

    def test_it_needs_a_reviewer_to_release_a_head(self):
        data = reviewed_mac()
        data["merge"]["approval"] = "green"
        data["merge"]["own_head_green"] = True
        self.assertIn("checks.instances.mac.reviewed_heads: merge.approval "
                      "is \"green\", so no reviewer approves a head to "
                      "release it", config.check(data))
        data = reviewed_mac()
        for entry in data["agents"].values():
            if entry.get("kind") == "reviewer":
                entry["kind"] = "developer"
                entry.pop("reviews", None)
        self.assertIn("checks.instances.mac.reviewed_heads needs an agent "
                      "of kind reviewer, to release a head",
                      config.check(data))

    def test_it_warns_without_the_armed_label(self):
        self.assertEqual(config.warnings(reviewed_mac()), [])
        self.assertEqual(config.warnings(reviewed_mac(False, armed=None)),
                         [])
        self.assertEqual(config.warnings(reviewed_mac(armed=None)), [
            "checks.instances.mac.reviewed_heads without labels.armed: "
            "only an approval releases a head, so its run starts later"])

    def test_configure_reads_it_for_the_instance_only(self):
        self.addCleanup(pc.configure, config.Project(example(), None))
        pc.configure(config.Project(reviewed_mac(
            {"early_label": "run-early"}), None), "mac")
        self.assertEqual((pc.REVIEWED_HEADS, pc.EARLY_LABEL),
                         (True, "run-early"))
        pc.configure(config.Project(reviewed_mac(), None), "mac")
        self.assertEqual((pc.REVIEWED_HEADS, pc.EARLY_LABEL), (True, None))
        pc.configure(config.Project(reviewed_mac(False), None), "mac")
        self.assertFalse(pc.REVIEWED_HEADS)
        pc.configure(config.Project(reviewed_mac(), None))
        self.assertFalse(pc.REVIEWED_HEADS)


def is_reviews(args):
    return args[:2] == ["gh", "api"] and any("/reviews" in a for a in args)


def is_events(args):
    return args[:2] == ["gh", "api"] and any("/events" in a for a in args)


def is_comments(args):
    return args[:2] == ["gh", "api"] and any("/comments" in a for a in args)


def is_unlabel(args):
    return args[:2] == ["gh", "api"] and "DELETE" in args


def pr_of(args):
    return int(next(a for a in args if "/pulls/" in a or "/issues/" in a)
               .replace("/issues/", "/pulls/").split("/pulls/")[1]
               .split("/")[0])


class ReviewedCase(StateCase):
    """A `mac` instance with reviewed_heads and an early label, ticked
    against a fake GitHub (designs/0064)."""

    REVIEWER = "reviewerwidgetagent[bot]"

    def setUp(self):
        super().setUp()
        pc.configure(config.Project(reviewed_mac(
            {"early_label": "run-early"}), None), "mac")
        self.addCleanup(pc.configure, config.Project(example(), None))
        self.approvers = {}
        # When each pull request's labels were last put on (#665): after
        # T0, when this instance first sees the heads, unless a test says.
        self.labelled = {}
        self.labeller = {}
        # Each pull request's (login, body) comments; by default its
        # reviewer's forge-arm comment naming the head (designs/0072).
        self.comments = {}
        self.comments_fail = False
        # What this tool said on the pull requests, as (pr, body).
        self.notes = []
        self.notes_fail = False
        self.reviews_fail = False
        self.posts = []
        # The first-sighting record began before these tests' heads.
        with open(os.path.join(self.state_dir, pc.ARMED_FILE), "w") as f:
            json.dump({"started": "2026-10-09T00:00:00Z"}, f)

    def tick(self, heads, posting=True, busy=(), checkout=None, git=(),
             when=T0):
        rows = "".join("%d\t%s\t%s\t%s\t\t%s\n" % (pr, sha, base.REPO,
                                                    draft, json.dumps(labels))
                       for pr, sha, draft, labels in heads)

        def reviews(args):
            if self.reviews_fail:
                return base.done(args, 1, "", "boom")
            return base.done(args, 0, "".join(
                login + "\n" for login in self.approvers.get(pr_of(args),
                                                             ())))

        def events(args):
            if any('"run-early"' in a for a in args):
                return base.done(args, 0, "alice\t2026-10-09T11:00:00Z\n")
            at = self.labelled.get(pr_of(args), "2026-10-09T12:05:00Z")
            if at is None:
                return base.done(args, 1, "", "boom")
            return base.done(args, 0, "%s\t%s\n" % (
                self.labeller.get(pr_of(args), self.REVIEWER), at))
        def comments(args):
            pr = pr_of(args)
            if "POST" in args:
                if self.notes_fail:
                    return base.done(args, 1, "", "refused")
                body = args[args.index("-f") + 1][len("body="):]
                self.notes.append((pr, body))
                return base.done(args, 0, "{}")
            if self.comments_fail:
                return base.done(args, 1, "", "boom")
            got = self.comments.get(pr)
            if got is None:
                got = [(self.REVIEWER, markers.armed_text(sha))
                       for n, sha, _, _ in heads if n == pr]
            return base.done(args, 0, "".join(
                json.dumps({"login": c[0], "body": c[1],
                            "unedited": c[2] if len(c) > 2 else True,
                            "at": c[3] if len(c) > 3 else None}) + "\n"
                for c in got + [("poster[bot]", body)
                                for n, body in self.notes if n == pr]))
        self.run = base.FakeRun(
            (base.is_pulls, base.done([], 0, rows)), (is_reviews, reviews),
            (is_events, events), (is_comments, comments),
            *git)
        self.spawned = []
        post = (lambda *a: self.posts.append(a) or True) if posting else None
        return pc.tick(self.state_dir, "tok", self.run,
                       lambda *a: self.spawned.append(a), self.lines.append,
                       when=when, post=post, slots=1, checkout=checkout)

    def armed_state(self):
        with open(os.path.join(self.state_dir, pc.ARMED_FILE)) as handle:
            return json.load(handle)

    def said(self, word):
        return [l.split(" ", 1)[1] for l in self.lines
                if l.split(" ", 2)[1:2] == [word]]

    def calls(self, match):
        return [c["args"] for c in self.run.calls if match(c["args"])]


class ReviewedHeads(ReviewedCase):
    """designs/0064: with reviewed_heads, an instance runs a head only
    once its pull request is approved by a reviewer agent, armed, or
    asked for early."""

    def test_a_head_nobody_reviewed_is_held_with_a_pending_status(self):
        self.tick([(7, base.SHA_A, "false", [])])
        self.assertEqual(self.state()["waiting"], {})
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.posts, [(base.SHA_A, "pending",
                                       pc.HELD_TEXT)])
        self.assertEqual(self.said("UNREVIEWED"), [
            "UNREVIEWED mac #7 aaaaaaaaaa: runs once a reviewer approves "
            "or arms it"])
        # Said and posted once; its reviews are asked again every tick.
        self.tick([(7, base.SHA_A, "false", [])])
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(len(self.said("UNREVIEWED")), 1)
        self.assertEqual(len(self.calls(is_reviews)), 1)

    def test_an_approval_releases_it_on_the_next_tick(self):
        self.tick([(7, base.SHA_A, "false", [])])
        self.approvers[7] = [self.REVIEWER]
        self.tick([(7, base.SHA_A, "false", [])])
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])
        self.assertEqual(self.said("RELEASED"), [
            "RELEASED mac #7 aaaaaaaaaa: approved by %s" % self.REVIEWER])

    def test_only_a_reviewer_agents_approval_releases(self):
        self.approvers[7] = ["someone"]
        self.tick([(7, base.SHA_A, "false", [])])
        self.assertEqual(self.spawned, [])

    def test_the_armed_label_releases_it(self):
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])
        self.assertEqual(self.said("RELEASED"), [
            "RELEASED mac #7 aaaaaaaaaa: armed"])
        self.assertEqual(self.said("UNREVIEWED"), [])

    def test_the_armed_label_taken_off_holds_a_head_not_started(self):
        self.tick([(7, base.SHA_A, "false", ["Review:armed"]),
                   (8, base.SHA_B, "false", ["Review:armed"])])
        self.assertIn(base.SHA_B, self.state()["waiting"])
        self.tick([(7, base.SHA_A, "false", []),
                   (8, base.SHA_B, "false", [])])
        self.assertNotIn(base.SHA_B, self.state()["waiting"])
        self.assertEqual(self.posts[-1], (base.SHA_B, "pending",
                                          pc.HELD_TEXT))

    def test_an_armed_label_older_than_the_head_doesnt_release_it(self):
        # agent-forge #665: a label left on from an earlier head (a
        # reviewer's waiter that died) isn't a review of this one.
        self.labelled[7] = "2026-10-09T11:00:00Z"
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.said("RELEASED"), [])
        self.assertEqual(self.said("ARMED-STALE"), [
            "ARMED-STALE mac #7 aaaaaaaaaa: Review:armed put on at "
            "2026-10-09T11:00:00Z, not after the head was first seen "
            "(2026-10-09T12:00:00Z); not counted"])
        self.assertEqual(len(self.calls(is_events)), 1)
        # Said once; not asked again within APPROVED_FRESH.
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual(len(self.said("ARMED-STALE")), 1)
        self.assertEqual(self.calls(is_events), [])

    def test_a_new_head_under_a_label_from_the_last_one_is_stale(self):
        # The label went on at 12:05 for SHA_A; SHA_B arrives at 12:10.
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])
        later = T0 + datetime.timedelta(minutes=10)
        self.tick([(7, base.SHA_B, "false", ["Review:armed"])], when=later)
        self.assertEqual(self.spawned, [])
        self.assertEqual(len(self.said("ARMED-STALE")), 1)

    def test_arrival_is_never_a_time_the_author_sets(self):
        # Only this instance's first sighting times a head: nothing about
        # the commit is read, so a backdated commit changes nothing.
        later = T0 + datetime.timedelta(minutes=10)
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])], when=later)
        self.assertEqual(self.spawned, [])
        self.assertFalse([c for c in self.run.calls
                          if any("/commits" in a or "/timeline" in a
                                 for a in c["args"])])

    def test_the_label_put_on_again_releases_it(self):
        self.labelled[7] = "2026-10-09T11:00:00Z"
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.labelled[7] = "2026-10-09T12:03:00Z"
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])],
                  when=T0 + pc.APPROVED_FRESH)
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])
        self.assertEqual(self.said("RELEASED"), [
            "RELEASED mac #7 aaaaaaaaaa: armed"])
        self.assertEqual(len(self.said("ARMED-STALE")), 1)

    def test_a_head_open_before_the_record_began_is_stale(self):
        # After an upgrade nothing knows when an open head arrived, only
        # that it was open when the record began, so its reviewer puts
        # the label on again, once, and that label counts (#740).
        os.remove(os.path.join(self.state_dir, pc.ARMED_FILE))
        self.labelled[7] = "2026-10-09T11:55:00Z"
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.said("ARMED-STALE"), [
            "ARMED-STALE mac #7 aaaaaaaaaa: Review:armed put on at "
            "2026-10-09T11:55:00Z, not after the head was first seen "
            "(before 2026-10-09T12:00:00Z); not counted"])
        # Put on again after the record began: it counts.
        self.labelled[7] = "2026-10-09T12:07:00Z"
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])],
                  when=T0 + pc.APPROVED_FRESH)
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])
        self.assertEqual(self.said("RELEASED"), [
            "RELEASED mac #7 aaaaaaaaaa: armed"])

    def test_a_label_put_on_as_the_record_began_is_still_stale(self):
        # The record's first tick: a label at that very moment isn't
        # after it, so it can't have gone on after the head.
        os.remove(os.path.join(self.state_dir, pc.ARMED_FILE))
        self.labelled[7] = pc.iso(T0)
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual(self.spawned, [])
        self.assertEqual(len(self.said("ARMED-STALE")), 1)

    def test_a_fresh_answer_is_kept_and_not_asked_again(self):
        self.tick([(7, base.SHA_A, "false", ["Review:armed"]),
                   (8, base.SHA_B, "false", [])])
        self.tick([(7, base.SHA_A, "false", ["Review:armed"]),
                   (8, base.SHA_B, "false", [])],
                  when=T0 + 2 * pc.APPROVED_FRESH)
        self.assertEqual(self.calls(is_events), [])
        kept = self.armed_state()
        self.assertEqual(kept["heads"], {base.SHA_A: {
            "at": pc.iso(T0), "fresh": True, "pr": 7}})
        self.assertEqual(kept["seen"], {base.SHA_A: pc.iso(T0),
                                        base.SHA_B: pc.iso(T0)})

    def test_a_label_only_a_reviewer_or_the_owner_put_on_counts(self):
        # An author whose App can label its own pull request mustn't arm
        # it (a security review, on agent-forge #731).
        self.labeller[7] = "authorwidgetagent[bot]"
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.said("ARMED-NOT-REVIEWER"), [
            "ARMED-NOT-REVIEWER mac #7 aaaaaaaaaa: Review:armed put on by "
            "authorwidgetagent[bot], not a reviewer agent or the owner; "
            "not counted"])
        # The owner's label orders a head but, like the owner's approval,
        # releases nothing (#578).
        self.labeller[8] = "Example-Owner"
        self.labelled[8] = "2026-10-09T12:06:00Z"
        self.tick([(8, base.SHA_B, "false", ["Review:armed"])],
                  when=T0 + pc.APPROVED_FRESH)
        self.assertEqual(self.spawned, [])
        kept = self.armed_state()
        self.assertEqual(kept["heads"][base.SHA_B]["fresh"], True)
        self.assertEqual(kept["heads"][base.SHA_B]["owner"], True)

    def test_a_push_while_the_label_went_on_isnt_armed(self):
        # agent-forge #732: the label went on after SHA_B was first seen,
        # but its reviewer named SHA_A, so SHA_B is neither released nor
        # ordered as approved.
        self.comments[7] = [(self.REVIEWER, markers.armed_text(base.SHA_A))]
        self.tick([(7, base.SHA_B, "false", ["Review:armed"])])
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.said("RELEASED"), [])
        self.assertEqual(self.said("ARMED-UNBOUND"), [
            "ARMED-UNBOUND mac #7 bbbbbbbbbb: Review:armed put on by %s, "
            "who named no armed head here; not counted" % self.REVIEWER])
        self.assertEqual(self.said("ARMED-STALE"), [])
        kept = self.armed_state()
        self.assertFalse(kept["heads"][base.SHA_B]["fresh"])
        # Logged once; asked again after APPROVED_FRESH, and the comment
        # naming SHA_B, once posted, arms it.
        self.tick([(7, base.SHA_B, "false", ["Review:armed"])],
                  when=T0 + datetime.timedelta(minutes=1))
        self.assertEqual(len(self.said("ARMED-UNBOUND")), 1)
        self.comments[7].append((self.REVIEWER,
                                 markers.armed_text(base.SHA_B)))
        self.tick([(7, base.SHA_B, "false", ["Review:armed"])],
                  when=T0 + pc.APPROVED_FRESH)
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_B])
        self.assertEqual(len(self.said("ARMED-UNBOUND")), 1)

    def armed_ticks(self, *minutes, draft="false", **tick):
        for k in minutes:
            self.tick([(7, base.SHA_A, draft, ["Review:armed"])],
                      when=T0 + datetime.timedelta(minutes=k), **tick)

    def test_an_arm_not_counted_is_said_once_on_the_pull_request(self):
        # agent-forge #954: the label went on before the first sighting,
        # the comment naming the head came later, and the label looked
        # as if it counted for over three hours.
        self.labelled[7] = "2026-10-09T11:59:55Z"
        self.comments[7] = []
        self.armed_ticks(0, 1, 4)
        self.comments[7] = [(self.REVIEWER, markers.armed_text(base.SHA_A),
                             True, "2026-10-09T12:04:30Z")]
        # An instance waits longer than the check before it.
        self.armed_ticks(5, 6, 9)
        self.assertEqual(self.notes, [])
        self.armed_ticks(10, 11, 15, 21)
        self.assertEqual(len(self.notes), 1)
        pr, body = self.notes[0]
        self.assertEqual(pr, 7)
        self.assertTrue(body.startswith(
            "Not-a-review\n\n`Review:armed` isn't counted on %s: it was put "
            "on before `" % base.SHA_A), body)
        self.assertIn("and before the comment naming it", body)
        self.assertIn("run `forge-arm` again", body)
        # The Router reads the head, the reason and the remedy (#956).
        sha, reason, remedy = markers.uncounted(body)
        self.assertEqual(sha, base.SHA_A)
        self.assertTrue(reason.startswith("it was put on before"), reason)
        self.assertTrue(remedy.startswith("To arm this commit"), remedy)
        # It names no head as armed itself, and is no review.
        self.assertEqual(markers.armed_shas(body), set())
        self.assertTrue(markers.is_not_a_review(body))
        self.assertEqual(self.said("ARMED-TOLD"), [
            "ARMED-TOLD mac #7 aaaaaaaaaa: said on the pull request that "
            "Review:armed isn't counted (stale)"])
        # Told, its comments are read once when the label is asked for
        # again, not a second time to see whether it was told.
        self.armed_ticks(26)
        self.assertEqual(len(self.calls(is_comments)), 1)
        # Armed again, it counts, and nothing more is said.
        self.labelled[7] = "2026-10-09T12:27:00Z"
        self.armed_ticks(31)
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])
        self.assertEqual(len(self.notes), 1)

    def test_each_instance_waits_its_turn_to_say_it(self):
        # agent-forge #954: they tick in the same second, so each would
        # find no note yet and post its own.
        self.assertEqual(pc.INSTANCE_PLACE, 1)
        self.comments[7] = []
        for place, first in ((0, 5), (1, 10), (2, 15)):
            self.notes.clear()
            os.remove(os.path.join(self.state_dir, pc.ARMED_FILE))
            with mock.patch.object(pc, "INSTANCE_PLACE", place):
                for k in (0, 5, 10, 15):
                    self.armed_ticks(k)
                    self.assertEqual(len(self.notes), int(k >= first),
                                     (place, k))
        data = reviewed_mac(True)
        one = data["checks"]["instances"]["mac"]
        data["checks"]["instances"]["two"] = dict(one, context="two/x")
        project = config.Project(data, None)
        for name, place in ((None, 0), ("mac", 1), ("two", 2)):
            pc.configure(project, name)
            self.assertEqual(pc.INSTANCE_PLACE, place)

    def test_an_arm_that_counts_is_not_commented_on(self):
        self.armed_ticks(0, 5, 10, 15)
        self.assertEqual(self.notes, [])

    def test_a_comment_that_arrives_in_time_says_nothing(self):
        self.comments[7] = []
        self.armed_ticks(0)
        self.assertEqual(len(self.said("ARMED-UNBOUND")), 1)
        del self.comments[7]
        self.armed_ticks(5)
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])
        self.assertEqual(self.notes, [])

    def test_the_other_reasons_are_named(self):
        self.comments[7] = []
        self.armed_ticks(0, 5, 10)
        self.assertIn("%s put it on, but has no unedited `Armed at` comment"
                      % self.REVIEWER, self.notes[0][1])
        self.notes.clear()
        os.remove(os.path.join(self.state_dir, pc.ARMED_FILE))
        self.labeller[7] = "alice"
        self.armed_ticks(15, 20, 25)
        self.assertIn("alice put it on, who is no reviewer agent",
                      self.notes[0][1])
        self.assertNotIn("forge-arm` again", self.notes[0][1])
        self.notes.clear()
        os.remove(os.path.join(self.state_dir, pc.ARMED_FILE))
        self.labeller[7] = "Example-Owner"
        self.labelled[7] = "2026-10-09T11:00:00Z"
        self.armed_ticks(30, 35, 40)
        self.assertIn("take it off and put it on again", self.notes[0][1])
        self.assertNotIn("comment naming it", self.notes[0][1])

    def test_another_instances_comment_is_enough(self):
        self.comments[7] = []
        self.notes.append((7, pc.uncounted_text(base.SHA_A, "stale", "x")))
        self.armed_ticks(0, 5, 10)
        self.assertEqual(len(self.notes), 1)
        self.assertTrue(self.armed_state()["heads"][base.SHA_A]["told"])
        # One for an earlier head isn't.
        self.notes[:] = [(7, pc.uncounted_text(base.SHA_B, "stale", "x"))]
        os.remove(os.path.join(self.state_dir, pc.ARMED_FILE))
        self.armed_ticks(15, 20, 25)
        self.assertEqual(len(self.notes), 2)

    def test_a_refused_comment_is_tried_again_with_the_next_answer(self):
        self.comments[7] = []
        self.notes_fail = True
        self.armed_ticks(0, 5, 10)
        self.assertTrue(any(l.startswith("ARMED-TELL-FAILED #7")
                            for l in self.lines), self.lines)
        self.notes_fail = False
        self.armed_ticks(11, 14)
        self.assertEqual(self.notes, [])
        self.armed_ticks(15, 16)
        self.assertEqual(len(self.notes), 1)

    def test_an_arm_made_again_since_the_answer_is_not_told(self):
        # The last answer is minutes old when the note is tried again,
        # or when a draft becomes ready; the arm may count by now.
        for draft in (False, True):
            self.notes.clear()
            path = os.path.join(self.state_dir, pc.ARMED_FILE)
            with open(path, "w") as f:
                json.dump({"started": "2026-10-09T00:00:00Z"}, f)
            self.comments[7] = []
            self.labelled.pop(7, None)
            self.notes_fail = not draft
            self.armed_ticks(0, 5, 10, draft="true" if draft else "false")
            self.notes_fail = False
            del self.comments[7]
            self.labelled[7] = "2026-10-09T12:10:30Z"
            self.armed_ticks(11, 12)
            self.assertEqual(self.notes, [], draft)
            self.armed_ticks(15)
            self.assertEqual(self.notes, [], draft)
            self.assertTrue(self.armed_state()["heads"][base.SHA_A]["fresh"])

    def test_nothing_is_said_where_the_label_no_longer_matters(self):
        self.comments[7] = []
        self.armed_ticks(0, 5, 10, posting=False)
        self.assertEqual(self.notes, [])
        self.armed_ticks(15, draft="true")
        self.assertEqual(self.notes, [])
        self.approvers[7] = [self.REVIEWER]
        self.armed_ticks(20)
        self.assertEqual(self.notes, [])

    def test_nothing_is_said_on_a_head_carried_judged_or_released(self):
        # A carried head is posted green and never run; one released
        # early waits for a slot, not for a review.
        self.comments[7] = []
        path = os.path.join(self.state_dir, pc.REVIEWED_FILE)
        self.armed_ticks(0, 5)
        for entry in ({"pr": 7, "updated": base.SHA_B, "posted": True},
                      {"pr": 7, "early": "early, asked by alice",
                       "released": "early, asked by alice"}):
            with open(path, "w") as f:
                json.dump({base.SHA_A: entry}, f)
            self.armed_ticks(10 if "updated" in entry else 15)
            self.assertEqual(self.notes, [], entry)
        when = T0 + datetime.timedelta(minutes=15)
        heads = [(7, base.SHA_A, base.REPO, False)]
        os.remove(path)

        def arms(state, busy=()):
            return pc.uncounted_arms(self.state_dir, heads,
                                     pc.awaiting_release(
                                         heads, state, self.state_dir, busy),
                                     when)
        self.assertEqual(len(arms({})), 1)
        self.assertEqual(arms({"results": {base.SHA_A: {}}}), [])
        self.assertEqual(arms({}, {base.SHA_A}), [])

    def test_reviews_that_cannot_be_read_say_nothing(self):
        # It may be approved.
        self.comments[7] = []
        self.reviews_fail = True
        self.armed_ticks(0, 5, 10)
        self.assertEqual(self.notes, [])
        self.reviews_fail = False
        self.armed_ticks(15)
        self.assertEqual(len(self.notes), 1)

    def test_what_github_cannot_say_is_not_said_either(self):
        # Not even as stale, though the label is older than the head.
        self.labelled[7] = "2026-10-09T11:00:00Z"
        self.comments_fail = True
        self.armed_ticks(0, 5, 10, 15)
        self.assertEqual(self.notes, [])
        self.assertNotIn("why", self.armed_state()["heads"][base.SHA_A])

    def test_an_edited_comment_doesnt_bind_the_label(self):
        # Only the reviewer's word as written counts.
        self.comments[7] = [(self.REVIEWER, markers.armed_text(base.SHA_A),
                             False)]
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual(self.spawned, [])
        self.assertEqual(len(self.said("ARMED-UNBOUND")), 1)

    def test_the_jq_marks_an_edited_comment(self):
        got = []

        def comments(args):
            got.append(args)
            return base.done(args, 0, "")
        pc.armed_named(7, "x", "tok", base.FakeRun((is_comments, comments)))
        jq = got[0][got[0].index("--jq") + 1]
        self.assertIn(".updated_at == .created_at", jq)

    def test_another_reviewers_comment_doesnt_bind_the_label(self):
        self.comments[7] = [("otherreviewer[bot]",
                             markers.armed_text(base.SHA_A))]
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual(self.spawned, [])
        self.assertEqual(len(self.said("ARMED-UNBOUND")), 1)

    def test_a_quoted_armed_at_doesnt_bind_the_label(self):
        self.comments[7] = [(self.REVIEWER, "```\n%s\n```"
                             % markers.armed_text(base.SHA_A))]
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual(self.spawned, [])

    def test_comments_github_cant_read_count_as_not_armed(self):
        self.comments_fail = True
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.said("ARMED-UNBOUND"), [])

    def stale_but_said(self, said_at, labelled="2026-10-09T11:55:00Z",
                       sha=None):
        # The label and the reviewer's comment both before this
        # instance first saw the head (a slow instance's tick, #813).
        os.remove(os.path.join(self.state_dir, pc.ARMED_FILE))
        self.labelled[7] = labelled
        self.comments[7] = [(self.REVIEWER,
                             markers.armed_text(sha or base.SHA_A), True,
                             said_at)]
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])

    def test_a_label_after_its_comment_counts_before_the_first_sighting(self):
        # agent-forge #813, designs/0072 amendment 1: the comment names the
        # commit, so the label can't be one left on from another head.
        self.stale_but_said("2026-10-09T11:54:58Z")
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])
        self.assertEqual(self.said("RELEASED"), [
            "RELEASED mac #7 aaaaaaaaaa: armed"])
        self.assertEqual(self.said("ARMED-STALE"), [])
        self.assertTrue(self.armed_state()["heads"][base.SHA_A]["fresh"])

    def test_a_label_in_the_same_second_as_its_comment_counts(self):
        self.stale_but_said("2026-10-09T11:55:00Z")
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])

    def test_a_label_put_on_before_its_comment_is_still_stale(self):
        # Left on from before: the comment alone doesn't date it.
        self.stale_but_said("2026-10-09T11:56:00Z")
        self.assertEqual(self.spawned, [])
        self.assertEqual(len(self.said("ARMED-STALE")), 1)

    def test_an_edited_comment_doesnt_date_the_label(self):
        os.remove(os.path.join(self.state_dir, pc.ARMED_FILE))
        self.labelled[7] = "2026-10-09T11:55:00Z"
        self.comments[7] = [(self.REVIEWER, markers.armed_text(base.SHA_A),
                             False, "2026-10-09T11:50:00Z")]
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual(self.spawned, [])
        self.assertEqual(len(self.said("ARMED-STALE")), 1)

    def test_a_comment_naming_an_older_head_doesnt_date_the_label(self):
        self.stale_but_said("2026-10-09T11:50:00Z", sha=base.SHA_B)
        self.assertEqual(self.spawned, [])
        self.assertEqual(len(self.said("ARMED-STALE")), 1)
        self.assertEqual(self.said("ARMED-UNBOUND"), [])

    def test_no_comment_leaves_an_early_label_stale(self):
        os.remove(os.path.join(self.state_dir, pc.ARMED_FILE))
        self.labelled[7] = "2026-10-09T11:55:00Z"
        self.comments[7] = []
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual(self.spawned, [])
        self.assertEqual(len(self.said("ARMED-STALE")), 1)

    def test_the_earliest_comment_naming_the_head_dates_the_label(self):
        os.remove(os.path.join(self.state_dir, pc.ARMED_FILE))
        self.labelled[7] = "2026-10-09T11:55:00Z"
        self.comments[7] = [
            (self.REVIEWER, markers.armed_text(base.SHA_A), True,
             "2026-10-09T11:58:00Z"),
            (self.REVIEWER, markers.armed_text(base.SHA_A), True,
             "2026-10-09T11:54:00Z")]
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])

    def test_the_owners_early_label_is_still_stale(self):
        os.remove(os.path.join(self.state_dir, pc.ARMED_FILE))
        self.labeller[8] = "Example-Owner"
        self.labelled[8] = "2026-10-09T11:55:00Z"
        self.comments[8] = [("Example-Owner", markers.armed_text(base.SHA_B),
                             True, "2026-10-09T11:50:00Z")]
        self.tick([(8, base.SHA_B, "false", ["Review:armed"])])
        self.assertFalse(self.armed_state()["heads"][base.SHA_B]["fresh"])
        self.assertEqual(len(self.said("ARMED-STALE")), 1)

    def test_armed_named_keeps_the_earliest_time_per_head(self):
        rows = "".join(json.dumps(c) + "\n" for c in (
            {"login": "x", "body": markers.armed_text(base.SHA_A),
             "unedited": True, "at": "2026-10-09T12:00:00Z"},
            {"login": "x", "body": markers.armed_text(base.SHA_A),
             "unedited": True, "at": "2026-10-09T11:00:00Z"},
            {"login": "x", "body": markers.armed_text(base.SHA_B),
             "unedited": True, "at": None},
            {"login": "y", "body": markers.armed_text(base.SHA_B),
             "unedited": True, "at": "2026-10-09T10:00:00Z"}))
        got = pc.armed_named(7, "x", "tok", base.FakeRun(
            (is_comments, lambda args: base.done(args, 0, rows))))
        self.assertEqual(got, {base.SHA_A: "2026-10-09T11:00:00Z",
                               base.SHA_B: None})

    def test_the_owners_label_needs_no_comment(self):
        self.comments[8] = []
        self.labeller[8] = "Example-Owner"
        self.tick([(8, base.SHA_B, "false", ["Review:armed"])])
        kept = self.armed_state()
        self.assertTrue(kept["heads"][base.SHA_B]["fresh"])
        self.assertEqual(self.calls(is_comments), [])

    def test_a_label_github_cant_date_counts_as_not_armed(self):
        self.labelled[7] = None
        self.tick([(7, base.SHA_A, "false", ["Review:armed"])])
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.said("ARMED-STALE"), [])

    def test_a_run_started_is_kept_when_its_release_is_taken_back(self):
        heads = [(7, base.SHA_A, base.REPO, False, "", [])]
        kept, todo = pc.reviewed(heads, self.state_dir, frozenset(), {},
                                 {base.SHA_A}, T0, out=self.lines.append,
                                 posting=True)
        self.assertEqual((kept, todo), (heads, []))

    def test_the_early_label_releases_one_head_and_comes_off(self):
        self.tick([(7, base.SHA_A, "false", ["run-early"])])
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])
        self.assertEqual(self.said("RELEASED"), [
            "RELEASED mac #7 aaaaaaaaaa: early, asked by alice"])
        self.assertEqual(len(self.calls(is_unlabel)), 1)
        self.assertIn("repos/example/widget/issues/7/labels/run-early",
                      self.calls(is_unlabel)[0])
        # A later push needs it again.
        self.tick([(7, base.SHA_B, "false", [])])
        self.assertNotIn(base.SHA_B, self.state()["waiting"])
        self.assertEqual(self.said("UNREVIEWED"), [
            "UNREVIEWED mac #7 bbbbbbbbbb: runs once a reviewer approves "
            "or arms it"])

    def test_the_early_label_waits_for_a_posting_tick(self):
        self.tick([(7, base.SHA_A, "false", ["run-early"])], posting=False)
        self.assertEqual(self.state()["waiting"], {})
        self.assertEqual(self.calls(is_unlabel), [])

    def test_a_push_after_approval_runs_at_once(self):
        self.approvers[7] = [self.REVIEWER]
        self.tick([(7, base.SHA_A, "false", [])])
        state = self.state()
        state["waiting"].clear()
        state["results"][base.SHA_A] = {"pr": 7, "ok": True, "failed": [],
                                        "finished": pc.iso(T0),
                                        "posted": True}
        self.write_state(state)
        # The approval is kept, not asked again, while the pull request
        # is open.
        self.approvers.clear()
        self.tick([(7, base.SHA_B, "false", [])])
        self.assertEqual(sorted(self.state()["waiting"]), [base.SHA_B])
        self.assertEqual(self.calls(is_reviews), [])

    def test_a_merge_of_main_into_a_judged_head_is_not_run(self):
        state = self.state()
        state["results"][base.SHA_A] = {"pr": 7, "ok": True, "failed": [],
                                        "finished": pc.iso(T0),
                                        "posted": True}
        self.write_state(state)
        self.approvers[7] = [self.REVIEWER]
        tip = "9" * 40

        def parents(args):
            return base.done(args, 0, "%s %s %s\n" % (base.SHA_B, base.SHA_A,
                                                      tip))
        git = ((lambda a: a[:1] == ["git"] and "--parents" in a, parents),)
        self.tick([(7, base.SHA_B, "false", [])],
                  checkout=self.state_dir, git=git)
        self.assertNotIn(base.SHA_B, self.state()["waiting"])
        # Its context says so (agent-forge #730).
        self.assertEqual(self.posts, [(base.SHA_B, "success", CARRIED)])
        self.assertEqual(self.said("UPDATED"), [
            "UPDATED mac #7 bbbbbbbbbb: only merges main into aaaaaaaaaa, "
            "judged here; not run"])

    def test_a_merge_of_main_into_a_red_head_is_run(self):
        # #575: the merge may be what fixes the red, so it isn't carried.
        state = self.state()
        state["results"][base.SHA_A] = {"pr": 7, "ok": False,
                                        "failed": ["test-mac"],
                                        "finished": pc.iso(T0),
                                        "posted": True}
        self.write_state(state)
        self.approvers[7] = [self.REVIEWER]
        tip = "9" * 40

        def parents(args):
            return base.done(args, 0, "%s %s %s\n" % (base.SHA_B, base.SHA_A,
                                                      tip))
        git = ((lambda a: a[:1] == ["git"] and "--parents" in a, parents),)
        self.tick([(7, base.SHA_B, "false", [])],
                  checkout=self.state_dir, git=git)
        self.assertIn(base.SHA_B, self.state()["waiting"])
        self.assertEqual(self.said("UPDATED"), [])

    def test_drafts_and_judged_heads_are_as_before(self):
        state = self.state()
        state["results"][base.SHA_B] = {"pr": 8, "ok": True, "failed": [],
                                        "finished": pc.iso(T0),
                                        "posted": True}
        self.write_state(state)
        self.tick([(7, base.SHA_A, "true", []), (8, base.SHA_B, "false", [])])
        self.assertEqual(self.posts, [])
        self.assertEqual(self.calls(is_reviews), [])

    def test_without_it_every_head_runs_and_nothing_is_asked(self):
        pc.configure(config.Project(reviewed_mac(False), None), "mac")
        self.tick([(7, base.SHA_A, "false", [])])
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])
        self.assertEqual(self.calls(is_reviews), [])
        self.assertFalse(os.path.exists(os.path.join(
            self.state_dir, pc.REVIEWED_FILE)))


def is_comment(args):
    return args[:2] == ["gh", "api"] and "POST" in args and any(
        a.endswith("/comments") for a in args)


CARRIED = ("carried from aaaaaaaaaa: only merges main into a head green "
           "here")


class CarriedHeads(ReviewedCase):
    """A head carried by `updated_from`: its context is posted success
    once (agent-forge #730), and labels.rerun runs it (#735)."""

    def setUp(self):
        super().setUp()
        data = reviewed_mac({"early_label": "run-early"})
        data["labels"]["rerun"] = "Check:rerun"
        pc.configure(config.Project(data, None), "mac")
        self.base_ok = True

    def tick(self, heads, posting=True, busy=(), checkout=None, git=(),
             when=T0):
        state = self.state()
        if base.SHA_A not in state["results"]:
            state["results"][base.SHA_A] = {
                "pr": 7, "ok": self.base_ok,
                "failed": [] if self.base_ok else ["test-mac"],
                "finished": pc.iso(T0), "posted": True}
            self.write_state(state)
        self.approvers[7] = [self.REVIEWER]
        tip = "9" * 40

        def parents(args):
            return base.done(args, 0, "%s %s %s\n" % (base.SHA_B, base.SHA_A,
                                                      tip))
        git = ((lambda a: a[:1] == ["git"] and "--parents" in a, parents),
               (is_unlabel, base.done([], 0, ""))) + tuple(git)
        super().tick(heads, posting, busy, self.state_dir, git, when)

    def carried_posts(self):
        return [p for p in self.posts if p[1:] == ("success", CARRIED)]

    def test_a_carried_head_is_posted_green_once(self):
        self.tick([(7, base.SHA_B, "false", [])])
        self.assertEqual(self.posts, [(base.SHA_B, "success", CARRIED)])
        self.assertNotIn(base.SHA_B, self.state()["waiting"])
        self.tick([(7, base.SHA_B, "false", [])])
        self.assertEqual(len(self.carried_posts()), 1)

    def test_a_refused_post_is_tried_again(self):
        self.tick([(7, base.SHA_B, "false", [])])
        # As finish_reviewed marks a post GitHub refused.
        known = pc.load_reviewed(self.state_dir)
        known[base.SHA_B]["posted"] = False
        pc.save_reviewed(self.state_dir, known)
        self.tick([(7, base.SHA_B, "false", [])])
        self.assertEqual(len(self.carried_posts()), 2)

    def test_finish_reviewed_marks_a_refused_post_for_next_tick(self):
        pc.save_reviewed(self.state_dir, {base.SHA_B: {
            "pr": 7, "updated": base.SHA_A, "posted": True}})
        said = []
        pc.finish_reviewed([(7, base.SHA_B, "carried", base.SHA_A)],
                           self.state_dir, "tok", base.FakeRun(),
                           lambda *a: said.append(a) and False)
        self.assertEqual(said, [(base.SHA_B, "success", CARRIED)])
        self.assertFalse(
            pc.load_reviewed(self.state_dir)[base.SHA_B]["posted"])

    def test_a_tick_that_doesn_t_post_posts_it_later(self):
        self.tick([(7, base.SHA_B, "false", [])], posting=False)
        self.assertEqual(self.posts, [])
        self.tick([(7, base.SHA_B, "false", [])])
        self.assertEqual(self.posts, [(base.SHA_B, "success", CARRIED)])

    def test_a_merge_into_a_red_head_gets_no_carried_green(self):
        self.base_ok = False
        self.tick([(7, base.SHA_B, "false", [])])
        self.assertEqual(self.carried_posts(), [])
        self.assertIn(base.SHA_B, self.state()["waiting"])

    def test_the_rerun_label_runs_a_carried_head(self):
        self.tick([(7, base.SHA_B, "false", [])])
        self.assertNotIn(base.SHA_B, self.state()["waiting"])
        self.lines.clear()
        self.tick([(7, base.SHA_B, "false", ["Check:rerun"])])
        state = self.state()
        self.assertIn(base.SHA_B, state["waiting"])
        self.assertEqual(state["reruns"][base.SHA_B]["carried"], base.SHA_A)
        self.assertEqual(self.said("RERUN"), [
            "RERUN mac #7 bbbbbbbbbb: carried from aaaaaaaaaa, never run "
            "here; queued by %s" % self.REVIEWER])
        self.assertIn((base.SHA_B, "pending", "queued to run here, not "
                       "carried, by %s" % self.REVIEWER), self.posts)
        unlabel = self.calls(is_unlabel)
        self.assertEqual(len(unlabel), 1)
        self.assertIn("issues/7/labels/Check%3Arerun", unlabel[0][-1])
        # Still queued on the next tick, the label gone.
        self.tick([(7, base.SHA_B, "false", [])])
        self.assertIn(base.SHA_B, self.state()["waiting"])

    def test_an_unposted_carry_the_label_runs_posts_only_pending(self):
        # Carried on a tick that didn't post, then labelled: the posting
        # tick queues it, and its pending is the last word, with no
        # carried success after it.
        self.tick([(7, base.SHA_B, "false", [])], posting=False)
        self.tick([(7, base.SHA_B, "false", ["Check:rerun"])])
        self.assertIn(base.SHA_B, self.state()["waiting"])
        self.assertEqual(self.carried_posts(), [])
        mine = [p[1:] for p in self.posts if p[0] == base.SHA_B]
        self.assertNotIn("success", [p[0] for p in mine])
        self.assertEqual(mine[-1], ("pending", "queued to run here, not "
                                    "carried, by %s" % self.REVIEWER))
        # The next tick doesn't post it either: it is queued, not carried.
        self.tick([(7, base.SHA_B, "false", [])])
        self.assertEqual(self.carried_posts(), [])

    def test_its_run_is_its_first_so_a_red_one_may_run_again(self):
        self.tick([(7, base.SHA_B, "false", [])])
        self.tick([(7, base.SHA_B, "false", ["Check:rerun"])])
        state = self.state()
        state["waiting"].pop(base.SHA_B)
        state["results"][base.SHA_B] = {"pr": 7, "ok": False,
                                        "failed": ["test-mac"],
                                        "finished": pc.iso(T0),
                                        "posted": True}
        self.write_state(state)
        self.assertEqual(pc.rerun_kind(state, base.SHA_B, carried=pc.
                                       carried_heads(self.state_dir)), "red")
        self.assertEqual(pc.rerun_kind(state, base.SHA_B), "red")

    def test_without_the_label_it_stays_carried(self):
        self.tick([(7, base.SHA_B, "false", [])])
        self.tick([(7, base.SHA_B, "false", ["run-early"])])
        self.assertNotIn(base.SHA_B, self.state()["waiting"])
        self.assertNotIn("reruns", self.state())


class EarlyLabelOutOfScope(ReviewedCase):
    """#615: an early label on a head the instance's paths leave out
    can release nothing; it is taken off, and the pull request told
    why, once."""

    def setUp(self):
        super().setUp()
        pc.configure(config.Project(reviewed_mac(
            {"early_label": "run-early"}, pull_requests=SCOPE), None),
            "mac")
        self.files = {7: "desktop/mac/App.swift\n", 8: "web/src/app.ts\n"}
        self.unlabel_rc = 0

    def tick(self, heads, posting=True, busy=(), checkout=None, git=()):
        def files(args):
            return base.done(args, 0, self.files.get(pr_of(args), ""))

        def unlabel(args):
            return base.done(args, self.unlabel_rc, "",
                             "HTTP 404" if self.unlabel_rc else "")
        return super().tick(heads, posting, busy, checkout,
                            git=((is_files, files), (is_unlabel, unlabel))
                            + tuple(git))

    def test_it_is_taken_off_and_said_on_the_pull_request(self):
        self.tick([(8, base.SHA_B, "false", ["run-early"])])
        self.assertEqual(self.state()["waiting"], {})
        self.assertEqual(self.spawned, [])
        unlabel = self.calls(is_unlabel)
        self.assertEqual(len(unlabel), 1)
        self.assertIn("repos/example/widget/issues/8/labels/run-early",
                      unlabel[0])
        comments = self.calls(is_comment)
        self.assertEqual(len(comments), 1)
        self.assertIn("repos/example/widget/issues/8/comments", comments[0])
        body = next(a for a in comments[0] if a.startswith("body="))
        self.assertTrue(body.startswith("body=Not-a-review\n\n"))
        self.assertIn("`run-early` does nothing on bbbbbbbbbb", body)
        self.assertIn("changes no path `ci/mac` runs", body)
        self.assertIn("add `Check:mac`", body)
        self.assertEqual(self.said("EARLY-OUTSIDE"), [
            "EARLY-OUTSIDE mac #8 bbbbbbbbbb: run-early taken off; the "
            "head is out of scope"])
        # No held status: the instance never runs it.
        self.assertEqual(self.posts, [])

    def test_a_label_already_off_is_not_told_again(self):
        self.tick([(8, base.SHA_B, "false", ["run-early"])])
        # GitHub's list can lag the delete by a tick.
        self.unlabel_rc = 1
        self.tick([(8, base.SHA_B, "false", ["run-early"])])
        self.assertEqual(len(self.calls(is_comment)), 0)
        self.assertEqual(self.said("EARLY-FAILED"), [])

    def test_a_label_added_after_the_head_was_left_out_is_told(self):
        self.tick([(8, base.SHA_B, "false", [])])
        self.assertEqual(self.calls(is_unlabel), [])
        self.tick([(8, base.SHA_B, "false", ["run-early"])])
        self.assertEqual(len(self.calls(is_comment)), 1)

    def test_a_non_posting_tick_leaves_it(self):
        self.tick([(8, base.SHA_B, "false", ["run-early"])], posting=False)
        self.assertEqual(self.calls(is_unlabel), [])
        self.assertEqual(self.calls(is_comment), [])

    def test_with_the_force_label_it_runs_and_is_released(self):
        self.tick([(8, base.SHA_B, "false", ["run-early", "Check:mac"])])
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_B])
        self.assertEqual(self.calls(is_comment), [])
        self.assertEqual(self.said("RELEASED"), [
            "RELEASED mac #8 bbbbbbbbbb: early, asked by alice"])

    def test_in_scope_it_releases_early_as_before(self):
        self.tick([(7, base.SHA_A, "false", ["run-early"])])
        self.assertEqual([s[1] for s in self.spawned], [base.SHA_A])
        self.assertEqual(self.calls(is_comment), [])
        self.assertEqual(self.said("EARLY-OUTSIDE"), [])

    def test_a_held_head_left_out_later_is_not_left_pending(self):
        # agent-forge #1034: in scope by a lower layer that has merged.
        head = [(7, base.SHA_A, "false", [])]
        self.tick(head)
        self.assertEqual([p[:2] for p in self.posts],
                         [(base.SHA_A, "pending")])
        self.posts.clear()
        pc.configure(config.Project(reviewed_mac(
            {"early_label": "run-early"}, pull_requests=dict(
                SCOPE, paths=["other/*"])), None), "mac")
        for _ in range(2):
            self.tick(head)
        self.assertEqual(self.posts, [(base.SHA_A, "success",
                                       pc.OUT_OF_SCOPE_TEXT)])

    def test_a_draft_is_left_alone(self):
        self.tick([(8, base.SHA_B, "true", ["run-early"])])
        self.assertEqual(self.calls(is_comment), [])
        self.assertEqual(self.calls(is_unlabel), [])

    def test_without_a_force_label_it_says_nothing_runs_it(self):
        pc.configure(config.Project(reviewed_mac(
            {"early_label": "run-early"},
            pull_requests={"paths": SCOPE["paths"]}), None), "mac")
        self.tick([(8, base.SHA_B, "false", ["run-early"])])
        body = next(a for a in self.calls(is_comment)[0]
                    if a.startswith("body="))
        self.assertIn("Nothing makes this instance run it.", body)

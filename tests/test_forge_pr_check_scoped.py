"""Tests for designs/0048 §1-§3: scoped steps (`checks.steps[].pull_requests`)
and their budget (`checks.scoped_minutes`).

The worker's tests use real git, since what matters is what a head
changes since its merge base.
"""

import datetime
import os
import pathlib
import time
import types
import unittest
from unittest import mock

from agent_forge import config
from tests.helpers import example
from tests.test_forge_pr_check import T0, done, git, pc
from tests.test_forge_pr_check_merge import RepoCase
from tests.test_forge_pr_check_side_by_side import side
from tests import test_forge_merger as tfm


def scoped_config(**step):
    data = example()
    entry = {"name": "slow", "run": ["make", "slow"],
             "pull_requests": {"paths": ["corpus/*"]}}
    entry.update(step)
    data["checks"]["steps"].append(entry)
    return data


class Configure(unittest.TestCase):

    def tearDown(self):
        pc.configure(config.Project(example(), None))

    def test_off_unless_a_step_is_scoped(self):
        pc.configure(config.Project(example(), None))
        self.assertEqual(pc.SCOPED, {})
        self.assertEqual(pc.SCOPED_S, 3600)

    def test_a_scoped_step_and_the_budget(self):
        data = scoped_config(pull_requests={"paths": ["corpus/*"],
                                            "label": "Check:slow"})
        data["checks"]["scoped_minutes"] = 90
        self.assertEqual(config.check(data), [])
        pc.configure(config.Project(data, None))
        self.assertEqual(pc.SCOPED, {"slow": (("corpus/*",), "Check:slow")})
        self.assertEqual(pc.SCOPED_S, 90 * 60)
        # Still one of the steps, in its place.
        self.assertEqual(pc.STEPS[-1][0], "slow")

    def test_the_scope_is_left_out_of_the_steps_digest(self):
        pc.configure(config.Project(scoped_config(), None))
        before = pc.STEP_ENTRIES["slow"]
        pc.configure(config.Project(scoped_config(pull_requests={
            "paths": ["other/*"]}), None))
        self.assertEqual(pc.STEP_ENTRIES["slow"], before)

    def test_a_scope_needs_paths_or_a_label(self):
        problems = config.check(scoped_config(pull_requests={}))
        self.assertTrue(any("checks.steps[5].pull_requests needs paths or "
                            "a label" in p for p in problems), problems)

    def test_an_empty_glob_and_a_bad_label(self):
        problems = config.check(scoped_config(pull_requests={
            "paths": [""], "label": 3}))
        self.assertTrue(any("pull_requests.paths: each must be a non-empty"
                            in p for p in problems), problems)
        self.assertTrue(any("pull_requests.label" in p for p in problems),
                        problems)

    def test_the_budget_at_least_a_minute(self):
        data = scoped_config()
        data["checks"]["scoped_minutes"] = 0
        self.assertIn("checks.scoped_minutes must be at least 1",
                      config.check(data))

    def test_refused_in_an_instances_steps(self):
        data = example()
        data["checks"]["instances"] = {"mac": {
            "context": "vm/mac", "steps": [
                {"name": "t", "run": ["make", "t"],
                 "pull_requests": {"paths": ["a/*"]}}]}}
        problems = config.check(data)
        self.assertTrue(any("checks.instances.mac.steps[0].pull_requests: "
                            "only checks' own steps" in p for p in problems),
                        problems)

    def test_no_budget_in_an_instance(self):
        data = example()
        data["checks"]["instances"] = {"mac": {
            "context": "vm/mac", "steps": [{"name": "t", "run": ["t"]}],
            "scoped_minutes": 5}}
        self.assertTrue(any("unknown key 'scoped_minutes'" in p
                            for p in config.check(data)))

    def test_an_unscoped_step_cant_wait_for_a_scoped_one(self):
        data = scoped_config()
        data["checks"]["steps"][1]["after"] = ["slow"]
        self.assertTrue(any("'slow' is scoped, so it runs after every step "
                            "that isn't" in p for p in config.check(data)))


class Helpers(unittest.TestCase):

    def test_scope_labels_keeps_only_the_scoped_labels(self):
        with mock.patch.object(pc, "SCOPED", {"slow": ((), "Check:slow")}):
            got = pc.scope_labels([
                (1, "a" * 40, "r", False, "x", ["Check:slow", "Other"]),
                (2, "b" * 40, "r", False, "x", ["Other"]),
                (3, "c" * 40, "r", True, "x", ["Check:slow"])])
        self.assertEqual(got, {"a" * 40: ["Check:slow"]})

    def test_last_main_is_the_newest_default_branch_verdict(self):
        state = {"results": {
            "a": {"main": True, "finished": "2026-10-09T10:00:00Z"},
            "b": {"main": True, "finished": "2026-10-09T11:00:00Z"},
            "c": {"finished": "2026-10-09T12:00:00Z"}}}
        self.assertEqual(pc.last_main(state, "z"), "b")
        self.assertEqual(pc.last_main(state, "b"), "a")
        self.assertIsNone(pc.last_main({"results": {}}, "z"))

    def test_a_match_must_have_run_what_the_head_needs(self):
        ran = {"scoped": {"slow": "ran: changes corpus/x",
                          "other": pc.OUT_OF_SCOPE}}
        accept = pc.scoped_too(None, {"slow": "changes corpus/y"})
        self.assertTrue(accept(ran))
        self.assertFalse(accept({"scoped": {"slow": pc.OUT_OF_SCOPE}}))
        # A verdict from before scoped steps says nothing of them.
        self.assertFalse(accept({}))
        self.assertTrue(accept({"scoped": {"slow": "reused: label L"}}))
        # And the other test still counts.
        self.assertFalse(pc.scoped_too(lambda r: False, {"slow": ""})(ran))
        # A head that needs none takes what `accept` takes.
        self.assertIsNone(pc.scoped_too(None, {}))

    def test_the_fast_lane_never_takes_a_scoped_head(self):
        costs = {"a": 5, "slow": 5}
        self.assertEqual(pc.lane_cost({"lane_steps": ["a"]}, costs), 5)
        self.assertIsNone(pc.lane_cost(
            {"lane_steps": ["a", "slow"], "lane_scoped": ["slow"]}, costs))


class Budget(unittest.TestCase):
    """check()'s deadline: a step stopped there, or not started."""

    def setUp(self):
        self.wt = os.getcwd()

    def test_a_step_after_the_deadline_isnt_run(self):
        calls = []
        ok, results = pc.check(self.wt, {}, lambda a, **k: calls.append(a)
                               or done(a), steps=[("slow", ["slow"], None)],
                               deadline=0)
        self.assertFalse(ok)
        self.assertEqual(calls, [])
        self.assertTrue(results[0]["over_budget"])
        self.assertIn("not started: over the scoped budget", results[0]["tail"])

    def test_a_step_stopped_at_the_deadline(self):
        seen = {}

        def run(args, cwd=None, env=None, timeout=None):
            seen["timeout"] = timeout
            return done(args, 124, "", "timed out")
        import time
        with mock.patch.object(pc, "STEP_TIMEOUT_S", 1800):
            ok, results = pc.check(self.wt, {}, run,
                                   steps=[("slow", ["slow"], None)],
                                   deadline=time.monotonic() + 100)
        self.assertFalse(ok)
        self.assertLessEqual(seen["timeout"], 100)
        self.assertTrue(results[0]["over_budget"])
        self.assertTrue(results[0]["tail"].startswith(
            "stopped: over the scoped budget"))

    def test_the_step_timeout_still_stands_when_sooner(self):
        seen = {}

        def run(args, cwd=None, env=None, timeout=None):
            seen["timeout"] = timeout
            return done(args, 124)
        import time
        with mock.patch.object(pc, "STEP_TIMEOUT_S", 60):
            ok, results = pc.check(self.wt, {}, run,
                                   steps=[("slow", ["slow"], None)],
                                   deadline=time.monotonic() + 3600)
        self.assertEqual(seen["timeout"], 60)
        self.assertNotIn("over_budget", results[0])


    def test_a_steps_own_timeout_stands_for_it_alone(self):
        seen = {}

        def run(args, cwd=None, env=None, timeout=None):
            seen[args[0]] = timeout
            return done(args)
        with mock.patch.object(pc, "STEP_TIMEOUT_S", 1800), \
                mock.patch.object(pc, "STEP_TIMEOUTS", {"slow": 2700}):
            pc.check(self.wt, {}, run, steps=[("slow", ["slow"], None),
                                              ("fast", ["fast"], None)])
        self.assertEqual(seen, {"slow": 2700, "fast": 1800})

    def test_step_timeout_minutes_is_configured_and_checked(self):
        from agent_forge import config
        from tests.helpers import example
        data = example()
        data["checks"] = {"steps": [
            {"name": "slow", "run": ["x"], "timeout_minutes": 45},
            {"name": "fast", "run": ["y"]}]}
        pc.configure(config.Project(data, None))
        self.addCleanup(pc.configure, config.Project(example(), None))
        self.assertEqual(pc.STEP_TIMEOUTS, {"slow": 2700})
        data["checks"]["steps"][0]["timeout_minutes"] = 0
        self.assertIn("checks.steps[0].timeout_minutes must be at least 1",
                      config.check(data))

class ScopedCase(RepoCase):
    """A fast step and a slow one scoped to corpus/*, each writing its
    name to `order` as it runs."""

    def setUp(self):
        super().setUp()
        self.order = os.path.join(self._tmp.name, "order")
        self.use([("fast", self.step("fast"), None),
                  ("slow", self.step("slow"), None)],
                 {"slow": (("corpus/*",), "Check:slow")})

    def use(self, steps, scoped, merge=False):
        for name, value in (("STEPS", steps), ("SCOPED", scoped),
                            ("MERGE_DEFAULT", merge)):
            patch = mock.patch.object(pc, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def step(self, name, rc=0, then=""):
        return ["sh", "-c", "echo %s >> %s; %s exit %d"
                % (name, self.order, then, rc)]

    def ran(self):
        path = pathlib.Path(self.order)
        return path.read_text().split() if path.exists() else []

    def work_labelled(self, sha, labels):
        state = self.state()
        state["scope_labels"] = {sha: labels}
        self.write_state(state)
        clock = iter([T0, T0 + datetime.timedelta(minutes=1)])
        state = self.state()
        state["waiting"] = {sha: {"pr": 7, "since": pc.iso(T0)}}
        self.write_state(state)
        return pc.worker(self.repo, self.state_dir, sha, 7, pc.sh,
                         self.lines.append, lambda: next(clock),
                         lambda *a: self.posts.append(a) or True)


class Scoped(ScopedCase):

    def test_out_of_scope_is_left_out(self):
        head = self.pull_request({"A": "a2\n"})
        self.assertEqual(self.work(head), 0)
        self.assertEqual(self.ran(), ["fast"])
        record = self.state()["results"][head]
        self.assertEqual(record["scoped"], {"slow": "skipped: out of scope"})
        self.assertEqual(record["scoped_seconds"], 0)
        self.assertIn("  scoped: slow out of scope", self.lines)

    def test_a_matching_path_runs_it_last(self):
        head = self.pull_request({"corpus/x": "x\n"})
        self.assertEqual(self.work(head), 0)
        self.assertEqual(self.ran(), ["fast", "slow"])
        record = self.state()["results"][head]
        self.assertEqual(record["scoped"], {"slow": "ran: changes corpus/x"})
        self.assertTrue(record["ok"])

    def test_scoped_steps_run_after_steps_listed_later(self):
        self.use([("slow", self.step("slow"), None),
                  ("fast", self.step("fast"), None)],
                 {"slow": (("corpus/*",), None)})
        head = self.pull_request({"corpus/x": "x\n"})
        self.work(head)
        self.assertEqual(self.ran(), ["fast", "slow"])

    def test_a_label_runs_it_whatever_changed(self):
        head = self.pull_request({"A": "a2\n"})
        self.assertEqual(self.work_labelled(head, ["Check:slow"]), 0)
        self.assertEqual(self.ran(), ["fast", "slow"])
        self.assertEqual(self.state()["results"][head]["scoped"],
                         {"slow": "ran: label Check:slow"})

    def test_not_run_after_an_earlier_red(self):
        self.use([("fast", self.step("fast", rc=1), None),
                  ("slow", self.step("slow"), None)],
                 {"slow": (("corpus/*",), None)})
        head = self.pull_request({"corpus/x": "x\n"})
        self.assertEqual(self.work(head), 1)
        self.assertEqual(self.ran(), ["fast"])
        record = self.state()["results"][head]
        self.assertEqual(record["failed"], ["fast"])
        self.assertEqual(record["scoped"],
                         {"slow": "skipped: an earlier step failed"})

    def test_one_that_does_not_apply_has_no_entry_and_is_no_red(self):
        self.use([("fast", self.step("fast"), None),
                  ("slow", self.step("slow"), "no/such/path")],
                 {"slow": (("corpus/*",), None)})
        head = self.pull_request({"corpus/x": "x\n"})
        self.assertEqual(self.work(head), 0)
        self.assertEqual(self.ran(), ["fast"])
        record = self.state()["results"][head]
        self.assertEqual((record["ok"], record["scoped"]), (True, {}))

    def test_never_green_with_one_in_scope_unrun(self):
        # Whatever lost it: here `check` leaves its result out.
        real = pc.check

        def check(*args, **how):
            ok, results = real(*args, **how)
            return ok, [r for r in results if r["name"] != "slow"]
        head = self.pull_request({"corpus/x": "x\n"})
        with mock.patch.object(pc, "check", check):
            self.assertEqual(self.work(head), 1)
        record = self.state()["results"][head]
        self.assertEqual((record["ok"], record["failed"], record["scoped"]),
                         (False, ["slow"],
                          {"slow": "skipped: an earlier step failed"}))
        self.assertIn("slow in scope and not run; red",
                      "\n".join(self.lines))

    def test_over_the_budget_is_red(self):
        self.use([("fast", self.step("fast"), None),
                  ("slow", self.step("slow", then="sleep 5;"), None),
                  ("slower", self.step("slower"), None)],
                 {"slow": (("corpus/*",), None),
                  "slower": (("corpus/*",), None)})
        head = self.pull_request({"corpus/x": "x\n"})
        with mock.patch.object(pc, "SCOPED_S", 1):
            self.assertEqual(self.work(head), 1)
        record = self.state()["results"][head]
        self.assertEqual(record["failed"], ["slow", "slower"])
        self.assertEqual(record["scoped"], {"slow": pc.OVER_BUDGET,
                                            "slower": pc.OVER_BUDGET})
        # The second never started.
        self.assertEqual(self.ran(), ["fast", "slow"])

    def test_side_by_side_scoped_steps_still_wait_for_the_rest(self):
        for p in [mock.patch.object(pc, "SIDE_BY_SIDE", 4)] + side():
            p.start()
            self.addCleanup(p.stop)
        self.use([("fast", self.step("fast", then="sleep 0.3;"), None),
                  ("slow", self.step("slow"), None)],
                 {"slow": (("corpus/*",), None)})
        head = self.pull_request({"corpus/x": "x\n"})
        self.assertEqual(self.work(head), 0)
        self.assertEqual(self.ran(), ["fast", "slow"])

    def test_the_scope_decides_over_the_tracer(self):
        # With depends, a tracer's choice that leaves the step out, or
        # takes it in, gives way to the scope.
        selection = {"base": self.first, "record": self.first,
                     "depends": "/nowhere", "ran": {"fast": "x"},
                     "skipped": ["slow"]}
        with mock.patch.object(pc, "DEPENDS", True), \
                mock.patch.object(pc, "choose", lambda *a, **k: {
                    k: (dict(v) if isinstance(v, dict) else
                        list(v) if isinstance(v, list) else v)
                    for k, v in selection.items()}):
            head = self.pull_request({"corpus/x": "x\n"})
            self.work(head)
            record = self.state()["results"][head]
        self.assertEqual(self.ran(), ["fast", "slow"])
        self.assertEqual(record["selection"]["ran"]["slow"],
                         "in scope: changes corpus/x")
        self.assertNotIn("slow", record["selection"]["skipped"])


class Matching(ScopedCase):
    """merge.test_ahead: a head is matched to a green verdict on its tree
    only when that verdict ran every scoped step it needs."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(pc, "TEST_AHEAD", True)
        patch.start()
        self.addCleanup(patch.stop)

    def twin(self):
        """Pull request 7's head again, the same tree, another commit."""
        git("commit", "-q", "--amend", "-m", "again", cwd=self.seed)
        self.push_head()
        return git("rev-parse", "HEAD", cwd=self.seed)

    def test_not_matched_to_a_verdict_that_left_it_out(self):
        head = self.pull_request({"corpus/x": "x\n"})
        with mock.patch.object(pc, "SCOPED", {}):
            self.work(head)
        self.assertEqual(self.ran(), ["fast", "slow"])
        again = self.twin()
        self.work(again, at=T0 + datetime.timedelta(minutes=5))
        self.assertEqual(self.ran(), ["fast", "slow", "fast", "slow"])
        self.assertNotIn("matched", self.state()["results"][again])

    def test_matched_to_one_that_ran_it(self):
        head = self.pull_request({"corpus/x": "x\n"})
        self.work(head)
        again = self.twin()
        self.work(again, at=T0 + datetime.timedelta(minutes=5))
        self.assertEqual(self.ran(), ["fast", "slow"])
        self.assertEqual(self.state()["results"][again]["matched"], head)


class FastLane(ScopedCase):

    def test_the_estimate_says_a_scoped_step_would_run(self):
        head = self.pull_request({"corpus/x": "x\n"})
        git("fetch", "-q", "origin", "refs/pull/7/head", cwd=self.repo)
        state = self.state()
        state["waiting"] = {head: {"pr": 7, "since": pc.iso(T0)}}
        self.write_state(state)
        with mock.patch.object(pc, "lane_steps", lambda *a, **k: {
                "base": self.first, "ran": {"fast": "x"}, "skipped": [],
                "stale": []}):
            pc.estimate(self.state_dir, self.repo, run=pc.sh)
        entry = self.state()["waiting"][head]
        self.assertEqual(entry["lane_steps"], ["fast", "slow"])
        self.assertEqual(entry["lane_scoped"], ["slow"])
        self.assertIsNone(pc.lane_cost(entry, {"fast": 1, "slow": 1}))

    def test_one_out_of_scope_stays_cheap(self):
        head = self.pull_request({"A": "a2\n"})
        git("fetch", "-q", "origin", "refs/pull/7/head", cwd=self.repo)
        state = self.state()
        state["waiting"] = {head: {"pr": 7, "since": pc.iso(T0)}}
        self.write_state(state)
        with mock.patch.object(pc, "lane_steps", lambda *a, **k: {
                "base": self.first, "ran": {"fast": "x", "slow": "y"},
                "skipped": [], "stale": []}):
            pc.estimate(self.state_dir, self.repo, run=pc.sh)
        entry = self.state()["waiting"][head]
        self.assertEqual(entry["lane_steps"], ["fast"])
        self.assertEqual(entry["lane_scoped"], [])
        self.assertEqual(pc.lane_cost(entry, {"fast": 1, "slow": 1}), 1)


class OnTheDefaultBranch(ScopedCase):

    def work_main(self, sha):
        state = self.state()
        state["waiting"] = {sha: {"pr": 0, "since": pc.iso(T0),
                                  "main": True}}
        self.write_state(state)
        clock = iter([T0, T0 + datetime.timedelta(minutes=1)])
        return pc.worker(self.repo, self.state_dir, sha, 0, pc.sh,
                         self.lines.append, lambda: next(clock), None,
                         main=True)

    def checked_main(self, sha):
        state = self.state()
        state["results"][sha] = {"main": True, "ok": True,
                                 "finished": pc.iso(T0)}
        self.write_state(state)

    def test_needed_never_runs_one(self):
        tip = self.move_main({"corpus/x": "x\n"})
        with mock.patch.object(pc, "MAIN_EVERY", False):
            self.work_main(tip)
        self.assertEqual(self.ran(), ["fast"])

    def test_every_runs_one_for_changes_since_the_last_head(self):
        self.checked_main(self.first)
        tip = self.move_main({"corpus/x": "x\n"})
        with mock.patch.object(pc, "MAIN_EVERY", True):
            self.work_main(tip)
        self.assertEqual(self.ran(), ["fast", "slow"])
        self.assertEqual(self.state()["results"][tip]["scoped"],
                         {"slow": "ran: changes corpus/x"})

    def test_every_leaves_it_out_when_nothing_matching_changed(self):
        self.checked_main(self.move_main({"corpus/x": "x\n"}))
        tip = self.move_main({"A": "a3\n"})
        with mock.patch.object(pc, "MAIN_EVERY", True):
            self.work_main(tip)
        self.assertEqual(self.ran(), ["fast"])

    def test_every_runs_each_with_no_earlier_head(self):
        tip = self.move_main({"A": "a3\n"})
        with mock.patch.object(pc, "MAIN_EVERY", True):
            self.work_main(tip)
        self.assertEqual(self.ran(), ["fast", "slow"])
        self.assertEqual(self.state()["results"][tip]["scoped"],
                         {"slow": "ran: no earlier main head checked here"})


class RedOnTheDefaultBranch(ScopedCase):
    """agent-forge #1036: a scoped step red on the default branch stays
    red until it has run green, whatever a match or a run left out."""

    def setUp(self):
        super().setUp()
        self.red = pathlib.Path(self._tmp.name, "red")
        self.use([("fast", self.step("fast"), None),
                  ("slow", self.step("slow", then="[ -e %s ] || exit 0;"
                                     % self.red, rc=1), None)],
                 {"slow": (("corpus/*",), "Check:slow")})
        for name, value in (("MAIN_EVERY", True), ("TEST_AHEAD", True)):
            patch = mock.patch.object(pc, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.reports, self.posts, self.minutes = [], [], 0

    def work_main(self, sha, ahead=False, rerun=False):
        """Check default-branch head sha, or a prediction of its tree;
        its verdict. Each run is ten minutes after the one before."""
        state = self.state()
        state["waiting"] = {} if ahead else {
            sha: {"pr": 0, "since": pc.iso(T0), "main": True}}
        if rerun:
            state["reruns"] = {sha: {"verdict": state["results"].pop(sha)}}
        self.write_state(state)
        self.minutes += 10
        at = T0 + datetime.timedelta(minutes=self.minutes)
        clock = iter([at, at + datetime.timedelta(minutes=1)])
        self.code = pc.worker(
            self.repo, self.state_dir, sha, 9 if ahead else 0, pc.sh,
            self.lines.append, lambda: next(clock),
            None if ahead else lambda *a: self.posts.append(a) or True,
            main=not ahead, ahead=ahead,
            report=lambda *a: self.reports.append(a))
        return self.state()["results"][sha]

    def predicted(self, files):
        """The default branch's next head, its tree tested as a
        prediction first."""
        tip = self.move_main(files)
        # The Merger's prediction: the same tree in another commit.
        twin = git("commit-tree", tip + "^{tree}", "-p", tip + "^", "-m",
                   "predicted", cwd=self.repo)
        self.assertTrue(self.work_main(twin, ahead=True)["ok"])
        return tip, twin

    def broken(self):
        self.red.touch()
        first = self.move_main({"corpus/x": "x\n"})
        self.assertEqual(self.work_main(first)["failed"], ["slow"])
        os.unlink(self.order)
        return first

    def test_a_match_that_ran_without_it_leaves_it_red(self):
        first = self.broken()
        tip, twin = self.predicted({"A": "a2\n"})
        record = self.work_main(tip)
        self.assertEqual(self.code, 1)
        self.assertEqual(self.ran(), ["fast"])        # the prediction's
        self.assertEqual(
            (record["ok"], record["failed"], record["still_red"],
             record["matched"], record["scoped"]),
            (False, ["slow"], {"slow": first}, twin,
             {"slow": "red: since %s, and not run" % first[:10]}))
        self.assertEqual(self.posts[-1][:2], (tip, "failure"))
        sha, ok, failed, same = self.reports[-1]
        self.assertEqual((sha, ok, [n for n, _ in failed], same),
                         (tip, False, ["slow"], None))
        self.assertTrue(any("MAIN-RED main %s: matched" % tip[:10] in line
                            and "slow (red at %s)" % first[:10] in line
                            for line in self.lines))
        # And on through the next, naming the head it was found red at.
        record = self.work_main(self.predicted({"A": "a3\n"})[0])
        self.assertEqual(record["still_red"], {"slow": first})
        # The Merger takes a train red in it alone for the branch's red.
        merger = {"results": {tip: self.state()["results"][tip], "t": {
            "ok": False, "failed": ["slow"], "tree": "T"}}}
        self.assertEqual(tfm.m.tree_base_red(merger, "T", tip), ["slow"])

    def test_a_match_that_ran_it_green_makes_it_green(self):
        for files, labels in (({"corpus/x": "mended\n"}, []),
                              ({"A": "mended\n"}, ["Check:slow"])):
            with self.subTest(labels=labels):
                self.red.touch()
                broken = {"corpus/x": "x%d\n" % len(labels)}
                self.assertFalse(self.work_main(self.move_main(broken))["ok"])
                self.red.unlink()
                with mock.patch.object(pc, "labels_within",
                                       lambda *a: labels):
                    tip, twin = self.predicted(files)
                record = self.work_main(tip)
                self.assertEqual((record["ok"], record["matched"]),
                                 (True, twin))
                self.assertTrue(record["scoped"]["slow"].startswith("ran"))
                self.assertEqual(self.reports[-1][1:], (True, [], twin))
                # And so is the next, matched to a run without it.
                record = self.work_main(self.predicted(
                    {"B": "b%d\n" % len(labels)})[0])
                self.assertEqual((record["ok"], "still_red" in record),
                                 (True, False))

    def test_a_match_dated_before_the_red_still_ends_it(self):
        first = self.broken()
        tip = self.move_main({"corpus/x": "mended\n"})
        state = self.state()
        early = pc.iso(T0 - datetime.timedelta(hours=1))
        state["results"][tip] = {"main": True, "ok": True, "failed": [],
                                 "finished": early}
        self.write_state(state)
        nxt = self.move_main({"A": "a2\n"})
        self.assertEqual(pc.last_main(self.state(), nxt), first)
        self.assertEqual(pc.red_scoped(self.state(), self.repo, nxt,
                                       ["slow"], pc.sh), {})

    def test_an_ordinary_step_goes_green_by_a_match_as_before(self):
        self.use([("fast", ["sh", "-c", "! [ -e %s ]" % self.red], None),
                  ("slow", self.step("slow"), None)],
                 {"slow": (("corpus/*",), None)})
        self.red.touch()
        first = self.move_main({"A": "a1\n"})
        self.assertEqual(self.work_main(first)["failed"], ["fast"])
        self.red.unlink()
        self.assertTrue(self.work_main(self.predicted({"A": "a2\n"})[0])[
            "ok"])

    def test_a_run_of_its_own_runs_it(self):
        self.broken()
        tip = self.move_main({"A": "a2\n"})
        self.assertEqual(self.work_main(tip)["failed"], ["slow"])
        self.assertEqual(self.ran(), ["fast", "slow"])
        self.red.unlink()
        record = self.work_main(self.move_main({"A": "a3\n"}))
        self.assertEqual((record["ok"], record["scoped"]), (
            True, {"slow": "ran: red since %s" % tip[:10]}))

    def test_a_run_that_leaves_it_out_leaves_it_red(self):
        # Another step red before it.
        first = self.broken()
        self.use([("fast", self.step("fast", rc=1), None),
                  ("slow", self.step("slow"), None)],
                 {"slow": (("corpus/*",), None)})
        record = self.work_main(self.move_main({"A": "a2\n"}))
        self.assertEqual((record["failed"], record["still_red"]),
                         (["fast", "slow"], {"slow": first}))
        self.assertEqual([n for n, _ in self.reports[-1][2]],
                         ["fast", "slow"])

    def test_a_run_of_only_the_stale_steps_leaves_it_red(self):
        # designs/0059: green in what it ran, which wasn't this step.
        first = self.broken()
        tip, _ = self.predicted({"A": "a2\n"})
        with mock.patch.object(pc, "TRACE_STALE_ONLY", True), \
                mock.patch.object(pc, "trace_matched",
                                  lambda *a: ["fast"]), \
                mock.patch.object(pc, "choose_fresh", lambda *a, **k: {
                    "records": {}, "record": first}), \
                mock.patch.object(pc, "compose", lambda *a: (None, {})):
            record = self.work_main(tip)
        self.assertEqual((self.code, record["ok"], record["failed"],
                          record["still_red"], "matched" in record),
                         (1, False, ["slow"], {"slow": first}, False))
        self.assertIn("MAIN-RED main %s: red(slow)" % tip[:10],
                      "\n".join(self.lines))

    def test_the_red_issue_stays_open_until_it_ran_green(self):
        writes = []

        def write(method, path, body):
            writes.append((method, path, body))
            return (201 if method == "POST" else 200), {"number": 5}
        self.broken()
        state = self.state()
        state["main_red"] = {"issue": 5, "since": "x", "told": []}
        self.write_state(state)

        def verdict(files):
            del writes[:]
            tip, _ = self.predicted(files)
            self.work_main(tip)
            with mock.patch.object(pc, "reopened", lambda *a: False):
                pc.report_main(self.state_dir, self.repo, *self.reports[-1],
                               write, self.lines.append)
            return [(m, path.split("/")[-1], body.get("state") or
                     body["body"].split("\n")[0].split(":")[0][:9])
                    for m, path, body in writes]
        self.assertEqual(verdict({"A": "a2\n"}),
                         [("POST", "comments", "Still red")])
        self.assertEqual(self.state()["main_red"]["issue"], 5)
        self.red.unlink()
        self.assertEqual(verdict({"corpus/x": "mended\n"})[-1],
                         ("PATCH", "5", "closed"))
        self.assertNotIn("main_red", self.state())

    def test_a_red_nothing_ran_is_no_flake(self):
        record = {"ok": True, "tree": "T", "host": "h", "steps": "s"}
        red = dict(record, ok=False, failed=["slow"])
        still = {"still_red": {"slow": "c"}}
        for more, flakes in (({}, ["b" * 40]), (still, []),
                             # Another step did run red beside it.
                             (dict(still, failed=["fast", "slow"]),
                              ["b" * 40])):
            self.assertEqual(pc.flakes_of({"results": {
                "b" * 40: dict(red, **more)}}, "a" * 40, record), flakes)

    def test_a_rerun_of_a_matched_red_runs(self):
        self.broken()
        tip, _ = self.predicted({"A": "a2\n"})
        self.assertFalse(self.work_main(tip)["ok"])
        self.red.unlink()
        record = self.work_main(tip, rerun=True)
        self.assertEqual((record["ok"], "matched" in record), (True, False))
        self.assertIn("slow", self.ran())

    def test_a_step_no_longer_there_is_forgotten(self):
        self.broken()
        self.assertEqual(pc.red_scoped(self.state(), self.repo,
                                       self.move_main({"A": "a2\n"}),
                                       ["other"], pc.sh), {})


class Predictions(ScopedCase):
    """A Merger's prediction: a batch's or a train's top (§3)."""

    def predict(self, *heads):
        git("checkout", "-q", "--detach", "main", cwd=self.seed)
        for head in heads:
            git("merge", "-q", "--no-ff", "--no-edit", head, cwd=self.seed)
        sha = git("rev-parse", "HEAD", cwd=self.seed)
        git("push", "-q", "-f", self.origin, "HEAD:refs/heads/prediction",
            cwd=self.seed)
        git("fetch", "-q", "origin", cwd=self.repo)
        return sha

    def work_ahead(self, sha, labels=None):
        state = self.state()
        state["scope_labels"] = labels or {}
        self.write_state(state)
        clock = iter([T0, T0 + datetime.timedelta(minutes=1)])
        return pc.worker(self.repo, self.state_dir, sha, 7, pc.sh,
                         self.lines.append, lambda: next(clock), None,
                         ahead=True)

    def test_any_members_change_runs_it(self):
        one = self.pull_request({"A": "a2\n"})
        git("checkout", "-q", "-B", "other", self.first, cwd=self.seed)
        two = self.commit({"corpus/y": "y\n"})
        top = self.predict(one, two)
        self.work_ahead(top)
        self.assertEqual(self.ran(), ["fast", "slow"])

    def test_any_members_label_runs_it(self):
        one = self.pull_request({"A": "a2\n"})
        git("checkout", "-q", "-B", "other", self.first, cwd=self.seed)
        two = self.commit({"B": "b2\n"})
        top = self.predict(one, two)
        self.work_ahead(top, {two: ["Check:slow"], "f" * 40: ["Check:slow"]})
        self.assertEqual(self.ran(), ["fast", "slow"])
        self.assertEqual(self.state()["results"][top]["scoped"],
                         {"slow": "ran: label Check:slow"})

    def test_no_member_in_scope(self):
        one = self.pull_request({"A": "a2\n"})
        top = self.predict(one)
        self.work_ahead(top, {"f" * 40: ["Check:slow"]})
        self.assertEqual(self.ran(), ["fast"])


class AfterARetry(ScopedCase):
    """A red step that turns green on its retry (retry_red): the scoped
    steps it kept from running run before the verdict (agent-forge
    #1031)."""

    predict, work_ahead = Predictions.predict, Predictions.work_ahead

    def go(self, stop, **red):
        """A prediction's (exit code, steps run, record), each step in
        `red` red its first that many runs."""
        def step(name):
            # Green once `order` has it more often than that.
            return self.step(name, then="[ $(grep -cx %s %s) -gt %d ] &&"
                             " exit 0;"
                             % (name, self.order, red.get(name, 0)), rc=1)
        self.use([(n, step(n), None) for n in ("fast", "slow", "later",
                                               "slower")],
                 {"slow": (("corpus/*",), None),
                  "slower": (("corpus/*",), None)})
        for name, value in (("RETRY_RED", True), ("STOP_ON_RED", stop)):
            patch = mock.patch.object(pc, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        if os.path.exists(self.order):
            os.unlink(self.order)
        top = self.predict(self.pull_request({"corpus/x": "x\n"}))
        code = self.work_ahead(top)
        return code, self.ran(), self.state()["results"][top]

    RAN = {"slow": "ran: changes corpus/x", "slower": "ran: changes corpus/x"}

    def test_the_scoped_steps_run_before_it_is_green(self):
        for stop, order in (
                (False, ["fast", "later", "fast", "slow", "slower"]),
                (True, ["fast", "fast", "later", "slow", "slower"])):
            with self.subTest(stop_on_red=stop):
                code, ran, record = self.go(stop, fast=1)
                self.assertEqual((code, ran), (0, order))
                self.assertEqual((record["ok"], record["scoped"]),
                                 (True, self.RAN))
                self.assertEqual(record["retried"],
                                 {"steps": ["fast"], "ok": True})
                self.assertIn("so the red was a flake; now the steps it "
                              "kept from running: %sslow, slower"
                              % ("later, " if stop else ""),
                              "\n".join(self.lines))

    def test_a_scoped_step_red_twice_is_red(self):
        for stop, order in (
                (False, ["fast", "later", "fast", "slow", "slower", "slow"]),
                (True, ["fast", "fast", "later", "slow", "slow"])):
            with self.subTest(stop_on_red=stop):
                code, ran, record = self.go(stop, fast=1, slow=2)
                self.assertEqual((code, ran), (1, order))
                self.assertEqual(
                    (record["ok"], record["failed"], record["retried"]),
                    (False, ["slow"], {"steps": ["fast", "slow"],
                                       "ok": False}))

    def test_a_scoped_step_red_once_leaves_none_unrun(self):
        # With stop_on_red its own red stopped the scoped one after it.
        for reds in ({"slow": 1}, {"fast": 1, "slow": 1}):
            for stop in (False, True):
                with self.subTest(reds=reds, stop_on_red=stop):
                    code, ran, record = self.go(stop, **reds)
                    self.assertEqual(code, 0)
                    self.assertEqual(ran.count("slow"), 2)
                    self.assertEqual(ran.count("slower"), 1)
                    self.assertEqual(record["scoped"], self.RAN)

    def test_none_runs_while_another_step_is_red(self):
        for stop in (False, True):
            with self.subTest(stop_on_red=stop):
                code, ran, record = self.go(stop, fast=1, later=2)
                self.assertEqual(code, 1)
                self.assertNotIn("slow", ran)
                self.assertEqual(record["scoped"], dict.fromkeys(
                    self.RAN, "skipped: an earlier step failed"))

    def test_they_keep_their_budget(self):
        for stop, reds, over in ((False, {"fast": 1}, ["slow", "slower"]),
                                 (True, {"fast": 1}, ["slow"]),
                                 # The budget the first began goes on.
                                 (True, {"slow": 1}, ["slower"])):
            with self.subTest(stop_on_red=stop, reds=reds):
                real, given = pc.check, []

                def check(*args, deadline=None, **how):
                    names = [s[0] for s in how["steps"]]
                    given.append((names, deadline))
                    if names[0] == over[0]:
                        deadline -= 3600
                    got = real(*args, deadline=deadline, **how)
                    if names == ["slow", "slower"]:
                        time.sleep(3)
                    return got
                with mock.patch.object(pc, "check", check):
                    code, _, record = self.go(stop, **reds)
                self.assertEqual((code, record["failed"]), (1, over))
                # Else its retried step would be filed as a flake of a
                # green run (checks.flake_issue).
                self.assertIs(record["retried"]["ok"], False)
                for name in over:
                    self.assertEqual(record["scoped"][name], pc.OVER_BUDGET)
                for names, deadline in given:
                    if "fast" in names or "later" in names:
                        self.assertIsNone(deadline)
                if "slow" in reds:
                    # The retry's own time isn't the budget's; the
                    # second before it is.
                    first, last = given[1][1], given[-1][1]
                    self.assertTrue(first < last < first + 2.9)


class ChangedPaths(unittest.TestCase):
    def paths(self, stdout, returncode=0):
        got = types.SimpleNamespace(returncode=returncode, stdout=stdout)
        with mock.patch.object(pc, "gh", lambda *args: got):
            return pc.changed_paths(7, "token")

    def test_the_files_github_lists(self):
        self.assertEqual(self.paths("a\nb\n"), ["a", "b"])

    def test_unread_is_unknown(self):
        self.assertIsNone(self.paths("", returncode=1))

    def test_an_empty_list_is_unknown(self):
        # Stored as out of scope, it held a head out of a gate for good:
        # a pull request read just after a push can list nothing.
        self.assertIsNone(self.paths(""))


if __name__ == "__main__":
    unittest.main()

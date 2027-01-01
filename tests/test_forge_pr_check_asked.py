"""Tests for the steps the Merger asks for on a default-branch commit
that left them out (designs/0011, amendment of 2026-12-31): ahead.json's
`ask`, and `--worker SHA --main --only STEP`."""

import datetime
import json
import os
import pathlib
import unittest
from unittest import mock

from tests import test_forge_merger as tfm
from tests import test_forge_pr_check as tpc
from tests import test_forge_pr_check_scoped as scoped
from tests.test_forge_pr_check import SHA_A, SHA_P, T0, TREE_1, pc


class Asked(scoped.ScopedCase):
    """The default branch has run `slow` green once; its heads since
    changed nothing in corpus/ and left it out."""

    def setUp(self):
        super().setUp()
        self.red = pathlib.Path(self._tmp.name, "red")
        self.use([("fast", self.step("fast"), None),
                  ("other", self.step("other"), None),
                  ("slow", self.step("slow", then="[ -e %s ] || exit 0;"
                                     % self.red, rc=1), None)],
                 {"slow": (("corpus/*",), None)})
        for name, value in (("MAIN_EVERY", True), ("TEST_AHEAD", True),
                            ("AFTER", {"slow": ["fast"]})):
            patch = mock.patch.object(pc, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.reports, self.posts, self.minutes = [], [], 0
        self.check(self.move_main({"corpus/x": "x\n"}))
        self.base = self.head("a1")

    def work(self, sha, **how):
        self.minutes += 10
        at = T0 + datetime.timedelta(minutes=self.minutes)
        clock = iter([at, at + datetime.timedelta(minutes=1)])
        return pc.worker(
            self.repo, self.state_dir, sha, 0, pc.sh, self.lines.append,
            lambda: next(clock),
            lambda *a: self.posts.append(a[:2]) or True, main=True,
            report=lambda *a: self.reports.append(a), **how)

    def check(self, sha):
        state = self.state()
        state["waiting"] = {sha: {"pr": 0, "since": pc.iso(T0),
                                  "main": True}}
        self.write_state(state)
        self.work(sha)
        return self.state()["results"][sha]

    def head(self, text, name="A"):
        """The default branch's next head, checked."""
        sha = self.move_main({name: text + "\n"})
        self.check(sha)
        return sha

    def ask(self, sha=None, *names):
        """The verdict on `sha` after it was asked for `names`."""
        del self.posts[:], self.reports[:]
        if os.path.exists(self.order):
            os.unlink(self.order)
        self.code = self.work(sha or self.base, only=names or ("slow",))
        return self.state()["results"].get(sha or self.base)

    def test_a_red_one_makes_the_verdict_red(self):
        was = self.state()["results"][self.base]
        self.assertEqual((was["ok"], was["scoped"]),
                         (True, {"slow": pc.OUT_OF_SCOPE}))
        self.red.touch()
        got = self.ask()
        # Only it and the step it comes after.
        self.assertEqual(self.ran(), ["fast", "slow"])
        self.assertEqual((got["ok"], got["failed"], got["asked"],
                          got["scoped"]),
                         (False, ["slow"], {"slow": "red"},
                          {"slow": "ran: asked for by the Merger"}))
        for key in ("step_seconds", "seconds", "finished", "tree"):
            self.assertEqual(got[key], was[key], key)
        self.assertEqual(self.posts, [(self.base, "failure")])
        (sha, ok, failed, same), = self.reports
        self.assertEqual((sha, ok, same), (self.base, False, None))
        self.assertEqual(failed[0][0], "slow")
        self.assertIn("left out on main as out of scope", failed[0][1])
        self.assertEqual(self.state().get("waiting"), {})
        # The Merger takes a train red in it alone for the branch's red.
        self.assertEqual(tfm.m.tree_base_red({"results": dict(
            self.state()["results"], t={"ok": False, "failed": ["slow"],
                                        "tree": "T"})}, "T", self.base),
            ["slow"])

    def test_it_runs_though_its_tree_was_green_elsewhere(self):
        # A match would put another run's verdict over the commit's own.
        state = self.state()
        state["results"]["f" * 40] = dict(
            state["results"][self.base], pr=9, main=False,
            scoped={"slow": "ran: label Check:slow"})
        self.write_state(state)
        self.red.touch()
        # It needs every step here, so the run is of the same list.
        with mock.patch.object(pc, "AFTER", {"slow": ["fast", "other"]}):
            got = self.ask()
        self.assertEqual((got["asked"], "matched" in got),
                         ({"slow": "red"}, False))

    def test_the_commits_own_logs_stay(self):
        kept = pathlib.Path(self.state_dir, pc.LOGS_DIR, self.base, "kept")
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.touch()
        self.ask()
        self.assertTrue(kept.exists())

    def again(self, sha):
        """`sha` run again by labels.rerun, as `take_reruns` leaves it."""
        state = self.state()
        state["reruns"] = {sha: {"verdict": state["results"].pop(sha)}}
        self.write_state(state)
        os.unlink(self.order)
        del self.posts[:], self.reports[:]
        return self.check(sha)

    def test_run_again_it_runs_the_step_again(self):
        self.red.touch()
        self.ask()
        got = self.again(self.base)
        self.assertIn("slow", self.ran())
        self.assertEqual((got["ok"], got["failed"]), (False, ["slow"]))
        self.assertEqual(self.posts[-1], (self.base, "failure"))
        self.assertFalse(self.reports[-1][1])
        two = self.head("a2")
        self.assertFalse(self.state()["results"][two]["ok"])
        # Mended, or a flake.
        self.red.unlink()
        got = self.again(two)
        self.assertEqual((got["ok"], got["failed"]), (True, []))
        self.assertIn("slow", self.ran())

    def test_run_again_mended_it_is_green(self):
        self.red.touch()
        self.ask()
        self.red.unlink()
        got = self.again(self.base)
        self.assertIn("slow", self.ran())
        self.assertEqual((got["ok"], got["failed"]), (True, []))
        self.assertTrue(self.reports[-1][1])

    def test_it_is_not_traced(self):
        # A record of these few steps would stand for the whole tree's.
        with mock.patch.object(pc, "DEPENDS", True), \
                mock.patch.object(pc, "tracer_for") as tracer:
            self.ask()
        tracer.assert_not_called()

    def test_a_status_not_posted_is_marked_so(self):
        self.red.touch()
        for answer in (False, True):
            with mock.patch.object(pc, "post_verdict", lambda *a: answer):
                self.ask()
            self.assertIs(self.state()["results"][self.base]["posted"],
                          answer)
            state = self.state()
            record = state["results"][self.base]
            record.update(ok=True, failed=[],
                          scoped={"slow": pc.OUT_OF_SCOPE})
            self.write_state(state)

    def test_only_default_branch_verdicts_go_red(self):
        state = {"results": {"a": {"main": True, "ok": True},
                             "b": {"ok": True}}}
        self.assertEqual(pc.spread_red(state, "a", ["slow"], ["b"]), ["a"])
        self.assertTrue(state["results"]["b"]["ok"])

    def test_a_green_one_is_only_noted(self):
        got = self.ask()
        self.assertEqual((got["ok"], got["failed"], got["asked"]),
                         (True, [], {"slow": "green"}))
        self.assertEqual((self.posts, self.reports), ([], []))

    def test_the_heads_after_it_are_red_too_until_one_ran_it(self):
        two, three = self.head("a2"), self.head("a3")
        self.red.touch()
        self.ask()
        results = self.state()["results"]
        for sha in two, three:
            self.assertEqual(
                (results[sha]["ok"], results[sha]["failed"],
                 results[sha]["still_red"], results[sha]["scoped"]),
                (False, ["slow"], {"slow": self.base},
                 {"slow": pc.STILL_RED % self.base[:10]}))
        self.assertEqual(self.posts, [(sha, "failure") for sha in
                                      (self.base, two, three)])
        # Only the newest is reported.
        self.assertEqual([r[0] for r in self.reports], [three])
        # The next that is checked runs it.
        self.red.unlink()
        four = self.head("a4")
        self.assertTrue(self.state()["results"][four]["ok"])

    def test_a_later_head_that_ran_it_green_ends_the_red(self):
        two = self.head("a2")
        mended = self.head("mended", "corpus/x")
        after = self.head("a3")
        self.red.touch()
        self.ask()
        results = self.state()["results"]
        self.assertEqual([results[sha]["ok"] for sha in
                          (self.base, two, mended, after)],
                         [False, False, True, True])
        # The default branch isn't red, so nothing is reported.
        self.assertEqual(self.reports, [])

    def test_a_head_checked_meanwhile_is_red_too(self):
        tip, real = self.move_main({"A": "a2\n"}), pc.check
        red = [{"name": "slow", "rc": 1, "tail": "t", "seconds": 1}]

        def check(*args, **how):
            pc.record_asked(self.repo, self.state_dir, self.base, ["slow"],
                            red, T0, pc.sh, out=self.lines.append)
            return real(*args, **how)
        with mock.patch.object(pc, "check", check):
            got = self.check(tip)
        self.assertEqual((got["ok"], got["failed"], got["still_red"]),
                         (False, ["slow"], {"slow": self.base}))

    def test_one_that_did_not_run_says_nothing(self):
        # The step it comes after is red now: a flake, or the host.
        self.red.touch()
        self.use([("fast", self.step("fast", rc=1), None),
                  ("slow", self.step("slow", rc=1), None)],
                 {"slow": (("corpus/*",), None)})
        got = self.ask()
        self.assertEqual(self.ran(), ["fast"])
        self.assertEqual((got["ok"], got["asked"], got["scoped"]),
                         (True, {"slow": "unrun"},
                          {"slow": pc.OUT_OF_SCOPE}))
        self.assertEqual((self.posts, self.reports), ([], []))

    def test_one_over_the_budget_says_nothing(self):
        self.red.touch()
        with mock.patch.object(pc, "SCOPED_S", 0):
            got = self.ask()
        self.assertEqual((got["ok"], got["asked"]), (True, {"slow": "unrun"}))

    def test_a_host_fault_is_tried_again_and_then_given_up(self):
        self.use([("fast", self.step("fast"), None),
                  ("slow", ["sh", "-c", "exit 127"], None)],
                 {"slow": (("corpus/*",), None)})
        for errors in range(1, pc.MAX_ERRORS):
            state = self.state()
            state.setdefault("asking", {}).setdefault(
                self.base, {})["started"] = pc.iso(T0)
            self.write_state(state)
            got = self.ask()
            self.assertEqual((self.code, "asked" in got), (2, False))
            self.assertEqual(self.state()["asking"],
                             {self.base: {"errors": errors}})
        got = self.ask()
        self.assertEqual((got["ok"], got["asked"]), (True, {"slow": "unrun"}))
        self.assertNotIn("asking", self.state())
        self.assertEqual((self.posts, self.reports), ([], []))

    def test_one_that_cannot_be_checked_out_is_given_up_too(self):
        with mock.patch.object(pc, "prepare_ahead",
                               lambda *a: ("error", "no")):
            for _ in range(pc.MAX_ERRORS):
                got = self.ask()
        self.assertEqual((got["ok"], got["asked"]), (True, {"slow": "unrun"}))
        self.assertEqual(self.posts, [])

    def test_a_verdict_that_has_gone_is_not_made_up(self):
        state = self.state()
        del state["results"][self.base]
        self.write_state(state)
        self.red.touch()
        self.assertIsNone(self.ask())
        self.assertEqual((self.posts, self.reports), ([], []))


class Needed(unittest.TestCase):

    def test_the_steps_it_comes_after_and_those_that_leave_something(self):
        steps = [(n, ["make", n], None) for n in
                 ("always", "a", "b", "c", "makes", "slow", "late", "more")]
        with mock.patch.object(pc, "AFTER", {"late": ["slow", "b"],
                                             "b": ["a"], "c": ["a"]}), \
                mock.patch.object(pc, "ALWAYS", frozenset(["always"])), \
                mock.patch.object(pc, "OUTPUTS", {"makes": ["x"],
                                                  "more": ["y"]}), \
                mock.patch.object(pc, "SCOPED", dict.fromkeys(
                    ("slow", "late", "more"), ((), "L"))):
            self.assertEqual(
                [s[0] for s in pc.with_needed(["late"], steps)],
                ["always", "a", "b", "makes", "slow", "late"])
            self.assertEqual(
                [s[0] for s in pc.with_needed(["slow"], steps)],
                ["always", "makes", "slow"])


class RedScoped(unittest.TestCase):

    def test_a_commit_run_again_adds_its_own_red_steps(self):
        state = {"results": {"old": {"main": True, "failed": ["slow",
                                                             "fast"]}},
                 "reruns": {"new": {"verdict": {
                     "main": True, "failed": ["wide", "late", "fast"],
                     "still_red": {"late": "first"}}}}}
        names = ["slow", "wide", "late"]
        run = lambda args: tpc.done(args, 0, "new\nold\n")
        self.assertEqual(pc.red_scoped(state, "wt", "new", names, run),
                         {"slow": "old", "wide": "new", "late": "first"})
        del state["reruns"]["new"]["verdict"]["main"]
        self.assertEqual(pc.red_scoped(state, "wt", "new", names, run),
                         {"slow": "old"})


class TickAsked(tpc.StateCase):

    def setUp(self):
        super().setUp()
        for name, value in (("SCOPED", {"slow": (("c/*",), None)}),
                            ("TEST_AHEAD", True)):
            patch = mock.patch.object(pc, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.merger = os.path.join(self._tmp.name, "merger")
        os.makedirs(self.merger)
        self.says({"sha": SHA_A, "steps": ["slow"]})
        self.main(scoped={"slow": pc.OUT_OF_SCOPE})

    def says(self, ask):
        tpc.write_ahead(self.merger, [tpc.entry(2, SHA_P, TREE_1)])
        path = os.path.join(self.merger, "ahead.json")
        with open(path) as handle:
            said = json.load(handle)
        with open(path, "w") as handle:
            json.dump(dict(said, ask=ask), handle)

    def main(self, asking=None, **more):
        state = tpc.empty()
        state["results"][SHA_A] = tpc.verdict(pr=0, main=True,
                                                tree=tpc.TREE_2, **more)
        if asking:
            state["asking"] = {SHA_A: asking}
        self.write_state(state)

    def started(self, slots=1):
        """What a tick starts: (sha, pr, slot, the steps asked for)."""
        spawned = []
        pc.tick(self.state_dir, "tok", tpc.FakeRun(
            (tpc.is_pulls, tpc.done([], 0, tpc.heads_tsv()))),
            lambda *a, **k: spawned.append((a[1], a[2], a[4],
                                            k.get("only"))),
            self.lines.append, when=T0, slots=slots, merger_dir=self.merger)
        return spawned

    def test_it_takes_the_next_free_slot_before_the_predictions(self):
        self.assertEqual(self.started(), [(SHA_A, 0, 1, ["slow"])])
        self.assertEqual(self.state()["asking"],
                         {SHA_A: {"started": pc.iso(T0)}})
        self.assertTrue(any(line.startswith("STARTED-ASKED main " + SHA_A[:10])
                            for line in self.lines), self.lines)

    def test_the_predictions_take_the_other_slots(self):
        self.assertEqual(self.started(2), [
            (SHA_A, 0, 1, ["slow"]), (SHA_P, 2, 2, None)])

    def test_not_while_it_runs_or_has_just_started(self):
        self.main(asking={"started": pc.iso(T0)})
        self.assertEqual(self.started()[0][0], SHA_P)
        self.main(asking={"started": pc.iso(
            T0 - datetime.timedelta(hours=1)), "errors": 1})
        self.assertEqual(self.started()[0][0], SHA_A)
        held = pc.try_lock(pc.lock_path(self.state_dir, 1),
                           "#0 %s %s pid=42 main asked" % (SHA_A, pc.iso(T0)))
        self.addCleanup(held.close)
        self.main()
        self.assertEqual(self.started(2), [(SHA_P, 2, 2, None)])

    def test_once_for_each_step(self):
        for more in ({"asked": {"slow": "unrun"}},
                     {"scoped": {"slow": "ran: changes c/x"}}):
            self.main(**more)
            self.assertEqual(self.started()[0][0], SHA_P)

    def test_only_where_the_default_branch_has_a_verdict(self):
        for results in ({}, {SHA_A: tpc.verdict(tree=tpc.TREE_2)}):
            self.write_state(dict(tpc.empty(), results=results))
            self.assertEqual(self.started()[0][0], SHA_P)

    def test_it_is_asked_with_nothing_predicted(self):
        path = os.path.join(self.merger, "ahead.json")
        with open(path) as handle:
            said = json.load(handle)
        for how, asked in (({}, True), ({"at": "2020-01-01T00:00:00Z"},
                                        False)):
            self.main()
            with open(path, "w") as handle:
                json.dump(dict(said, entries=[], **how), handle)
            self.assertEqual(self.started(), [(SHA_A, 0, 1, ["slow"])]
                             if asked else [])

    def test_what_is_malformed_asks_nothing(self):
        for ask in (None, [], {"sha": SHA_A}, {"sha": "x", "steps": ["slow"]},
                    {"sha": SHA_A, "steps": "slow"},
                    {"sha": SHA_A, "steps": ["fast", 3]}):
            self.main()
            self.says(ask)
            self.assertEqual(self.started()[0][0], SHA_P, ask)

    def test_the_worker_is_told_the_steps(self):
        with mock.patch.object(pc.subprocess, "Popen") as popen, \
                mock.patch.object(pc, "worker_scope",
                                  lambda *a: ([], None)):
            pc.spawn_worker(self.state_dir, SHA_A, 0, main=True,
                            only=["slow", "b"])
        args = popen.call_args[0][0]
        at = args.index("--only")
        self.assertEqual(args[at:at + 4], ["--only", "slow", "--only", "b"])


if __name__ == "__main__":
    unittest.main()

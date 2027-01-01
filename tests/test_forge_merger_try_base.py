"""Tests for merge.test_ahead.try_base_steps (designs/0011, amendment of
2026-12-31): a red train's base is asked about the scoped steps its own
verdict left out, and ends the search when it is red in them."""

import os
import unittest
from unittest import mock

from tests import test_forge_merger as tfm
from tests import test_forge_pr_check as tpc
from tests.test_forge_merger import m, pr, project, review, run_git

LATE = "2099-01-01T00:00:00Z"


class TryBase(tfm.RepoCase):
    """#5, #6 and #8 in one train, red in `slow`, which the verdict on
    the default branch's tip left out."""

    item, other_pr, tick = (tfm.Decide.item, tfm.Tick.other_pr,
                            tfm.Tick.tick)

    def setUp(self):
        self.fresh()
        self.addCleanup(m.configure, project())
        self.start()

    def fresh(self):
        super().setUp()
        self.advance_main()
        self.head = self.repo.merge("origin/main")
        self.repo.publish_pr(5, self.head)

    def start(self, on=True, failed=("slow",), base=None, **more):
        m.configure(project(ci_workflow="", test_ahead={
            "batch": 3, "batches": 3, "depth": 8, "trains": "live",
            "train_merge": True, "try_base_steps": on, **more}))
        self.prs = [self.item(), self.other_pr(), self.own_pr(8, "f8.txt")]
        self.minute = 0
        self.base = self.repo.main_tip()
        self.results = {self.base: dict(
            {"tree": "base", "ok": True, "main": True, "failed": [],
             "scoped": {"slow": m.OUT_OF_SCOPE}}, **(base or {}))}
        self.checks = {"results": self.results}
        self.go()
        self.ran(2, *failed)
        self.lines = self.go()

    def own_pr(self, number, name):
        """An approved pull request changing `name`, a file of its own."""
        self.repo.branch("own%d" % number, "origin/main")
        sha = self.repo.commit(name, "own\n", "own %d" % number)
        self.repo.publish_pr(number, sha)
        self.repo.branch("feature", "feature")
        return pr(number, tfm.T1, head=sha,
                  reviews=[review(tfm.REVIEWER, oid=sha)])

    def go(self):
        self.minute += 1
        self.record, lines = self.tick(
            self.prs, conclusions=(None,), live=True, minutes=self.minute,
            check_state=self.checks)
        self.ahead = m.load_json(os.path.join(self.state, m.AHEAD_FILE), {})
        return lines

    def ran(self, at, *failed):
        """The build check's run of the prediction `at`."""
        entry = self.ahead["entries"][at]
        self.results[entry["sha"]] = {
            "tree": entry["tree"], "ok": not failed, "failed": list(failed)}

    def answer(self, said, sha=None, step="slow"):
        """What forge-pr-check records on the base (`record_asked`)."""
        got = self.results[sha or self.base]
        got.setdefault("asked", {})[step] = said
        if said != "unrun":
            got["scoped"][step] = "ran: asked for by the Merger"
        if said == "red":
            got.update(ok=False, failed=got["failed"] + [step])

    def searching(self):
        return os.path.exists(os.path.join(self.state, m.SUSPECTS_FILE))

    def reds(self):
        return sorted(m.load_json(os.path.join(
            self.state, m.RED_SUSPECT_FILE), {}))

    def said(self, lines, word):
        return [l for l in lines if l.startswith(word)]

    def name_five(self, *failed):
        """The search finds #5, first, red on its own."""
        self.ran(0, *(failed or ("slow",)))
        return self.go()

    def test_the_base_is_asked_in_the_tick_the_search_starts(self):
        self.assertTrue(self.searching())
        ask = {"sha": self.base, "steps": ["slow"]}
        self.assertEqual((self.ahead["ask"], self.record["ask"]), (ask, ask))
        self.assertEqual(len(self.said(self.lines, "BASE-ASKED")), 1)
        # Until it is answered, and said once.
        self.assertEqual(self.said(self.go(), "BASE-ASKED"), [])
        self.assertEqual(self.ahead["ask"], ask)

    def test_what_it_writes_forge_pr_check_reads(self):
        self.assertEqual(m.OUT_OF_SCOPE, tpc.pc.OUT_OF_SCOPE)

    def test_a_red_base_ends_the_search_and_names_nobody(self):
        self.answer("red")
        lines = self.go()
        self.assertEqual(len(self.said(lines, "SEARCH-ENDED #5..#8: red only "
                                              "in slow")), 1, lines)
        for _ in range(3):
            self.assertFalse(self.searching())
            self.assertNotIn("ask", self.ahead)
            self.assertEqual(self.reds(), [])
            self.assertEqual(self.record["trains"], [[5, 6, 8]])
            lines = self.go()
            self.assertEqual(self.said(lines, "SEARCH-ENDED"), [])
        self.assertFalse([d for d in self.record["decisions"]
                          if d["action"] == "HAND-BACK"])

    def test_then_its_mend_goes_first(self):
        self.answer("red")
        self.go()
        self.prs.append(self.own_pr(9, "f9.txt"))
        # Nothing of the first in flight.
        os.remove(os.path.join(self.state, "next.json"))
        with mock.patch.object(m, "MAIN_RED_FIXES", frozenset({9})):
            self.go()
        self.assertEqual(self.record["trains"][0][0], 9)

    def test_a_green_base_or_one_not_run_lets_the_search_go_on(self):
        for said in ("green", "unrun"):
            with self.subTest(said=said):
                self.fresh()
                self.start()
                self.answer(said)
                self.go()
                self.assertTrue(self.searching())
                self.assertNotIn("ask", self.ahead)
                self.name_five()
                self.assertEqual(self.reds(), ["5"])
                self.assertEqual(self.said(self.go(), "SUSPECT-REL"), [])
                self.assertEqual(self.reds(), ["5"])

    def test_one_named_meanwhile_is_released(self):
        self.name_five()
        self.assertEqual((self.reds(), self.searching()), (["5"], False))
        # Its search is over, and the base is still asked.
        self.assertEqual(self.ahead["ask"], {"sha": self.base,
                                             "steps": ["slow"]})
        self.go()
        self.assertEqual(self.ahead["ask"]["sha"], self.base)
        self.answer("red")
        lines = self.go()
        self.assertEqual(len(self.said(lines, "SUSPECT-RELEASED #5: red only "
                                              "in slow")), 1, lines)
        self.assertEqual(self.reds(), [])
        self.assertIn("isn't this pull request's", str(self.github.writes))
        self.assertNotIn("5", m.load_json(os.path.join(
            self.state, "handed-back.json"), {}))
        self.assertIn(5, self.ahead_numbers())
        self.assertEqual(self.said(self.go(), "SUSPECT-RELEASED"), [])

    def test_one_named_with_nothing_else_queued_is_released_too(self):
        self.name_five()
        del self.prs[1:]
        self.go()
        self.assertEqual(self.ahead["entries"], [])
        self.assertEqual(self.ahead["ask"]["sha"], self.base)
        self.assertEqual(tpc.pc.merger_says(
            self.state, m.parse_time(self.ahead["at"]),
            self.repo.path)["ask"], self.ahead["ask"])
        self.answer("red")
        self.go()
        self.assertEqual(self.reds(), [])

    def ahead_numbers(self):
        return [e["pr"] for e in self.ahead["entries"]]

    def test_one_named_for_another_step_too_stays_named(self):
        self.name_five("slow", "fast")
        # Its own answer isn't worth a run now.
        self.assertNotIn("ask", self.ahead)
        self.answer("red")
        self.go()
        self.go()
        self.assertEqual(self.reds(), ["5"])

    def test_one_red_at_its_own_head_is_released_too(self):
        head = self.prs[1]["headRefOid"]
        old = "d" * 40
        self.results[head] = {"tree": "own", "ok": False, "base": old,
                              "failed": ["slow"]}
        self.go()
        self.assertEqual(self.reds(), ["6"])
        tried = m.load_json(os.path.join(
            self.state, m.RED_SUSPECT_FILE), {})["6"]["tried"]
        self.assertEqual(tried, {"asked": True, "base": self.base,
                                 "failed": ["slow"], "on": old})
        self.answer("red")
        self.assertEqual(len(self.said(self.go(), "SUSPECT-RELEASED #6")), 1)

    def test_one_red_where_the_default_branch_ran_green_stays_named(self):
        tried = {"asked": True, "base": self.base, "failed": ["slow"]}
        self.answer("red")
        old = "e" * 40
        for on, said in ((old, ["5"]), ("f" * 40, []), (None, [])):
            self.results[old] = {"main": True, "ok": True, "failed": [],
                                 "scoped": {"slow": "ran: changes x"}}
            reds = {"5": {"head": "h", "reason": "r",
                          "tried": dict(tried, on=on)}}
            m.release_named(self.state, reds, self.prs, self.checks, None,
                            {}, False, self.lines.append)
            self.assertEqual(sorted(reds), said, on)

    def test_one_waiting_for_its_rerun_is_released_without_a_word(self):
        self.answer("red")
        reds = {"5": {"head": "h", "reason": "r", "rerun": {"asked": LATE},
                      "tried": {"asked": True, "base": self.base,
                                "failed": ["slow"], "on": self.base}}}
        # No GitHub to write to.
        self.assertEqual(m.release_named(
            self.state, reds, self.prs, self.checks, None, {}, True,
            self.lines.append), [5])
        self.assertEqual(self.reds(), [])

    def test_a_dry_run_releases_nobody_for_good(self):
        self.name_five()
        self.answer("red")
        before = self.reds()
        self.tick(self.prs, conclusions=(None,), check_state=self.checks,
                  minutes=9)
        self.assertEqual(self.reds(), before)

    def test_a_step_the_base_passed_asks_nothing(self):
        for how in ({"failed": ("slow", "fast")}, {"failed": ("fast",)},
                    {"base": {"scoped": {"slow": "ran: changes x"}}},
                    {"base": {"main": False}}, {"failed": ("slow",),
                                                "on": False}):
            with self.subTest(how=how):
                self.fresh()
                self.start(**how)
                self.assertTrue(self.searching())
                self.assertNotIn("ask", self.ahead)
                self.assertEqual(self.said(self.lines, "BASE-ASKED"), [])

    def test_a_step_the_base_failed_itself_may_be_among_them(self):
        self.fresh()
        self.start(failed=("slow", "fast"),
                   base={"ok": False, "failed": ["fast"]})
        self.assertEqual(self.ahead["ask"]["steps"], ["slow"])
        self.answer("red")
        self.go()
        self.assertFalse(self.searching())

    def test_red_in_one_of_two_goes_on(self):
        self.fresh()
        self.start(failed=("slow", "wide"), base={"scoped": {
            "slow": m.OUT_OF_SCOPE, "wide": m.OUT_OF_SCOPE}})
        self.assertEqual(self.ahead["ask"]["steps"], ["slow", "wide"])
        self.answer("red")
        self.answer("green", step="wide")
        self.go()
        self.assertTrue(self.searching())
        self.assertNotIn("ask", self.ahead)

    def test_a_suspect_red_in_one_more_step_than_the_base_stays(self):
        # Red in all of them, not in one.
        self.answer("red")
        tried = {"base": self.base, "failed": ["slow", "fast"]}
        self.assertFalse(m.base_is_red(self.checks, dict(tried, asked=True)))
        tried["failed"] = ["slow"]
        self.assertTrue(m.base_is_red(self.checks, dict(tried, asked=True)))
        # Nor by a red nobody asked for, which judges as before.
        self.assertFalse(m.base_is_red(self.checks, tried))
        self.assertFalse(m.base_is_red(self.checks, None))

    def test_a_green_verdict_is_red_in_nothing(self):
        state = {"results": {"a": {"main": True, "ok": True,
                                   "failed": ["slow"]}}}
        self.assertEqual(m.main_broken(state, "a"), set())

    def test_one_named_by_a_search_that_asked_nothing_has_no_mark(self):
        self.fresh()
        self.start(failed=("slow", "fast"))
        self.name_five()
        self.assertEqual(self.reds(), ["5"])
        self.assertNotIn("tried", m.load_json(os.path.join(
            self.state, m.RED_SUSPECT_FILE), {})["5"])

    def test_without_the_switch_nothing_is_kept(self):
        self.fresh()
        self.start(on=False)
        self.assertNotIn("tried", m.load_suspects(self.state))
        # Nor is what a run before it was turned off left behind.
        path = os.path.join(self.state, m.RED_SUSPECT_FILE)
        self.name_five()
        reds = m.load_json(path, {})
        reds["5"]["tried"] = {"asked": True, "base": self.base,
                              "failed": ["slow"], "on": self.base}
        m.save_json(path, reds)
        self.go()
        self.assertNotIn("ask", self.ahead)

    def test_a_base_judged_only_after_the_search_began_is_asked(self):
        own = self.results.pop(self.base)
        self.go()
        self.assertNotIn("ask", self.ahead)
        self.results[self.base] = own
        self.go()
        self.assertEqual(self.ahead["ask"]["sha"], self.base)

    def test_red_on_the_old_base_ends_it_when_main_has_moved(self):
        # A later head green in the step: the trains are cut on it, and
        # the default branch isn't red.
        for later, ok in (("ran: changes x", True), (m.OUT_OF_SCOPE, False)):
            with self.subTest(ok=ok):
                self.fresh()
                self.start()
                self.advance_main("m2.txt", "x\n")
                tip = self.repo.main_tip()
                self.results[tip] = {
                    "tree": "tip", "ok": ok, "main": True,
                    "failed": [] if ok else ["slow"],
                    "scoped": {"slow": later}}
                self.go()
                self.assertEqual(self.ahead["ask"]["sha"], self.base)
                self.answer("red")
                self.go()
                self.assertFalse(self.searching())
                self.assertEqual(self.ahead["base"], tip)
                self.go()
                self.assertFalse(self.searching())

    def keep(self):
        """labels.keep_trains keeps the trains on their base though the
        default branch moves, here by a labelled merge."""
        for patch in (mock.patch.object(m, "KEEP_LABEL", "keep"),
                      mock.patch.object(m, "kept_by_label",
                                        lambda *a: 11009)):
            patch.start()
            self.addCleanup(patch.stop)
        self.advance_main("m2.txt", "x\n")
        tip = self.repo.main_tip()
        self.results[tip] = {"tree": "tip", "ok": True, "main": True,
                             "failed": [], "scoped": {"slow": "ran: x"}}
        return tip

    def test_trains_kept_on_the_old_base_leave_it(self):
        tip = self.keep()
        self.go()
        self.assertEqual(self.ahead["base"], self.base)
        self.answer("red")
        lines = self.go()
        self.assertEqual(len(self.said(lines, "TRAIN-KEEP: %s is red in a "
                                       "step run there" % self.base[:10])), 1)
        for _ in range(2):
            self.assertFalse(self.searching())
            self.assertEqual(self.ahead["base"], tip)
            self.assertEqual(self.said(self.go(), "TRAIN-KEEP"), [])

    def test_a_green_answer_keeps_them(self):
        self.keep()
        self.answer("green")
        self.go()
        self.assertEqual(self.ahead["base"], self.base)
        # With no search either.
        self.name_five()
        lines = self.go()
        self.assertFalse(self.searching())
        self.assertEqual(self.said(lines, "TRAIN-KEEP"), [])
        self.assertEqual(self.ahead["base"], self.base)

    def left(self):
        """A tick in which #8 left a train that is red, its search not
        begun."""
        self.fresh()
        self.start(failed=("slow",))
        os.remove(os.path.join(self.state, m.SUSPECTS_FILE))
        kept = dict(self.ahead["kept_trains"])
        m.save_json(os.path.join(self.state, m.AHEAD_FILE), kept)
        del self.prs[2]

    def test_a_red_train_a_member_left_asks_too(self):
        self.left()
        self.assertEqual(len(self.said(self.go(), "TRAIN-RED")), 1)
        self.assertEqual(self.ahead["ask"], {"sha": self.base,
                                             "steps": ["slow"]})
        self.answer("red")
        self.go()
        self.assertFalse(self.searching())

    def test_one_red_as_its_old_base_starts_no_search(self):
        self.left()
        self.answer("red")
        self.advance_main("m2.txt", "x\n")
        self.assertEqual(self.said(self.go(), "TRAIN-RED"), [])
        self.assertFalse(self.searching())

    def test_a_search_beside_a_bypass_train(self):
        self.fresh()
        self.start(bypass_search=True)
        saved = m.load_suspects(self.state)
        self.assertEqual((saved["base"], saved["tried"]["base"]),
                         (self.base, self.base))
        self.answer("red")
        self.go()
        self.assertFalse(self.searching())

    def test_a_cover_counts_for_nothing(self):
        state = {"results": {"a": {"tree": "t", "failed": ["x"]},
                             "b": {"tree": "t", "failed": ["y"],
                                   "covered": True},
                             "c": {"tree": "u", "failed": ["z"]}}}
        self.assertEqual(m.tried_on(state, "t", "B"),
                         {"base": "B", "failed": ["x"]})
        # Without the names of the steps there is nothing to ask.
        self.assertEqual(m.steps_to_ask(state, {"base": "B",
                                                "failed": []}), [])


if __name__ == "__main__":
    unittest.main()

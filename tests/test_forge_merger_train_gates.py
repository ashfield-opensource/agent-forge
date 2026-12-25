"""forge-merger: the `merge.gate` tools are asked about every member of a
train before it merges."""
import datetime
import os
import subprocess
import unittest
from unittest import mock

from tests import test_forge_merger as tfm

m = tfm.m
START = datetime.datetime(2026, 10, 7, 12, 0, 0,
                          tzinfo=datetime.timezone.utc)


class TrainGates(tfm.RepoCase):

    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.tmp.name, "state")
        os.makedirs(self.state)
        self.addCleanup(m.configure, tfm.project())
        self.repo.publish_pr(5, self.approved)
        self.refuses = {}
        self.asked = []
        self.minute = 0
        for name, value in (("RESOLVE_IDENTITY", ("Merger", "m@x")),
                            ("CI_WORKFLOW", "")):
            patch = mock.patch.object(m, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def configure(self, gate=("closing-keywords", "--pr", "{pr}", "--range",
                              "{base}..{head}", "--below", "{below}"),
                  merge=None, **ahead):
        m.configure(tfm.project(
            gate=[list(gate)], stacks={}, ci_workflow="", **dict(
                merge or {}, test_ahead=dict(
                    {"batch": 8, "depth": 1, "trains": "live",
                     "train_merge": True}, **ahead))))

    def pr(self, number, on="origin/main", base="main", body=""):
        """An approved pull request changing a file of its own."""
        self.repo.branch("own%d" % number, on)
        sha = self.repo.commit("f%d.txt" % number, "own\n", "own")
        self.repo.publish_pr(number, sha)
        self.repo.branch("feature", "feature")
        return tfm.pr(number, tfm.T1, head=sha, base=base, body=body,
                      reviews=[tfm.review(tfm.REVIEWER, oid=sha)])

    def five(self):
        return tfm.pr(5, head=self.approved, reviews=[
            tfm.review(tfm.REVIEWER, oid=self.approved)])

    def run_tools(self, args, cwd=None, env=None):
        if os.path.basename(args[0]) == "closing-keywords":
            number = int(args[args.index("--pr") + 1])
            span = args[args.index("--range") + 1]
            self.asked.append((number, tfm.run_git(
                self.repo.path, "rev-list", span).split(), tuple(
                    args[args.index("--below") + 1:])))
            code = self.refuses.get(number, 0)
            return subprocess.CompletedProcess(
                args, code, "not #%d" % number if code else "", "")
        if "push" in args:
            args = [self.repo.origin if a.startswith("https://github.com/")
                    else a for a in args]
        return m.sh(args, cwd, env)

    def tick(self, prs, check_state=None):
        """The next minute's tick; nobody's own check has finished."""
        table = dict(tfm.answers((None,), prs=prs), **{
            tfm.SLUG + "/pulls/%d" % p["number"]: {"merged": True}
            for p in prs})
        self.github = tfm.FakeGitHub(table)
        self.lines = []
        now = START + datetime.timedelta(minutes=self.minute)
        self.minute += 1
        self.asked = []
        return m.tick(self.repo.path, self.state, self.github,
                      self.run_tools, self.lines.append, now=lambda: now,
                      live=True, check_state=check_state)

    def green(self, prs):
        """`prs` board a train, whose top goes green: the tick after it,
        with `refuses` as it is by then."""
        self.advance_main("moved%d.txt" % self.minute)
        refuses, self.refuses = self.refuses, {}
        record = self.tick(prs)
        self.assertEqual(record["ahead"], [p["number"] for p in prs])
        self.refuses = refuses
        top = m.load_json(os.path.join(self.state, m.AHEAD_FILE),
                          {})["entries"][-1]
        self.check = {"results": {top["sha"]: {"tree": top["tree"],
                                               "ok": True}}}
        return self.tick(prs, self.check)

    def did(self, record):
        return [(d["pr"], d["action"], d.get("result"))
                for d in record["decisions"]]

    def test_every_member_is_asked_when_its_train_merges(self):
        # More of them than `depth`, the number asked before a train is
        # cut; and asked again, though they were asked then.
        self.configure()
        prs = [self.five()] + [self.pr(n) for n in (6, 7, 8)]
        record = self.green(prs)
        self.assertEqual(self.did(record), [
            (n, "MERGE", "done") for n in (5, 6, 7, 8)])
        self.assertEqual([a[0] for a in self.asked], [5, 6, 7, 8])
        # Each is judged by its own commits alone, where it lands.
        self.assertEqual([a[1] for a in self.asked],
                         [[p["headRefOid"]] for p in prs])
        self.assertEqual({a[2] for a in self.asked}, {()})

    def test_the_members_below_a_refused_one_merge_without_it(self):
        self.configure()
        prs = [self.five()] + [self.pr(n) for n in (6, 7, 8)]
        self.refuses = {7: 1}
        record = self.green(prs)
        self.assertEqual(self.did(record), [
            (7, "HAND-BACK", "done"), (5, "MERGE", "done"),
            (6, "MERGE", "done")])
        self.assertIn("TRAIN-GATE #5..#8: #7 closing-keywords exited 1: "
                      "not #7; #5..#6 merge without it", self.lines)
        self.assertTrue(any(line.startswith("TRAIN-MERGE #5..#6: merged 2")
                            for line in self.lines), self.lines)
        # Its status names the top that tested it, which held them all.
        self.assertEqual([w[2]["description"][:49] for w in
                          self.github.writes if "/statuses/" in w[1]],
                         ["green: the Merger's train #5..#6, under a top tes"])
        # Told once, and in no train at that head.
        record = self.tick(prs[2:])
        self.assertEqual(record["ahead"], [8])
        self.assertEqual(self.did(record)[0],
                         (7, "HAND-BACK", "already said"))

    def test_a_refused_first_member_holds_nobody_back(self):
        # Behind main, it would wait for its train's top, head the next
        # train, and be refused there, for good.
        self.configure()
        prs = [self.five(), self.pr(6), self.pr(7)]
        self.refuses = {5: 1}
        record = self.green(prs)
        self.assertEqual([d for d in self.did(record) if d[0] == 5],
                         [(5, "HAND-BACK", "done")])
        self.assertEqual([a[0] for a in self.asked].count(5), 1)
        self.assertFalse([d for d in record["decisions"]
                          if d["action"] in ("MERGE", "UPDATE")])
        self.assertIn("TRAIN-GATE #5..#7: #5 closing-keywords exited 1: "
                      "not #5; none merges this tick", self.lines)
        self.assertEqual(record["ahead"], [6, 7])
        top = m.load_json(os.path.join(self.state, m.AHEAD_FILE),
                          {})["entries"][-1]
        record = self.tick(prs, {"results": {top["sha"]: {
            "tree": top["tree"], "ok": True}}})
        self.assertEqual(self.did(record), [
            (6, "MERGE", "done"), (7, "MERGE", "done")])
        # Alone, it is still not updated, nor told again.
        record = self.tick(prs[:1])
        self.assertEqual(self.did(record), [(5, "HAND-BACK",
                                             "already said")])
        self.assertEqual(self.github.writes, [])
        # The tool takes it now, at the same head: it goes on.
        self.refuses = {}
        record = self.tick(prs[:1])
        self.assertEqual(record["ahead"], [5])

    def test_a_refusal_for_now_is_held_and_asked_again(self):
        self.configure()
        prs = [self.five(), self.pr(6)]
        self.refuses = {5: m.GATE_RETRY_EXIT}
        record = self.green(prs)
        self.assertEqual(self.did(record)[0],
                         (5, "HAND-BACK", "held for now (1 of 2)"))
        self.assertEqual(record["ahead"], [6])
        self.assertEqual(self.github.writes, [])
        # Not asked again, nor counted, before it is due.
        record = self.tick(prs[:1])
        self.assertEqual(self.did(record), [(5, "HAND-BACK",
                                             "held for now")])
        self.assertEqual(self.asked, [])
        self.minute += 5
        self.refuses = {}
        record = self.tick(prs[:1])
        self.assertEqual(record["ahead"], [5])

    def test_a_stacks_layer_is_asked_too(self):
        for refuses in ({}, {6: 1}):
            with self.subTest(refuses=refuses):
                self.state = os.path.join(self.tmp.name, "s%d" % len(refuses))
                os.makedirs(self.state)
                self.configure(stacks=True, layers_need_own_green=False)
                layer = self.pr(6, on=self.approved, base="b5")
                self.refuses = refuses
                record = self.green([self.five(), layer])
                # Its base's commits aren't its own.
                self.assertEqual(self.asked, [
                    (5, [self.approved], ()),
                    (6, [layer["headRefOid"]], ())])
                self.assertEqual(self.did(record), [
                    (6, "HAND-BACK", "done"), (5, "MERGE", "done")]
                    if refuses else [
                    (5, "MERGE", "done"), (6, "MERGE", "done")])

    def test_a_layer_that_boarded_on_its_own_green_is_asked_too(self):
        # layers_need_own_green true, the default (#940).
        for refuses in ({}, {6: 1}):
            with self.subTest(refuses=refuses):
                self.state = os.path.join(self.tmp.name, "g%d" % len(refuses))
                os.makedirs(self.state)
                self.configure(stacks=True, merge={"own_head_green": True})
                layer = self.pr(6, on=self.approved, base="b5")
                m.save_greens(self.state, {
                    self.approved: "success",
                    layer["headRefOid"]: "success"})
                self.refuses = refuses
                record = self.green([self.five(), layer])
                self.assertEqual([a[0] for a in self.asked], [5, 6])
                self.assertEqual(self.did(record), [
                    (6, "HAND-BACK", "done"), (5, "MERGE", "done")]
                    if refuses else [
                    (5, "MERGE", "done"), (6, "MERGE", "done")])

    def test_one_behind_its_blocker_merges_with_it_and_is_asked(self):
        # merge.test_ahead.blocked_by.
        for refuses in ({}, {6: 1}):
            with self.subTest(refuses=refuses):
                self.state = os.path.join(self.tmp.name, "b%d" % len(refuses))
                os.makedirs(self.state)
                self.configure(blocked_by=True)
                self.refuses = refuses
                record = self.green([self.five(), self.pr(
                    6, body="Blocked-by: #5")])
                self.assertEqual(record["held"], {"6": "Blocked-by: #5"})
                self.assertEqual([a[0] for a in self.asked], [5, 6])
                self.assertEqual(self.did(record), [
                    (6, "HAND-BACK", "done"), (5, "MERGE", "done")]
                    if refuses else [
                    (5, "MERGE", "done"), (6, "MERGE", "done")])

    def test_the_base_a_member_lands_on_and_the_layer_below(self):
        self.configure()
        prs = [self.five(), self.pr(6), self.pr(7)]
        self.advance_main("moved.txt")
        self.tick(prs)
        entries = m.load_json(os.path.join(self.state, m.AHEAD_FILE),
                              {})["entries"]
        tip, seen = self.repo.main_tip(), []

        def run(args, cwd=None, env=None):
            if os.path.basename(args[0]) == "closing-keywords":
                base = args[args.index("--range") + 1].split("..")[0]
                seen.append((base, tfm.run_git(
                    self.repo.path, "rev-parse", base + "^{tree}")))
            return self.run_tools(args, cwd, env)
        self.asked = []
        # #6 is a layer whose base, #4, merged before this train.
        self.assertIsNone(m.refused_in_train(
            self.repo.path, entries, prs, tip, {}, run,
            {6: (4, "a" * 40)}))
        self.assertEqual(seen[0][0], tip)
        # What a tool reads at the base is what the members below leave.
        self.assertEqual([tree for _, tree in seen[1:]],
                         [e["tree"] for e in entries[:2]])
        self.assertEqual([(a[0], a[2]) for a in self.asked],
                         [(5, ()), (6, ("4",)), (7, ())])

    def test_the_train_past_a_search_is_asked_too(self):
        # merge.test_ahead.bypass_search.
        self.configure(batch=2, batches=2, bypass_search=True)
        prs = [self.five(), self.pr(6)]
        self.tick(prs)
        top = m.load_json(os.path.join(self.state, m.AHEAD_FILE),
                          {})["entries"][1]
        check = {"results": {top["sha"]: {"tree": top["tree"], "ok": False}}}
        self.tick(prs, check)
        prs.append(self.pr(8))
        self.tick(prs, check)
        entry = m.load_json(os.path.join(self.state, m.AHEAD_FILE),
                            {})["bypass"]["entries"][0]
        check["results"][entry["sha"]] = {"tree": entry["tree"], "ok": True}
        self.refuses = {8: 1}
        record = self.tick(prs, check)
        self.assertIn((8, "HAND-BACK", "done"), self.did(record))
        self.assertNotIn((8, "MERGE", "done"), self.did(record))
        self.assertFalse([line for line in self.lines
                          if line.startswith("TRAIN-MERGE")], self.lines)

    def test_without_the_commit_it_lands_on_it_doesnt_merge(self):
        self.configure()
        prs = [self.five(), self.pr(6)]
        with mock.patch.object(m, "landing", lambda repo, tip, entries,
                               prs, run: None if entries else tip):
            record = self.green(prs)
        self.assertEqual(self.did(record), [(5, "MERGE", "done")])
        self.assertIn("TRAIN-GATE #5..#6: #6 can't be judged: git could not "
                      "make the commit it lands on; #5..#5 merge without it",
                      self.lines)

    def test_a_train_that_isnt_tried_asks_nothing(self):
        self.configure()
        m.save_json(os.path.join(self.state, m.TRAIN_REVIEW_FILE),
                    {"at": m.iso(START), "why": "x"})
        self.green([self.five(), self.pr(6)])
        self.assertTrue([line for line in self.lines
                         if line.startswith("TRAIN-SKIP")], self.lines)
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()

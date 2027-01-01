"""Tests for forge-pr-check's checks.instances.<name>.own_changes_first
(docs/designs/0068, amendment of 2027-01-01): a head in an instance's
scope only through the layer below it goes last. git is real, in a
temporary directory."""

import datetime
import json
import os
import subprocess
import unittest

from agent_forge import config
from tests.helpers import Repo, example
from tests.test_forge_pr_check import REPO, SHA_A, SHA_B, SHA_C, T0, pc

SHA_D = "d" * 40
MAC = {"context": "mac/build", "steps": [{"name": "m", "run": ["m"]}],
       "pull_requests": {"paths": ["mac/*"], "label": "mac"},
       "own_changes_first": True}


def mac_on(test, **block):
    data = example()
    data["checks"]["instances"] = {"mac": dict(MAC, **block)}
    test.assertEqual(config.check(data), [])
    pc.configure(config.Project(data, None), "mac")
    test.addCleanup(pc.configure, config.Project(example(), None))


def ago(minutes):
    return pc.iso(T0 - datetime.timedelta(minutes=minutes))


def head(pr, sha, ref, base, repo=REPO, draft=False, labels=()):
    """An open_heads tuple."""
    return (pr, sha, repo, draft, "", list(labels), ref, base)


class Configured(unittest.TestCase):

    def problems(self, checks=(), **block):
        data = example()
        data["checks"].update(checks)
        data["checks"]["instances"] = {"mac": dict(MAC, **block)}
        return config.check(data)

    def test_on_in_an_instance_only(self):
        self.assertFalse(pc.OWN_CHANGES_FIRST)
        mac_on(self)
        self.assertTrue(pc.OWN_CHANGES_FIRST)
        mac_on(self, own_changes_first=False)
        self.assertFalse(pc.OWN_CHANGES_FIRST)

    def test_what_it_needs(self):
        where = "checks.instances.mac.own_changes_first"
        self.assertEqual(self.problems(own_changes_first="yes"),
                         [where + " must be true or false"])
        self.assertEqual(self.problems(pull_requests={"label": "mac"}), [
            where + " needs checks.instances.mac.pull_requests.paths: they "
            "are what a head's own changes are compared with"])
        self.assertIn(where + ": not with tier \"train\", where a head runs "
                      "only on request", self.problems(tier="train"))
        self.assertEqual(self.problems({"own_changes_first": True}), [
            "checks.own_changes_first: only an instance may set it, since "
            "checks.context runs every head, whatever it changes"])
        self.assertEqual(self.problems(
            {"own_changes_first": False}, own_changes_first=False,
            pull_requests={"label": "mac"}), [])


class Borrowed(unittest.TestCase):
    """Which heads are borrowed, by git's answer."""

    def setUp(self):
        mac_on(self)
        r = Repo(self)
        self.repo = os.path.join(r.dir, "repo")
        r.git(r.dir, "init", "-q", "-b", "main", self.repo)
        self.git = lambda *args: r.git(self.repo, *args).stdout.strip()
        self.git("config", "user.name", "T")
        self.git("config", "user.email", "t@example.org")
        self.asked, self.seen = [], {"waiting": {}, "results": {}}
        self.main = self.commit("main", "a")
        self.low = self.commit("low", "mac/low", on="main")
        self.up = self.commit("up", "b", on="low")

    def commit(self, branch, path, on=None):
        if on is not None:
            self.git("checkout", "-q", "-B", branch, on)
        elif branch != "main":
            self.git("checkout", "-q", branch)
        full = os.path.join(self.repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "a") as handle:
            handle.write("x\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", branch + " " + path)
        if branch == "main":
            self.git("update-ref", "refs/remotes/origin/main", "main")
        return self.git("rev-parse", "HEAD")

    def run_git(self, args, **kw):
        self.asked.append(args[3:])
        return subprocess.run(args, capture_output=True, text=True)

    def found(self, *every, heads=None, checkout=True):
        got = pc.borrowed_heads(
            list(every), list(every if heads is None else heads), self.seen,
            self.repo if checkout else None, self.run_git)
        self.seen["waiting"] = {sha: {"own_changes": said}
                                for sha, said in got.items()}
        return {sha: said["borrowed"] for sha, said in got.items()}

    def stack(self, **upper):
        return (head(1, self.low, "low", "main"),
                head(2, self.up, "up", "low", **upper))

    def test_a_layer_with_no_change_of_its_own_to_the_paths(self):
        self.assertEqual(self.found(*self.stack()), {self.up: True})

    def test_one_that_changes_them_isnt(self):
        self.up = self.commit("up", "mac/up")
        self.assertEqual(self.found(*self.stack()), {self.up: False})

    def test_nor_one_that_changes_the_lower_ones_file(self):
        self.up = self.commit("up", "mac/low")
        self.assertEqual(self.found(*self.stack()), {self.up: False})

    def test_what_it_merged_from_the_default_branch_isnt_its_own(self):
        self.git("checkout", "-q", "main")
        self.commit("main", "mac/main")
        self.git("checkout", "-q", "up")
        self.git("merge", "-q", "-m", "main", "main")
        self.up = self.git("rev-parse", "HEAD")
        self.assertEqual(self.found(*self.stack()), {self.up: True})

    def test_what_an_older_lower_head_had_isnt_its_own(self):
        """The layer below has been pushed to since."""
        self.low = self.commit("low", "mac/more")
        self.assertEqual(self.found(*self.stack()), {self.up: True})

    def test_a_third_layer(self):
        top = self.commit("top", "c", on="up")
        self.up = self.commit("up", "d")
        self.assertEqual(self.found(
            *self.stack(), head(3, top, "top", "up")),
            {self.up: True, top: True})

    def test_one_with_the_label_isnt(self):
        self.assertEqual(self.found(*self.stack(labels=["mac"])), {})
        self.assertEqual(self.found(*self.stack(labels=["other"])),
                         {self.up: True})

    def test_it_must_hold_for_every_pull_request_of_the_commit(self):
        stack = self.stack()
        again = head(3, self.up, "up-2", "low")
        self.assertEqual(self.found(*stack, again), {self.up: True})
        for other in (head(3, self.up, "up-2", "main"),
                      head(3, self.up, "up-2", "main", draft=True),
                      head(3, self.up, "up-2", "low", labels=["mac"])):
            self.assertEqual(self.found(*stack, other, heads=stack), {})
        # Based on two layers, with a change of its own over one.
        side = self.commit("side", "e", on="main")
        self.assertEqual(self.found(
            *stack, again[:7] + ("side",), head(4, side, "side", "main")),
            {self.up: False})

    def test_the_layer_below_counts_in_scope_or_not_and_as_a_draft(self):
        low, up = self.stack()
        self.assertEqual(self.found(low[:3] + (True,) + low[4:], up,
                                    heads=[up]), {self.up: True})

    def test_a_base_that_is_no_open_pull_requests_branch(self):
        low, up = self.stack()
        self.assertEqual(self.found(up), {})
        self.assertEqual(self.found(
            head(1, self.low, "low", "main", repo="someone/widget"), up), {})
        # Nor its own.
        self.assertEqual(self.found(head(2, self.up, "up", "up")), {})

    def test_when_git_cant_say_nothing_is(self):
        low, up = self.stack()
        self.assertEqual(self.found(head(1, SHA_A, "low", "main"), up), {})
        self.assertEqual(self.found(low, head(2, SHA_A, "up", "low")), {})
        self.assertEqual(self.found(low, up, checkout=False), {})

    def test_nor_over_a_lower_head_with_no_history_in_common(self):
        alone = self.git("commit-tree", "-m", "alone", self.low + "^{tree}")
        self.assertEqual(self.found(head(1, alone, "low", "main"),
                                    self.stack()[1]), {})

    def test_a_lower_head_the_checkout_lacks_is_fetched(self):
        real, lacks = self.run_git, [True]

        def run(args, **kw):
            if "fetch" in args:
                lacks.clear()
                self.assertIn("refs/pull/1/head", args)
                return subprocess.CompletedProcess(args, 0, "", "")
            if lacks and any(self.low in arg for arg in args):
                return subprocess.CompletedProcess(args, 128, "", "")
            return real(args, **kw)
        self.run_git = run
        self.assertEqual(self.found(*self.stack()), {self.up: True})
        self.assertEqual(lacks, [])

    def test_a_judged_one_and_a_draft_arent_asked_about(self):
        self.assertEqual(self.found(*self.stack(draft=True)), {})
        self.seen["results"][self.up] = {}
        self.assertEqual(self.found(*self.stack()), {})
        self.assertFalse([a for a in self.asked if a[0] == "diff"])

    def test_an_answer_is_kept_until_what_it_rests_on_changes(self):
        def diffs():
            count = len([a for a in self.asked if a[0] == "diff"])
            del self.asked[:]
            return count
        self.found(*self.stack())
        self.assertTrue(diffs())
        self.assertEqual(self.found(*self.stack()), {self.up: True})
        self.assertFalse(diffs())
        # The layer below moves.
        self.low = self.commit("low", "f")
        self.found(*self.stack())
        self.assertTrue(diffs())
        # The default branch does.
        self.git("checkout", "-q", "main")
        self.commit("main", "g")
        self.found(*self.stack())
        self.assertTrue(diffs())
        # The paths do.
        mac_on(self, pull_requests={"paths": ["b"]})
        self.assertEqual(self.found(*self.stack()), {self.up: False})
        # Without the default branch's tip nothing is kept.
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.assertEqual(self.found(*self.stack()), {})

    def test_off_nothing_is_asked(self):
        mac_on(self, own_changes_first=False)
        self.assertEqual(self.found(*self.stack()), {})
        self.assertEqual(self.asked, [])

    def test_through_a_whole_tick(self):
        """One slot, and the layer has waited longest."""
        own = self.commit("own", "mac/own", on="main")
        rows = "".join("%d\t%s\t%s\tfalse\t\t[]\t%s\t%s\n" % (
            pr, sha, REPO, ref, base) for pr, sha, ref, base in (
                (1, self.low, "low", "main"), (2, self.up, "up", "low"),
                (3, own, "own", "main")))
        started = []

        def tick(state_dir):
            os.makedirs(state_dir)
            pc.save(state_dir, {
                "refused": {},
                "results": {self.low: {"pr": 1, "verdict": "green",
                                       "finished": ago(5)}},
                "waiting": {self.up: {"pr": 2, "since": ago(90),
                                      "queued": ago(90)}}})
            pc.tick(state_dir, "tok", lambda args, **kw: (
                self.run_git(args) if args[0] == "git"
                else subprocess.CompletedProcess(args, 0, rows, "")),
                lambda *a: started.append(a[1:3]), lambda line: None,
                when=T0, slots=1, checkout=self.repo)
            return pc.load(state_dir)["waiting"][self.up]
        entry = tick(os.path.join(self.repo, ".git", "on"))
        self.assertEqual(started, [(own, 3)])
        self.assertIs(entry["own_changes"]["borrowed"], True)
        mac_on(self, own_changes_first=False)
        entry = tick(os.path.join(self.repo, ".git", "off"))
        self.assertEqual(started[1:], [(self.up, 2)])
        self.assertNotIn("own_changes", entry)


class Order(unittest.TestCase):

    def pick(self, entries, **how):
        """The heads in the order they would start."""
        state = {"waiting": {}, "results": {}}
        for sha, entry in entries.items():
            said = {"own_changes": {"key": "k", "borrowed": True}} \
                if entry.pop("lent", False) else {}
            state["waiting"][sha] = dict(
                {"pr": ord(sha[0]) - 96, "since": ago(10)}, **said, **entry)
        got = []
        while True:
            pick = pc.next_head(state, got, when=T0, **how)
            if pick is None:
                return "".join(sha[0] for sha in got)
            got.append(pick[0])

    def test_it_goes_last_however_long_it_waited(self):
        self.assertEqual(self.pick({
            SHA_A: {"lent": True, "since": ago(900)},
            SHA_B: {}, SHA_C: {"since": ago(5)}}), "bca")

    def test_one_with_a_change_of_its_own_keeps_its_place(self):
        self.assertEqual(self.pick({
            SHA_A: {"since": ago(900), "own_changes": {
                "key": "k", "borrowed": False}}, SHA_B: {}}), "ab")

    def test_behind_every_other_kind(self):
        mac_on(self, approved_first=True, max_wait_minutes=60)
        self.assertEqual(self.pick({
            SHA_A: {"lent": True, "since": ago(900), "approved": True},
            SHA_B: {"since": ago(1)},
            SHA_C: {"since": ago(90)},
            SHA_D: {"approved": True}}, first_pr=1), "dcba")

    def test_one_that_failed_to_prepare_goes_first_too(self):
        self.assertEqual(self.pick({
            SHA_A: {"lent": True}, SHA_B: {"errors": 1}}), "ba")

    def test_an_urgent_one_keeps_its_place(self):
        self.assertEqual(self.pick({
            SHA_A: {"lent": True, "urgent": True}, SHA_B: {}}), "ab")

    def test_the_default_branchs_keep_theirs(self):
        entries = {SHA_A: {"lent": True}, SHA_B: {
            "main": True, "pr": 0, "since": ago(1)}}
        # Not due: behind every pull request's, this one too.
        self.assertEqual(self.pick(dict(entries)), "ab")
        entries = {SHA_A: {"lent": True}, SHA_B: {
            "main": True, "pr": 0, "since": ago(900)}, SHA_C: {}}
        self.assertEqual(self.pick(entries), "bca")

    def test_alone_they_go_as_ever(self):
        self.assertEqual(self.pick({
            SHA_A: {"lent": True, "since": ago(1)},
            SHA_B: {"lent": True}}), "ba")

    def test_the_fast_lane_too(self):
        lent = {"own_changes": {"borrowed": True}}
        state = {"results": {}, "waiting": {
            SHA_A: dict(lent, pr=1, since=ago(90)),
            SHA_B: {"pr": 2, "since": ago(1)}}}
        cheap = {SHA_A: 5, SHA_B: 5}
        self.assertEqual(pc.lane_head(state, cheap, (), T0), (SHA_B, 2))
        self.assertEqual(pc.lane_head(state, cheap, (SHA_B,), T0),
                         (SHA_A, 1))
        # And a cheap one of its own goes before it in a full slot.
        self.assertEqual(pc.next_head(state, when=T0, cheap={SHA_B: 5}),
                         (SHA_B, 2))

    def test_a_waiting_head_carries_its_answer_while_there_is_one(self):
        state = {"waiting": {}, "results": {}, "refused": {}}
        said = {"key": "k", "borrowed": True}
        heads = [head(1, SHA_A, "low", "main"), head(2, SHA_B, "up", "low")]
        pc.note_heads(state, heads, T0, None, owned={SHA_B: said})
        self.assertEqual([state["waiting"][s].get("own_changes")
                          for s in (SHA_A, SHA_B)], [None, said])
        json.dumps(state)
        pc.note_heads(state, heads, T0, None, owned={})
        self.assertNotIn("own_changes", state["waiting"][SHA_B])


if __name__ == "__main__":
    unittest.main()

"""agent_forge.paths: a pull request's paths, read the same way by
forge-merger and forge-pr-check."""
import errno
import json
import itertools
import os
import random
import subprocess
import tempfile
import unittest
from unittest import mock

from agent_forge import paths, trace
from tests import test_forge_merger as tfm
from tests import test_forge_pr_check as tpc

m, pc, run_git = tfm.m, tpc.pc, tfm.run_git
RANDOM_SEED, RANDOM_CASES = 80, 40


class Unquoted(unittest.TestCase):

    def test_gits_quoting_is_undone(self):
        for quoted, name in (('a b.txt', 'a b.txt'),
                             ('"a/\\303\\251"', "a/\u00e9"),
                             ('"a\\nb"', "a\nb"), ('"a\\"b\\\\c"', 'a"b\\c'),
                             ('"\u00e9\\t"', "\u00e9\t"), ('"', '"')):
            self.assertEqual(paths.unquoted(quoted), name)

    def test_a_traced_change_is_read_by_its_real_name(self):
        # Quoted, it matched nothing a step read, and the step was
        # skipped.
        changed, touched = trace.changes('M\t"a/\\303\\251"\nA\tb c\n')
        self.assertEqual((changed, touched), ({"a/\u00e9", "b c"}, {"b c"}))
        record = {"reads": {"test": ["a/\u00e9"]}}
        self.assertEqual(trace.why_runs("test", record, changed, set()),
                         "a/\u00e9")


class BothTools(tfm.RepoCase):
    """The Merger and the build check list the same paths, on real
    repositories."""

    def both(self, head):
        merger = m.scope_files(self.repo.path, self.repo.main_tip(),
                               tfm.pr(6, tfm.T1, head=head), {})
        checker, _ = pc.git_changed_paths(6, head, self.repo.path)
        self.assertEqual(sorted(merger), checker)
        self.assertEqual(pc.tree_changes(self.repo.path, head,
                                         listing=paths.scope), checker)
        return checker

    def start(self, name, ref="origin/main"):
        self.repo.branch(name, ref)
        os.makedirs(os.path.join(self.repo.path, "mac"), exist_ok=True)

    def test_any_name(self):
        for name in ("mac/\u00e9.txt", "mac/a b.txt", "mac/a\nb.txt",
                     'mac/a"b.txt'):
            self.start("named")
            self.assertEqual(self.both(self.repo.commit(name, "x\n", "n")),
                             [name])

    def test_a_move_counts_by_both_names(self):
        self.start("main")
        self.repo.commit("mac/x.txt", "a line\n" * 30, "x")
        self.repo.push("main")
        self.start("moved")
        run_git(self.repo.path, "mv", "mac/x.txt", "x.txt")
        run_git(self.repo.path, "commit", "-qm", "move")
        self.assertEqual(self.both(run_git(self.repo.path, "rev-parse",
                                           "HEAD")), ["mac/x.txt", "x.txt"])

    def test_undoing_mains_change_after_a_criss_cross(self):
        self.start("crossed")
        first = self.repo.commit("c1.txt", "one\n", "one")
        self.start("main")
        theirs = self.repo.commit("mac/x.txt", "x\n", "on main")
        self.repo.merge(first)
        self.repo.push("main")
        self.start("crossed", "crossed")
        self.repo.merge(theirs)
        run_git(self.repo.path, "rm", "-q", "mac/x.txt")
        run_git(self.repo.path, "commit", "-qm", "undo it")
        head = run_git(self.repo.path, "rev-parse", "HEAD")
        self.assertEqual(len(pc.git_bases(head, self.repo.path)), 2)
        self.assertIn("mac/x.txt", self.both(head))

    def scoped(self, head, state_dir):
        """Whether the build check keeps `head`, scoped to mac/*, in a
        checkout whose fetches of a head get it as `self.fetches` says."""
        with mock.patch.object(pc, "PULL_REQUESTS", (("mac/*",), None)), \
                mock.patch.object(pc, "fetch_head", self.fetch_head), \
                mock.patch.object(pc, "changed_paths",
                                  lambda *a, **k: ["README.md"]):
            kept, _ = pc.in_scope([(6, head, "", False, "", [])], state_dir,
                                  "tok", self.git_run, lambda *a: None,
                                  checkout=self.repo.path)
        return bool(kept)

    def git_run(self, args, *rest, **kw):
        """git, without the heads `self.missing` names."""
        if any(m in a for a in args for m in self.missing):
            return tpc.done(args, 128, "")
        return pc.sh(args, *rest, **kw)

    def fetch_head(self, checkout, pr, sha, *rest, **kw):
        self.fetched += 1
        if self.fetches:
            self.missing.discard(sha)

    def test_a_missing_head_left_out_is_fetched_and_judged_again(self):
        self.start("scoped")
        head = self.repo.commit("mac/x.txt", "x\n", "in scope")
        self.missing, self.fetches, self.fetched = {head}, False, 0
        with tempfile.TemporaryDirectory() as state_dir:
            # The fetch fails, and GitHub's list lacks the path.
            self.assertFalse(self.scoped(head, state_dir))
            self.assertFalse(self.scoped(head, state_dir))
            self.assertEqual(self.fetched, 2)     # asked again each tick
            self.fetches = True
            self.assertTrue(self.scoped(head, state_dir))

    def test_a_head_pruned_before_its_bases_change_is_fetched(self):
        self.start("crossed")
        first = self.repo.commit("c1.txt", "one\n", "one")
        self.start("main")
        theirs = self.repo.commit("mac/x.txt", "x\n", "on main")
        self.repo.push("main")
        self.start("crossed", "crossed")
        self.repo.merge(theirs)
        run_git(self.repo.path, "rm", "-q", "mac/x.txt")
        run_git(self.repo.path, "commit", "-qm", "undo it")
        head = run_git(self.repo.path, "rev-parse", "HEAD")
        self.missing, self.fetches, self.fetched = set(), True, 0
        with tempfile.TemporaryDirectory() as state_dir:
            path = os.path.join(state_dir, pc.SCOPE_FILE)
            with open(path, "w") as handle:       # left out by older bases
                json.dump({head: {"pr": 6, "in": False, "bases": [first],
                                  "tip": first, "globs": pc.globs_key(
                                      ("mac/*",))}}, handle)
            self.missing = {head}
            self.assertTrue(self.scoped(head, state_dir))
            self.assertEqual(self.fetched, 1)

    def test_unrelated_histories_cant_be_listed(self):
        self.start("feature", "feature")
        run_git(self.repo.path, "checkout", "-q", "--orphan", "alone")
        run_git(self.repo.path, "commit", "-qm", "alone", "--allow-empty")
        head = run_git(self.repo.path, "rev-parse", "HEAD")
        self.assertEqual(pc.git_changed_paths(6, head, self.repo.path),
                         (None, None))
        self.assertIsNone(pc.tree_changes(self.repo.path, head))

    def upper_layer(self):
        """designs/0080: the upper layer of a stack, which took in a
        change of main's, once main has merged the layer below."""
        self.start("layer")
        lower = self.repo.commit("lower.txt", "lower\n", "lower")
        self.start("main")
        theirs = self.repo.commit("mac/x.txt", "x\n", "on main")
        self.repo.merge(lower)
        self.repo.push("main")
        self.start("upper", lower)
        self.repo.merge(theirs)
        return self.repo.commit("upper.txt", "upper\n", "upper")

    def test_a_stacks_upper_layer_counts_only_its_own_change(self):
        head = self.upper_layer()
        self.assertEqual(len(pc.git_bases(head, self.repo.path)), 2)
        self.assertEqual(self.both(head), ["upper.txt"])

    def test_an_instance_leaves_the_upper_layer_out(self):
        head = self.upper_layer()
        self.missing, self.fetches, self.fetched = set(), True, 0
        with tempfile.TemporaryDirectory() as state_dir:
            self.assertFalse(self.scoped(head, state_dir))
        for globs, applies in ((("mac/*",), False), (("upper*",), True)):
            self.assertIs(m.in_scope(
                self.repo.path, tfm.pr(6, tfm.T1, head=head),
                self.repo.main_tip(), {}, globs, None), applies)

    def test_a_layer_in_scope_by_the_one_below_is_out_once_that_merged(self):
        """agent-forge #1034: both tools change their answer together."""
        self.start("below")
        lower = self.repo.commit("mac/x.txt", "x\n", "lower")
        self.start("above", lower)
        plain = self.repo.commit("upper.txt", "upper\n", "upper")
        self.start("own", lower)
        own = self.repo.commit("mac/y.txt", "y\n", "upper, in scope")
        self.missing, self.fetches, self.fetched = set(), True, 0

        def asked(head, state_dir):
            merger = m.in_scope(
                self.repo.path, tfm.pr(6, tfm.T1, head=head),
                self.repo.main_tip(), {}, ("mac/*",), None)
            self.assertIs(self.scoped(head, state_dir), merger)
            return merger
        with tempfile.TemporaryDirectory() as one, \
                tempfile.TemporaryDirectory() as two:
            self.assertTrue(asked(plain, one))
            self.assertTrue(asked(own, two))
            self.start("main")
            self.repo.commit("z.txt", "z\n", "on main")
            self.repo.merge(lower)
            self.repo.push("main")
            self.assertFalse(asked(plain, one))
            self.assertTrue(asked(own, two))

    def test_a_step_leaves_the_upper_layer_out(self):
        head = self.upper_layer()
        with mock.patch.object(pc, "SCOPED", {
                "device": (("mac/*",), None), "own": (("upper*",), None)}):
            self.assertEqual(pc.scope_of(self.repo.path, head),
                             {"own": "changes upper.txt"})

    def test_a_second_layer_merging_leaves_it_out_still(self):
        """agent-forge #977: two layers merge one after the other, and
        the head left out with two bases is judged again with three."""
        self.start("one")
        one = self.repo.commit("one.txt", "1\n", "one")
        self.start("main")
        self.repo.commit("mac/x.txt", "x\n", "on main")
        self.repo.push("main")
        self.start("two")
        two = self.repo.commit("two.txt", "2\n", "two")
        self.start("main")
        theirs = self.repo.commit("mac/y.txt", "y\n", "on main again")
        self.repo.push("main")
        self.start("upper", one)
        self.repo.merge(two)
        self.repo.merge(theirs)
        head = self.repo.commit("upper.txt", "upper\n", "upper")
        for count, layer, others in ((2, two, ["one.txt"]), (3, one, [])):
            run_git(self.repo.path, "checkout", "-q", "main")
            self.repo.commit("mac/z.txt", "%d\n" % count, "on main")
            self.repo.merge(layer)
            self.repo.push("main")
            self.assertEqual(len(pc.git_bases(head, self.repo.path)), count)
            self.assertEqual(self.both(head), others + ["upper.txt"])
            self.assertFalse(m.in_scope(
                self.repo.path, tfm.pr(6, tfm.T1, head=head),
                self.repo.main_tip(), {}, ("mac/*",), None))
            with mock.patch.object(pc, "SCOPED",
                                   {"device": (("mac/*",), None)}):
                self.assertEqual(pc.scope_of(self.repo.path, head), {})
        # Without the rule it would count what main changed.
        self.assertIn("mac/y.txt", pc.tree_changes(self.repo.path, head))

    def test_what_else_lists_paths_lists_as_before(self):
        head = self.upper_layer()
        every = ["lower.txt", "mac/x.txt", "upper.txt"]
        pull, cache = tfm.pr(6, tfm.T1, head=head), {}
        # A train cut by files, whichever list its tick asked for first.
        m.scope_files(self.repo.path, self.repo.main_tip(), pull, cache)
        self.assertEqual(sorted(m.changed_files(
            self.repo.path, self.repo.main_tip(), pull, cache)), every)
        # cache_fault_crash; forge-units asks agent_forge.paths.since.
        self.assertEqual(pc.tree_changes(self.repo.path, head), every)


def git_at(path, *config):
    """git in the repository at `path`, as agent_forge.paths asks."""
    def ask(*args):
        return subprocess.run(["git", "-C", path, *config, *args],
                              capture_output=True, text=True)
    return ask


class Scope(unittest.TestCase):
    """designs/0080: agent_forge.paths.scope, on trees made by hand."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_git(tmp.name, "init", "-q", "-b", "main")
        run_git(tmp.name, "config", "user.name", "t")
        run_git(tmp.name, "config", "user.email", "t@example.com")
        self.path, self.git, self.blobs = tmp.name, git_at(tmp.name), {}
        # The same commits, so the same order of their ids, every time.
        dates = mock.patch.dict("os.environ", {
            "GIT_AUTHOR_DATE": "1700000000 +0000",
            "GIT_COMMITTER_DATE": "1700000000 +0000"})
        dates.start()
        self.addCleanup(dates.stop)

    def blob(self, text):
        if text not in self.blobs:
            self.blobs[text] = subprocess.run(
                ["git", "-C", self.path, "hash-object", "-w", "--stdin"],
                input=text, capture_output=True, text=True,
                check=True).stdout.strip()
        return self.blobs[text]

    def commit(self, files, *parents, message="c"):
        """A commit of `files`, {path: text}."""
        run_git(self.path, "read-tree", "--empty")
        if files:
            subprocess.run(
                ["git", "-C", self.path, "update-index", "--add",
                 "--index-info"], input="".join(
                    "100644 %s\t%s\n" % (self.blob(text), name)
                    for name, text in files.items()),
                text=True, check=True)
        args = [a for p in parents for a in ("-p", p)]
        return run_git(self.path, "commit-tree", run_git(
            self.path, "write-tree"), *args, "-m", message)

    def crossed(self, root, *bases, git=None):
        """(since, scope) of a head, the last of `bases`, whose merge
        bases, the others, were each made from `root`, in any order."""
        *bases, head = bases
        top = self.commit(root)
        found = [self.commit(files, top) for files in bases]
        head = self.commit(head, *found)
        git = git or self.git
        got, *others = [(paths.since(git, order, head),
                         paths.scope(git, order, head))
                        for order in itertools.permutations(found)]
        for other in others:
            self.assertEqual(got, other)
        return got

    def test_what_only_one_base_changed_doesnt_count(self):
        root = {"a": "0", "b": "0", "c": "0"}
        self.assertEqual(self.crossed(
            root, dict(root, a="1"), dict(root, b="1"),
            {"a": "1", "b": "1", "c": "1"}), (["a", "b", "c"], ["c"]))

    def test_taking_back_what_one_base_changed_counts(self):
        root = {"a": "0", "b": "0"}
        self.assertEqual(self.crossed(
            root, dict(root, a="1"), dict(root, b="1"),
            {"a": "0", "b": "1"})[1], ["a"])

    def test_a_path_gone_from_either_base_counts(self):
        root = {"a": "0", "b": "0"}
        self.assertEqual(self.crossed(
            root, {"b": "0"}, dict(root, b="1"), {"b": "1"}),
            (["a", "b"], ["a"]))

    def test_a_path_the_head_shares_with_both_bases_never_counts(self):
        # Gone from both: `since` doesn't list it, so neither does this.
        self.assertEqual(self.crossed(
            {"a": "0", "b": "0"}, {"b": "1"}, {"b": "0", "c": "1"},
            {"b": "1", "c": "1"}), (["b", "c"], []))

    def test_bases_that_conflict_count_as_before(self):
        root = {"a": "0", "b": "0"}
        every, scope = self.crossed(root, dict(root, a="1"),
                                    {"a": "2", "b": "1"},
                                    {"a": "1", "b": "1"})
        self.assertEqual((every, scope), (["a", "b"], ["a", "b"]))

    def test_a_host_that_moves_files_with_their_directory(self):
        text = "a line\n" * 20
        old = {"old/%d" % i: text + str(i) for i in range(4)}
        moved = {"new/%d" % i: text + str(i) for i in range(4)}
        for value in ("true", "conflict", "false"):
            ask = git_at(self.path, "-c", "merge.directoryRenames=" + value)
            _, scope = self.crossed(
                old, moved, dict(old, **{"old/more": "more\n"}),
                dict(moved, **{"new/more": "more\n"}), git=ask)
            self.assertIn("old/more", scope, value)

    def test_one_base_or_none(self):
        root = {"a": "0", "b": "0"}
        base = self.commit(root)
        head = self.commit(dict(root, a="1"), base)
        self.assertEqual(paths.scope(self.git, [base], head), ["a"])
        self.assertIsNone(paths.scope(self.git, None, head))

    def test_bases_without_one_common_ancestor_count_as_before(self):
        root = {"a": "0", "b": "0"}
        one, two = dict(root, a="1"), dict(root, b="1")
        top = self.commit(root)
        alone = [self.commit(one), self.commit(two)]
        first = [self.commit(one, top), self.commit(two, top)]
        crossed = [self.commit(one, *first), self.commit(two, *first)]
        # Each of `crossed` took back what one of `first` changed, so
        # merged they give the root's files, as the last head has them.
        for found, files in ((alone, {"a": "1", "b": "1"}),
                             (crossed, {"a": "1", "b": "1"}),
                             (crossed, root)):
            head = self.commit(files, *found)
            self.assertEqual(paths.scope(self.git, found, head), ["a", "b"])

    def test_as_before_when_git_cant_say(self):
        root = {"a": "0", "b": "0"}
        for fails, code in (("merge-base", 128), ("merge-tree", 1),
                            ("merge-tree", 128), ("--diff-filter=D", 128)):
            def ask(*args):
                got = self.git(*args)
                if fails in args:       # its output isn't to be used
                    got.returncode = code
                return got
            self.assertEqual(self.crossed(
                root, dict(root, a="1"), dict(root, b="1"),
                {"a": "1", "b": "1"}, git=ask)[1], ["a", "b"],
                (fails, code))

    def test_as_before_when_the_merged_tree_cant_be_compared(self):
        def ask(*args):
            if "merge-tree" in args:
                return subprocess.CompletedProcess(args, 0, "0" * 40, "")
            return self.git(*args)
        root = {"a": "0", "b": "0"}
        self.assertEqual(self.crossed(
            root, dict(root, a="1"), dict(root, b="1"),
            {"a": "1", "b": "1"}, git=ask)[1], ["a", "b"])

    def test_three_bases_count_only_the_heads_own_change(self):
        root = {"a": "0", "b": "0", "c": "0", "d": "0"}
        three = [dict(root, **{n: "1"}) for n in "abc"]
        self.assertEqual(self.crossed(
            root, *three, {n: "1" for n in "abcd"}),
            (["a", "b", "c", "d"], ["d"]))
        # A head that takes back what one base changed, whichever it is.
        for back in "abc":
            head = dict({n: "1" for n in "abc"}, d="0", **{back: "0"})
            self.assertEqual(self.crossed(root, *three, head)[1], [back])

    def test_a_path_gone_from_any_of_three_bases_counts(self):
        root = {"a": "0", "b": "0", "c": "0"}
        self.assertEqual(self.crossed(
            root, {"b": "0", "c": "0"}, dict(root, b="1"),
            dict(root, c="1"), {"b": "1", "c": "1"}),
            (["a", "b", "c"], ["a"]))

    def test_gone_from_the_base_with_the_lowest_or_the_highest_id(self):
        # The merge bases are merged by their ids, so each side of a
        # merge has to be looked at.
        root = {"a": "0", "b": "0", "c": "0"}
        top = self.commit(root)
        others = [self.commit(dict(root, **{n: "1"}), top) for n in "bc"]
        for place in (0, 2):
            gone = next(c for c in (self.commit(
                {"b": "0", "c": "0"}, top, message=str(n))
                for n in itertools.count()) if sorted(
                    [c, *others]).index(c) == place)
            found = [gone, *others]
            head = self.commit({"b": "1", "c": "1"}, *found)
            self.assertEqual(paths.scope(self.git, found, head), ["a"], place)

    def test_three_bases_of_which_two_conflict_count_as_before(self):
        root = {"a": "0", "b": "0", "c": "0"}
        every, scope = self.crossed(
            root, dict(root, a="1"), dict(root, b="1"),
            dict(root, a="2", c="1"), {"a": "1", "b": "1", "c": "1"})
        self.assertEqual((every, scope), (["a", "b", "c"],) * 2)

    def test_three_bases_without_one_common_ancestor(self):
        """Two bases merged and a third that holds a commit of each:
        git finds two common ancestors, once the third comes last."""
        root = {n: "0" for n in "abcde"}
        top = self.commit(root)
        one = self.commit(dict(root, a="1"), top)
        two = self.commit(dict(root, b="1"), top)
        found = [self.commit(dict(root, a="1", c="1"), one),
                 self.commit(dict(root, b="1", d="1"), two)]
        third = (self.commit(dict(root, a="1", b="1", e=str(n)), one, two)
                 for n in itertools.count(1))
        found.append(next(c for c in third if c > max(found)))
        head = self.commit(dict({n: "1" for n in "abcd"}, e="0"), *found)
        self.assertEqual(paths.scope(self.git, found, head),
                         paths.since(self.git, found, head))

    def test_the_commit_in_between_is_always_the_same(self):
        root = {"a": "0", "b": "0", "c": "0"}
        top = self.commit(root)
        found = [self.commit(dict(root, **{n: "1"}), top) for n in root]
        head = self.commit({"a": "1", "b": "1", "c": "1"}, *found)

        def objects():
            return self.git("cat-file", "--batch-all-objects",
                            "--batch-check").stdout
        before = objects()
        self.assertEqual(paths.scope(self.git, found, head), [])
        once = objects()
        self.assertEqual(once.count(" commit "),
                         before.count(" commit ") + 1)
        other = git_at(self.path, "-c", "user.name=other",
                       "-c", "core.autocrlf=true")
        with mock.patch.dict("os.environ", GIT_AUTHOR_NAME="other",
                             GIT_COMMITTER_DATE="1700000000 +0100"):
            self.assertEqual(paths.scope(other, found[::-1], head), [])
        self.assertEqual(objects(), once)

    def test_three_bases_as_before_when_git_cant_write(self):
        def ask(*args):
            if "hash-object" in args:
                return subprocess.CompletedProcess(args, 128, "", "full")
            return self.git(*args)
        root = {"a": "0", "b": "0", "c": "0"}
        self.assertEqual(self.crossed(
            root, *(dict(root, **{n: "1"}) for n in "abc"),
            {"a": "1", "b": "1", "c": "1"}, git=ask)[1], ["a", "b", "c"])

    def test_three_bases_as_before_when_the_temporary_folder_is_full(self):
        root = {"a": "0", "b": "0", "c": "0"}
        full = OSError(errno.ENOSPC, "No space left on device")
        for fails in ("write", "open"):
            handle = mock.MagicMock()
            handle.__enter__.return_value.write.side_effect = full
            # As a real file's: it lets the error through.
            handle.__exit__.return_value = False
            with mock.patch.object(
                    paths.tempfile, "NamedTemporaryFile",
                    return_value=handle,
                    side_effect=full if fails == "open" else None):
                self.assertEqual(self.crossed(
                    root, *(dict(root, **{n: "1"}) for n in "abc"),
                    {"a": "1", "b": "1", "c": "1"})[1], ["a", "b", "c"])

    def test_random_histories_miss_nothing_since_finds(self):
        """The design's comparison: whatever a real, clean merge of the
        head changes and `since` lists, `scope` lists too."""
        for count, cases in (2, RANDOM_CASES), (3, 25), (4, 25):
            with self.subTest(bases=count):
                self.random_histories(count, cases)

    def random_histories(self, count, cases):
        rand, fewer, merged = random.Random(RANDOM_SEED + count), 0, 0
        names = ["old/f0", "old/f1", "f2", "f3", "f4"]
        shared = "".join("line %d\n" % i for i in range(12))

        def edit(files, most):
            files = dict(files)
            for _ in range(rand.randint(0, most)):
                name, what = rand.choice(names), rand.random()
                if what < .1:       # a whole directory moves
                    files = {n.replace("old/", "new/"): text
                             for n, text in files.items()}
                elif what < .25:
                    files.pop(name, None)
                elif what < .45 and files:
                    files[name] = files.pop(rand.choice(sorted(files)))
                else:
                    files[name] = "%s%s%d\n" % (name, shared,
                                                rand.randint(0, 3))
            return files

        def mix(sides):
            """Any merge of them, also a wrong one."""
            files = {}
            for name in sorted(set().union(*sides)):
                text = rand.choice(sides).get(name)
                if text is not None:
                    files[name] = text
            return edit(files, 1)
        for case in range(cases):
            root = {n: "%s%s0\n" % (n, shared) for n in names[:4]}
            top = self.commit(root)
            sides = [edit(root, 2) for _ in range(count)]
            marks = {"mark%d" % i: str(i) for i in range(count)}
            found = [self.commit(dict(side, **{mark: marks[mark]}), top)
                     for side, mark in zip(sides, marks)]
            main = self.commit(dict(mix(sides), **marks), *found)
            head = self.commit(dict(mix(sides), **marks), *found[::-1])
            self.assertEqual(paths.bases(self.git, main, head),
                             sorted(found))
            every = set(paths.since(self.git, found, head))
            scope = set(paths.scope(self.git, found, head))
            self.assertLessEqual(scope, every)
            fewer += scope < every
            got = self.git("merge-tree", "--write-tree", "--no-messages",
                           main, head)
            if got.returncode == 0:
                merged += 1
                real = set(paths.between(self.git, main, got.stdout.strip()))
                self.assertEqual(real & every - scope, set(), case)
        self.assertGreater(fewer, cases // 2)
        self.assertGreater(merged, cases // 4)


if __name__ == "__main__":
    unittest.main()

"""agent_forge.paths: a pull request's paths, read the same way by
forge-merger and forge-pr-check."""
import json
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

    def test_a_step_leaves_the_upper_layer_out(self):
        head = self.upper_layer()
        with mock.patch.object(pc, "SCOPED", {
                "device": (("mac/*",), None), "own": (("upper*",), None)}):
            self.assertEqual(pc.scope_of(self.repo.path, head),
                             {"own": "changes upper.txt"})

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

    def blob(self, text):
        if text not in self.blobs:
            self.blobs[text] = subprocess.run(
                ["git", "-C", self.path, "hash-object", "-w", "--stdin"],
                input=text, capture_output=True, text=True,
                check=True).stdout.strip()
        return self.blobs[text]

    def commit(self, files, *parents):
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
            self.path, "write-tree"), *args, "-m", "c")

    def crossed(self, root, one, two, head, git=None):
        """(since, scope) of a head whose two merge bases, `one` and
        `two`, were each made from `root`, whichever comes first."""
        top = self.commit(root)
        found = [self.commit(one, top), self.commit(two, top)]
        head = self.commit(head, *found)
        git = git or self.git
        got, swapped = ((paths.since(git, order, head),
                         paths.scope(git, order, head))
                        for order in (found, found[::-1]))
        self.assertEqual(got, swapped)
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
                dict(moved, **{"new/more": "more\n"}), ask)
            self.assertIn("old/more", scope, value)

    def test_other_numbers_of_bases_count_as_before(self):
        root = {"a": "0", "b": "0", "c": "0"}
        top = self.commit(root)
        found = [self.commit(dict(root, **{n: "1"}), top) for n in root]
        head = self.commit({"a": "1", "b": "1", "c": "1"}, *found)
        for some in (found, found[:1]):
            self.assertEqual(paths.scope(self.git, some, head),
                             paths.since(self.git, some, head))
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
                {"a": "1", "b": "1"}, ask)[1], ["a", "b"], (fails, code))

    def test_as_before_when_the_merged_tree_cant_be_compared(self):
        def ask(*args):
            if "merge-tree" in args:
                return subprocess.CompletedProcess(args, 0, "0" * 40, "")
            return self.git(*args)
        root = {"a": "0", "b": "0"}
        self.assertEqual(self.crossed(
            root, dict(root, a="1"), dict(root, b="1"),
            {"a": "1", "b": "1"}, ask)[1], ["a", "b"])

    def test_random_histories_miss_nothing_since_finds(self):
        """The design's comparison: whatever a real, clean merge of the
        head changes and `since` lists, `scope` lists too."""
        rand, fewer, merged = random.Random(RANDOM_SEED), 0, 0
        names = ["f%d" % i for i in range(5)]
        shared = "".join("line %d\n" % i for i in range(12))

        def edit(files, most):
            files = dict(files)
            for _ in range(rand.randint(0, most)):
                name, what = rand.choice(names), rand.random()
                if what < .2:
                    files.pop(name, None)
                elif what < .45 and files:
                    files[name] = files.pop(rand.choice(sorted(files)))
                else:
                    files[name] = "%s%s%d\n" % (name, shared,
                                                rand.randint(0, 3))
            return files

        def mix(one, two):
            """Any merge of the two, also a wrong one."""
            files = {}
            for name in sorted(set(one) | set(two)):
                text = rand.choice((one, two)).get(name)
                if text is not None:
                    files[name] = text
            return edit(files, 1)
        for case in range(RANDOM_CASES):
            root = {n: "%s%s0\n" % (n, shared) for n in names[:4]}
            top = self.commit(root)
            one, two = edit(root, 2), edit(root, 2)
            found = [self.commit(dict(one, one="1"), top),
                     self.commit(dict(two, two="2"), top)]
            both = {"one": "1", "two": "2"}
            main = self.commit(dict(mix(one, two), **both), *found)
            head = self.commit(dict(mix(one, two), **both), *found[::-1])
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
        self.assertGreater(fewer, RANDOM_CASES // 2)
        self.assertGreater(merged, RANDOM_CASES // 4)


if __name__ == "__main__":
    unittest.main()

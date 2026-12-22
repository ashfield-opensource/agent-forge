"""agent_forge.paths: a pull request's paths, read the same way by
forge-merger and forge-pr-check."""
import json
import os
import tempfile
import unittest
from unittest import mock

from agent_forge import paths, trace
from tests import test_forge_merger as tfm
from tests import test_forge_pr_check as tpc

m, pc, run_git = tfm.m, tpc.pc, tfm.run_git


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
        merger = m.changed_files(self.repo.path, self.repo.main_tip(),
                                 tfm.pr(6, tfm.T1, head=head), {})
        checker, _ = pc.git_changed_paths(6, head, self.repo.path)
        self.assertEqual(sorted(merger), checker)
        self.assertEqual(pc.tree_changes(self.repo.path, head), checker)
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


if __name__ == "__main__":
    unittest.main()

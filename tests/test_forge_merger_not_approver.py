"""agent-forge #993: a pull request whose head only somebody who isn't an
approver has approved, the owner say, is logged once per head and login."""

import os
import tempfile
import unittest

from tests import test_forge_merger as tfm

m = tfm.m
A, B = "a" * 40, "b" * 40


class NotAnApprover(unittest.TestCase):

    def setUp(self):
        m.configure(tfm.urgent_project())
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.lines = []

    def log(self, *prs, live=True):
        self.lines.clear()
        m.log_approved_by_others(self.dir, list(prs), self.lines.append, live)
        return list(self.lines)

    def by_owner(self, head=A, **more):
        return tfm.pr(5, head=head, reviews=[tfm.review("boss", oid=head)],
                      **more)

    def test_it_names_who_and_what_it_waits_for(self):
        lines = self.log(self.by_owner())
        self.assertEqual(len(lines), 1)
        self.assertIn("NOT-AN-APPROVER #5 aaaaaaaaaa: approved by boss, who "
                      "isn't one of the approvers (", lines[0])
        for name in m.APPROVERS.values():
            self.assertIn(name, lines[0])
        self.assertTrue(m.APPROVERS)

    def test_once_per_head_and_login(self):
        self.assertEqual(len(self.log(self.by_owner())), 1)
        self.assertEqual(self.log(self.by_owner()), [])
        self.assertEqual(len(self.log(self.by_owner(B))), 1)
        other = tfm.pr(5, head=B, reviews=[tfm.review("guest", oid=B)])
        self.assertIn("by guest", self.log(other)[0])

    def test_closed_ones_are_forgotten(self):
        self.log(self.by_owner())
        self.log()
        self.assertEqual(m.load_json(
            os.path.join(self.dir, m.NOT_APPROVER_FILE), None), {})

    def test_an_approvers_approval_beside_it_is_enough(self):
        both = self.by_owner()
        both["reviews"].append(tfm.review(tfm.REVIEWER))
        self.assertEqual(self.log(both), [])

    def test_only_an_approval_of_the_present_head_by_another(self):
        old = tfm.pr(5, head=B, reviews=[tfm.review("boss", oid=A)])
        own = tfm.pr(6, reviews=[tfm.review(tfm.AUTHOR)])
        said = tfm.pr(7, reviews=[tfm.review("boss", "COMMENTED")])
        self.assertEqual(self.log(old, own, said, tfm.pr(8, reviews=[]),
                                  self.by_owner(draft=True)), [])

    def test_only_each_ones_newest_verdict_counts(self):
        for state, lines in (("CHANGES_REQUESTED", 0), ("DISMISSED", 0),
                             ("COMMENTED", 1)):
            both = tfm.pr(5, reviews=[tfm.review("boss", state, at=tfm.T2),
                                      tfm.review("boss", at=tfm.T1)])
            self.assertEqual(len(self.log(both, live=False)), lines, state)

    def test_a_dry_run_remembers_nothing(self):
        self.assertEqual(len(self.log(self.by_owner(), live=False)), 1)
        self.assertEqual(os.listdir(self.dir), [])
        self.assertEqual(len(self.log(self.by_owner())), 1)

    def test_nothing_to_say_writes_no_file(self):
        self.log(tfm.pr(5))
        self.assertEqual(os.listdir(self.dir), [])


if __name__ == "__main__":
    unittest.main()

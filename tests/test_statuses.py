"""Tests for agent_forge/statuses.py."""
import unittest

from agent_forge import paths, statuses


def status(state, said="", by="merger[bot]", context="build"):
    return {"context": context, "state": state, "description": said,
            "creator": {"login": by}}


LEFT_OUT = status("success", paths.NOT_RUN)


class Newest(unittest.TestCase):

    def newest(self, *listed, creator="merger[bot]"):
        return statuses.newest_status(list(listed), "build", creator)

    def test_the_first_listed_is_the_newest(self):
        self.assertEqual(self.newest(status("failure", "red"),
                                     status("success", "green")),
                         ("failure", "red"))

    def test_another_context_or_creator_doesnt_count(self):
        self.assertEqual(self.newest(status("success", context="docs"),
                                     status("success", by="other[bot]")),
                         (None, ""))

    def test_without_a_creator_anyones_counts(self):
        self.assertEqual(self.newest(status("success", by="other[bot]"),
                                     creator=None), ("success", ""))

    def test_not_run_is_passed_over_with_the_pending_it_ended(self):
        self.assertEqual(self.newest(LEFT_OUT, status("pending")), (None, ""))
        self.assertEqual(self.newest(LEFT_OUT, status("pending"),
                                     status("failure", "red")),
                         ("failure", "red"))

    def test_a_pending_after_not_run_is_the_answer(self):
        self.assertEqual(self.newest(status("pending", "queued"), LEFT_OUT),
                         ("pending", "queued"))

    def test_nothing_listed(self):
        self.assertEqual(self.newest(), (None, ""))
        self.assertEqual(statuses.newest_status(None, "build", None),
                         (None, ""))

    def test_only_a_green_is_not_run(self):
        self.assertTrue(statuses.not_run(LEFT_OUT))
        self.assertFalse(statuses.not_run(status("failure", paths.NOT_RUN)))
        self.assertFalse(statuses.not_run(status("success")))

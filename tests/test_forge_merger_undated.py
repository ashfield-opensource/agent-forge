"""agent-forge #622: an approved pull request held by a `Defer-until:`
that isn't a time is told so once per head and value; #844: so is one
held by a `Blocked-by:` line that doesn't parse."""

import tempfile
import unittest

from tests import test_forge_merger as tfm

m = tfm.m


def tell_undated(state_dir, github, prs, held, live):
    return m.tell_once(state_dir, m.UNDATED_FILE, github, prs, held,
                       m.undated_text, live)


class Undated(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_reason_names_the_value(self):
        pr = tfm.pr(5, body="Defer-until: #4 merges")
        _, why = m.eligible(pr, {5}, m.now_utc())
        self.assertEqual(m.UNDATED_RE.match(why).group(1), "#4 merges")

    def test_a_time_is_not_undated(self):
        pr = tfm.pr(5, body="Defer-until: 2999-01-01T00:00:00Z")
        _, why = m.eligible(pr, {5}, m.now_utc())
        self.assertIsNone(m.UNDATED_RE.match(why))

    def test_said_once_per_head_and_value(self):
        github = tfm.FakeGitHub({})
        prs = [tfm.pr(5, head="a" * 40)]
        first = tell_undated(self.dir, github, prs, {5: "#4 merges"}, True)
        again = tell_undated(self.dir, github, prs, {5: "#4 merges"}, True)
        self.assertEqual([e["result"] for e in first + again],
                         ["done", "already said"])
        self.assertEqual(len(github.writes), 1)
        body = github.writes[0][2]["body"]
        self.assertTrue(body.startswith("Not-a-review"))
        self.assertIn("`Defer-until: #4 merges`", body)
        self.assertIn("Blocked-by: #N", body)

    def test_a_new_head_is_told_again(self):
        github = tfm.FakeGitHub({})
        tell_undated(self.dir, github, [tfm.pr(5, head="a" * 40)],
                     {5: "#4 merges"}, True)
        tell_undated(self.dir, github, [tfm.pr(5, head="b" * 40)],
                     {5: "#4 merges"}, True)
        self.assertEqual(len(github.writes), 2)

    def test_dry_run_writes_nothing(self):
        github = tfm.FakeGitHub({})
        told = tell_undated(self.dir, github, [tfm.pr(5)],
                            {5: "soon"}, False)
        self.assertEqual(github.writes, [])
        self.assertNotIn("result", told[0])


class Unparsed(unittest.TestCase):
    LINE = "Blocked-by: #2 (once its release is out, @someone)"

    def tearDown(self):
        m.configure(tfm.project())

    def test_the_text_quotes_the_line_and_gives_the_forms(self):
        body = m.unparsed_text(self.LINE)
        self.assertTrue(body.startswith("Not-a-review\n"))
        self.assertIn("```\n%s\n```" % self.LINE, body)
        for form in ("`Blocked-by: #N`", "`Blocked-by: #N, #M`",
                     "`Blocked-by: none`"):
            self.assertIn(form, body)
        self.assertTrue(body.endswith("— Merger"))

    def test_the_comment_is_no_hold_itself(self):
        # Under "everywhere" the newest text with a line decides, so a
        # quoted line read as one would outlive the author's fix.
        m.configure(tfm.project(merge={"blocked_by": "everywhere"}))
        item = tfm.pr(5, body="Blocked-by: none", comments=[
            tfm.comment(tfm.PEER, at=tfm.T3, body=m.unparsed_text(self.LINE))])
        self.assertEqual(m.blocker_state(item), (set(), None))


if __name__ == "__main__":
    unittest.main()

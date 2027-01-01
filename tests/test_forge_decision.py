"""Tests for bin/forge-decision, with GitHub faked."""
import unittest

from agent_forge import config
from tests.helpers import EXAMPLE, example, load_tool

tool = load_tool("forge-decision")
OWNER = "example-owner"


def comment(cid, at, login=OWNER, kind="User", assoc="OWNER", updated=None,
            body="yes"):
    return {"id": cid, "created_at": at, "updated_at": updated or at,
            "author_association": assoc, "body": body,
            "user": {"login": login, "type": kind}}


class FakeGitHub:
    def __init__(self, comments, owner=OWNER, opened="2026-10-01T00:00:00Z",
                 fail=None, org=None, membership=None, body_edited=None,
                 renamed=()):
        self.comments, self.owner, self.opened, self.fail = \
            comments, owner, opened, fail
        self.org, self.membership = org, membership
        self.body_edited, self.renamed = body_edited, renamed
        self.tokens = set()

    def __call__(self, url, token, scheme="Bearer", method="GET", body=None):
        self.tokens.add(token)
        path = url.split("api.github.com", 1)[1]
        if self.fail and self.fail in path:
            return 502, {}
        if path == "/graphql":
            item = {"lastEditedAt": self.body_edited}
            assert "last:1,itemTypes:[RENAMED_TITLE_EVENT]" in body["query"]
            item["timelineItems"] = None if self.renamed is None else {
                "nodes": [{"createdAt": at} for at in self.renamed[-1:]]}
            return 200, {"data": {"repository": {
                "issueOrPullRequest": item}}}
        if path.startswith("/repos/example/widget/issues/7/comments"):
            page = int(path.rsplit("page=", 1)[1])
            return 200, self.comments[(page - 1) * 100:page * 100]
        if path == "/repos/example/widget/issues/7":
            return 200, {"created_at": self.opened}
        if path == "/repos/example/widget":
            if self.org:
                return 200, {"owner": {"login": self.org,
                                       "type": "Organization"}}
            return 200, {"owner": {"login": self.owner, "type": "User"}}
        if self.org and path == "/orgs/%s/memberships/%s" % (self.org,
                                                             OWNER):
            if self.membership is None:
                return 403, {}
            return 200, self.membership
        return 404, {}


class Decisions(unittest.TestCase):

    def run_tool(self, gh, answering="1", *extra, environ=None):
        self.out, self.err = [], []
        return tool.main(["--issue", "7", "--answering", answering, *extra],
                         self.out.append, self.err.append, gh,
                         lambda: config.Project(example(), str(EXAMPLE)),
                         {"GH_TOKEN": "t"} if environ is None else environ)

    ASK = comment(1, "2026-10-02T00:00:00Z", login="leaddevwidgetagent[bot]",
                  kind="Bot", assoc="NONE", body="May I?")

    def test_an_owner_comment_after_the_ask_is_a_decision(self):
        gh = FakeGitHub([self.ASK, comment(2, "2026-10-02T01:00:00Z")])
        self.assertEqual(self.run_tool(gh), 0)
        self.assertEqual(self.out[0], "decision: comment 2 by example-owner "
                                      "at 2026-10-02T01:00:00Z")
        self.assertIn("  | yes", self.out)
        self.assertEqual(gh.tokens, {"t"})

    def test_before_the_ask_is_not(self):
        gh = FakeGitHub([comment(2, "2026-10-01T23:00:00Z"), self.ASK])
        self.assertEqual(self.run_tool(gh), 1)

    def test_only_the_owner_as_a_user_counts(self):
        later = "2026-10-03T00:00:00Z"
        gh = FakeGitHub([self.ASK,
                         comment(3, later, kind="Bot"),
                         comment(4, later, assoc="MEMBER"),
                         comment(5, later, login="someone-else")])
        self.assertEqual(self.run_tool(gh), 1)

    def test_an_edited_candidate_is_2(self):
        gh = FakeGitHub([self.ASK, comment(2, "2026-10-03T00:00:00Z",
                                           updated="2026-10-04T00:00:00Z")])
        self.assertEqual(self.run_tool(gh), 2)
        self.assertIn("was edited", self.err[0])

    def test_an_ask_from_another_item_is_2(self):
        gh = FakeGitHub([comment(2, "2026-10-03T00:00:00Z")])
        self.assertEqual(self.run_tool(gh, "99"), 2)
        self.assertIn("not on example/widget#7", self.err[0])

    def test_the_body_as_the_ask(self):
        gh = FakeGitHub([comment(2, "2026-10-01T01:00:00Z")])
        self.assertEqual(self.run_tool(gh, "body"), 0)
        gh = FakeGitHub([comment(2, "2026-10-01T01:00:00Z")],
                        opened="2026-10-02T00:00:00Z")
        self.assertEqual(self.run_tool(gh, "body"), 1)

    def test_a_body_edited_after_the_decision_is_2(self):
        yes = comment(2, "2026-10-02T00:00:00Z")
        gh = FakeGitHub([yes], body_edited="2026-10-02T00:00:01Z")
        self.assertEqual(self.run_tool(gh, "body"), 2)
        self.assertIn("ask for a fresh one", self.err[0])
        gh = FakeGitHub([yes], body_edited="2026-10-01T12:00:00Z")
        self.assertEqual(self.run_tool(gh, "body"), 0)

    def test_only_decisions_on_the_edited_text_count(self):
        gh = FakeGitHub([comment(2, "2026-10-02T00:00:00Z", body="old"),
                         comment(3, "2026-10-04T00:00:00Z", body="new")],
                        body_edited="2026-10-03T00:00:00Z")
        self.assertEqual(self.run_tool(gh, "body"), 0)
        self.assertTrue(self.out[0].startswith(
            "BEFORE-THE-ASK-WAS-EDITED: comment 2 "))
        self.assertEqual(self.out[1], (
            "EDITED-BEFORE-THE-ANSWER: the title or text was last edited at "
            "2026-10-03T00:00:00Z, 1 day, 0:00:00 before comment 3"))
        self.assertIn("  | new", self.out)
        self.assertNotIn("  | old", self.out)

    def test_an_ask_comment_edited_after_the_decision_is_2(self):
        ask = comment(1, "2026-10-02T00:00:00Z", kind="Bot", assoc="NONE",
                      updated="2026-10-04T00:00:00Z")
        gh = FakeGitHub([ask, comment(2, "2026-10-03T00:00:00Z")])
        self.assertEqual(self.run_tool(gh), 2)
        gh = FakeGitHub([ask, comment(2, "2026-10-04T00:00:05Z")])
        self.assertEqual(self.run_tool(gh), 0)
        self.assertEqual(self.out[0], (
            "EDITED-BEFORE-THE-ANSWER: the comment that asked was last "
            "edited at 2026-10-04T00:00:00Z, 0:00:05 before comment 2"))

    def test_an_unreadable_edit_time_is_2(self):
        yes = comment(2, "2026-10-02T00:00:00Z")
        self.assertEqual(self.run_tool(
            FakeGitHub([yes], fail="/graphql"), "body"), 2)
        ask = dict(self.ASK, updated_at=None)
        self.assertEqual(self.run_tool(FakeGitHub(
            [ask, comment(2, "2026-10-03T00:00:00Z")])), 2)

    def test_without_a_token_the_body_as_the_ask_is_2(self):
        gh = FakeGitHub([comment(2, "2026-10-02T00:00:00Z")])
        self.assertEqual(self.run_tool(gh, "body", environ={}), 2)
        self.assertIn("needs a token", self.err[0])
        self.assertEqual(self.out, [])
        gh = FakeGitHub([])
        self.assertEqual(self.run_tool(gh, "body", environ={}), 1)
        gh = FakeGitHub([self.ASK, comment(2, "2026-10-03T00:00:00Z")])
        self.assertEqual(self.run_tool(gh, environ={}), 0)

    def test_a_token_that_cannot_be_minted_is_no_yes(self):
        from unittest import mock
        gh = FakeGitHub([comment(2, "2026-10-02T00:00:00Z")])
        with mock.patch.object(tool.github, "token", side_effect=(
                tool.github.MintError(401, "no key"))):
            self.assertEqual(self.run_tool(
                gh, "body", environ={"FORGE_AGENT": "LeadDev"}), 2)
        self.assertIn("needs a token", self.err[0])

    def test_api_failures_are_2_not_no(self):
        for part in ("/comments", "/repos/example/widget"):
            gh = FakeGitHub([self.ASK, comment(2, "2026-10-03T00:00:00Z")],
                            fail=part)
            self.assertEqual(self.run_tool(gh), 2, part)

    def test_pages_are_followed(self):
        filler = [comment(100 + i, "2026-10-01T00:00:00Z", login="x",
                          kind="Bot", assoc="NONE") for i in range(99)]
        gh = FakeGitHub([self.ASK] + filler + [comment(2,
                                                       "2026-10-03T00:00:00Z")])
        self.assertEqual(self.run_tool(gh), 0)

    def test_a_mistyped_ask_is_refused(self):
        with self.assertRaises(SystemExit):
            import contextlib
            import io
            with contextlib.redirect_stderr(io.StringIO()):
                self.run_tool(FakeGitHub([]), "bdoy")


class EditedText(unittest.TestCase):
    """An answer counts if it is newer than the last edit of the item's
    title and body, in the repository of decisions as in any other."""

    YES = comment(2, "2026-10-03T00:00:00Z")
    BEFORE, AFTER = "2026-10-02T23:59:00Z", "2026-10-04T00:00:00Z"

    def run_tool(self, gh, answering="body", repo="Example/Widget",
                 environ=None):
        data = example()
        if repo:
            data["merge"]["pin_decisions"] = {"repo": repo, "app": "Merger"}
        self.out, self.err = [], []
        return tool.main(["--issue", "7", "--answering", answering],
                         self.out.append, self.err.append, gh,
                         lambda: config.Project(data, str(EXAMPLE)),
                         {"GH_TOKEN": "t"} if environ is None else environ)

    def everywhere(self, comments, code, **edits):
        """The same in the repository of decisions, beside one, and
        without the setting; what was said."""
        said = []
        for repo in ("Example/Widget", "example/decisions", None):
            self.assertEqual(self.run_tool(FakeGitHub(comments, **edits),
                                           repo=repo), code, (repo, edits))
            said.append((self.out, self.err))
        self.assertEqual(said[1:], said[:1] * 2)
        return "\n".join(self.out + self.err)

    def test_a_text_never_edited(self):
        self.assertNotIn("EDITED", self.everywhere([self.YES], 0))
        self.everywhere([], 1)

    def test_an_edit_before_the_answer_is_said(self):
        for edits in ({"body_edited": self.BEFORE},
                      {"renamed": [self.BEFORE]},
                      {"body_edited": self.BEFORE,
                       "renamed": ["2026-10-01T00:00:01Z"]},
                      {"body_edited": "2026-10-01T00:00:01Z",
                       "renamed": ["2026-10-01T00:00:02Z", self.BEFORE]}):
            said = self.everywhere([self.YES], 0, **edits)
            self.assertTrue(said.startswith(
                "EDITED-BEFORE-THE-ANSWER: the title or text was last edited "
                "at 2026-10-02T23:59:00Z, 0:01:00 before comment 2\n"
                "decision: comment 2 "), said)

    def test_an_edit_after_the_answer_or_in_its_second_undoes_it(self):
        for when in (self.AFTER, self.YES["created_at"]):
            for edits in ({"body_edited": when}, {"renamed": [when]},
                          {"body_edited": when, "renamed": [self.BEFORE]},
                          {"body_edited": self.BEFORE, "renamed": [when]}):
                said = self.everywhere([self.YES], 2, **edits)
                self.assertIn("was edited at %s, and no decision on it is "
                              "newer" % when, said)

    def test_of_two_answers_only_the_one_after_the_edit_counts(self):
        late = comment(3, "2026-10-05T00:00:00Z", body="still")
        for edits in {"body_edited": self.AFTER}, {"renamed": [self.AFTER]}:
            said = self.everywhere([self.YES, late], 0, **edits)
            self.assertIn("BEFORE-THE-ASK-WAS-EDITED: comment 2 ", said)
            self.assertIn("1 day, 0:00:00 before comment 3", said)
            self.assertNotIn("decision: comment 2", said)

    def test_the_items_own_text_isnt_what_a_comment_asked(self):
        self.assertEqual(self.run_tool(FakeGitHub(
            [Decisions.ASK, self.YES], body_edited=self.AFTER), "1"), 0)

    def test_edits_that_cant_be_read_are_2(self):
        for gh in (FakeGitHub([self.YES], renamed=None),
                   FakeGitHub([self.YES], renamed=[None]),
                   FakeGitHub([self.YES], fail="/graphql")):
            self.assertEqual(self.run_tool(gh), 2)
            self.assertIn("cannot read whether", self.err[0])
        self.assertEqual(self.run_tool(FakeGitHub([self.YES]), environ={}), 2)
        self.assertIn("needs a token", self.err[0])

    def test_a_refused_query_says_why(self):
        gh = FakeGitHub([self.YES])
        for errors, said in (
                ([{"message": "No such\n event"}, {"message": "Nor field"}],
                 "was edited (No such event; Nor field)"),
                ([{"message": "x" * 999}], "(" + "x" * 200 + ")"),
                ([{"type": "ODD"}, "odd"], "(200)"), ("odd", "(200)")):
            def call(url, *args, errors=errors, **kw):
                if url.endswith("/graphql"):
                    return 200, {"data": None, "errors": errors}
                return gh(url, *args, **kw)
            with self.subTest(said=said[:40]):
                self.assertEqual(self.run_tool(call), 2)
                self.assertIn("cannot read whether the text of", self.err[0])
                self.assertIn(said, self.err[0])


class Organization(unittest.TestCase):
    """agent-forge #619: on an organization's repository the configured
    owner decides, whatever association GitHub reports."""

    ASK = Decisions.ASK
    ADMIN = {"role": "admin", "state": "active"}

    def run_tool(self, gh):
        self.out, self.err = [], []
        return tool.main(["--issue", "7", "--answering", "1"],
                         self.out.append, self.err.append, gh,
                         lambda: config.Project(example(), str(EXAMPLE)),
                         {"GH_TOKEN": "t"})

    def test_the_configured_owner_as_member_or_contributor_decides(self):
        for assoc in ("MEMBER", "CONTRIBUTOR"):
            gh = FakeGitHub([self.ASK, comment(2, "2026-10-03T00:00:00Z",
                                               assoc=assoc)],
                            org="example-org", membership=self.ADMIN)
            self.assertEqual(self.run_tool(gh), 0, assoc)
            self.assertFalse(any("UNVERIFIED" in o for o in self.out))

    def test_someone_else_does_not(self):
        gh = FakeGitHub([self.ASK, comment(2, "2026-10-03T00:00:00Z",
                                           login="someone", assoc="MEMBER")],
                        org="example-org", membership=self.ADMIN)
        self.assertEqual(self.run_tool(gh), 1)

    def test_a_bot_does_not(self):
        gh = FakeGitHub([self.ASK, comment(2, "2026-10-03T00:00:00Z",
                                           kind="Bot", assoc="MEMBER")],
                        org="example-org", membership=self.ADMIN)
        self.assertEqual(self.run_tool(gh), 1)

    def test_an_unreadable_role_is_said(self):
        gh = FakeGitHub([self.ASK, comment(2, "2026-10-03T00:00:00Z",
                                           assoc="CONTRIBUTOR")],
                        org="example-org")
        self.assertEqual(self.run_tool(gh), 0)
        self.assertTrue(self.out[0].startswith("UNVERIFIED-ORG-ROLE"))

    def test_a_non_admin_is_2(self):
        gh = FakeGitHub([self.ASK, comment(2, "2026-10-03T00:00:00Z",
                                           assoc="MEMBER")],
                        org="example-org",
                        membership={"role": "member", "state": "active"})
        self.assertEqual(self.run_tool(gh), 2)

    def test_edited_is_still_2(self):
        gh = FakeGitHub([self.ASK, comment(2, "2026-10-03T00:00:00Z",
                                           assoc="MEMBER",
                                           updated="2026-10-04T00:00:00Z")],
                        org="example-org", membership=self.ADMIN)
        self.assertEqual(self.run_tool(gh), 2)


if __name__ == "__main__":
    unittest.main()

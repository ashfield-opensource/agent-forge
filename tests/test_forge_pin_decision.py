"""Tests for bin/forge-pin-decision, with GitHub faked and git real."""
import os
import re
import subprocess
import unittest
from unittest import mock

from agent_forge import config
from tests.helpers import EXAMPLE, Repo, example, load_tool

tool = load_tool("forge-pin-decision")
OWNER = "example-owner"
REVIEWER, UI = "reviewerwidgetagent[bot]", "uireviewerwidgetagent[bot]"
REPO = "decider/choices"


def review(rid, who, commit, state="APPROVED", body=""):
    return {"id": rid, "state": state, "commit_id": commit, "body": body,
            "user": {"login": who,
                     "type": "User" if who == OWNER else "Bot"}}


def answer(cid, at="2026-10-02T00:00:00Z", login=OWNER, kind="User",
           updated=None):
    return {"id": cid, "created_at": at, "updated_at": updated or at,
            "author_association": "MEMBER", "body": "yes",
            "user": {"login": login, "type": kind}}


class PinCase(unittest.TestCase):
    """agent-forge's history is old - new, with `side` on neither; the
    project's default branch pins `old` and pull request 5 pins `new`."""

    def setUp(self):
        self.r = Repo(self)
        self.forge = os.path.join(self.r.dir, "forge")
        self.git(None, "init", "-q", "-b", "main", self.forge)
        self.old, self.new = (self.commit(self.forge, "f", t)
                              for t in ("1", "2"))
        self.git(self.forge, "checkout", "-q", "-b", "side", self.old)
        self.side = self.commit(self.forge, "f", "3")
        self.git(self.forge, "checkout", "-q", "main")
        self.install = os.path.join(self.r.dir, "install")
        self.git(None, "clone", "-q", self.forge, self.install)
        self.git(self.install, "reset", "-q", "--hard", self.old)
        self.repo = os.path.join(self.r.dir, "repo")
        self.git(None, "init", "-q", "-b", "main", self.repo)
        self.base = self.pin(self.old + " v1\n")
        self.git(self.repo, "checkout", "-q", "-b", "bump")
        self.head = self.pin(self.new + " v2\n")
        self.body = "Bump.\n\nDecision: 12\n"
        self.issue = {"created_at": "2026-10-01T00:00:00Z",
                      "body": "May %s go in?" % self.new}
        self.edited, self.author = None, "leaddevwidgetagent[bot]"
        self.renamed = []
        self.answers = [answer(777)]
        self.reviews = [review(1, REVIEWER, self.head, body="Read 777.")]
        self.fail, self.tokens, self.minted = None, {}, "ghs_reader"
        self.role = {"role": "admin", "state": "active"}
        self.data = example()
        self.data["machinery"]["Decider"] = {"app_id": 106,
                                             "installation_id": 206}
        self.data["merge"]["gate"].append(
            ["forge-pin-decision", "--pr", "{pr}", "--base", "{base}",
             "--head", "{head}"])
        self.data["merge"]["pin_decisions"] = {
            "repo": REPO, "app": "Decider", "url": self.forge}
        self.data["agents"]["UIReviewer"].update(app_id=107,
                                                 installation_id=207)
        for name, value in (("ROOT", self.install),):
            patch = mock.patch.object(tool, name, value)
            patch.start()
            self.addCleanup(patch.stop)

        def token(project, name, call, sign):
            if not self.minted:
                raise tool.github.MintError(2, "no key at /home/me/k.pem")
            self.assertEqual(name, "Decider")
            return self.minted
        patch = mock.patch.object(tool.github, "token", token)
        patch.start()
        self.addCleanup(patch.stop)

    def git(self, cwd, *args):
        return self.r.git(cwd or self.r.dir, "-c", "user.name=T", "-c",
                          "user.email=t@example.org", *args).stdout.strip()

    def commit(self, repo, name, text):
        path = os.path.join(repo, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-q", "-m", "c")
        return self.git(repo, "rev-parse", "HEAD")

    def pin(self, text):
        return self.commit(self.repo, tool.PIN, text)

    def call(self, url, token, scheme="Bearer", method="GET", body=None):
        path = re.sub(r"\?.*", "", url.split("api.github.com", 1)[1])
        if self.fail and self.fail in path:
            return 502, {}
        self.tokens[path] = token
        ours, theirs = "/repos/example/widget", "/repos/" + REPO
        return {
            ours + "/pulls/5": (200, {
                "head": {"sha": self.head}, "body": self.body,
                "user": {"login": self.author}}),
            ours + "/pulls/5/reviews": (200, self.reviews),
            theirs: (200, {"owner": {"login": "decider",
                                     "type": "Organization"}}),
            "/orgs/decider/memberships/" + OWNER: (
                200 if self.role else 403, self.role or {}),
            theirs + "/issues/12": (200, self.issue),
            theirs + "/issues/12/comments": (200, self.answers),
            "/graphql": (200, {"data": {"repository": {
                "issueOrPullRequest": {
                    "lastEditedAt": self.edited, "timelineItems": {
                        "nodes": [{"createdAt": at}
                                  for at in self.renamed]}}}}}),
        }.get(path, (404, {}))

    def run_tool(self, base=None, head=None):
        self.assertEqual(config.check(self.data), [])
        self.out, self.err = [], []
        got = tool.main(
            ["--pr", "5", "--base", base or self.base, "--head",
             head or self.head], self.out.append, self.err.append,
            self.call, load=lambda: config.Project(self.data, str(EXAMPLE)),
            run=self.r.run(self.repo), environ={"GH_TOKEN": "ghs_merger"},
            cwd=self.repo)
        self.assertEqual(len(self.out) + len(self.err), 1)
        self.assertNotIn("decider", "".join(self.out + self.err).lower())
        return got

    def refused(self, why, code=1):
        self.assertEqual(self.run_tool(), code, self.out)
        self.assertIn(why, self.err[0])


class PinDecision(PinCase):

    def test_a_decided_and_read_pin_passes(self):
        self.assertEqual(self.run_tool(), 0, self.err)
        self.assertIn("decision 12, comment 777, read by Reviewer",
                      self.out[0])
        self.assertNotIn(";", self.out[0])
        for path, token in self.tokens.items():
            self.assertEqual(token, "ghs_merger" if "widget" in path
                             else "ghs_reader", path)

    def test_it_passes_on_what_forge_decision_says_beside_it(self):
        self.role = None
        self.assertEqual(self.run_tool(), 0, self.err)
        self.assertIn("; UNVERIFIED-ORG-ROLE: could not read whether "
                      "example-owner is an admin of their organization",
                      self.out[0])
        self.role = {"role": "member", "state": "active"}
        self.refused("is not an active admin")

    def test_a_pull_request_that_leaves_the_pin_alone_asks_nothing(self):
        self.git(self.repo, "checkout", "-q", "main")
        self.base = self.pin(self.new + " v2\n")
        self.git(self.repo, "checkout", "-q", "-b", "other", "HEAD~1")
        self.head = self.commit(self.repo, "x", "x")
        self.assertEqual(self.run_tool(), 0)
        self.head = self.pin(self.new + " v2\n")
        self.assertEqual(self.run_tool(), 0)
        self.assertEqual(self.tokens, {})

    def test_a_pin_one_of_two_merge_bases_has_is_still_a_change(self):
        # `bump` pins new; `other` doesn't. The default branch merged both
        # and kept the old pin, and so did a head that kept the new one.
        self.git(self.repo, "checkout", "-q", "-b", "other", self.base)
        other = self.commit(self.repo, "x", "x")
        bump = self.head
        self.git(self.repo, "merge", "-q", "-s", "ours", "--no-edit", bump)
        self.base = self.git(self.repo, "rev-parse", "HEAD")
        self.git(self.repo, "checkout", "-q", "-B", "bump", bump)
        self.git(self.repo, "merge", "-q", "--no-edit", other)
        self.head = self.git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(len(self.git(self.repo, "merge-base", "--all",
                                      self.base, self.head).split()), 2)
        self.body = ""
        self.refused("one line `Decision: <number>`")

    def test_new_words_for_the_same_commit_pass(self):
        self.head = self.pin(self.old + " the first\n")
        self.assertEqual(self.run_tool(), 0)

    def test_the_description_names_one_decision(self):
        for body in (None, "Decision: twelve", "See Decision: 12",
                     "Decision: 12\nDecision: 13",
                     "```\nDecision: 12\n```"):
            self.body = body
            self.refused("one line `Decision: <number>`")
        self.body = "Decision: #12\r\nDecision: 12\r\n"
        self.assertEqual(self.run_tool(), 0)

    def test_the_decision_names_the_commit_in_full(self):
        for body in (None, "May %s go in?" % self.new[:12],
                     "May a%s go in?" % self.new):
            self.issue["body"] = body
            self.refused("doesn't name")

    def test_the_owner_answered(self):
        self.answers = [answer(777, login="someone"),
                        answer(777, kind="Bot")]
        self.refused("hasn't answered decision 12")
        self.answers = [answer(777, updated="2026-10-03T00:00:00Z")]
        self.refused("was edited")
        self.answers = [answer(777)]
        for when in "2026-10-02T00:00:00Z", "2026-10-03T00:00:00Z":
            for self.edited, self.renamed in (when, []), (None, [when]):
                self.refused("the ask on decision 12 was edited at " + when)

    def test_an_edit_before_the_answer_is_said_to_the_reviewer(self):
        when = "2026-10-01T23:50:00Z"
        line = ("; EDITED-BEFORE-THE-ANSWER: the title or text was last "
                "edited at %s, 0:10:00 before comment 777" % when)
        for self.edited, self.renamed in (when, []), (None, [when]):
            self.reviews[0]["body"] = "Fine."
            self.refused("quotes 777")
            self.assertTrue(self.err[0].endswith(line), self.err)
            self.reviews[0]["body"] = "Read 777."
            self.assertEqual(self.run_tool(), 0, self.err)
            self.assertTrue(self.out[0].endswith(line), self.out)

    def test_the_review_quotes_the_newest_answer(self):
        self.answers.append(answer(778, "2026-10-03T00:00:00Z"))
        self.refused("quotes 778")
        self.reviews[0]["body"] = "Read 777 and 778."
        self.assertEqual(self.run_tool(), 0)
        self.reviews[0]["body"] = "Read 17780."
        self.refused("quotes 778")

    def test_only_a_reviewers_standing_approval_counts(self):
        quoted = dict(body="Read 777.")
        for reviews in (
                [], [review(1, "someone[bot]", self.head, **quoted)],
                [review(1, "leaddevwidgetagent[bot]", self.head, **quoted)],
                [review(1, REVIEWER, self.head, "COMMENTED", **quoted)],
                [review(1, REVIEWER, self.head, **quoted),
                 review(2, REVIEWER, self.head, "CHANGES_REQUESTED",
                        **quoted)],
                [review(1, REVIEWER, self.head, **quoted),
                 review(2, REVIEWER, self.head)]):
            self.reviews = reviews
            self.refused("no reviewer's approval")
        self.reviews.append(review(3, UI, self.head, **quoted))
        self.assertEqual(self.run_tool(), 0)

    def test_a_reviewers_own_pull_request_needs_another_reviewer(self):
        self.author = REVIEWER
        self.refused("no reviewer's approval")
        self.reviews.append(review(2, UI, self.head, body="Read 777."))
        self.assertEqual(self.run_tool(), 0)

    def test_an_approval_outlives_a_clean_merge_but_not_another_pin(self):
        approved = self.head
        self.git(self.repo, "checkout", "-q", "main")
        self.base = self.commit(self.repo, "x", "x")
        self.git(self.repo, "checkout", "-q", "bump")
        self.git(self.repo, "merge", "-q", "--no-edit", "main")
        self.head = self.git(self.repo, "rev-parse", "HEAD")
        self.assertNotEqual(self.head, approved)
        self.assertEqual(self.run_tool(), 0, self.err)
        self.head = self.pin(self.new + " v3\n")
        self.refused("no reviewer's approval")
        self.reviews[0]["commit_id"] = "e" * 40
        self.refused("no reviewer's approval")

    def test_an_owners_approval_of_another_change_does_not_count(self):
        # Approved from old to side; the default branch then moved on.
        self.git(self.repo, "checkout", "-q", "-B", "bump", self.base)
        approved = self.pin(self.side + "\n")
        self.git(self.repo, "checkout", "-q", "main")
        self.base = self.pin(self.new + " v2\n")
        self.git(self.repo, "checkout", "-q", "bump")
        self.git(self.repo, "merge", "-q", "-X", "ours", "--no-edit", "main")
        self.head = self.git(self.repo, "rev-parse", "HEAD")
        self.reviews = [review(1, OWNER, approved)]
        self.refused("doesn't name")
        self.reviews = [review(1, OWNER, self.head)]
        self.assertEqual(self.run_tool(), 0)

    def test_the_commit_is_newer_and_on_the_default_branch(self):
        self.head = self.pin(self.side + "\n")
        self.issue["body"] = "May %s go in?" % self.side
        self.reviews[0]["commit_id"] = self.head
        self.refused("isn't on the default branch of agent-forge's "
                     "repository")
        self.assertNotIn(self.forge, self.err[0])
        self.git(self.repo, "checkout", "-q", "main")
        self.base = self.pin(self.new + "\n")
        self.git(self.repo, "checkout", "-q", "-b", "back")
        self.head = self.pin(self.old + "\n")
        self.issue["body"] = "May %s go in?" % self.old
        self.reviews[0]["commit_id"] = self.head
        self.refused("NOT-NEWER")
        self.assertNotIn("--allow-older", self.err[0])
        self.assertIn("needs example-owner's approval on this pull request",
                      self.err[0])
        # The installation itself was only read.
        self.assertEqual(self.git(self.install, "rev-parse", "HEAD"),
                         self.old)

    def test_the_owners_own_approval_is_enough(self):
        self.body, self.minted = "", None
        self.reviews = [review(1, OWNER, self.head)]
        self.assertEqual(self.run_tool(), 0)
        for state in ("CHANGES_REQUESTED", "DISMISSED"):
            self.reviews = [review(1, OWNER, self.head),
                            review(2, OWNER, self.head, state)]
            self.refused("one line")
        self.reviews = [review(1, OWNER, self.head)]
        self.reviews[0]["user"]["type"] = "Bot"
        self.refused("one line")

    def test_a_pin_that_names_no_commit_needs_the_owner(self):
        self.head = self.pin("main\n")
        self.refused("doesn't start with a full commit SHA")
        self.git(self.repo, "rm", "-q", tool.PIN)
        self.git(self.repo, "commit", "-q", "-m", "gone")
        self.head = self.git(self.repo, "rev-parse", "HEAD")
        self.refused("doesn't start with a full commit SHA")
        os.makedirs(os.path.join(self.repo, ".agent-forge"), exist_ok=True)
        os.symlink(self.new, os.path.join(self.repo, tool.PIN))
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "-m", "link")
        self.head = self.git(self.repo, "rev-parse", "HEAD")
        self.refused("doesn't start with a full commit SHA")
        self.reviews = [review(1, OWNER, self.head)]
        self.assertEqual(self.run_tool(), 0)

    def test_a_present_pin_that_names_no_commit_needs_the_owner(self):
        self.git(self.repo, "checkout", "-q", "main")
        self.base = self.pin("main\n")
        self.git(self.repo, "checkout", "-q", "-b", "fix")
        self.head = self.pin(self.new + "\n")
        self.reviews[0]["commit_id"] = self.head
        self.refused("names no commit to compare with")

    def test_a_first_pin_needs_a_decision_too(self):
        self.git(self.repo, "checkout", "-q", "--orphan", "bare")
        self.git(self.repo, "rm", "-q", "-rf", ".")
        self.base = self.commit(self.repo, "x", "x")
        self.head = self.pin(self.new + "\n")
        self.reviews[0]["commit_id"] = self.head
        self.assertEqual(self.run_tool(), 0, self.err)
        self.answers = []
        self.refused("hasn't answered")

    def test_what_cannot_be_read_never_passes(self):
        for part in ("/pulls/5", "/reviews", "/issues/12", "/comments",
                     "/graphql", "/repos/" + REPO):
            self.fail = part
            self.refused("can't tell for now", 3)
        self.fail, self.minted = None, None
        self.refused("no token could be minted", 3)
        self.assertNotIn("/home", self.err[0])
        self.minted = "ghs_reader"
        self.data["merge"]["pin_decisions"]["url"] = self.forge + "-gone"
        self.git(self.install, "remote", "set-url", "origin",
                 self.forge + "-gone")
        self.refused("can't be fetched", 3)
        self.assertNotIn(self.r.dir, self.err[0])

    def test_a_moved_head_or_an_unknown_commit_waits(self):
        was = self.head
        self.head = self.pin(self.new + " more\n")
        self.assertEqual(self.run_tool(head=was), 3)
        self.assertEqual(self.run_tool(base="e" * 40), 3)

    def test_without_the_setting_only_the_owner_opens_it(self):
        del self.data["merge"]["pin_decisions"]
        self.refused("has no merge.pin_decisions")
        self.reviews = [review(1, OWNER, self.head)]
        self.assertEqual(self.run_tool(), 0)

    def test_an_unusable_configuration_is_2(self):
        def load():
            raise config.ConfigError(["bad"], "x")
        said = []
        self.assertEqual(tool.main(
            ["--pr", "5", "--base", "a", "--head", "b"], said.append,
            said.append, self.call, load=load), 2)

    def test_the_setting_is_checked(self):
        def problems(**change):
            data = dict(self.data, merge=dict(self.data["merge"], **change))
            return [p for p in config.check(data) if "pin_decisions" in p]
        good = {"repo": REPO, "app": "Decider"}
        self.assertEqual(problems(pin_decisions=good), [])
        for bad in ({"app": "Decider"}, dict(good, repo="choices"),
                    dict(good, app="LeadDev"), {"repo": REPO},
                    dict(good, more=1)):
            self.assertEqual(len(problems(pin_decisions=bad)), 1, bad)
        self.assertEqual(len(problems(gate=[["forge-commit-identity"]])), 1)



class GoBack(PinCase):
    """designs/0079, amendment of 2027-01-01. agent-forge's history is
    old - new - newest. The default branch went from `old` to `new` under
    decision 12, which may go back to `old`, and pull request 5 does."""

    def setUp(self):
        super().setUp()
        self.newest = self.commit(self.forge, "f", "4")
        self.forward = self.issue["body"]
        self.line = "May go back to: "
        self.issue["body"] = self.decision(self.new, self.old)
        self.git(self.repo, "checkout", "-q", "main")
        self.start = self.base
        self.base = self.pin(self.new + " v2\n")
        self.turn(self.old)

    def decision(self, to, back):
        return "May %s go in?\n\n%s%s\n\nThanks.\n" % (to, self.line, back)

    def turn(self, commit, words=""):
        """Pull request 5 pins `commit`, approved, from the base."""
        self.git(self.repo, "checkout", "-q", "-B", "bump", self.base)
        self.head = self.pin(commit + words + "\n")
        self.reviews = [review(1, REVIEWER, self.head, body="Read 777.")]

    def land(self):
        """Pull request 5 is merged, as one commit on the default branch."""
        text = self.git(self.repo, "show", "%s:%s" % (self.head, tool.PIN))
        self.git(self.repo, "checkout", "-q", "-B", "main", self.base)
        self.base = self.pin(text + "\n")

    def test_back_to_the_commit_in_the_line(self):
        self.assertEqual(self.run_tool(), 0, self.err)
        self.assertIn("back to %s by decision 12, comment 777, read by "
                      "Reviewer" % self.old[:12], self.out[0])
        self.issue["body"] = self.issue["body"].replace("\n", "\r\n").upper()
        self.assertEqual(self.run_tool(), 0, self.err)
        # The installation was only read.
        self.assertEqual(self.git(self.install, "rev-parse", "HEAD"), self.old)

    def test_without_the_line_it_needs_the_owner(self):
        self.issue["body"] = self.forward
        self.refused("doesn't name %s in full" % self.old)
        self.issue["body"] = "From %s to %s?" % (self.old, self.new)
        self.refused("NOT-NEWER")
        self.reviews = [review(1, OWNER, self.head)]
        self.assertEqual(self.run_tool(), 0)

    def test_a_line_nobody_sees_or_that_is_not_whole_does_not_count(self):
        good = self.line + self.old
        for line in ("```\n%s\n```" % good, "<!--\n%s\n-->" % good,
                     "<!-- open\n" + good, "    " + good, "> " + good,
                     self.line + "`%s`" % self.old, self.line + self.old[:12],
                     good + " or so", good + "\n" + self.line + self.side):
            self.issue["body"] = "May %s go in?\n\n%s\n" % (self.new, line)
            self.assertEqual(self.run_tool(), 1, line)
            self.assertIsNone(tool.go_back(self.issue["body"])[0], line)
            self.assertIn("doesn't name", self.err[0], line)
        self.issue["body"] = "May %s go in?\n%s\n%s\n" % (self.new, good, good)
        self.assertEqual(self.run_tool(), 0, self.err)

    def test_only_from_the_decisions_own_commit(self):
        self.issue["body"] = self.decision(self.newest, self.old)
        self.refused("isn't the decision for the present pin")

    def test_only_to_a_commit_in_the_present_pins_history(self):
        # On agent-forge's default branch, but newer; and on none of it.
        for commit in self.newest, self.side:
            self.turn(commit)
            self.issue["body"] = self.decision(self.new, commit)
            self.refused("%s isn't in the present pin's history" % commit[:12])

    def test_only_from_a_commit_on_agent_forges_default_branch(self):
        self.base = self.start
        self.turn(self.side)
        self.land()
        self.turn(self.old)
        self.issue["body"] = self.decision(self.side, self.old)
        self.refused("isn't on the default branch")

    def test_the_line_opens_no_way_forward(self):
        self.base = self.start
        self.turn(self.new)
        self.issue["body"] = self.decision(self.newest, self.new)
        self.refused("names %s only as the one to go back to" % self.new)
        # Nor does one that isn't written as it should be.
        self.issue["body"] = "May %s go in? It may go back to %s." % (
            self.newest, self.new)
        self.refused("doesn't name %s in full" % self.new)

    def test_the_way_forward_of_a_decision_with_the_line(self):
        self.base = self.start
        self.turn(self.new)
        self.assertEqual(self.run_tool(), 0, self.err)
        self.assertNotIn("back to", self.out[0])

    def test_one_step_back_and_no_chain(self):
        # To newest under another decision, and back to new under that one.
        self.turn(self.newest)
        self.land()
        self.turn(self.new)
        self.issue["body"] = self.decision(self.newest, self.new)
        self.assertEqual(self.run_tool(), 0, self.err)
        self.land()
        # The first decision's line would now open the next step.
        self.turn(self.old)
        self.issue["body"] = self.decision(self.new, self.old)
        self.refused("was itself reached by going back")
        # New words for the same commit are no move.
        self.turn(self.new, " the same")
        self.land()
        self.turn(self.old)
        self.refused("was itself reached by going back")
        # Forward again, the way back is open again.
        self.turn(self.newest)
        self.land()
        self.turn(self.new)
        self.issue["body"] = self.decision(self.newest, self.new)
        self.assertEqual(self.run_tool(), 0, self.err)

    def test_the_pin_before_is_the_default_branchs(self):
        # A merge commit brings in a branch on which the pin went another way.
        self.git(self.repo, "checkout", "-q", "-B", "side", self.start)
        self.pin(self.newest + "\n")
        self.pin(self.new + "\n")
        self.git(self.repo, "checkout", "-q", "-B", "main", self.start)
        self.git(self.repo, "merge", "-q", "--no-ff", "--no-edit", "side")
        self.base = self.git(self.repo, "rev-parse", "HEAD")
        self.turn(self.old)
        self.assertEqual(self.run_tool(), 0, self.err)

    def test_no_pin_before_needs_the_owner(self):
        self.git(self.repo, "checkout", "-q", "--orphan", "bare")
        self.base = self.pin(self.new + "\n")
        self.turn(self.old)
        self.refused("the pin before the present one can't be told")
        # Nor one that names no commit, or one agent-forge doesn't have.
        self.git(self.repo, "checkout", "-q", "-B", "main", self.start)
        self.pin("main\n")
        self.base = self.pin(self.new + "\n")
        self.turn(self.old)
        self.refused("the pin before the present one can't be told")
        self.git(self.repo, "checkout", "-q", "-B", "main", self.start)
        self.pin("e" * 40 + "\n")
        self.base = self.pin(self.new + "\n")
        self.turn(self.old)
        self.refused("was itself reached by going back: eeeeeeeeeeee")

    def test_a_history_git_cannot_read_waits(self):
        real = self.r.run(self.repo)

        def run(args, **kw):
            if args[1] == "log":
                return subprocess.CompletedProcess(args, 128, "", "broken")
            return real(args, **kw)
        self.r.run = lambda repo: run
        self.refused("can't read the pin's history", 3)

    def test_the_answer_and_the_approval_as_for_the_way_forward(self):
        self.reviews[0]["body"] = "Fine."
        self.refused("quotes 777")
        self.reviews[0]["body"] = "Read 777."
        self.answers.append(answer(778, "2026-10-03T00:00:00Z"))
        self.refused("quotes 778")
        self.answers = [answer(777)]
        self.edited = "2026-10-03T00:00:00Z"
        self.refused("was edited at")
        self.edited, self.answers = None, []
        self.refused("hasn't answered")


if __name__ == "__main__":
    unittest.main()

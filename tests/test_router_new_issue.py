"""Tests for rule 30 (designs/0083): an issue labelled `Owner:<Name>`
wakes Name. One a person opened with the label on is told at once and
reminded; any other is told once, by a full run; nothing labelled
before `new_issues.json`'s time is told.
"""

import datetime
import json
import os
import tempfile
import unittest

from agent_forge import config, router
from agent_forge import rules_default as rules
from tests.helpers import example
from tests.test_forge_router import (LEADDEV, NOW, OWNER, REVIEWER,
                                     FakeGitHub, comment, issue_node,
                                     pr_node, r, response)

START = "2026-10-09T09:00:00Z"
OPENED = "2026-10-09T13:40:00Z"
WITH_IT = "2026-10-09T13:40:02Z"       # on when it was opened
LATER = "2026-10-09T13:50:00Z"         # put on afterwards
SAID = "2026-10-09T13:55:00Z"
PERSON = "someone"
LEAD = "Owner:LeadDev"


def at(minutes):
    return NOW + datetime.timedelta(minutes=minutes)


def stamp(minutes):
    return at(minutes).strftime("%Y-%m-%dT%H:%M:%SZ")


def event(name, when, who, on=True):
    return {"__typename": "LabeledEvent" if on else "UnlabeledEvent",
            "createdAt": when, "label": {"name": name},
            "actor": {"login": who}}


def new(number=30, author=PERSON, put=WITH_IT, by=None, labels=(),
        body="", comments=(), more=(), kind="User", created=OPENED,
        edited=None, editor=None, owner=LEAD):
    """An issue by `author`, labelled `owner` at `put` by `by` (its
    author, when not given). `more` are further label events."""
    node = issue_node(number, author=author, labels=[owner] + list(labels),
                      body=body, created=created, edited=edited,
                      comments=comments)
    node["title"] = "item %d" % number
    node["author"]["__typename"] = kind
    node["editor"] = {"login": editor} if editor else None
    node["ownerLabels"] = {"nodes": [event(owner, put, by or author)]
                           + list(more)}
    return node


class Case(unittest.TestCase):
    ROUTER = {}
    MORE = {}

    def project(self):
        return config.Project(dict(example(), router=dict(self.ROUTER),
                                   **self.MORE), None)

    def setUp(self):
        r.configure(self.project())
        self.addCleanup(r.configure, config.Project(example(), None))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.file = os.path.join(self.dir, "new_issues.json")
        self.write(json.dumps({"since": START}))
        self.lines, self.refuse, self.listing = [], None, None

    def write(self, text):
        with open(self.file, "w") as handle:
            handle.write(text)

    def since(self):
        with open(self.file) as handle:
            return json.load(handle)["since"]

    def run_router(self, *issues, prs=(), only=None, when=NOW, send=True,
                   **more):
        """The messages one run sends: [(session, text)]."""
        posts = []

        def post(session, text):
            posts.append((session, text))
            return self.refuse
        self.lines.clear()
        r.run(FakeGitHub(response(list(prs), list(issues))),
              rules.Roster(self.project()), self.dir, send, post, only,
              self.lines.append, when=when,
              directory=(lambda: (self.listing, None))
              if self.listing else None, **more)
        return posts

    def told(self, *issues, **more):
        """The numbers a run tells LeadDev of."""
        return [int(line[1:].split()[0]) for session, text in
                self.run_router(*issues, **more)
                if session == "WidgetLeadDev"
                for line in text.splitlines() if line.startswith("#")]


class OpenedByAPerson(Case):

    def test_told_in_the_deliverys_own_run(self):
        (session, text), = self.run_router(new(), only=[30])
        self.assertEqual(session, "WidgetLeadDev")
        self.assertIn('Your turn:\n#30 is a new issue from someone, and '
                      'yours: "item 30". Start it, or say on it when you '
                      'will or why not.', text)

    def test_the_project_owner_is_a_person(self):
        (_, text), = self.run_router(new(author=OWNER), only=[30])
        self.assertIn("a new issue from " + OWNER, text)

    def test_reminded_until_the_agent_comments(self):
        self.assertEqual(self.told(new(), only=[30]), [30])
        self.assertEqual(self.told(new(), when=at(60)), [])
        self.assertEqual(self.told(new(), when=at(121)), [30])
        self.assertIn("(reminder)", "".join(
            t for _, t in self.run_router(new(), when=at(242))))
        said = new(comments=[comment(LEADDEV, stamp(300))])
        self.assertEqual(self.told(said, when=at(600)), [])

    def test_quiet_with_a_pull_request_of_hers(self):
        mine = pr_node(41, draft=True)
        mine["body"] = "Closes #30"
        self.assertEqual(self.told(new(), prs=[mine]), [])
        other = pr_node(41, author=REVIEWER, draft=True)
        other["body"] = "Closes #30"
        self.assertEqual(self.told(new(), prs=[other]), [30])

    def test_a_minute_is_the_limit(self):
        self.assertEqual(
            self.told(new(put="2026-10-09T13:41:00Z"), only=[30]), [30])
        self.assertEqual(
            self.told(new(put="2026-10-09T13:41:01Z"), only=[30]), [])

    def test_no_title(self):
        node = new()
        node["title"] = ""
        (_, text), = self.run_router(node)
        self.assertIn("from someone, and yours. Start it", text)


class TheOtherKind(Case):

    def others(self):
        return {"by an agent": new(author=REVIEWER, kind="Bot"),
                "by the Merger": new(author="mergerwidgetagent",
                                     kind="Bot"),
                "by another App": new(author="some-tool", kind="Bot"),
                "signed by an agent": new(author=OWNER,
                                          body="Do it.\n\n— Reviewer\n"),
                "labelled later": new(put=LATER),
                "labelled later by another": new(put=LATER, by=OWNER)}

    def test_left_to_the_full_run_told_once_never_reminded(self):
        for what, node in self.others().items():
            with self.subTest(what):
                os.path.exists(os.path.join(self.dir, "state.json")) and \
                    os.remove(os.path.join(self.dir, "state.json"))
                self.assertEqual(self.told(node, only=[30]), [])
                self.assertIn("#30 LeadDev's, rule 30: left to the next "
                              "full run", self.lines)
                self.assertEqual(self.told(node), [30])
                # A delivery's run after it neither forgets nor repeats.
                self.assertEqual(self.told(node, only=[30], when=at(1)), [])
                self.assertNotIn("left to the next", "".join(self.lines))
                with open(os.path.join(self.dir, "previous.json")) as handle:
                    self.assertIn("30", json.load(handle)["items"])
                self.assertEqual(self.told(node, when=at(2)), [])
                self.assertEqual(self.told(node, when=at(9000)), [])

    def test_what_it_says(self):
        (_, text), = self.run_router(new(put=LATER, by=REVIEWER))
        self.assertIn('#30 is yours now, labelled by Reviewer: "item 30"\n',
                      text + "\n")
        (_, text), = self.run_router(new(
            31, author=OWNER, body="Do it.\n\n— Reviewer"))
        self.assertIn("#31 is yours now, labelled by Reviewer", text)

    def test_one_not_delivered_is_told_by_the_next_full_run(self):
        self.refuse = "relay unreachable"
        self.assertEqual(self.told(new(put=LATER)), [30])
        self.refuse = None
        self.assertEqual(self.told(new(put=LATER), when=at(5)), [30])
        self.assertEqual(self.told(new(put=LATER), when=at(10)), [])

    def test_thirty_in_one_go_are_one_message(self):
        issues = [new(n, put=LATER, by=OWNER) for n in range(30, 60)]
        for n in range(30, 60):
            self.assertEqual(self.run_router(*issues, only=[n]), [])
        (_, text), = self.run_router(*issues)
        self.assertEqual(sum(line.startswith("#")
                             for line in text.splitlines()), 30)

    def test_taken_off_and_put_on_again_is_new(self):
        self.assertEqual(self.told(new()), [30])
        again = new(more=[event(LEAD, LATER, PERSON, on=False),
                          event(LEAD, SAID, PERSON)])
        self.assertEqual(self.told(again, only=[30], when=at(5)), [])
        self.assertEqual(self.told(again, when=at(6)), [30])

    def test_a_dry_run_says_what_it_leaves(self):
        self.run_router(new(put=LATER), only=[30], send=False)
        self.assertIn("#30 LeadDev's, rule 30: left to the next full run",
                      self.lines)


class NotHers(Case):

    def test_her_own_issue_label_or_signature(self):
        for what, node in {
                "her issue": new(author=LEADDEV, kind="Bot"),
                "her label": new(put=LATER, by=LEADDEV),
                "her label at once": new(by=LEADDEV),
                "her signature": new(author=OWNER, body="x\n\n— LeadDev"),
                "her signature, labelled later": new(
                    author=OWNER, body="x\n\n— LeadDev", put=LATER)}.items():
            with self.subTest(what):
                self.assertEqual(self.run_router(node), [])

    def test_a_signature_under_another_login_is_only_text(self):
        # A person's issue still: told in the delivery's own run.
        self.assertEqual(self.told(new(body="x\n\n— LeadDev"), only=[30]),
                         [30])

    def test_somebody_else_labels_her_issue(self):
        self.assertEqual(self.told(new(author=LEADDEV, kind="Bot",
                                       put=LATER, by=OWNER)), [30])

    def test_a_name_that_is_no_agent(self):
        for name in ("Owner:Nobody", "Owner:Merger", "Owner:"):
            self.assertEqual(self.run_router(new(owner=name)), [])

    def test_a_comment_of_hers_since_the_label(self):
        self.assertEqual(self.told(new(
            put=LATER, comments=[comment(LEADDEV, SAID)])), [])
        self.assertEqual(self.told(new(
            put=LATER, comments=[comment(LEADDEV, WITH_IT)])), [30])

    def test_a_comment_by_another_is_rule_12s_alone(self):
        (_, text), = self.run_router(new(comments=[comment(PERSON, SAID)]))
        self.assertIn("has a comment by someone", text)
        self.assertNotIn("new issue", text)

    def test_no_label_event_says_nothing(self):
        node = new()
        node["ownerLabels"] = {"nodes": []}
        self.assertEqual(self.run_router(node), [])


class AuthorFallback(Case):
    ROUTER = {"owners": {}}

    def test_only_the_label_counts(self):
        node = new(author=LEADDEV, kind="Bot", owner="Owner:Nobody", by=OWNER)
        self.assertEqual(self.run_router(node), [])


class Waits(Case):
    ROUTER = {"quiet_labels": ["later"],
              "nightly_wake": {"label": "awaiting-nightly"}}

    def told_after(self, waiting, free, when=at(300)):
        """Nothing while `waiting`; then what tells her of `free`."""
        self.assertEqual(self.run_router(waiting, when=at(5)), [])
        return "".join(t for _, t in self.run_router(free, when=when))

    def test_a_label_taken_off(self):
        for label in ("Status:waiting-owner", "Status:waiting-external",
                      "Status:waiting-parts", "later", "awaiting-nightly"):
            for put in (WITH_IT, LATER):
                with self.subTest(label=label, put=put):
                    self.setUp()
                    off = [event(label, stamp(1), PERSON),
                           event(label, stamp(200), PERSON, on=False)]
                    text = self.told_after(
                        new(put=put, labels=[label], more=off[:1]),
                        new(put=put, more=off))
                    self.assertEqual(text.count("#30 is"), 1)

    def test_a_deferral_is_rule_24s(self):
        body = "Defer-until: 2026-10-09T16:00Z"
        for put in (WITH_IT, LATER):
            self.setUp()
            node = new(put=put, body=body)
            text = self.told_after(node, node)
            self.assertIn("Defer-until", text)
            self.assertNotIn("#30 is", text)

    def blocked(self, state, **more):
        node = new(put=LATER, body="Blocked-by: #7", **more)
        gone = {"state": state,
                "closedAt": None if state == "OPEN" else stamp(100)}

        def attach(github, repo, prs, issues):
            for issue in issues:
                issue["blockedBy"] = {7: gone}
        old = rules.lookups
        self.addCleanup(setattr, rules, "lookups", old)
        rules.lookups = (router.Lookup("blockers", attach),)
        return node

    def test_a_blocker_that_closed_is_rule_14s_and_not_told_twice(self):
        self.assertEqual(self.run_router(self.blocked("OPEN")), [])
        text = "".join(t for _, t in self.run_router(
            self.blocked("CLOSED"), when=at(120)))
        self.assertIn("carry on", text)
        self.assertNotIn("#30 is", text)
        # She clears the line, as rule 14 asks: she knows of the issue.
        hers = new(put=LATER, body="Blocked-by: none", edited=stamp(130),
                   editor=LEADDEV)
        self.assertEqual(self.run_router(hers, when=at(500)), [])
        # Somebody else cleared it before she was told anything.
        theirs = new(put=LATER, body="Blocked-by: none", edited=stamp(130),
                     editor=PERSON)
        self.assertEqual(self.told(theirs, when=at(500)), [30])

    def test_a_wait_she_ended_herself(self):
        name = "Status:waiting-owner"
        on = event(name, stamp(1), LEADDEV)
        for who, want in ((LEADDEV, []), (PERSON, [30])):
            self.setUp()
            node = new(put=LATER, more=[on, event(name, stamp(9), who,
                                                  on=False)])
            self.assertEqual(self.told(node, when=at(30)), want)

    def test_an_edit_of_hers_before_a_wait_another_ended(self):
        name = "Status:waiting-owner"
        node = new(put=LATER, edited=stamp(-5), editor=LEADDEV, more=[
            event(name, stamp(1), PERSON),
            event(name, stamp(9), PERSON, on=False)])
        self.assertEqual(self.told(node, when=at(30)), [30])

    def test_an_edit_of_hers_before_the_label(self):
        node = new(put=LATER, edited="2026-10-09T13:45:00Z", editor=LEADDEV)
        self.assertEqual(self.told(node), [30])

    def test_told_then_a_wait(self):
        name = "Status:waiting-owner"
        for put in (WITH_IT, LATER):
            for minutes, want in ((30, []), (90, [30])):
                with self.subTest(put=put, minutes=minutes):
                    self.setUp()
                    self.assertEqual(self.told(new(put=put), forget_s=3600),
                                     [30])
                    on = event(name, stamp(1), PERSON)
                    held = new(put=put, labels=[name], more=[on])
                    for m in range(5, minutes, 5):
                        self.assertEqual(self.told(
                            held, when=at(m), forget_s=3600), [])
                    free = new(put=put, more=[on, event(
                        name, stamp(minutes - 1), PERSON, on=False)])
                    self.assertEqual(self.told(
                        free, when=at(minutes), forget_s=3600), want)


class Since(Case):

    def test_the_first_run_tells_nothing_and_writes_its_time(self):
        for text in (None, "", "{", "[]", "{}", '{"since": 3}',
                     '{"since": "soon"}'):
            with self.subTest(text):
                os.remove(self.file)
                if text is not None:
                    self.write(text)
                issues = [new(), new(31, put=LATER)]
                self.assertEqual(self.run_router(*issues), [])
                self.assertEqual(self.since(), stamp(0))
                self.assertEqual(self.run_router(*issues, when=at(5)), [])
                self.assertEqual(self.told(
                    *issues, new(32, created=stamp(5), put=stamp(6)),
                    when=at(7)), [32])
                self.assertEqual(self.since(), stamp(0))

    def test_a_dry_run_writes_no_file(self):
        os.remove(self.file)
        self.run_router(new(), send=False)
        self.assertFalse(os.path.exists(self.file))

    def test_a_deliverys_run_writes_no_file(self):
        os.remove(self.file)
        self.assertEqual(self.run_router(new(), only=[30]), [])
        self.assertFalse(os.path.exists(self.file))

    def test_the_time_itself_is_old(self):
        self.write(json.dumps({"since": WITH_IT}))
        self.assertEqual(self.run_router(new()), [])

    def test_no_state_directory_no_turn(self):
        _, issues = r.fetch(FakeGitHub(response([], [new()])))
        ctx = router.Context(rules.Roster(self.project()), NOW, [], issues)
        self.assertIsNone(rules.route_issue(issues[0], ctx.roster, ctx)["who"])
        self.assertIsNone(rules.route_issue(issues[0], ctx.roster)["who"])
        self.assertEqual(list(rules.each_run(ctx)), [])


class WithTheIdleRules(Case):
    ROUTER = {"idle_offer": {"report_to": "Reviewer"}}

    def setUp(self):
        super().setUp()
        self.listing = {"complete": True, "agents": [
            {"name": "WidgetLeadDev", "status": "idle",
             "idle_since": "2026-10-09T13:30:00Z"}]}

    def test_the_second_kind_is_told_and_only_later_offered(self):
        node = new(put=LATER)
        (_, text), = self.run_router(node)
        self.assertEqual(text.count("#30"), 1)
        self.assertIn("#30 is yours now", text)
        (_, text), = self.run_router(node, when=at(5))
        self.assertIn('#30 "item 30" is yours and nothing blocks it', text)
        self.assertNotIn("it is your turn", text)

    def test_a_deliverys_run_before_it_changes_nothing(self):
        node = new(put=LATER)
        self.assertEqual(self.run_router(node, only=[30]), [])
        (_, text), = self.run_router(node)
        self.assertEqual(text.count("#30"), 1)

    def test_an_older_issue_is_offered_beside_it(self):
        old = new(29, put="2026-10-09T08:00:00Z",
                  created="2026-10-09T08:00:00Z")
        (_, text), = self.run_router(new(put=LATER), old)
        self.assertIn('#29 "item 29" is yours and nothing blocks it', text)
        self.assertEqual(text.count("#30"), 1)

    def test_the_first_kind_is_a_turn(self):
        (_, text), = self.run_router(new())
        self.assertEqual(text.count("#30"), 1)
        (_, text), = self.run_router(new(), when=at(5))
        self.assertIn("it is your turn: #30 is a new issue", text)


class Engine(Case):

    def test_full_run_must_be_true_or_false(self):
        with self.assertRaisesRegex(ValueError, "full_run"):
            r.check(router.Decision(1, "LeadDev", 1, "e", "x", full_run=1))

    def test_a_recheck_gets_the_state_directory(self):
        seen = []
        self.addCleanup(setattr, rules, "recheck", rules.recheck)
        rules.recheck = lambda item, ctx: seen.append(ctx.state_dir) or \
            rules.decide(item, ctx)
        page = {"data": {"repository": {"n30": dict(
            new(), __typename="Issue", state="OPEN")}}}
        posts = []
        r.run(FakeGitHub(response([], [new()]), page),
              rules.Roster(self.project()), self.dir, True,
              lambda s, t: posts.append(s), None, self.lines.append,
              when=NOW)
        self.assertEqual(seen, [self.dir])
        self.assertEqual(posts, ["WidgetLeadDev"])


if __name__ == "__main__":
    unittest.main()

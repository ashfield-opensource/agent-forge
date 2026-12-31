"""Tests for bin/forge-receiver-sweep, and the cursor paging it reads
with. GitHub is a fake `call` and a fake `paged`; nothing mints a token
or reaches GitHub."""

import json
import os
import tempfile
import unittest

from agent_forge import config, github
from tests.helpers import example, load_tool

sw = load_tool("forge-receiver-sweep")


def delivery(n, guid, status="OK", event="issues", action="opened"):
    return {"id": 9000000000000000000 + n, "guid": guid, "status": status,
            "status_code": 202 if status == "OK" else 500, "event": event,
            "action": action, "delivered_at": "2026-12-04T07:00:%02dZ" % n}


class ToRedeliver(unittest.TestCase):
    def test_one_per_guid_newest_first_skipping_ok_and_seen(self):
        ds = [delivery(9, "a", "failed"),   # newest attempt of a
              delivery(8, "b", "OK"),
              delivery(7, "a", "failed"),
              delivery(6, "c", "failed"),   # c failed, later OK below
              delivery(5, "c", "OK"),
              delivery(4, "d", "failed"),   # d: the receiver took it
              delivery(3, "e", "failed")]
        got = sw.to_redeliver(ds, {"d"})
        self.assertEqual([d["id"] - 9000000000000000000 for d in got],
                         [9, 3])

    def test_no_guid_is_skipped(self):
        self.assertEqual(sw.to_redeliver([{"id": 1, "status": "x"}], set()),
                         [])


class CursorPaged(unittest.TestCase):
    def pages(self, *bodies, fail_at=None):
        seen = []

        def call(url, token, scheme="Bearer"):
            n = len(seen)
            seen.append(url)
            if n == fail_at:
                return 502, {}, None
            nxt = "https://api.github.com/next?cursor=%d" % (n + 1) \
                if n + 1 < len(bodies) else None
            return 200, bodies[n], nxt
        return call, seen

    def test_follows_next_links(self):
        call, seen = self.pages([1, 2], [3, 4], [5])
        self.assertEqual(github.cursor_paged("t", "/x", 100, call),
                         (200, [1, 2, 3, 4, 5], False))
        self.assertEqual(seen[1], "https://api.github.com/next?cursor=1")

    def test_stops_at_the_limit_and_says_so(self):
        call, seen = self.pages([1, 2], [3, 4], [5])
        self.assertEqual(github.cursor_paged("t", "/x", 3, call),
                         (200, [1, 2, 3], True))
        self.assertEqual(len(seen), 2)

    def test_exactly_the_limit_at_the_end_is_not_cut(self):
        call, _ = self.pages([1, 2], [3])
        self.assertEqual(github.cursor_paged("t", "/x", 3, call),
                         (200, [1, 2, 3], False))

    def test_a_later_failure_returns_nothing(self):
        call, _ = self.pages([1, 2], [3, 4], fail_at=1)
        self.assertEqual(github.cursor_paged("t", "/x", 100, call),
                         (502, [], False))

    def test_next_link(self):
        header = ('<https://api.github.com/a?cursor=v1_9>; rel="next", '
                  '<https://api.github.com/a>; rel="first"')
        self.assertEqual(github.next_link(header),
                         "https://api.github.com/a?cursor=v1_9")
        self.assertIsNone(github.next_link('<https://x>; rel="first"'))
        self.assertIsNone(github.next_link(""))


class Main(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        self.checkout = os.path.join(root, "cron")
        self.data = example()
        self.data["receiver"]["hook_id"] = 42
        self.write()
        self.state = os.path.join(root, "state")
        self.environ = {"FORGE_STATE_DIR": self.state, "GH_TOKEN": "tok",
                        "HOME": root}
        self.repo = config.Project(self.data, None).repo
        self.posted, self.lines, self.errors, self.listed = [], [], [], []
        self.answer = 202
        self.deliveries = []

    def write(self):
        path = os.path.join(self.checkout, config.CONFIG_NAME)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            json.dump(self.data, handle)

    def seen(self, guids):
        where = os.path.join(self.state, config.Project(
            self.data, None).name, "receiver")
        os.makedirs(where, exist_ok=True)
        with open(os.path.join(where, sw.SEEN_FILE), "w") as handle:
            json.dump(guids, handle)

    def call(self, url, token, scheme="Bearer", method="GET", body=None):
        if method == "POST":
            self.posted.append(url)
            return self.answer, {"message": "nope"}
        if url.endswith("/repos/%s/hooks" % self.repo):
            return 200, [
                {"id": 7, "config": {"url": "https://ci.example.org/other"}},
                {"id": 8, "config": {"url": "https://ci.example.org/hook"}}]
        return 404, {}

    def paged(self, token, path, limit):
        self.listed.append((token, path, limit))
        return 200, self.deliveries[:limit], len(self.deliveries) > limit

    def run_main(self, *argv):
        return sw.main(["--checkout", self.checkout] + list(argv),
                       out=self.lines.append, err=self.errors.append,
                       environ=self.environ, call=self.call,
                       paged=self.paged, sleep=lambda s: None)

    def test_redelivers_what_was_missed_once_per_guid(self):
        self.deliveries = [delivery(3, "a", "failed"),
                           delivery(2, "a", "failed"),
                           delivery(1, "b", "OK")]
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(len(self.posted), 1)
        self.assertTrue(self.posted[0].endswith(
            "/repos/%s/hooks/42/deliveries/%d/attempts"
            % (self.repo, 9000000000000000003)))
        self.assertEqual(self.listed[0][0], "tok")
        self.assertIn("/hooks/42/deliveries?per_page=100", self.listed[0][1])
        self.assertEqual(self.listed[0][2], 1000)
        self.assertIn("asked GitHub to redeliver 1, 0 refused", self.lines)

    def test_skips_what_the_receiver_has_seen(self):
        self.seen(["a"])
        self.deliveries = [delivery(3, "a", "failed")]
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.posted, [])

    def refused(self, code, times, first=True):
        """`times` attempts of one GUID, newest first, the first of them
        the original unless GitHub no longer lists it."""
        self.deliveries = [
            dict(delivery(n % 60, "a", "failed"), id=n, status_code=code,
                 redelivery=not (first and n == 1))
            for n in range(times, 0, -1)]

    def test_one_that_is_too_large_is_named_and_not_asked_for(self):
        self.refused(413, 1)
        self.deliveries.append(delivery(5, "b", "failed"))
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(len(self.posted), 1)
        self.assertIn("/deliveries/9000000000000000005/", self.posted[0])
        self.assertIn("  GIVEN-UP 1 issues/opened code=413 "
                      "2026-12-04T07:00:01: too large for the receiver, not "
                      "asked for again", self.lines)
        self.assertIn("2 deliveries in the window, 2 GUIDs, 1 to redeliver",
                      self.lines)

    def test_only_the_newest_attempt_says_that_it_is_too_large(self):
        self.refused(413, 2)
        self.deliveries[0]["status_code"] = 401
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(len(self.posted), 1)

    def test_one_that_is_refused_is_asked_for_up_to_the_limit(self):
        for code in (400, 401, 499):
            for times, asked in ((1, 1), (sw.ATTEMPTS - 1, 1),
                                 (sw.ATTEMPTS, 0)):
                with self.subTest(code=code, times=times):
                    self.posted, self.lines = [], []
                    self.refused(code, times)
                    self.assertEqual(self.run_main(), 0)
                    self.assertEqual(len(self.posted), asked)
                    self.assertEqual(
                        any("refused 100 times, not asked" in l
                            for l in self.lines), not asked)

    def test_attempts_during_an_outage_are_no_refusals(self):
        self.refused(401, sw.ATTEMPTS + 5)
        for d in self.deliveries[1:7]:
            d["status_code"] = 502
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(len(self.posted), 1)
        # Nor does one end the asking, after however many refusals.
        self.refused(401, sw.ATTEMPTS + 5)
        self.deliveries[0]["status_code"] = 502
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(len(self.posted), 2)

    def test_each_delivery_has_its_own_count(self):
        self.refused(401, sw.ATTEMPTS)
        self.deliveries.insert(0, dict(delivery(5, "b", "failed"),
                                       status_code=401, redelivery=False))
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(len(self.posted), 1)
        self.assertIn("/deliveries/9000000000000000005/", self.posted[0])

    def test_an_outage_has_no_limit(self):
        for code in (0, None, 500, 502):
            with self.subTest(code=code):
                self.posted = []
                self.refused(code, sw.ATTEMPTS + 5)
                self.assertEqual(self.run_main(), 0)
                self.assertEqual(len(self.posted), 1)

    def test_an_outage_may_outlast_githubs_list(self):
        self.refused(502, 280, first=False)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(len(self.posted), 1)

    def test_one_refused_whose_first_delivery_is_gone_is_given_up(self):
        self.refused(401, 3, first=False)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.posted, [])
        self.assertTrue(self.lines[1].endswith(
            ": refused, and its first delivery is too old for GitHub's list, "
            "not asked for again"), self.lines)

    def test_but_not_when_the_first_may_lie_beyond_the_pages_read(self):
        self.data["receiver"]["sweep_pages"] = 1
        self.write()
        self.refused(401, 101)
        for d in self.deliveries[5:]:
            d["status_code"] = 502
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(len(self.posted), 1)

    def test_the_log_names_ten_given_up(self):
        self.deliveries = [dict(delivery(n, "g%d" % n, "failed"),
                                status_code=413) for n in range(12)]
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(sum("GIVEN-UP" in l for l in self.lines), 10)
        self.assertIn("  ... and 2 more given up", self.lines)

    def test_dry_run_asks_for_none(self):
        self.deliveries = [delivery(3, "a", "failed")]
        self.assertEqual(self.run_main("--dry-run"), 0)
        self.assertEqual(self.posted, [])
        self.assertIn("--dry-run: asked for none", self.lines)

    def test_a_refusal_exits_1(self):
        self.answer = 422
        self.deliveries = [delivery(3, "a", "failed")]
        self.assertEqual(self.run_main(), 1)
        self.assertTrue(self.errors[0].startswith("REFUSED "))

    def test_an_unread_list_exits_2(self):
        self.paged = lambda token, path, limit: (502, [], False)
        self.assertEqual(self.run_main(), 2)
        self.assertTrue(self.errors[0].startswith("NO-LIST:"))

    def test_the_limit_is_said(self):
        self.data["receiver"]["sweep_pages"] = 1
        self.write()
        self.deliveries = [delivery(n % 60, "g%d" % n) for n in range(150)]
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.listed[0][2], 100)
        self.assertTrue(self.lines[0].startswith("LIMIT:"))

    def test_finds_the_hook_by_path_without_hook_id(self):
        del self.data["receiver"]["hook_id"]
        self.write()
        self.assertEqual(self.run_main(), 0)
        self.assertIn("/hooks/8/deliveries", self.listed[0][1])

    def test_no_single_hook_exits_2(self):
        del self.data["receiver"]["hook_id"]
        self.data["receiver"]["path"] = "/elsewhere"
        self.write()
        self.assertEqual(self.run_main(), 2)
        self.assertTrue(self.errors[0].startswith("NO-HOOK:"))

    def test_no_token_exits_2(self):
        del self.environ["GH_TOKEN"]
        self.assertEqual(self.run_main(), 2)
        self.assertTrue(self.errors[0].startswith("NO-TOKEN:"))


class Config(unittest.TestCase):
    def problems(self, **receiver):
        data = example()
        data["receiver"].update(receiver)
        return "\n".join(config.check(data))

    def test_the_sweep_keys_are_checked(self):
        self.assertEqual(self.problems(hook_id=1, sweep_pages=3,
                                       sweep_as="Merger"), "")
        self.assertIn("receiver.sweep_pages must be at least 1",
                      self.problems(sweep_pages=0))
        self.assertIn("receiver.sweep_as 'Nobody' is not in machinery",
                      self.problems(sweep_as="Nobody"))


if __name__ == "__main__":
    unittest.main()

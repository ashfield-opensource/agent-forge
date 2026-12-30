"""checks.host_fault_alert (agent-forge #973): agents are told when run
after run on a host fails for the host, and that it works again."""

import datetime
import json
import os
import tempfile
import unittest
from unittest import mock

from agent_forge import config, host_alert
from tests import test_forge_pr_check as base
from tests.helpers import example
from tests.test_forge_pr_check import SHA_A, FakeRun, done, is_mint, pc

NOW = datetime.datetime(2026, 12, 30, 9, 0, tzinfo=datetime.timezone.utc)
MINUTE = datetime.timedelta(minutes=1)
ONCE = {"runs": 3, "retell": None}


class Record(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, host_alert.NAME)
        self.sent = []
        self.taken = True

    def fault(self, n=0, **more):
        host_alert.note_fault(self.path, "#%d aaaaaaaaaa" % n, "test",
                              "no mounts", NOW + n * MINUTE, **more)

    def tell(self, at=0, alert=ONCE):
        """What is told at `at` minutes: the kind of each message."""
        self.sent.clear()

        def send(text, what):
            self.sent.append((what, text))
            return self.taken
        host_alert.tell(self.path, alert, "check on h1", NOW + at * MINUTE,
                        send)
        return [what for what, _ in self.sent]

    def test_told_once_at_the_third_in_a_row(self):
        for n in (1, 2):
            self.fault(n)
            self.assertEqual(self.tell(), [])
        self.fault(3)
        self.assertEqual(self.tell(4), ["HOST-FAULTS-TOLD"])
        text = self.sent[0][1]
        for part in ("check on h1", "3 runs have", "2026-12-30T09:01:00Z",
                     "#3 aaaaaaaaaa", "step test", "no mounts"):
            self.assertIn(part, text)
        self.fault(5)
        self.assertEqual(self.tell(100_000), [])

    def test_a_finished_run_starts_the_count_again(self):
        self.fault(1)
        self.fault(2)
        host_alert.note_finished(self.path, NOW)
        self.assertFalse(os.path.exists(self.path))
        self.fault(3)
        self.assertEqual(self.tell(), [])

    def test_the_end_is_told_only_to_those_who_were_told(self):
        for n in (1, 2, 3):
            self.fault(n)
        self.tell(4)
        host_alert.note_finished(self.path, NOW + 9 * MINUTE)
        self.assertEqual(self.tell(9), ["HOST-WORKS-TOLD"])
        self.assertIn("2026-12-30T09:09:00Z. 3 run(s)", self.sent[0][1])
        self.assertEqual(self.tell(10), [])
        self.assertFalse(os.path.exists(self.path))

    def test_a_listed_text_is_told_at_the_first(self):
        self.fault(1, at_once=True)
        self.fault(2)
        self.assertEqual(self.tell(), ["HOST-FAULTS-TOLD"])
        self.assertEqual(self.tell(), [])

    def test_told_again_while_it_lasts_when_asked_to(self):
        alert = dict(ONCE, retell=60 * MINUTE)
        self.fault(1, at_once=True)
        self.assertEqual([len(self.tell(at, alert))
                          for at in (0, 59, 60, 61, 120)], [1, 0, 1, 0, 1])

    def test_what_nobody_took_is_tried_again(self):
        self.taken = False
        self.fault(1, at_once=True)
        host_alert.note_gave_up(self.path, "#1+#2 bbbbbbbbbb", "x", NOW)
        for _ in range(2):
            self.assertEqual(self.tell(), ["HOST-FAULTS-TOLD",
                                           "GAVE-UP-TOLD"])
        self.taken = True
        self.assertEqual(len(self.tell()), 2)
        self.assertEqual(self.tell(), [])

    def test_nothing_is_sent_that_cannot_be_remembered(self):
        # A full disk is a host fault itself: sent first and noted
        # after, the same message would go out at every tick.
        self.fault(1, at_once=True)
        host_alert.note_gave_up(self.path, "#1 x", "y", NOW)
        before = host_alert.load(self.path)
        with mock.patch.object(host_alert.json, "dump",
                               side_effect=OSError(28, "No space left")):
            for _ in range(5):
                with self.assertRaises(OSError):
                    self.tell()
                self.assertEqual(self.sent, [])
        self.assertEqual(host_alert.load(self.path), before)
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.path))), [
            host_alert.NAME, host_alert.NAME + ".lock"])
        self.assertEqual(len(self.tell()), 2)

    def test_a_sender_that_raises_leaves_it_to_be_sent_again(self):
        self.fault(1, at_once=True)

        def send(text, what):
            raise RuntimeError("no relay")
        with self.assertRaises(RuntimeError):
            host_alert.tell(self.path, ONCE, "x", NOW, send)
        self.assertEqual(self.tell(), ["HOST-FAULTS-TOLD"])

    def test_it_is_written_down_before_it_is_sent(self):
        self.fault(1, at_once=True)
        seen = []

        def send(text, what):
            seen.append(host_alert.load(self.path)["streak"].get("told"))
            return True
        host_alert.tell(self.path, ONCE, "x", NOW, send)
        self.assertEqual(seen, [host_alert.stamp(NOW)])

    def test_a_prediction_given_up_on_is_told_with_what_comes_next(self):
        host_alert.note_gave_up(self.path, "#1 bbbbbbbbbb", "no mounts", NOW)
        host_alert.note_gave_up(self.path, "#2 cccccccccc", "no mounts", NOW,
                                again="2026-12-30T09:30:00Z")
        self.assertEqual(self.tell(), ["GAVE-UP-TOLD"])
        text = self.sent[0][1]
        self.assertIn("not run again by itself", text)
        self.assertIn("one more try from 2026-12-30T09:30:00Z", text)
        self.assertEqual(self.tell(), [])

    def test_a_long_list_is_cut_and_counted(self):
        for n in range(12):
            host_alert.note_gave_up(self.path, "#%d x" % n, "y", NOW)
        self.tell()
        self.assertIn("gave up on 12 ", self.sent[0][1])
        self.assertIn("; and 2 before them", self.sent[0][1])
        self.assertNotIn("#1 x", self.sent[0][1])

    def test_a_broken_file_is_an_empty_one(self):
        for text in ("{", "[]", '{"streak": 3, "gave_up": {}}'):
            with open(self.path, "w") as handle:
                handle.write(text)
            self.assertEqual(self.tell(), [])
        self.fault(1)
        self.assertEqual(host_alert.load(self.path)["streak"]["count"], 1)


def configured(alert=None, **checks):
    data = example()
    if alert is not None:
        data["checks"]["host_fault_alert"] = alert
    data["checks"].update(checks)
    pc.configure(config.Project(data, None))


class Runs(base.Worker):
    """What a worker notes, and what its tick sends."""

    def setUp(self):
        super().setUp()
        self.addCleanup(configured)
        self.path = os.path.join(self.state_dir, host_alert.NAME)

    def broken(self, tail="mount refused", rc=127):
        plain = self.run_for()

        def run(args, **kwargs):
            if args[0] in ("make", "npm"):
                return done(args, rc, "", tail + "\n")
            return plain(args, **kwargs)
        return run

    def record(self):
        return host_alert.load(self.path)

    def test_a_host_fault_is_counted_and_a_verdict_ends_it(self):
        configured({"tell": ["LeadDev"]})
        self.queue()
        self.work(self.broken())
        streak = self.record()["streak"]
        self.assertEqual((streak["count"], streak["at_once"]), (1, False))
        self.assertIn(SHA_A[:10], streak["run"])
        self.assertIn("exit 127", streak["why"])
        # A red counts as finished: the host ran it.
        self.work(self.broken(rc=1))
        self.assertEqual(self.record(), {})

    def test_a_listed_text_anywhere_in_the_steps_output(self):
        configured({"tell": ["LeadDev"], "at_once": ["mount refused"]})
        self.queue()
        self.work(self.broken())
        self.assertTrue(self.record()["streak"]["at_once"])

    def test_a_listed_text_in_another_step_is_not_this_faults(self):
        configured({"tell": ["LeadDev"], "at_once": ["mount refused"]})
        self.queue()
        plain, seen = self.run_for(), []

        def run(args, **kwargs):
            if args[0] not in ("make", "npm"):
                return plain(args, **kwargs)
            seen.append(args)
            return done(args, 127, "", "no\n") if len(seen) == 1 \
                else done(args, 1, "", "mount refused\n")
        self.work(run)
        self.assertGreater(len(seen), 1)
        self.assertFalse(self.record()["streak"]["at_once"])

    def test_a_listed_text_makes_no_red_a_host_fault(self):
        configured({"tell": ["LeadDev"], "at_once": ["mount refused"]})
        self.queue()
        self.assertEqual(self.work(self.broken(rc=1)), 1)
        self.assertEqual(self.record(), {})

    def test_a_head_that_moved_counts_as_neither(self):
        configured({"tell": ["LeadDev"]})
        host_alert.note_fault(self.path, "#1 x", "test", "why", NOW)
        self.queue()
        self.work(self.run_for(fetched="b" * 40, here=False))
        self.assertEqual(self.record()["streak"]["count"], 1)

    def test_nothing_is_kept_without_the_setting(self):
        configured()
        self.queue()
        self.work(self.broken())
        self.assertFalse(os.path.exists(self.path))

    def test_a_note_that_fails_changes_nothing(self):
        configured({"tell": ["LeadDev"]})
        self.queue()
        with mock.patch.object(host_alert, "changing",
                               side_effect=OSError("full")):
            self.assertEqual(self.work(self.broken()), 2)
        self.assertIn("HOST-FAULT-NOTE-FAILED: full", self.lines)

    def test_a_prediction_given_up_on_is_noted(self):
        configured({"tell": ["LeadDev"]})
        for _ in range(pc.MAX_ERRORS):
            pc.worker("/repo", self.state_dir, SHA_A, 7, self.broken(),
                      self.lines.append, ahead=True)
        given = self.record().get("gave_up")
        self.assertEqual(len(given or ()), 1, self.lines)
        self.assertIn("%d host faults" % pc.MAX_ERRORS, given[0]["why"])
        due = self.state()["ahead_retry"][SHA_A]["due"]
        self.assertTrue(due)
        self.assertEqual(given[0]["again"], due)

    def test_a_prediction_that_cannot_be_prepared_is_noted_too(self):
        configured({"tell": ["LeadDev"]})
        with mock.patch.object(pc, "prepare_ahead",
                               return_value=("error", "no such commit")):
            for _ in range(pc.MAX_ERRORS):
                pc.worker("/repo", self.state_dir, SHA_A, 7, self.run_for(),
                          self.lines.append, ahead=True)
        record = self.record()
        self.assertEqual(len(record["gave_up"]), 1)
        self.assertIn("no such commit", record["gave_up"][0]["why"])
        self.assertNotIn("streak", record)

    def test_a_verdict_that_ran_no_step_says_nothing_of_the_host(self):
        configured({"tell": ["LeadDev"]})
        host_alert.note_fault(self.path, "#1 x", "test", "why", NOW)
        self.queue()
        with mock.patch.object(pc, "check", return_value=(True, [])):
            self.assertEqual(self.work(self.run_for()), 0)
        self.assertEqual(self.record()["streak"]["count"], 1)

    def test_the_tick_names_the_check_and_the_host(self):
        configured({"tell": ["LeadDev", "Reviewer"], "runs": 1})
        host_alert.note_fault(self.path, "#1 x", "test", "why", NOW)
        sent = []
        pc.tell_host_faults(self.state_dir, NOW, lambda name, text:
                            sent.append((name, text)), self.lines.append)
        self.assertEqual([name for name, _ in sent], ["LeadDev", "Reviewer"])
        self.assertIn("(`%s`) on %s: a run has" % (
            pc.STATUS_CONTEXT, pc.socket.gethostname()), sent[0][1])
        self.assertEqual(self.lines,
                         ["HOST-FAULTS-TOLD: LeadDev,Reviewer"])


class MainTells(base.StateCase):
    """Only a posting tick tells, through the sender main is given."""

    def setUp(self):
        super().setUp()
        self.addCleanup(configured)
        self.checkout = os.path.join(self._tmp.name, "cron")
        os.makedirs(os.path.join(self.checkout, ".agent-forge"))
        data = example()
        data["checks"]["host_fault_alert"] = {"tell": ["LeadDev"], "runs": 1}
        with open(os.path.join(self.checkout, config.CONFIG_NAME), "w") as f:
            json.dump(data, f)
        host_alert.note_fault(os.path.join(self.state_dir, host_alert.NAME),
                              "#1 x", "test", "why", NOW)
        self.sent = []

    def run_main(self, *argv):
        run = FakeRun((lambda a: "--show-toplevel" in a,
                       done([], 0, self.checkout + "\n")),
                      (is_mint, done([], 0, "tok\n")))
        return pc.main(
            ["--state-dir", self.state_dir] + list(argv), run,
            lambda *a: None, self.lines.append,
            environ={"HOME": self._tmp.name,
                     "FORGE_CRON_CHECKOUT": self.checkout},
            sender=lambda project, environ: lambda name, text:
            self.sent.append(name))

    def test_a_dry_run_sends_nothing(self):
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.sent, [])

    def test_a_posting_tick_sends_once(self):
        for _ in range(2):
            self.assertEqual(self.run_main("--post"), 0)
        self.assertEqual(self.sent, ["LeadDev"])
        self.assertIn("HOST-FAULTS-TOLD: LeadDev", self.lines)

    def test_a_record_that_cannot_be_written_is_said_and_no_more(self):
        with mock.patch.object(host_alert, "save",
                               side_effect=OSError("full")):
            self.assertEqual(self.run_main("--post"), 0)
        self.assertEqual(self.sent, [])
        self.assertIn("HOST-FAULTS-TELL-FAILED: full", self.lines)


class Settings(unittest.TestCase):

    def test_an_instance_inherits_it(self):
        self.addCleanup(configured)
        data = example()
        data["checks"]["host_fault_alert"] = {"tell": ["LeadDev"], "runs": 5}
        data["checks"]["instances"] = {"second": {
            "context": "second/check", "steps": []}}
        pc.configure(config.Project(data, None), "second")
        self.assertEqual(pc.HOST_FAULT_ALERT["runs"], 5)

    def problems(self, alert):
        data = example()
        data["checks"]["host_fault_alert"] = alert
        return config.check(data)

    def test_good_and_bad(self):
        self.assertEqual(self.problems({
            "tell": ["LeadDev"], "runs": 2, "at_once": ["no mounts"],
            "retell_minutes": 60}), [])
        at = "checks.host_fault_alert."
        self.assertEqual(self.problems({}), [
            at + "tell must name at least one agent"])
        self.assertEqual(self.problems({"tell": ["LeadDev"], "runs": 0}), [
            at + "runs must be at least 1"])
        self.assertEqual(self.problems(
            {"tell": ["LeadDev"], "at_once": [" "]}), [
            at + "at_once must be a list of non-empty strings"])

    def test_the_defaults(self):
        self.addCleanup(configured)
        configured()
        self.assertIsNone(pc.HOST_FAULT_ALERT)
        configured({"tell": ["LeadDev"]})
        self.assertEqual(pc.HOST_FAULT_ALERT, {
            "tell": ("LeadDev",), "runs": 3, "at_once": (), "retell": None})


if __name__ == "__main__":
    unittest.main()

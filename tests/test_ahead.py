"""agent_forge/ahead.py: when a prediction is given up on, and when it is
tried again (agent-forge #958)."""
import datetime
import unittest

from agent_forge import ahead

T0 = datetime.datetime(2026, 12, 26, 20, 30, tzinfo=datetime.timezone.utc)


def minutes(n):
    return datetime.timedelta(minutes=n)


class GivenUp(unittest.TestCase):

    def fail(self, state, times, host=True, when=T0):
        for _ in range(times):
            got = ahead.count_error(state, "top", when, host)
        return got

    def test_only_at_the_limit(self):
        state = {}
        self.assertEqual(self.fail(state, ahead.MAX_ERRORS - 1), (2, None))
        self.assertFalse(ahead.given_up(state, "top", T0))
        self.assertNotIn("ahead_retry", state)
        self.assertEqual(self.fail(state, 1), (3, T0 + minutes(15)))
        self.assertTrue(ahead.given_up(state, "top", T0))
        self.assertFalse(ahead.given_up(state, "other", T0))

    def test_one_more_try_after_a_wait_that_doubles_up_to_a_limit(self):
        state, when = {}, T0
        self.fail(state, ahead.MAX_ERRORS)
        for wait in (15, 30, 60, 120, 240, 240, 240):
            self.assertTrue(ahead.given_up(
                state, "top", when + minutes(wait) - minutes(1)), wait)
            when += minutes(wait)
            self.assertFalse(ahead.given_up(state, "top", when), wait)
            self.fail(state, 1, when=when)
        # However often: no power too large for a date.
        state["ahead_errors"]["top"] = 10 ** 6
        self.assertEqual(self.fail(state, 1)[1], T0 + minutes(240))

    def test_one_that_cannot_be_prepared_stays_given_up_on(self):
        state = {}
        self.fail(state, ahead.MAX_ERRORS)
        self.assertEqual(self.fail(state, 1, host=False), (4, None))
        self.assertNotIn("ahead_retry", state)
        self.assertTrue(ahead.given_up(state, "top", T0 + minutes(9999)))

    def test_a_host_started_since_the_fault_makes_it_due_at_once(self):
        state = {}
        self.fail(state, ahead.MAX_ERRORS)
        now = T0 + minutes(5)
        for started in (None, T0 - minutes(1), T0):
            self.assertEqual(ahead.host_started(state, started, now), [])
        self.assertTrue(ahead.given_up(state, "top", now))
        self.assertEqual(ahead.host_started(state, T0 + minutes(4), now),
                         ["top"])
        self.assertFalse(ahead.given_up(state, "top", now))
        # Said once; and a fault after that start waits as usual.
        self.assertEqual(ahead.host_started(state, T0 + minutes(4),
                                            now + minutes(1)), [])
        self.fail(state, 1, when=now + minutes(2))
        self.assertEqual(ahead.host_started(state, T0 + minutes(4),
                                            now + minutes(3)), [])
        self.assertTrue(ahead.given_up(state, "top", now + minutes(3)))

    def test_a_state_it_cannot_read_is_as_before(self):
        # A count from before this was recorded has no next try.
        for retry in ({}, {"ahead_retry": []}, {"ahead_retry": {"top": 1}},
                      {"ahead_retry": {"top": {"due": "x"}}}):
            state = dict(retry, ahead_errors={"top": ahead.MAX_ERRORS})
            self.assertTrue(ahead.given_up(state, "top", T0))
            self.assertEqual(ahead.host_started(state, T0, T0), [])
        for state in (None, {}, {"ahead_errors": []},
                      {"ahead_errors": {"top": "3"}}):
            self.assertFalse(ahead.given_up(state, "top", T0))


if __name__ == "__main__":
    unittest.main()

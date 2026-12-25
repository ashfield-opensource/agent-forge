"""Tests for designs/0078: a check instance leaves signs of life on
GitHub (`checks.instances.<name>.alive`), and the first host's check
tells agents when they stop, and when they are back."""

import datetime
import json
import os
import re
import subprocess
import unittest

from agent_forge import config
from tests.helpers import example, load_tool

from tests.test_forge_pr_check import FakeRun, StateCase, done, is_mint, pc

UTC = datetime.timezone.utc
T0 = datetime.datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
MINUTE = datetime.timedelta(minutes=1)
DAY = datetime.timedelta(days=1)
CONTEXT = "mac/check-alive"


def data(alive=None, **block):
    """The example project with an instance `mac`, with `alive`."""
    got = example()
    got["checks"]["instances"] = {"mac": dict({
        "context": "mac/check", "steps": [], "host": "mac-1",
        "poster": "LeadDev"}, **block)}
    if alive is not None:
        got["checks"]["instances"]["mac"]["alive"] = alive
    return got


def configured(alive=None, instance=None, **block):
    pc.configure(config.Project(data(alive, **block), None), instance)


def reset():
    pc.configure(config.Project(example(), None))


class GitHub:
    """Commit statuses as GitHub keeps them: at most 1000 for a commit
    and context, listed newest first. `down` answers nothing."""

    def __init__(self):
        self.kept, self.down, self.reads = {}, False, 0
        self.when, self.login = T0, "example-leaddev[bot]"

    def sign(self, sha, context, text):
        if self.down:
            return "HTTP 502 "
        page = self.kept.setdefault(sha, [])
        if sum(s["context"] == context for s in page) >= 1000:
            return "HTTP 422 too many"
        page.insert(0, {"context": context, "state": "success",
                        "description": text, "creator": {
                            "login": self.login},
                        "created_at": pc.iso(self.when)})
        return None

    def statuses(self, sha):
        self.reads += 1
        return None if self.down else self.kept.get(sha, [])[:100]


class Sender:

    def __init__(self, problem=None):
        self.sent, self.problem = [], problem

    def __call__(self, name, text):
        self.sent.append((name, text))
        return self.problem


def history(dates):
    """A run answering day_commit's rev-list from `dates`, [(sha, when
    made)], newest first, as git does."""
    def run(args, **_):
        limit = next(int(a.split("=")[1]) for a in args
                     if a.startswith("--min-age="))
        return done(args, 0, "\n".join(
            [sha for sha, at in dates if at.timestamp() <= limit][:10]))
    return run


def one_commit(args, **_):
    return done(args, 0, "a" * 40 + "\n")


class Config(unittest.TestCase):

    def problems(self, alive, **block):
        return config.check(data(alive, **block))

    def test_good_settings(self):
        for alive in ({"tell": []}, {"tell": ["LeadDev"]},
                      {"tell": ["LeadDev"], "every_minutes": 30,
                       "quiet_minutes": 60, "retell_minutes": 1}):
            self.assertEqual(self.problems(alive), [])

    def test_bad_settings(self):
        at = "checks.instances.mac.alive"
        for alive, said in (
                ({}, at + ": missing 'tell' ([] only logs)"),
                ({"tell": ["Nobody"]}, at + ".tell: 'Nobody' is not an "
                 "agent"),
                ({"tell": [], "every_minutes": 14},
                 at + ".every_minutes must be at least 15"),
                ({"tell": [], "quiet_minutes": 29},
                 at + ".quiet_minutes must be at least twice every_minutes "
                 "(30)"),
                ({"tell": [], "every_minutes": 31},
                 at + ".quiet_minutes must be at least twice every_minutes "
                 "(62)"),
                ({"tell": [], "retell_minutes": 0},
                 at + ".retell_minutes must be at least 1")):
            self.assertEqual(self.problems(alive), [said])
        self.assertIn("unknown key 'room'",
                      self.problems({"tell": [], "room": "x"})[0])
        self.assertIn("must be an object", " ".join(self.problems(True)))

    def test_the_first_host_cannot_watch_itself(self):
        said = ["checks.instances.mac.alive needs a host other than the "
                "first host's, which watches it"]
        self.assertEqual(self.problems(
            {"tell": []}, host="build.example.org"), said)
        got = data({"tell": []})
        del got["checks"]["instances"]["mac"]["host"]
        self.assertEqual(config.check(got), said)

    def test_only_an_instance_may_set_it(self):
        got = example()
        got["checks"]["alive"] = {"tell": []}
        self.assertEqual(config.check(got), [
            "checks.alive: only an instance may set it; the first host's "
            "check is the one that watches"])

    def test_the_signs_context_is_its_own(self):
        got = data({"tell": []})
        got["checks"]["context"] = CONTEXT
        self.assertIn("checks.instances.mac.alive: its signs' context, "
                      "'mac/check-alive', is another check's context",
                      config.check(got))

    def test_it_warns_when_nobody_watches_the_watcher(self):
        got = data({"tell": []})
        self.assertEqual(config.warnings(got), [])
        del got["merge"]["stall_alert"]
        self.assertEqual(len(config.warnings(got)), 1)
        self.assertIn("mac.alive without merge.stall_alert",
                      config.warnings(got)[0])
        self.assertEqual(config.warnings(data()), [])

    def test_defaults_and_the_poster(self):
        got = data({"tell": ["LeadDev"]})
        want = {"name": "mac", "context": CONTEXT, "host": "mac-1",
                "poster": "LeadDev", "tell": ("LeadDev",), "every": 15,
                "quiet": 60, "retell": 240}
        self.assertEqual(config.alive_instances(got), [want])
        del got["checks"]["instances"]["mac"]["poster"]
        self.assertEqual(config.alive_instances(got)[0]["poster"], "Merger")
        self.assertEqual(config.alive_instances(data()), [])

    def test_who_signs_and_who_watches(self):
        self.addCleanup(reset)
        configured({"tell": []}, "mac")
        self.assertEqual((pc.ALIVE["context"], pc.WATCHED), (CONTEXT, ()))
        configured({"tell": []})
        self.assertIsNone(pc.ALIVE)
        self.assertEqual([one["login"] for one in pc.WATCHED],
                         [config.Project(example(), None).bot_login(
                             "LeadDev")])
        configured()
        self.assertEqual((pc.ALIVE, pc.WATCHED), (None, ()))


class DayCommit(unittest.TestCase):
    """Against a real git: both hosts find the same commit."""

    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = os.path.join(tmp.name, "origin")
        self.git("init", "-q", "-b", "main", self.top, cwd=tmp.name)
        self.addCleanup(reset)
        reset()
        self.assertEqual(pc.MAIN, "main")

    def git(self, *args, cwd=None, at=None):
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_SYSTEM=os.devnull)
        for who in ("AUTHOR", "COMMITTER"):
            env["GIT_%s_NAME" % who] = "A"
            env["GIT_%s_EMAIL" % who] = "a@example.org"
            if at:
                env["GIT_%s_DATE" % who] = "%d +0000" % at.timestamp()
        return subprocess.run(("git",) + args, cwd=cwd or self.top, env=env,
                              check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, at, name="c"):
        self.git("commit", "-q", "--allow-empty", "-m", name, at=at)
        sha = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        return sha

    def day(self, when, top=None):
        return pc.day_commit(top or self.top, pc.day_of(when))

    def test_the_same_all_day_from_any_checkout_after_a_merge(self):
        made = [self.commit(T0 - (20 - n) * DAY) for n in range(15)]
        morning = T0.replace(hour=0)
        found = self.day(morning)
        back = 9 - pc.day_of(T0) % 10
        self.assertEqual(found, made[-1 - back])
        other = self.top + "-clone"
        self.git("clone", "-q", self.top, other)
        self.commit(morning)
        self.commit(T0)
        self.assertEqual(self.day(morning + 1439 * MINUTE), found)
        self.assertEqual(self.day(T0, other), found)
        self.assertNotEqual(self.day(T0 + DAY), found)

    def test_a_merged_branch_does_not_count(self):
        base = self.commit(T0 - 9 * DAY)
        self.git("checkout", "-q", "-b", "side")
        self.git("commit", "-q", "--allow-empty", "-m", "s", at=T0 - 5 * DAY)
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "m", "side", at=T0 - 2 * DAY)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        merge = self.git("rev-parse", "HEAD")
        self.assertEqual({self.day(T0 + n * DAY) for n in range(10)},
                         {base, merge})

    def test_few_commits_none_that_old_and_no_git(self):
        first = self.commit(T0 - DAY)
        self.assertEqual({self.day(T0 + n * DAY) for n in range(10)},
                         {first})
        self.assertEqual(self.day(T0 - DAY), "")
        self.assertIsNone(self.day(T0, os.path.dirname(self.top)))


class DueAgain(unittest.TestCase):

    def test_whole_minutes_of_the_clock(self):
        late = T0 + datetime.timedelta(seconds=50)
        self.assertTrue(pc.due_again(None, 15, T0))
        self.assertTrue(pc.due_again(late, 15, T0 + 15 * MINUTE))
        self.assertFalse(pc.due_again(T0, 15, late + 14 * MINUTE))
        self.assertTrue(pc.due_again(T0 + DAY, 15, T0))


class Signing(StateCase):

    def setUp(self):
        super().setUp()
        self.addCleanup(reset)
        configured({"tell": ["LeadDev"]}, "mac")
        self.github = GitHub()

    def tick(self, when, run=one_commit):
        self.github.when = when
        pc.leave_sign(self.state_dir, self.github, "/x", when, run,
                      self.lines.append)

    def signs(self):
        return [s["created_at"] for s in self.github.kept.get("a" * 40, [])]

    def test_one_every_so_often(self):
        for n in range(31):
            self.tick(T0 + n * MINUTE)
        self.assertEqual(self.signs(), [pc.iso(T0 + n * MINUTE)
                                        for n in (30, 15, 0)])
        sign = self.github.kept["a" * 40][0]
        self.assertEqual((sign["context"], sign["description"]),
                         (CONTEXT, "mac-1 is being started"))
        self.assertEqual(self.lines, ["ALIVE mac/check-alive on "
                                      + "a" * 10] * 3)

    def test_a_refused_one_is_tried_on_the_next_tick(self):
        self.github.down = True
        self.tick(T0)
        self.assertEqual(self.lines, ["ALIVE-FAILED: mac/check-alive on "
                                      "aaaaaaaaaa: HTTP 502 "])
        self.github.down = False
        self.tick(T0 + MINUTE)
        self.assertEqual(len(self.signs()), 1)

    def test_no_commit_to_sign(self):
        for rc in (0, 1):
            self.tick(T0, lambda args, **_: done(args, rc, ""))
        self.assertEqual(self.lines, ["ALIVE-FAILED: git names no commit of "
                                      "main made before today"] * 2)
        self.assertEqual(self.github.kept, {})

    def test_off_does_nothing(self):
        configured(None, "mac")
        self.tick(T0, None)
        self.assertEqual((self.lines, os.listdir(self.state_dir)), ([], []))

    def test_no_commit_reaches_githubs_limit(self):
        """One merge a day for ten days, then none, and no merge at
        all, from each day of the ten the commit moves over."""
        for merges in (0, 10):
            for start in range(10):
                first = T0.replace(hour=0) + start * DAY
                dates = [("%040d" % n, first + (n - 20) * DAY
                          + 60 * MINUTE)
                         for n in range(20 + merges, -1, -1)]
                count = {}
                for n in range(90):
                    sha = pc.day_commit("/x", pc.day_of(first + n * DAY),
                                        history(dates))
                    count[sha] = count.get(sha, 0) + 96
                self.assertLess(max(count.values()), 1000)


class Watching(StateCase):

    def setUp(self):
        super().setUp()
        self.addCleanup(reset)
        configured({"tell": ["LeadDev", "Reviewer"]})
        self.github, self.send = GitHub(), Sender()
        self.github.login = pc.WATCHED[0]["login"]
        self.run = one_commit

    def sign(self, when, sha="a" * 40, context=CONTEXT):
        self.github.when = when
        self.assertIsNone(self.github.sign(sha, context, "x"))

    def tick(self, when):
        pc.watch_signs(self.state_dir, self.github, "/x", when, self.send,
                       self.lines.append, self.run)

    def ticks(self, first, last):
        for n in range(first, last + 1):
            self.tick(T0 + n * MINUTE)

    def test_quiet_is_told_once_then_again_and_back_once(self):
        self.sign(T0)
        self.ticks(0, 60)
        self.assertEqual((self.lines, self.send.sent), ([], []))
        self.ticks(61, 314)
        self.assertEqual(self.lines, [
            "INSTANCE-QUIET mac since 2026-12-25T12:00:00Z",
            "INSTANCE-QUIET-TOLD: LeadDev,Reviewer"])
        self.assertEqual([name for name, _ in self.send.sent],
                         ["LeadDev", "Reviewer"])
        for part in ("instance mac (`mac/check`) on mac-1 has gone quiet",
                     "last sign of life was at 2026-12-25T12:00:00Z",
                     "`forge-pr-check --instance mac`"):
            self.assertIn(part, self.send.sent[0][1])
        self.ticks(315, 330)
        self.assertEqual(len(self.send.sent), 4)
        self.sign(T0 + 331 * MINUTE)
        self.ticks(331, 380)
        self.assertEqual(self.lines[4:], [
            "INSTANCE-BACK mac", "INSTANCE-BACK-TOLD: LeadDev,Reviewer"])
        self.assertIn("mac on mac-1 is back: its latest sign of life was at "
                      "2026-12-25T17:31:00Z", self.send.sent[-1][1])
        self.assertEqual(len(self.send.sent), 6)

    def test_it_reads_as_often_as_signs_are_left(self):
        self.ticks(0, 14)
        self.assertEqual(self.github.reads, 2)
        self.ticks(15, 15)
        self.assertEqual(self.github.reads, 4)

    def test_never_seen_counts_from_the_first_read(self):
        self.github.down = True
        self.ticks(0, 90)
        self.assertEqual(self.lines[0], "ALIVE-UNREAD mac: its signs of life "
                         "can't be read")
        self.github.down = False
        self.lines.clear()
        self.ticks(91, 151)
        self.assertEqual(self.lines, [])
        self.ticks(152, 166)
        self.assertIn("no sign of life since the first look for one, at "
                      "2026-12-25T13:31:00Z", self.send.sent[0][1])

    def test_an_unreadable_github_tells_nobody(self):
        self.sign(T0)
        self.ticks(0, 15)
        self.github.down = True
        self.ticks(16, 200)
        self.assertEqual(self.send.sent, [])
        self.assertNotIn("INSTANCE-QUIET", " ".join(self.lines))
        self.github.down = False
        self.sign(T0 + 200 * MINUTE)
        self.ticks(201, 201)
        self.assertEqual(self.send.sent, [])

    def test_nor_does_an_unreadable_git(self):
        self.sign(T0)
        self.ticks(0, 0)
        self.run = lambda args, **_: done(args, 128, "")
        self.ticks(15, 200)
        self.assertEqual(self.send.sent, [])

    def test_another_app_or_context_does_not_count(self):
        ours, self.github.login = self.github.login, "other[bot]"
        self.sign(T0 + 60 * MINUTE)
        self.github.login = ours
        self.sign(T0 + 60 * MINUTE, context="mac/check")
        self.ticks(0, 75)
        self.assertEqual(len(self.send.sent), 2)

    def test_just_after_midnight_yesterdays_sign_counts(self):
        """Eleven days without a merge: today's commit holds signs, but
        only from ten days before."""
        midnight = T0.replace(hour=0)
        self.run = history([("%040d" % n, midnight - (40 - n) * DAY)
                            for n in range(20, -1, -1)])
        today, before = (pc.day_commit("/x", pc.day_of(at), self.run)
                         for at in (midnight, midnight - DAY))
        self.assertNotEqual(today, before)
        self.assertEqual(today, pc.day_commit(
            "/x", pc.day_of(midnight) - 10, self.run))
        self.sign(midnight - 10 * DAY, today)
        self.sign(midnight - 5 * MINUTE, before)
        self.tick(midnight + MINUTE)
        self.tick(midnight + 16 * MINUTE)
        self.assertEqual((self.lines, self.send.sent), ([], []))

    def test_the_last_one_seen_counts_when_the_commit_moved(self):
        self.sign(T0)
        self.tick(T0)
        self.run = lambda args, **_: done(args, 0, "b" * 40)
        self.ticks(15, 60)
        self.assertEqual(self.lines, [])

    def test_a_message_nobody_took_is_tried_on_the_next_tick(self):
        self.sign(T0)
        self.send.problem = "relay down"
        self.ticks(0, 76)
        self.assertEqual(len(self.send.sent), 4)
        self.send.problem = None
        self.ticks(77, 100)
        self.assertEqual(len(self.send.sent), 6)
        self.sign(T0 + 101 * MINUTE)
        self.send.problem = "relay down"
        self.ticks(101, 107)
        self.send.problem = None
        self.ticks(108, 130)
        self.assertEqual(self.lines[-1],
                         "INSTANCE-BACK-TOLD: LeadDev,Reviewer")
        self.assertEqual(self.lines.count(self.lines[-1]), 1)

    def test_going_quiet_again_soon_after_is_told_too(self):
        self.sign(T0)
        self.ticks(0, 75)
        self.sign(T0 + 76 * MINUTE)
        self.ticks(76, 150)
        self.assertEqual(self.lines, [
            "INSTANCE-QUIET mac since 2026-12-25T12:00:00Z",
            "INSTANCE-QUIET-TOLD: LeadDev,Reviewer",
            "INSTANCE-BACK mac", "INSTANCE-BACK-TOLD: LeadDev,Reviewer",
            "INSTANCE-QUIET mac since 2026-12-25T13:16:00Z",
            "INSTANCE-QUIET-TOLD: LeadDev,Reviewer"])

    def test_back_untold_is_tried_on_the_very_next_tick(self):
        self.sign(T0)
        self.ticks(0, 75)
        self.sign(T0 + 76 * MINUTE)
        self.send.problem = "relay down"
        self.ticks(76, 90)
        self.assertEqual(self.lines[-1], "INSTANCE-BACK-TOLD: nobody; "
                         "LeadDev: relay down; Reviewer: relay down")
        self.send.problem = None
        self.ticks(91, 91)
        self.assertEqual(self.lines[-1],
                         "INSTANCE-BACK-TOLD: LeadDev,Reviewer")

    def test_back_is_not_told_when_quiet_never_was(self):
        self.sign(T0)
        self.send.problem = "relay down"
        self.ticks(0, 75)
        self.send = Sender()
        self.sign(T0 + 76 * MINUTE)
        self.ticks(76, 90)
        self.assertEqual(self.lines[-1], "INSTANCE-BACK mac")
        self.assertEqual(self.send.sent, [])

    def test_nobody_to_tell_only_logs(self):
        configured({"tell": []})
        self.sign(T0)
        self.ticks(0, 200)
        self.sign(T0 + 201 * MINUTE)
        self.ticks(201, 230)
        self.assertEqual(self.lines, [
            "INSTANCE-QUIET mac since 2026-12-25T12:00:00Z",
            "INSTANCE-BACK mac"])
        self.assertEqual(self.send.sent, [])

    def test_turned_off_it_is_forgotten(self):
        self.sign(T0)
        self.tick(T0)
        path = os.path.join(self.state_dir, pc.ALIVE_SEEN_NAME)
        self.assertTrue(os.path.exists(path))
        configured()
        reads = self.github.reads
        self.tick(T0 + 15 * MINUTE)
        self.assertEqual((os.listdir(self.state_dir), self.github.reads),
                         ([], reads))
        configured({"tell": ["LeadDev"]})
        self.github.kept.clear()
        self.tick(T0 + DAY)
        self.assertEqual(self.send.sent, [])

    def test_a_repository_made_today_is_not_quiet(self):
        self.run = lambda args, **_: done(args, 0, "")
        self.ticks(0, 90)
        self.assertEqual(self.send.sent, [])
        self.run = history([("c" * 40, T0)])
        self.sign(T0 + DAY, "c" * 40)
        self.tick(T0 + DAY)
        self.assertEqual(self.send.sent, [])


class Main(StateCase):
    """What a whole tick does, by its arguments."""

    def setUp(self):
        super().setUp()
        self.addCleanup(reset)
        self.checkout = os.path.join(self._tmp.name, "cron")
        os.makedirs(os.path.join(self.checkout, ".agent-forge"))
        self.github, self.send, self.pulls = GitHub(), Sender(), 0
        self.made = []

        def refs(project, call=None, note=True):
            self.made.append(note)
            return self.github
        self.addCleanup(setattr, pc, "make_refs", pc.make_refs)
        pc.make_refs = refs

    def run_main(self, alive, *argv):
        with open(os.path.join(self.checkout, config.CONFIG_NAME), "w") as f:
            json.dump(data(alive), f)
        run = FakeRun((lambda a: "--show-toplevel" in a,
                       done([], 0, self.checkout + "\n")),
                      (is_mint, done([], 0, "tok\n")),
                      (lambda a: "rev-list" in a, one_commit),
                      (lambda a: any("/pulls?" in x for x in a),
                       lambda a: done(a, self.pulls, "", "no")))
        self.lines.clear()
        return pc.main(["--state-dir", self.state_dir] + list(argv), run,
                       lambda *a: None, self.lines.append,
                       environ={"HOME": self._tmp.name,
                                "FORGE_CRON_CHECKOUT": self.checkout},
                       sender=lambda project, environ: self.send)

    ALIVE = {"tell": ["LeadDev"]}

    def test_an_idle_instance_signs_uncounted(self):
        self.assertEqual(self.run_main(self.ALIVE, "--instance", "mac",
                                       "--post"), 0)
        self.assertEqual(len(self.github.kept["a" * 40]), 1)
        self.assertEqual(self.made, [False])

    def test_no_sign_without_post_or_the_pull_requests(self):
        self.run_main(self.ALIVE, "--instance", "mac")
        self.pulls = 1
        self.assertEqual(self.run_main(self.ALIVE, "--instance", "mac",
                                       "--post"), 2)
        self.assertEqual((self.github.kept, self.made), ({}, []))

    def test_the_first_host_watches_only_when_posting(self):
        self.run_main(self.ALIVE)
        self.assertEqual(self.github.reads, 0)
        self.run_main(self.ALIVE, "--post")
        self.assertEqual(self.github.reads, 2)
        self.assertEqual(self.github.kept, {})

    def test_the_first_host_tells(self):
        old = pc.now_utc() - 2 * 60 * MINUTE
        with open(os.path.join(self.state_dir, pc.ALIVE_SEEN_NAME),
                  "w") as f:
            json.dump({"mac": {"seen": pc.iso(old)}}, f)
        self.run_main(self.ALIVE, "--post")
        self.assertEqual([name for name, _ in self.send.sent], ["LeadDev"])

    def test_off_leaves_a_tick_as_it_was(self):
        for argv in ((), ("--instance", "mac")):
            self.run_main(None, "--post", *argv)
            self.assertEqual((self.github.reads, self.github.kept,
                              self.send.sent), (0, {}, []))
            self.assertIsNone(re.search("ALIVE|INSTANCE-",
                                        "\n".join(self.lines)))

    def test_a_failure_does_not_fail_the_tick(self):
        def broken(sha):
            raise OSError("no route")
        self.github.statuses = broken
        self.assertEqual(self.run_main(self.ALIVE, "--post"), 0)
        self.assertEqual(self.lines[-1], "ALIVE-FAILED: no route")


class NobodyElseReadsThem(unittest.TestCase):

    def test_the_merger_reads_the_check_beneath_any_number(self):
        fm = load_tool("forge-merger")
        github = GitHub()
        github.when, github.login = T0, "poster[bot]"
        github.sign("a" * 40, "mac/check", "passed")
        without = fm.newest_status(github.kept["a" * 40], "mac/check",
                                   "poster[bot]")
        for _ in range(200):
            github.sign("a" * 40, CONTEXT, "mac-1 is being started")
        self.assertEqual(fm.newest_status(
            github.kept["a" * 40], "mac/check", "poster[bot]"), without)
        self.assertEqual(without, ("success", "passed"))


class Refs(unittest.TestCase):
    """The request a sign is, and that it isn't counted as a write."""

    def setUp(self):
        self.addCleanup(reset)
        self.addCleanup(setattr, pc, "WRITE_LOG", None)
        self.addCleanup(setattr, pc.github, "token", pc.github.token)
        configured({"tell": []}, "mac")
        pc.github.token = lambda *a: "tok"
        self.noted = []
        self.addCleanup(setattr, pc, "note_write", pc.note_write)
        pc.note_write = lambda *a, **k: self.noted.append(a)
        self.calls = []

    def refs(self, status, note):
        def call(url, token, scheme="Bearer", method="GET", body=None):
            self.calls.append((method, url, body))
            return status, {"message": "no"}
        return pc.make_refs(None, call, note=note)

    def test_the_status(self):
        self.assertIsNone(self.refs(201, False).sign("a" * 40, CONTEXT, "x"))
        method, url, body = self.calls[0]
        self.assertEqual(method, "POST")
        self.assertTrue(url.endswith("/statuses/" + "a" * 40))
        self.assertEqual(body, {"state": "success", "context": CONTEXT,
                                "description": "x"})
        self.assertEqual(self.noted, [])
        self.assertEqual(self.refs(403, True).sign("a" * 40, CONTEXT, "x"),
                         "HTTP 403 no")
        self.assertEqual(len(self.noted), 1)

    def test_no_token(self):
        pc.github.token = lambda *a: None
        self.assertIn("could not mint",
                      self.refs(201, False).sign("a" * 40, CONTEXT, "x"))
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()

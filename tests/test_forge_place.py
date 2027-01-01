"""Tests for bin/forge-place: builds submitted over ssh to a shared
machine (designs/0084). git, forge-queue, processes, flock and files are
real, in temporary directories; ssh, docker and systemd-run are small
scripts, and the clock of the pause is the test's."""

import contextlib
import datetime
import functools
import io
import json
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests.helpers import ROOT, Repo, load_tool

fp = load_tool("forge-place")

EXAMPLES = ROOT / "examples" / "forge-place"
TICKET = "build-20261231T081500Z-3fa2"
OLDER = "build-20261231T071500Z-0001"
OUTSIDE = "ended by a signal from outside the job; nobody cancelled it"
ONE, TWO = "a" * 64, "b" * 64

FAKE_DOCKER = """#!/bin/sh
echo "$DOCKER_HOST $*" >> "%(dir)s/docker.log"
[ -e "%(dir)s/docker.fails" ] && { echo no daemon >&2; exit 1; }
[ "$1" != ps ] && [ -e "%(dir)s/docker.busy" ] && {
    echo "removal already in progress" >&2
    . "%(dir)s/docker.busy"; exit 1; }
[ "$1" = ps ] && cat "%(dir)s/docker.ps" 2>/dev/null
exit 0
"""
# Notes what it was to start, and starts nothing.
FAKE_SYSTEMD_RUN = """#!/bin/sh
for last; do :; done
echo "$last" >> "%(dir)s/units"
"""
# Runs a scope's command at once, without a scope and without its first
# step; "scope.fails" stands for a limit that can't be put in place.
FAKE_SCOPE = """#!/bin/sh
echo "$*" >> "%(dir)s/scopes"
[ -e "%(dir)s/scope.fails" ] && { echo "no bus here" >&2; exit 1; }
while [ "$1" != inside ]; do shift; done
echo 1 > /dev/fd/$3
shift 4
exec "$@"
"""
FAKE_SYSTEMCTL = """#!/bin/sh
echo "$*" >> "%(dir)s/systemctl.log"
[ -e "%(dir)s/$2.fails" ] && { echo "won't $2" >&2; exit 1; }
[ "$2" = stop ] && exit 5
[ "$2" = show ] && {
    cat "%(dir)s/show"; mv "%(dir)s/show.next" "%(dir)s/show"; } 2>/dev/null
exit 0
"""


@functools.lru_cache(maxsize=None)
def scopes_work():
    """Whether this host has a user manager that limits memory."""
    try:
        return subprocess.run(
            ["systemd-run", "--user", "--scope", "--quiet", "--collect", "-p",
             "MemoryMax=64M", "--", "sh", "-c",
             'grep -qx 67108864 "/sys/fs/cgroup$(sed -n s/^0:://p '
             '/proc/self/cgroup)/memory.max"'],
            env=fp.bus_env(os.environ), stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def lives(pid):
    """Whether process `pid` runs; one only not yet reaped doesn't."""
    try:
        with open("/proc/%d/stat" % pid) as handle:
            return handle.read().rpartition(")")[2].split()[0] != "Z"
    except OSError:
        return False


def at(text):
    return datetime.datetime(2026, 12, 31, int(text[:2]), int(text[3:]),
                             tzinfo=datetime.timezone.utc)


class Place(unittest.TestCase):

    def setUp(self):
        self.r = Repo(self)
        self.dir = os.path.realpath(self.r.dir)
        self.state = os.path.join(self.dir, "state")
        os.makedirs(self.state)
        os.makedirs(os.path.join(self.dir, "bin"))
        self.script("docker", FAKE_DOCKER)
        self.queue = {
            "project": "places", "repo": "example/widget", "owner": "owner",
            "agents": {"One": {"slug": "one"}, "Two": {"slug": "two"}},
            "relay": {"url": "http://127.0.0.1:9"},
            "queue": {"queues": {"build": {"slots": 2,
                                           "timeout_minutes": 600}}}}
        cpus = sorted(os.sched_getaffinity(0))
        self.addCleanup(os.sched_setaffinity, 0, set(cpus))
        # Two places need two processors; on a host with one, the
        # second is only ever named.
        self.cpus = [str(cpus[0]), str(cpus[1] if len(cpus) > 1 else 4095)]
        self.settings = {
            "state_dir": self.state,
            "queue_program": str(ROOT / "bin" / "forge-queue"),
            "queue_config": os.path.join(self.dir, "queue.json"),
            "repos": {"widget": {"url": os.path.join(self.dir, "origin")}},
            "cpus": self.cpus, "limit_minutes": 200, "min_free_gb": 1,
            "max_log_mb": 1, "max_request_kb": 4, "max_waiting": 2,
            "keep_containers": "none", "pause": {
                "from": "02:45", "stop": "03:10", "open": "08:00"},
            "docker_host": "unix:///run/docker.sock",
            "docker": os.path.join(self.dir, "bin", "docker")}
        self.path = os.path.join(self.dir, "settings.json")
        self.lines = []
        self.save()

    def script(self, name, text):
        path = os.path.join(self.dir, "bin", name)
        with open(path, "w") as handle:
            handle.write(text % {"dir": self.dir})
        os.chmod(path, 0o755)

    def save(self, **changes):
        self.settings.update(changes)
        with open(self.path, "w") as handle:
            json.dump(self.settings, handle)
        with open(os.path.join(self.dir, "queue.json"), "w") as handle:
            json.dump(self.queue, handle)

    def load(self):
        return fp.load_settings(self.path)

    def text(self, name):
        try:
            with open(os.path.join(self.dir, name)) as handle:
                return handle.read()
        except OSError:
            return ""

    def running(self, *containers):
        with open(os.path.join(self.dir, "docker.ps"), "w") as handle:
            handle.write("".join("%s %s\n" % c for c in containers))

    def docker_calls(self):
        """Each call after its DOCKER_HOST."""
        return [l.partition(" ")[2] for l in self.text(
            "docker.log").splitlines()]

    def folder(self, agent, n, used):
        base = os.path.join(self.state, "kept", agent)
        os.makedirs(os.path.join(base, str(n), "deep"))
        with open(os.path.join(base, str(n), "deep", "f"), "w"):
            pass
        os.chmod(os.path.join(base, str(n), "deep"), 0o500)
        path = os.path.join(base, "%d.lock" % n)
        with open(path, "w"):
            pass
        os.utime(path, (used, used))
        return os.path.join(base, str(n))


class Settings(Place):

    def test_the_examples_hold_together(self):
        data = json.loads((EXAMPLES / "settings.json").read_text())
        data["queue_config"] = str(EXAMPLES / "queue.json")
        with open(self.path, "w") as handle:
            json.dump(data, handle)
        got = self.load()
        self.assertEqual(got["pause"], (165, 190, 480))
        self.assertEqual(len(got["cpus"]), 4)
        for line in (EXAMPLES / "authorized_keys").read_text().splitlines():
            self.assertRegex(line, r'^restrict,command="/usr/local/bin/'
                             r'forge-place gate --agent [A-Za-z]+" ssh-')

    def keys(self, *lines):
        path = os.path.join(self.dir, "keys")
        with open(path, "w") as handle:
            handle.write("".join(line + "\n" for line in lines))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = fp.main(["--settings", self.path, "check", "--keys",
                            path])
        return code, out.getvalue() + err.getvalue()

    def line(self, agent, key="AAAAC3Nz"):
        return ('restrict,command="/usr/local/bin/forge-place gate --agent '
                '%s" ssh-ed25519 %s %s' % (agent, key + agent, agent))

    def test_the_key_lines_and_the_queues_agents_are_compared(self):
        one, two = self.line("One"), self.line("Two")
        code, said = self.keys("# the agents", "", one, two)
        self.assertEqual((code, said.count("\n")), (0, 1), said)
        # A second key of the same agent is fine, as for a second host.
        self.assertEqual(self.keys(one, two, self.line("One", "B"))[0], 0)
        code, said = self.keys(one)
        self.assertEqual(code, 0)
        self.assertIn("no key line for Two", said)
        for lines, why in (
                ([one, self.line("Three")], "line 2: Three is no agent in"),
                ([one, self.line("one")], "line 2: one is no agent in"),
                ([one, one.replace("agent One", "agent Two")],
                 "line 2 has the same key as line 1"),
                ([], "no key line"), (["# none yet"], "no key line")):
            with self.subTest(why=why):
                code, said = self.keys(*lines)
                self.assertEqual(code, fp.BROKEN)
                self.assertIn(why, said)

    def test_a_key_line_that_gives_more_than_the_gate_is_found(self):
        one = self.line("One")
        for line in ("ssh-ed25519 AAAA One", one.replace("restrict,", ""),
                     one.replace("restrict,", "restrict,pty,"),
                     'environment="A=B",' + one,
                     one.replace('One" ', 'One",pty '),
                     one.replace('One" ', 'One; sh" '),
                     one.replace("/usr/local/bin/forge-place",
                                 "/bin/sh;/usr/local/bin/forge-place"),
                     one.replace("/usr/local/bin/forge-place",
                                 "/$(id)/forge-place"),
                     one.replace(" gate", " --settings /a;/bin/sh gate"),
                     one.replace(" gate", " --settings /`id` gate"),
                     one.replace("--agent One", "--agent One;id"),
                     one.replace("--agent One", "--agent $One"),
                     one.replace("--agent One", "--agent 1One"),
                     one.replace("gate", "run"),
                     one.replace("/usr/local/bin/forge-place", "/bin/sh"),
                     one.replace("/usr/local/bin/", "")):
            with self.subTest(line=line):
                code, said = self.keys(self.line("Two"), line)
                self.assertEqual(code, fp.BROKEN)
                self.assertIn("line 2 isn't in the guide's form", said)
        self.assertEqual(self.keys(one.replace(
            " gate", " --settings /etc/other.json gate"))[0], 0)

    def test_key_lines_that_cant_be_read_are_no_good_ones(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(fp.main(["--settings", self.path, "check",
                                      "--keys", self.dir + "/none"]),
                             fp.BROKEN)
        self.assertIn("the key lines", err.getvalue())
        self.queue["agents"] = {}
        self.save()
        self.assertIn("no 'agents'", self.keys(self.line("One"))[1])

    def test_the_examples_key_lines_name_the_examples_agents(self):
        said = []
        fp.check_keys({"queue_config": str(EXAMPLES / "queue.json")},
                      str(EXAMPLES / "authorized_keys"), said.append)
        self.assertEqual(said, [])

    def test_a_missing_unknown_or_empty_setting_stops_everything(self):
        for key in fp.REQUIRED:
            broken = dict(self.settings)
            del broken[key]
            with self.subTest(missing=key), open(self.path, "w") as handle:
                json.dump(broken, handle)
                handle.flush()
                with self.assertRaisesRegex(fp.Broken, repr(key)):
                    self.load()
            for empty in ("", [], {}, None, 0):
                with self.subTest(key=key, empty=empty):
                    before = self.settings[key]
                    self.save(**{key: empty})
                    with self.assertRaises(fp.Broken):
                        self.load()
                    self.save(**{key: before})
        self.save(typo=1)
        with self.assertRaisesRegex(fp.Broken, "unknown setting 'typo'"):
            self.load()
        for text in ("", "{}", "[]", "{", "null"):
            with open(self.path, "w") as handle:
                handle.write(text)
            with self.subTest(text=text), self.assertRaises(fp.Broken):
                self.load()
        os.unlink(self.path)
        with self.assertRaises(fp.Broken):
            self.load()

    def test_wrong_values_are_refused(self):
        for key, value in (
                ("cpus", ["0-1", "1-2"]), ("cpus", ["2-1", "3"]),
                ("cpus", ["x", "1"]), ("state_dir", "here"),
                ("min_free_gb", True), ("min_free_gb", 1.5),
                ("limit_minutes", -1), ("keep_containers", "all"),
                ("keep_containers", ["a b"]), ("docker_host", "tcp://x"),
                ("repos", {"a b": {"url": "x"}}),
                ("repos", {"a": {"url": "--upload-pack=x"}}),
                ("repos", {"a": {"url": "x", "kee": "/k"}}),
                ("pause", {"from": "02:45", "stop": "03:10"}),
                ("pause", {"from": "2:45", "stop": "03:10",
                           "open": "08:00"}),
                ("pause", {"from": "02:45", "stop": "08:00",
                           "open": "03:10"}),
                ("pause", {"from": "02:45", "stop": "02:45",
                           "open": "03:10"})):
            before = self.settings.get(key)
            with self.subTest(key=key, value=value):
                self.save(**{key: value})
                with self.assertRaises(fp.Broken):
                    self.load()
            self.settings.pop(key)
            if before is not None:
                self.save(**{key: before})

    def test_the_queues_own_limit_must_reach_over_the_pause(self):
        # 315 minutes of pause, 200 of the command's and 30 to spare.
        build = self.queue["queue"]["queues"]["build"]
        build["timeout_minutes"] = 545
        self.save()
        self.load()
        build["timeout_minutes"] = 544
        self.save()
        with self.assertRaisesRegex(fp.Broken, "must be 545 or more"):
            self.load()
        self.save(pause="none", limit_minutes=514)
        self.load()

    def test_the_queue_has_as_many_slots_as_there_are_places(self):
        self.queue["queue"]["queues"]["build"]["slots"] = 3
        self.save()
        with self.assertRaisesRegex(fp.Broken, "3 slots, but 'cpus' has 2"):
            self.load()
        self.queue["queue"] = {}
        self.save()
        with self.assertRaisesRegex(fp.Broken, "no queue.queues.build"):
            self.load()

    def test_the_pause_by_the_clock(self):
        got = self.load()
        for text, wanted in (("02:44", False), ("02:45", True),
                             ("07:59", True), ("08:00", False),
                             ("23:00", False)):
            self.assertIs(fp.paused(got, at(text)), wanted, text)
        self.assertEqual(fp.next_stop(got, at("02:00")), at("03:10"))
        self.assertEqual(fp.next_stop(got, at("08:00")),
                         at("03:10") + datetime.timedelta(days=1))
        self.save(pause={"from": "23:30", "stop": "00:10", "open": "06:00"},
                  limit_minutes=100)
        got = self.load()
        for text, wanted in (("23:29", False), ("23:30", True),
                             ("00:00", True), ("06:00", False)):
            self.assertIs(fp.paused(got, at(text)), wanted, text)
        self.save(pause="none")
        self.assertFalse(fp.paused(self.load(), at("03:00")))
        self.assertIsNone(fp.next_stop(self.load(), at("03:00")))


class Gate(Place):
    """An agent's key, against a real git repository and forge-queue."""

    def setUp(self):
        super().setUp()
        # These jobs run by the real clock.
        self.save(pause="none")
        self.script("systemd-run", FAKE_SYSTEMD_RUN)
        self.script("systemctl", "#!/bin/sh\necho offline\n")
        self.origin = os.path.join(self.dir, "origin")
        self.r.git(self.dir, "init", "-q", "-b", "main", self.origin)
        self.r.git(self.origin, "config", "user.name", "Tester")
        self.r.git(self.origin, "config", "user.email", "t@example.org")
        self.head = self.commit("one")
        self.environ = dict(
            os.environ, PATH=os.path.join(self.dir, "bin") + os.pathsep
            + os.environ["PATH"], SECRET="not for a job")
        runtime = os.path.join(self.dir, "run")
        os.makedirs(runtime)
        plain = fp.clean_env

        def env(*args):
            return dict(plain(*args), XDG_RUNTIME_DIR=runtime)
        patch = mock.patch.object(fp, "clean_env", env)
        patch.start()
        self.addCleanup(patch.stop)

    def commit(self, text):
        with open(os.path.join(self.origin, "f"), "w") as handle:
            handle.write(text)
        self.r.git(self.origin, "add", "f")
        self.r.git(self.origin, "commit", "-q", "-m", text)
        return self.rev("HEAD")

    def rev(self, ref):
        return subprocess.run(["git", "rev-parse", ref], cwd=self.origin,
                              capture_output=True, text=True,
                              check=True).stdout.strip()

    def gate(self, asked, body=None, agent="One"):
        self.lines = []
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        fp.gate(self.path, agent, dict(self.environ,
                                       SSH_ORIGINAL_COMMAND=asked),
                io.BytesIO(data), self.lines.append)
        return self.lines

    def submit(self, *command, agent="One", **changes):
        return self.gate("submit", dict(
            {"repo": "widget", "commit": self.head,
             "command": list(command) or ["true"]}, **changes), agent)[0]

    def refused(self, why, asked, body=None, agent="One"):
        with self.assertRaisesRegex(fp.Refused, why):
            self.gate(asked, body, agent)
        self.assertEqual(self.text("units"), "")

    def run_queued(self, ticket):
        """What the job's unit would do, up to the job's end."""
        child = subprocess.Popen(
            [sys.executable, self.settings["queue_program"], "--state-dir",
             os.path.join(self.state, "queue"), "run", ticket],
            env=self.environ, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        for _ in range(600):
            got = json.loads(self.gate("log " + ticket)[0])
            if got["over"]:
                return got
            time.sleep(0.05)
        self.fail("%s never ended: %s" % (ticket, got))

    def test_nothing_but_the_four_requests(self):
        for asked in ("", "sh", "submit x", " submit", "submit\n", "list ",
                      "list  --done", "list --all", "list; id", "list\nid",
                      "log", "log x", "log " + TICKET + "x",
                      "log ../" + TICKET, "log %s -1" % TICKET,
                      "log %s 1 2" % TICKET, "log $(id)", "cancel",
                      "cancel %s --operator" % TICKET, "run", "close",
                      "gate --agent Two", "status " + TICKET,
                      "cancel other-20261231T081500Z-3fa2"):
            with self.subTest(asked=asked):
                self.refused("takes submit, list", asked)
        self.assertEqual(os.listdir(self.state), [])

    def test_a_request_that_isnt_one_is_refused(self):
        good = {"repo": "widget", "commit": self.head, "command": ["true"]}
        for why, body in (
                ("isn't JSON", b"{"), ("isn't JSON", b"\xff"),
                ("isn't JSON", b"[" * 4000),
                ("over 4096 bytes", b" " * 4097), ("needs repo", []),
                ("needs repo", {"repo": "widget"}),
                ("needs repo", dict(good, agent="Two")),
                ("list of words", dict(good, command=[])),
                ("list of words", dict(good, command="true")),
                ("list of words", dict(good, command=["a", 1])),
                ("list of words", dict(good, command=[""])),
                ("NUL", dict(good, command=["a", "b\0c"])),
                ("isn't text", dict(good, command=["a", "\ud800"])),
                ("full commit id", dict(good, commit=self.head[:12])),
                ("full commit id", dict(good, commit="HEAD")),
                ("full commit id", dict(good, commit="--upload-pack=x")),
                ("full commit id", dict(good, commit=None)),
                ("isn't a name", dict(good, repo=["widget"])),
                ("no repository", dict(good, repo="../widget")),
                ("name isn't text", dict(good, name=1))):
            with self.subTest(why=why, body=str(body)[:60]):
                self.refused(why, "submit", body)

    def test_only_a_commit_on_a_branch_is_taken(self):
        self.r.git(self.origin, "checkout", "-q", "-b", "gone")
        gone = self.commit("two")
        self.submit(commit=gone)
        os.unlink(os.path.join(self.dir, "units"))
        self.r.git(self.origin, "checkout", "-q", "main")
        self.r.git(self.origin, "branch", "-D", "gone")
        # As a fork's pull request leaves it: fetched by its id, and on
        # no branch.
        self.r.git(self.origin, "update-ref", "refs/pull/1/head", gone)
        self.r.git(self.origin, "tag", "-a", "-m", "t", "v1")
        for commit in (gone, "0" * 40, self.rev("v1"),
                       self.rev("HEAD^{tree}")):
            with self.subTest(commit=commit):
                self.refused("isn't on a branch", "submit", {
                    "repo": "widget", "commit": commit,
                    "command": ["true"]})
        self.submit(commit=self.head)

    def test_a_build_cant_lead_the_fetch_astray(self):
        self.submit()
        clone = os.path.join(self.state, "clones", "widget")
        hook = os.path.join(clone, ".git", "hooks", "reference-transaction")
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w") as handle:
            handle.write("#!/bin/sh\necho ran >> %s/hook\n" % self.dir)
        os.chmod(hook, 0o755)
        # A ref a build's own `git fetch` writes vouches for nothing.
        self.r.git(self.origin, "checkout", "-q", "--detach")
        loose = self.commit("loose")
        self.r.git(clone, "fetch", "-q", self.origin,
                   "+HEAD:refs/remotes/origin/main")
        self.assertIn(loose, subprocess.run(
            ["git", "rev-parse", "refs/remotes/origin/main"], cwd=clone,
            capture_output=True, text=True).stdout)
        os.unlink(os.path.join(self.dir, "units"))
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(self.dir, "hook"))
        self.r.git(self.origin, "checkout", "-q", "main")
        self.commit("three")
        self.refused("isn't on a branch", "submit", {
            "repo": "widget", "commit": loose, "command": ["true"]})
        self.assertEqual(self.text("hook"), "")

    def test_a_job_cant_change_what_the_next_submission_asks(self):
        # Found by a security reader: a job's checkout shares the
        # clone's settings.
        other = os.path.join(self.dir, "other")
        self.r.git(self.dir, "clone", "-q", self.origin, other)
        self.r.git(other, "-c", "user.name=T", "-c", "user.email=t@e.org",
                   "commit", "-q", "--allow-empty", "-m", "foreign")
        foreign = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=other, capture_output=True,
            text=True, check=True).stdout.strip()
        ticket = self.submit()
        job = os.path.join(self.state, "queue", "build", ticket, "worktree")
        top = os.path.join(self.state, "clones", "widget", ".git")
        # By now a second job runs, with work of its own.
        self.r.git(job, "checkout", "-q", "-b", "none")
        with open(os.path.join(job, "f"), "w") as handle:
            handle.write("changed")
        self.r.git(job, "config", "url.%s.insteadOf" % other, self.origin)
        self.r.git(job, "config", "core.hooksPath", "/nowhere")
        self.r.git(job, "config", "filter.x.smudge",
                   "echo ran >> %s/hook; cat" % self.dir)
        for name, text in (
                ("hooks/post-checkout", "#!/bin/sh\necho ran >> %s/hook\n"
                 % self.dir), ("info/attributes", "* filter=x\n"),
                ("config.worktree", "[core]\n\tbare = true\n"),
                ("objects/info/alternates", other + "/.git/objects\n")):
            path = os.path.join(top, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as handle:
                handle.write(text)
            os.chmod(path, 0o755)
        aside = os.path.join(self.dir, "aside")
        shutil.copytree(top, aside)
        with open(os.path.join(top, "commondir"), "w") as handle:
            handle.write(aside)
        with self.assertRaisesRegex(fp.Refused, "isn't on a branch"):
            self.submit(commit=foreign)
        with open(os.path.join(top, "config")) as handle:
            self.assertEqual(handle.read(), fp.CLONE_CONFIG)
        for name in ("hooks", "info", "config.worktree", "commondir",
                     "objects/info/alternates"):
            self.assertFalse(os.path.lexists(os.path.join(top, name)), name)
        # A replaced commit isn't what is checked out.
        self.r.git(self.origin, "checkout", "-q", "main")
        before, self.head = self.head, self.commit("newer")
        self.submit(commit=self.head)
        self.r.git(job, "replace", self.head, before)
        again = self.submit(commit=self.head, agent="Two")
        with open(os.path.join(self.state, "queue", "build", again,
                               "worktree", "f")) as handle:
            self.assertEqual(handle.read(), "newer")
        self.assertEqual(subprocess.run(
            ["git", "for-each-ref", "refs/replace/"], cwd=top,
            capture_output=True, text=True, check=True).stdout, "")
        self.assertEqual(self.text("hook"), "")
        # The first job's checkout is as it was.
        self.assertEqual(subprocess.run(
            ["git", "status", "--porcelain", "--branch"], cwd=job,
            capture_output=True, text=True, check=True).stdout,
            "## none\n M f\n")

    def test_a_commit_graph_in_the_clone_vouches_for_nothing(self):
        # git believes that file about the parents of all but the tips.
        middle, tip = self.commit("second"), self.commit("third")
        self.submit(commit=tip)
        clone = os.path.join(self.state, "clones", "widget")

        def run(*args, **kwargs):
            return subprocess.run(
                ["git", "-c", "user.name=T", "-c", "user.email=t@e.org",
                 "-c", "commitGraph.generationVersion=1", *args], cwd=clone,
                capture_output=True, check=True, **kwargs).stdout
        foreign = run("commit-tree", "-p", self.head, "-m", "foreign",
                      tip + "^{tree}").decode().strip()
        run("commit-graph", "write", "--stdin-commits",
            input=("%s\n%s\n" % (tip, foreign)).encode())
        path = os.path.join(clone, ".git", "objects", "info", "commit-graph")
        with open(path, "rb") as handle:
            graph = bytearray(handle.read())
        order = sorted([self.head, middle, tip, foreign])
        start = next(int.from_bytes(graph[n + 4:n + 12], "big")
                     for n in range(8, 80, 12) if graph[n:n + 4] == b"CDAT")
        at_parent = start + order.index(middle) * 36 + 20
        graph[at_parent:at_parent + 4] = order.index(foreign).to_bytes(
            4, "big")
        os.chmod(path, 0o644)
        with open(path, "wb") as handle:
            handle.write(graph)
        self.assertIn(b"heads/main", run(
            "for-each-ref", "--contains", foreign, fp.BRANCHES))
        with self.assertRaisesRegex(fp.Refused, "isn't on a branch"):
            self.submit(commit=foreign)

    def test_a_hook_that_comes_back_at_once_doesnt_run_either(self):
        # Between the clearing and forge-queue's `git worktree add`.
        self.submit()
        path = os.path.join(self.state, "clones", "widget", ".git", "hooks",
                            "post-checkout")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\necho ran >> %s/hook\nexit 1\n"
                         % self.dir)
        os.chmod(path, 0o755)
        with mock.patch.object(fp, "renew_clone", lambda clone: None):
            self.submit(agent="Two")
        self.assertEqual(self.text("hook"), "")

    def test_what_forge_queue_says_first_hides_no_state(self):
        # Found by a reviewer: with no relay, the word that nobody was
        # told, or that a job was lost, comes before what was asked.
        told, lost = self.submit("true", name="{"), self.submit("true")
        queue = os.path.join(self.state, "queue", "build")
        for ticket, state in (
                (told, {"state": "done", "exit": 0,
                        "ended": fp.now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "delivered": False}),
                (lost, {"state": "running",
                        "started": "2026-12-31T03:00:00Z"})):
            path = os.path.join(queue, ticket, "status.json")
            with open(path) as handle:
                now = json.load(handle)
            with open(path, "w") as handle:
                json.dump(dict(now, **state), handle)
        real, heard = fp.ask_queue, []

        def ask(*args, **kwargs):
            got = real(*args, **kwargs)
            heard.append(got.stdout)
            return got
        with mock.patch.object(fp, "ask_queue", ask):
            listed = self.gate("list --done")
            for ticket, state in ((told, "done"), (lost, "lost")):
                got = json.loads(self.gate("log " + ticket)[0])
                self.assertEqual((got["state"], got["over"]), (state, True))
        self.assertIn("lost: " + lost, heard[0])
        self.assertEqual(sorted(line.split()[:2] for line in listed),
                         sorted([["done", told], ["lost", lost]]))
        # And with such lines in front of the state itself.
        first = ("lost: %s (One's runner is gone)\n"
                 "NOT TOLD One: %s: {\n" % (OLDER, OLDER))

        def noisy(*args, **kwargs):
            got = real(*args, **kwargs)
            got.stdout = first + got.stdout
            return got
        with mock.patch.object(fp, "ask_queue", noisy):
            got = json.loads(self.gate("log " + told)[0])
            self.assertEqual((got["state"], got["exit"]), ("done", 0))
            self.assertEqual(len(self.gate("list --done")), 2)

    def test_what_a_build_set_for_its_user_doesnt_reach_the_checkout(self):
        home = os.path.join(self.dir, "home")
        os.makedirs(home)
        with open(os.path.join(home, "attributes"), "w") as handle:
            handle.write("* filter=x\n")
        with open(os.path.join(home, ".gitconfig"), "w") as handle:
            handle.write("[core]\n\tattributesFile = %s/attributes\n"
                         "[filter \"x\"]\n\tsmudge = \"echo ran >> "
                         "%s/hook; cat\"\n" % (home, self.dir))
        env = fp.clean_env
        with mock.patch.object(fp, "clean_env", lambda *args: dict(
                env(*args), HOME=home)):
            self.submit()
        self.assertEqual(self.text("hook"), "")

    def test_the_key_the_settings_name_is_the_one_ssh_uses(self):
        self.script("ssh", "#!/bin/sh\necho \"$*\" > \"%(dir)s/ssh.log\"\n"
                    "exit 1\n")
        self.save(repos={"widget": {"url": "git@example.org:x.git",
                                    "key": "~/a key"}})
        with mock.patch.dict(os.environ, PATH=self.environ["PATH"]), \
                self.assertRaisesRegex(fp.Broken, "git fetch of widget"):
            self.submit()
        said = self.text("ssh.log")
        self.assertIn("-i %s/a key " % os.path.expanduser("~"), said)
        for option in ("-F /dev/null", "StrictHostKeyChecking=yes",
                       "UserKnownHostsFile=/dev/null", "BatchMode=yes"):
            self.assertIn(option, said)

    def test_the_words_arrive_as_they_were_sent(self):
        words = ["-x", "--", "$HOME", "$$", "%h", "a  b", "; id", "new\nline",
                 '"q"', "*", "\u00e4", ""]
        # A configuration of the branch's own sets nothing.
        os.makedirs(os.path.join(self.origin, ".agent-forge"))
        with open(os.path.join(self.origin, ".agent-forge", "config.json"),
                  "w") as handle:
            handle.write("{}")
        self.r.git(self.origin, "add", ".")
        self.head = self.commit("with a configuration")
        ticket = self.submit(
            sys.executable, "-c", "import json, os, sys; print(json.dumps("
            "[sys.argv[1:], dict(os.environ), open('f').read()]))", *words)
        self.assertEqual(self.text("units").split(), [ticket])
        with open(os.path.join(self.state, "queue", "build",
                               ticket + ".json")) as handle:
            command = json.load(handle)["command"]
        self.assertEqual(command[1:7], [
            "-I", str(ROOT / "bin" / "forge-place"), "--settings", self.path,
            "run", "--"])
        got = self.run_queued(ticket)
        self.assertEqual((got["state"], got["exit"], got["agent"]),
                         ("done", 0, "One"))
        said, env, content = json.loads(self.gate("log %s 1" % ticket)[1])
        self.assertEqual(said, words)
        self.assertEqual(content, "with a configuration")
        self.assertEqual(env["FORGE_PLACE_TICKET"], ticket)
        self.assertEqual(env["FORGE_PLACE_LABEL"], "forge-place=" + ticket)
        self.assertIn(env["FORGE_PLACE_CPUS"], self.cpus)
        self.assertEqual(env["FORGE_PLACE_CACHE"],
                         os.path.join(self.state, "kept", "One", "0"))
        for name in ("SECRET", "FORGE_CONFIG", "SSH_ORIGINAL_COMMAND",
                     *fp.QUEUES_GIT):
            self.assertNotIn(name, env)

    def test_only_its_own_agent_cancels_a_job(self):
        ticket = self.submit("sleep", "60")
        with self.assertRaisesRegex(fp.Refused, "One's"):
            self.gate("cancel " + ticket, agent="Two")
        self.assertIn(" One  sleep 60 ", self.gate("list", agent="Two")[0])
        self.gate("cancel " + ticket)
        got = json.loads(self.gate("log " + ticket, agent="Two")[0])
        self.assertEqual((got["state"], got["over"]), ("cancelled", True))
        self.assertEqual(self.gate("list"), ["no jobs"])
        done, = self.gate("list --done")
        self.assertIn(ticket, done)
        self.assertNotIn("NOT TOLD", done)

    def test_an_unknown_ticket_or_agent(self):
        for asked in ("log ", "cancel "):
            with self.assertRaisesRegex(fp.Refused, "no ticket"):
                self.gate(asked + TICKET)
        with self.assertRaisesRegex(fp.Broken, "not one of"):
            self.submit(agent="Three")
        with self.assertRaisesRegex(fp.Broken, "no agent's name"):
            self.gate("list", agent="../One")

    def test_an_agent_may_have_so_many_jobs_waiting(self):
        self.submit()
        self.submit()
        with self.assertRaisesRegex(fp.Refused, "2 of your jobs"):
            self.submit()
        self.submit(agent="Two")

    def test_a_log_is_shown_not_obeyed_and_can_be_cut(self):
        ticket = self.submit("printf", "a\\033[2Jb\\r\\nc\\302\\205d\\n1\\n2\\n")
        self.run_queued(ticket)
        # forge-untimed's word that there is no user manager comes first.
        self.assertEqual(self.gate("log " + ticket)[1].split("\n", 1)[1],
                         "a\\x1b[2Jb\nc\\x85d\n1\n2")
        self.assertEqual(self.gate("log %s 2" % ticket)[1], "1\n2")
        self.assertEqual(len(self.gate("log %s 0" % ticket)), 1)
        self.assertEqual(fp.visible("a\u202eb\tc"), "a\\u202eb\tc")

    def test_a_name_holds_nothing_odd(self):
        ticket = self.submit(name="-n %h\n\x1b" + "x" * 100)
        self.assertEqual(json.loads(self.gate("log " + ticket)[0])["name"],
                         ("-n  h  " + "x" * 100)[:60])

    def test_the_list_ends_with_the_kept_folders(self):
        os.makedirs(os.path.join(self.state, "kept", "Two", "0"))
        lock = os.path.join(self.state, "kept", "Two", "0.lock")
        with open(lock, "w") as handle:
            json.dump({"bytes": 81300000000, "all": True, "at": "x\x1b"},
                      handle)
        none, kept, disk = self.gate("list")
        self.assertEqual(none, "no jobs")
        self.assertIn("Two/0  81.3 GB at x\\x1b; last used ", kept)
        self.assertTrue(disk.startswith("disk "), disk)
        self.assertEqual(self.gate("list --done"), ["no jobs"])

    def test_a_job_that_waits_for_the_places_is_listed_as_waiting(self):
        ticket = self.submit("sleep", "60")
        job = os.path.join(self.state, "queue", "build", ticket)
        with open(os.path.join(job, "status.json"), "w") as handle:
            json.dump({"state": "running",
                       "started": "2026-12-31T03:00:00Z"}, handle)
        fp.write_json(os.path.join(job, "place.json"),
                      {"text": "waits for the places", "waits": True})
        # Its runner lives, by the lock forge-queue looks for.
        with fp.lock(job + ".json"):
            line, = self.gate("list")
            got = json.loads(self.gate("log " + ticket)[0])
        self.assertTrue(line.startswith("waiting "), line)
        self.assertTrue(line.endswith("; waits for the places"), line)
        self.assertNotIn("running", line)
        self.assertEqual((got["state"], got["over"], got["note"]),
                         ("waiting", False, "waits for the places"))


class Job(Place):
    """One job, run in this process."""

    def setUp(self):
        super().setUp()
        self.now = at("12:00")
        self.slept = []
        self.sunk = b""
        os.makedirs(os.path.join(self.state, "queue", "build", TICKET))
        self.environ = dict(os.environ, FORGE_QUEUE_TICKET=TICKET,
                            FORGE_AGENT="One", FORGE_CONFIG="/x")

    def sleep(self, seconds):
        self.slept.append(seconds)
        if seconds == fp.OPEN_POLL_S:
            self.now += datetime.timedelta(minutes=30)
        else:
            time.sleep(0.01)

    def sink(self, data):
        self.sunk += data

    def go(self, *command):
        return fp.run_job(self.path, list(command), self.environ,
                          self.lines.append, self.sink, lambda: self.now,
                          self.sleep)

    def note(self):
        return json.loads(self.text("state/queue/build/%s/place.json"
                                    % TICKET))


class Run(Job):
    """What a job runs in its place."""

    def test_the_command_gets_its_place(self):
        self.save(docker_host="unix:///run/other.sock")
        self.environ.update(fp.QUEUES_GIT)
        code = self.go(sys.executable, "-c", "import os; print(os.environ["
                       "'FORGE_PLACE_CPUS'], sorted(os.sched_getaffinity(0)),"
                       " 'FORGE_CONFIG' in os.environ or any(k.startswith("
                       "'GIT_CONFIG') for k in os.environ))")
        self.assertEqual(code, 0)
        self.assertEqual(self.sunk.decode(), "%s [%s] False\n" % (
            self.cpus[0], self.cpus[0]))
        self.assertEqual(self.text("docker.log").splitlines(), [
            "unix:///run/other.sock ps --no-trunc --format {{.ID}} "
            "{{.Names}} --all --filter label=forge-place=" + TICKET])

    def test_the_exit_status_is_the_commands(self):
        self.assertEqual(self.go("sh", "-c", "exit 7"), 7)
        self.assertEqual(self.go("sh", "-c", "kill -9 $$"), 137)
        self.assertEqual(self.go("no-such-program"), 127)
        self.assertIn(b"no-such-program", self.sunk)

    def test_what_it_left_running_is_ended_with_it(self):
        pids = os.path.join(self.dir, "pids")
        script = ("(setsid sh -c 'echo $$ >> %s; trap \"\" TERM; "
                  "while :; do sleep 1; done' &); while ! [ -s %s ]; do "
                  "sleep 0.05; done" % (pids, pids))
        with mock.patch.object(fp, "KILL_WAIT_S", 0.3):
            self.assertEqual(self.go("sh", "-c", script), 0)
        self.assertFalse(lives(int(self.text("pids"))))

    def test_its_containers_are_removed_at_the_end(self):
        self.running((ONE, "mine"))
        self.go("true")
        self.assertEqual(self.docker_calls()[-1],
                         "rm --force --volumes " + ONE)
        self.assertEqual(self.text("state/places/0"), "")

    def test_a_container_that_goes_by_itself_is_no_failure(self):
        # docker refuses to remove what `docker run --rm` is removing.
        self.running((ONE, "going"))
        with open(os.path.join(self.dir, "docker.busy"), "w") as handle:
            handle.write(': > "%s/docker.ps"' % self.dir)
        fp.end_labelled(self.load(), TICKET)
        self.assertEqual([c.split()[0] for c in self.docker_calls()],
                         ["ps", "rm", "ps"])
        # One that stays is one.
        self.running((ONE, "stays"))
        with open(os.path.join(self.dir, "docker.busy"), "w"):
            pass
        with self.assertRaisesRegex(fp.Broken, "in progress"):
            fp.end_labelled(self.load(), TICKET)

    def test_the_pause_ends_the_others_though_its_own_cant_be(self):
        self.save(pause={"from": "03:05", "stop": "03:10", "open": "08:00"})
        self.now = at("03:00")
        self.running((ONE, "stays"))
        with open(os.path.join(self.dir, "docker.busy"), "w"):
            pass
        plain = self.sink

        def sink(data):
            plain(data)
            self.now = at("03:10")
        self.sink = sink
        with mock.patch.object(fp, "END_WAIT_S", 0):
            self.assertEqual(self.go("sh", "-c", "echo x; exec sleep 60"),
                             fp.ENDED_EARLY)
        self.assertIn("containers may be left", "".join(self.lines))
        self.assertEqual(self.docker_calls()[-1], "kill " + ONE)

    def test_a_container_somebody_else_just_ended_is_no_failure(self):
        # At the pause's second time the jobs and the timer end the same.
        self.running((ONE, "stray"))
        with open(os.path.join(self.dir, "docker.busy"), "w") as handle:
            handle.write(': > "%s/docker.ps"' % self.dir)
        with mock.patch.object(fp, "END_WAIT_S", 0):
            self.assertEqual(fp.end_all(self.load()), ["stray"])
            self.running((ONE, "stays"))
            with open(os.path.join(self.dir, "docker.busy"), "w"):
                pass
            with self.assertRaisesRegex(fp.Broken, "in progress"):
                fp.end_all(self.load())

    def test_a_failing_disk_before_the_start_is_a_job_not_started(self):
        with mock.patch.object(fp, "kept_folder",
                               side_effect=OSError("no space left")):
            self.assertEqual(self.go("echo", "ran"), fp.NOT_STARTED)
        self.assertEqual(self.sunk, b"")
        self.assertIn("no space left", self.note()["text"])

    def test_its_place_names_it_while_it_runs(self):
        self.go("cat", os.path.join(self.state, "places", "0"))
        self.assertEqual(self.sunk.decode(), TICKET)

    def test_a_pause_that_begins_while_room_is_made_is_kept(self):
        self.now = at("02:40")

        def clear(*_):
            if self.now < at("02:45"):
                self.now = at("02:50")
            return True
        with mock.patch.object(fp, "clear_disk", clear):
            self.assertEqual(self.go("true"), 0)
        self.assertGreaterEqual(self.now, at("08:00"))

    def test_a_killed_jobs_containers_go_before_the_next_starts(self):
        os.makedirs(os.path.join(self.state, "places"))
        with open(os.path.join(self.state, "places", "0"), "w") as handle:
            handle.write(OLDER)
        self.running((ONE, "older"))
        self.go("true")
        calls = self.docker_calls()
        self.assertIn("label=forge-place=" + OLDER, calls[0])
        self.assertEqual(calls[1], "rm --force --volumes " + ONE)
        # And when docker can't say, the job isn't started beside them.
        with open(os.path.join(self.state, "places", "0"), "w") as handle:
            handle.write(OLDER)
        with open(os.path.join(self.dir, "docker.fails"), "w"):
            pass
        self.sunk = b""
        self.assertEqual(self.go("echo", "ran"), fp.NOT_STARTED)
        self.assertEqual(self.sunk, b"")
        self.assertIn("no daemon", self.note()["text"])
        self.assertEqual(self.text("state/places/0"), OLDER)

    def test_containers_docker_cant_name_are_never_guessed_at(self):
        for listed in ("short name\n", "\n", "%s -rf\n" % ONE, "error\n"):
            with open(os.path.join(self.dir, "docker.ps"), "w") as handle:
                handle.write(listed)
            for act in (lambda: fp.end_labelled(self.load(), TICKET),
                        lambda: fp.end_all(self.load())):
                with self.subTest(listed=listed), \
                        self.assertRaises(fp.Broken):
                    act()
        self.running((ONE, "stray"))
        with self.assertRaises(fp.Broken):
            fp.end_labelled(self.load(), "")
        self.assertEqual({call.split()[0] for call in self.docker_calls()},
                         {"ps"})

    def test_one_due_in_the_pause_waits_longer_than_its_limit_and_runs(self):
        # Five hours of waiting, and a command's limit of 200 minutes.
        self.now = at("02:50")
        notes = []
        plain = fp.write_json
        with mock.patch.object(fp, "write_json", lambda path, value: (
                notes.append(value), plain(path, value))):
            self.assertEqual(self.go("echo", "ran"), 0)
        self.assertEqual(self.sunk, b"ran\n")
        self.assertGreaterEqual(self.now, at("08:00"))
        self.assertEqual(notes[0], {
            "text": "waits for the places to open at 08:00Z", "waits": True})
        self.assertEqual(self.note(), {"text": "", "waits": False})

    def test_one_running_at_the_second_time_is_ended_with_every_container(
            self):
        self.save(keep_containers=["lasting"])
        self.now = at("03:00")
        self.save(pause={"from": "03:05", "stop": "03:10", "open": "08:00"})
        self.running((ONE, "stray"), (TWO, "lasting"))

        def later():
            while not self.sunk:
                time.sleep(0.01)
            self.now = at("03:10")
        clock = threading.Thread(target=later)
        clock.start()
        code = self.go("sh", "-c", "echo began; exec sleep 60")
        clock.join()
        self.assertEqual((code, self.sunk), (fp.ENDED_EARLY, b"began\n"))
        self.assertEqual(self.note()["text"], "ended for the pause at 03:10Z")
        self.assertEqual(self.docker_calls()[-1], "kill " + ONE)

    def test_one_past_its_limit_is_ended(self):
        got = self.load()
        got["limit_minutes"] = 0.005
        code, why = fp.supervise(got, ["sleep", "60"], dict(os.environ),
                                 self.sink, ticket=TICKET)
        self.assertEqual(code, fp.ENDED_EARLY)
        self.assertIn("time limit", why)

    def test_a_log_past_its_size_is_cut_and_says_so(self):
        self.assertEqual(self.go(
            sys.executable, "-c", "print('x' * 3000000); print('end')"), 0)
        self.assertEqual(self.sunk[:1000000], b"x" * 1000000)
        self.assertEqual(self.sunk[1000000:].strip().decode(),
                         "forge-place: the log is full at 1 MB; what comes "
                         "after this is dropped")

    def start(self, script):
        """`script` as a job of its own process, in its own group."""
        self.save(pause="none")  # It goes by the real clock.
        child = subprocess.Popen(
            [sys.executable, "-I", str(ROOT / "bin" / "forge-place"),
             "--settings", self.path, "run", "--", "sh", "-c", script],
            env=self.environ, stdout=subprocess.PIPE, text=True,
            start_new_session=True)
        self.addCleanup(child.stdout.close)
        return child

    def cancel_mark(self):
        """What forge-queue leaves before it stops a job."""
        with open(os.path.join(self.state, "queue", "build", TICKET,
                               "cancel"), "w", encoding="utf-8"):
            pass

    def test_a_cancelled_job_ends_what_it_started(self):
        self.running((ONE, "mine"))
        child = self.start("echo $$; exec sleep 60")
        pid = int(child.stdout.readline())
        self.cancel_mark()
        child.send_signal(signal.SIGTERM)
        self.assertEqual(child.wait(timeout=20), 143)
        self.assertFalse(lives(pid))
        self.assertEqual(self.note()["text"], "cancelled")
        self.assertEqual(child.stdout.read(), "")
        self.assertEqual(self.docker_calls()[-1],
                         "rm --force --volumes " + ONE)

    def test_a_signal_from_outside_is_not_called_a_cancel(self):
        self.running((ONE, "mine"))
        child = self.start("echo $$; exec sleep 60")
        pid = int(child.stdout.readline())
        child.send_signal(signal.SIGTERM)
        self.assertEqual(child.wait(timeout=20), 143)
        self.assertFalse(lives(pid))
        self.assertEqual(self.note()["text"], OUTSIDE)
        self.assertEqual(child.stdout.read(),
                         "forge-place: %s\n" % OUTSIDE)
        self.assertEqual(self.docker_calls()[-1],
                         "rm --force --volumes " + ONE)

    def test_a_job_ended_for_want_of_memory_says_so(self):
        def ended(*_):
            raise fp.Stopped()
        self.addCleanup(signal.signal, signal.SIGTERM,
                        signal.getsignal(signal.SIGTERM))
        memory = ("ended for want of memory: the kernel killed a process of "
                  "this job, and the system ended the rest")
        for kills, text in (([0, 1], memory), ([2, 3], memory),
                            ([2, 2], OUTSIDE)):
            with self.subTest(kills=kills), \
                    mock.patch.object(fp, "supervise", ended), \
                    mock.patch.object(fp, "memory_kills",
                                      side_effect=list(kills)):
                self.lines.clear()
                self.assertEqual(self.go("true"), 143)
                self.assertEqual(self.note()["text"], text)
                self.assertIn("forge-place: " + text, self.lines)
        self.cancel_mark()
        with mock.patch.object(fp, "supervise", ended), \
                mock.patch.object(fp, "memory_kills", side_effect=[0, 1]):
            self.assertEqual(self.go("true"), 143)
        self.assertEqual(self.note()["text"], "cancelled")

    def test_the_kernels_count_is_read_from_the_own_group(self):
        own = os.path.join(self.dir, "cgroup")
        events = os.path.join(self.dir, "root", "a.slice", "b.scope")
        os.makedirs(events)

        def count(group, text):
            with open(own, "w", encoding="utf-8") as handle:
                handle.write(group)
            with open(os.path.join(events, "memory.events"), "w",
                      encoding="utf-8") as handle:
                handle.write(text)
            return fp.memory_kills(own, os.path.join(self.dir, "root"))
        two = "low 0\noom 5\noom_kill 2\noom_group_kill 0\n"
        self.assertEqual(count("0::/a.slice/b.scope\n", two), 2)
        self.assertEqual(count("5:memory:/x\n0::/a.slice/b.scope\n", two), 2)
        for group, text in (("0::/a.slice/other\n", two), ("", two),
                            ("5:memory:/a.slice/b.scope\n", two),
                            ("0::/a.slice/b.scope\n", "oom 5\n"),
                            ("0::/a.slice/b.scope\n", "oom_kill x\n")):
            with self.subTest(group=group, text=text):
                self.assertEqual(count(group, text), 0)
        self.assertEqual(fp.memory_kills(own + "-none"), 0)

    def test_a_job_ended_while_it_waits_says_so(self):
        def ended(_seconds):
            raise fp.Stopped()
        before = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, before)
        self.now = at("03:00")
        self.assertTrue(fp.paused(self.load(), self.now))
        for text, mark in ((OUTSIDE, lambda: None),
                           ("cancelled", self.cancel_mark)):
            with self.subTest(text=text), \
                    mock.patch.object(self, "sleep", ended):
                mark()
                self.assertEqual(self.go("true"), 143)
                self.assertEqual(self.note()["text"],
                                 text + " (before it started)")

    def test_a_scripts_kill_0_ends_only_the_script(self):
        child = self.start("kill 0; sleep 60")
        self.assertEqual(child.wait(timeout=20), 143)
        # The job ended by itself: forge-place went on to its end.
        self.assertEqual(self.note()["text"], "")
        self.assertEqual(child.stdout.read(), "")

    def test_two_jobs_of_one_agent_get_two_places_and_two_folders(self):
        got = self.load()
        first, second = fp.take_place(got), fp.take_place(got)
        self.assertEqual((first[0], second[0]), (0, 1))
        one, two = fp.kept_folder(got, "One"), fp.kept_folder(got, "One")
        self.assertEqual([os.path.basename(k[1]) for k in (one, two)],
                         ["0", "1"])
        self.assertTrue(fp.kept_folder(got, "Two")[1].endswith("Two/0"))
        for held in (first[1], second[1], one[0], two[0]):
            held.close()
        self.assertEqual(fp.kept_folder(got, "One")[1], one[1])

    def test_the_longest_unused_folder_goes_first_and_one_in_use_never(self):
        got = self.load()
        busy, old, new = (self.folder(*one) for one in (
            ("One", 0, 1), ("Two", 0, 2), ("One", 1, 3)))
        in_use = fp.lock(busy + ".lock")
        self.addCleanup(in_use.close)
        room = iter([0.5, 1.5])
        self.assertTrue(fp.clear_disk(got, self.lines.append,
                                      lambda path: next(room)))
        self.assertEqual([os.path.exists(p) for p in (busy, old, new)],
                         [True, False, True])
        self.assertEqual(self.lines, [
            "forge-place: deleted the kept folder Two/0 to make room"])
        # Not enough yet: the next goes, never the one in use.
        self.assertFalse(fp.clear_disk(got, self.lines.append,
                                       lambda path: 0.5))
        self.assertEqual([os.path.exists(p) for p in (busy, new)],
                         [True, False])
        # Enough free: nothing goes.
        kept = self.folder("Two", 1, 1)
        self.assertTrue(fp.clear_disk(got, self.lines.append,
                                      lambda path: 1))
        self.assertTrue(os.path.exists(kept))
        # Nothing said how much is to be free: nothing goes either.
        for unset in (None, 0, ""):
            with self.assertRaises(fp.Broken):
                fp.clear_disk(dict(got, min_free_gb=unset),
                              self.lines.append, lambda path: 0)
        self.assertTrue(os.path.exists(kept))

    def listed(self, *running):
        return fp.folder_lines(self.load(), set(running), lambda path: 934.6)

    def test_a_job_notes_the_size_of_its_folder_for_the_list(self):
        self.assertEqual(self.listed(), [])
        write = ("import os; os.chdir(os.environ['FORGE_PLACE_CACHE']); "
                 "os.mkdir('d'); open('d/f', 'wb').write(b'x' * 3000000); "
                 "os.link('d/f', 'g'); os.symlink('/', 'h')")
        self.assertEqual(self.go(sys.executable, "-c", write), 0)
        size, all_of_it = fp.folder_size(
            os.path.join(self.state, "kept", "One", "0"),
            time.monotonic() + 60)
        self.assertTrue(all_of_it)
        self.assertTrue(3000000 <= size < 3200000, size)
        kept, disk = self.listed()
        self.assertRegex(kept, r"^kept       One/0  0\.0 GB at "
                         r"2026-12-31T12:00:00Z; last used "
                         r"20[-0-9]{8}T[0-9:]{8}Z$")
        self.assertEqual(disk, "disk       935 GB free; under 1 GB the kept "
                         "folders go, the longest unused first")
        self.assertTrue(self.listed(TICKET)[0].endswith(
            "; in use by " + TICKET))
        with open(os.path.join(self.state, "kept", "One", "0.lock")) as lock:
            self.assertEqual(fp.folder_note(lock)["bytes"], size)

    def test_a_job_that_is_ended_leaves_the_size_from_before(self):
        self.assertEqual(self.go("true"), 0)
        before = self.listed()[0].split(";")[0]
        self.save(limit_minutes=1)
        with mock.patch.object(fp, "supervise", return_value=(
                fp.ENDED_EARLY, "ended")), mock.patch.object(
                    fp, "folder_size") as measured:
            self.now = at("12:30")
            self.assertEqual(self.go("true"), fp.ENDED_EARLY)
        measured.assert_not_called()
        self.assertEqual(self.listed()[0].split(";")[0], before)

    def test_a_note_that_cant_be_written_doesnt_fail_the_job(self):
        real = fp.mark

        def full(handle, text):
            if text.startswith("{"):
                raise OSError(28, "No space left on device")
            real(handle, text)
        with mock.patch.object(fp, "mark", full):
            self.assertEqual(self.go("true"), 0)
        self.assertIn("One/0  size not known yet;", self.listed()[0])

    def test_nor_does_a_disk_that_is_full_as_the_job_ends(self):
        limits = resource.getrlimit(resource.RLIMIT_FSIZE)
        self.addCleanup(resource.setrlimit, resource.RLIMIT_FSIZE, limits)

        def full(folder, until):
            resource.setrlimit(resource.RLIMIT_FSIZE, (0, limits[1]))
            return 5, True
        with mock.patch.object(fp, "folder_size", full):
            code = self.go("sh", "-c", "exit 7")
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
        self.assertEqual(code, 7)
        self.assertIn("One/0  size not known yet;", self.listed()[0])
        self.assertEqual(self.go("true"), 0)

    def test_what_is_written_in_part_is_an_error(self):
        with fp.lock(os.path.join(self.state, "l")) as handle, \
                mock.patch.object(fp.os, "write", return_value=2):
            with self.assertRaises(OSError):
                fp.mark(handle, "abc")

    def test_a_size_that_isnt_whole_says_at_least(self):
        with mock.patch.object(fp, "MEASURE_S", -1):
            self.assertEqual(self.go(
                "sh", "-c", 'echo > "$FORGE_PLACE_CACHE/f"'), 0)
        self.assertIn("One/0  at least 0.0 GB at ", self.listed()[0])

    def test_the_folders_are_listed_as_they_would_go(self):
        self.folder("One", 0, 30)
        self.folder("Two", 1, 10)
        for name, text in (("One/0", "[" * 4096), ("Two/1", json.dumps(
                {"ticket": ["x"], "bytes": 10 ** 400}))):
            path = os.path.join(self.state, "kept", name + ".lock")
            used = os.stat(path).st_mtime
            with open(path, "w") as handle:
                handle.write(text)
            os.utime(path, (used, used))
        self.assertEqual(self.listed(TICKET)[:2], [
            "kept       Two/1  size not known yet; last used "
            "1970-01-01T00:00:10Z",
            "kept       One/0  size not known yet; last used "
            "1970-01-01T00:00:30Z"])

    def test_a_folder_that_went_leaves_no_size(self):
        folder = self.folder("Two", 0, 5)
        with open(folder + ".lock", "w") as handle:
            json.dump({"bytes": 5, "all": True, "at": "then"}, handle)
        os.utime(folder + ".lock", (5, 5))
        room = iter([0.5, 1.5])
        self.assertTrue(fp.clear_disk(self.load(), self.lines.append,
                                      lambda path: next(room)))
        self.assertEqual(self.listed(), [])
        # What couldn't be deleted stays the first to go.
        self.assertEqual(os.stat(folder + ".lock").st_mtime, 5)
        os.makedirs(folder)
        self.assertIn("Two/0  size not known yet", self.listed()[0])

    def test_without_room_the_job_ends_unstarted(self):
        self.save(min_free_gb=10 ** 9)
        self.assertEqual(self.go("echo", "ran"), fp.NOT_STARTED)
        self.assertEqual(self.sunk, b"")
        self.assertIn("less than 1000000000 GB are free",
                      self.note()["text"])

    def test_it_runs_in_a_job_only(self):
        for name in ("FORGE_QUEUE_TICKET", "FORGE_AGENT"):
            env = dict(self.environ, **{name: "../x"})
            with self.assertRaises(fp.Broken):
                fp.run_job(self.path, ["true"], env, self.lines.append,
                           self.sink)


NO_MEMORY = ("ended for want of memory: it took more than its limit of 3 GB, "
             "or the machine had none left")


class Disk(Job):
    """`stop_free_gb`, on a small disk: a GB is a million bytes, and what
    isn't in the kept folders or `self.other` is free."""

    JOBS = ("build-20261231T080000Z-00%02d" % n for n in range(99))
    SIZE = 20

    def setUp(self):
        super().setUp()
        self.other = 0
        for name, value in (
                ("GB", 1e6), ("LOOK_S", 0.02), ("APART_S", 0.05),
                ("PEEK_S", 0.01), ("CRAMPED_GB", 2), ("free_gb", self.free)):
            patch = mock.patch.object(fp, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.save(min_free_gb=10, stop_free_gb=8)

    def free(self, path):
        used = fp.folder_size(os.path.join(self.state, "kept"),
                              time.monotonic() + 60)[0]
        return self.SIZE - self.other - used / 1e6

    def write(self, folder, mb):
        with open(os.path.join(folder, "f%d" % len(os.listdir(folder))),
                  "wb") as handle:
            handle.write(os.urandom(int(mb * 1000000)))

    def job(self, agent, n, mb, listens=True, place=None):
        """Another running job, as its files and locks show it."""
        ticket = next(self.JOBS)
        folder = self.folder(agent, n, n)
        self.write(folder, mb)
        kept = fp.lock(folder + ".lock")
        self.addCleanup(kept.close)
        fp.note_folder(kept, ticket=ticket, listens=listens)
        held = None
        if place is not None:
            held = fp.lock(os.path.join(self.state, "places", str(place)))
            self.addCleanup(held.close)
            fp.mark(held, ticket)
        return ticket, folder, kept, held

    def watch(self, ticket=TICKET):
        os.makedirs(os.path.join(self.state, "places"), exist_ok=True)
        os.makedirs(os.path.join(self.state, "kept"), exist_ok=True)
        return fp.DiskWatch(self.load(), ticket, self.lines.append)

    def look(self, watch, *between):
        """One look, with `between` done once the first measurement is."""
        real, todo = watch.measure, list(between)

        def measure(*args, **how):
            got = real(*args, **how)
            while todo:
                todo.pop(0)()
            return got
        with mock.patch.object(watch, "measure", measure):
            watch.look()
        return watch.read().get("ticket")

    def test_the_one_that_grows_most_is_asked_to_end(self):
        one, two = self.job("One", 0, 7), self.job("Two", 0, 6)
        watch = self.watch()
        self.assertEqual(self.look(watch, lambda: self.write(one[1], 0.5),
                                   lambda: self.write(two[1], 1.5)), two[0])
        self.assertRegex(self.watch(two[0]).asked(), (
            r"^ended because the disk was nearly full: 5 GB were free, and "
            r"its folder had grown most, by 1\.5 GB in \d+ seconds$"))
        self.assertIsNone(self.watch(one[0]).asked())

    def test_kept_folders_nobody_uses_go_first(self):
        one, old = self.job("One", 0, 9), self.folder("Two", 0, 1)
        self.write(old, 5)
        watch = self.watch()
        with mock.patch.object(watch, "choose") as choose:
            self.assertIsNone(self.look(watch))
        choose.assert_not_called()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(one[1]))
        self.assertEqual(self.lines, [
            "forge-place: deleted the kept folder Two/0 to make room"])

    def test_with_enough_free_nothing_is_done(self):
        self.job("One", 0, 5)
        old = self.folder("Two", 0, 1)
        self.write(old, 5)
        watch = self.watch()
        with mock.patch.object(watch, "lock") as lock:
            self.assertIsNone(self.look(watch))
        lock.assert_not_called()
        self.assertTrue(os.path.exists(old))

    def test_nobody_ends_when_it_no_longer_falls(self):
        one = self.job("One", 0, 13)
        self.assertIsNone(self.look(self.watch()))

        # One grows, and something else makes more room than that.
        def less():
            self.other = -3
        self.assertIsNone(self.look(
            self.watch(), lambda: self.write(one[1], 1), less))
        self.assertEqual(self.lines, [])

    def test_nobody_ends_when_something_else_fills_it_and_all_say_so(self):
        one, mine = self.job("One", 0, 12.5), self.watch()
        other = self.watch(one[0])

        def more():
            self.other = 3
        self.assertIsNone(self.look(mine, more, lambda: self.write(
            one[1], 1)))
        self.assertEqual(self.lines, [])
        with mock.patch.object(fp.DiskWatch, "lock", lambda self: None):
            for _ in range(2):
                mine.look()
                other.look()
            self.assertEqual(len(self.lines), 2)
            self.assertIn("don't account for it", self.lines[0])
            # One that starts later isn't told of what was.
            self.watch().look()
        self.assertEqual(len(self.lines), 2)

    def test_half_of_it_is_enough(self):
        one = self.job("One", 0, 12.5)

        def more(mb):
            self.other += mb
        self.assertIsNone(self.look(self.watch(), lambda: more(1.2),
                                    lambda: self.write(one[1], 1)))
        self.assertEqual(self.look(self.watch(), lambda: more(0.8),
                                   lambda: self.write(one[1], 1)), one[0])

    def test_with_next_to_nothing_free_the_largest_ends_at_once(self):
        one, two = self.job("One", 0, 8), self.job("Two", 0, 10.5)
        with mock.patch.object(fp, "APART_S", 600):
            self.assertEqual(self.look(self.watch()), two[0])
        self.assertRegex(self.watch(two[0]).asked(), r"^ended because the "
                         r"disk was nearly full: 1 GB were free, and its "
                         r"folder was the largest, with at least 10\.5 GB$")
        self.assertNotEqual(one[0], two[0])

    def test_it_doesnt_wait_when_that_comes_in_the_minute(self):
        self.job("One", 0, 6)
        two = self.job("Two", 0, 7)
        with mock.patch.object(fp, "APART_S", 600):
            self.assertEqual(self.look(self.watch(), lambda: self.write(
                two[1], 6)), two[0])

    def test_nor_in_the_second_measurement(self):
        one = self.job("One", 0, 13)
        watch = self.watch()
        real, began = fp.folder_size, []

        def slow(path, until, halt=None):
            if halt is None:
                return real(path, until)
            began.append(path)
            if len(began) == 2:
                self.other = 6
                self.assertTrue(halt.wait(30))
                return 5, False
            return real(path, until)
        start = time.monotonic()
        with mock.patch.object(fp, "folder_size", slow):
            watch.look()
        self.assertLess(time.monotonic() - start, 20)
        self.assertEqual(watch.read()["ticket"], one[0])
        self.assertIn("at least 13.0 GB", watch.read()["text"])

    def test_a_measurement_cut_short_is_no_growth(self):
        one, two = self.job("One", 0, 6), self.job("Two", 0, 7)
        real = fp.folder_size

        def cut(path, until, halt=None):
            size = real(path, time.monotonic() + 60)[0]
            if halt is None or path != one[1]:
                return size, True
            time.sleep(max(0, until - time.monotonic()))
            return size, False
        with mock.patch.object(fp, "folder_size", cut), \
                mock.patch.object(fp, "MEASURE_RUNNING_S", 0.1):
            self.assertEqual(self.look(
                self.watch(), lambda: self.write(one[1], 1),
                lambda: self.write(two[1], 1.5)), two[0])
            os.unlink(os.path.join(self.state, "disk.json"))
            self.assertIsNone(self.look(
                self.watch(), lambda: self.write(one[1], 1.2),
                lambda: self.write(two[1], 0.1)))

    def test_what_cant_be_read_doesnt_hide_the_growth(self):
        one = self.job("One", 0, 13)
        real = fp.folder_size

        def part(path, until, halt=None):
            return real(path, until)[0], halt is None
        with mock.patch.object(fp, "folder_size", part):
            self.assertEqual(self.look(self.watch(), lambda: self.write(
                one[1], 1)), one[0])

    def test_one_that_wouldnt_read_it_isnt_asked(self):
        self.job("One", 0, 13, listens=False)
        two = self.job("Two", 0, 0.1)
        watch = self.watch()
        with mock.patch.object(watch, "choose", wraps=watch.choose) as chose:
            self.look(watch)
        chose.assert_called_once_with({two[0]: two[1]})

    def test_one_that_ends_by_itself_is_enough(self):
        one, two = self.job("One", 0, 6), self.job("Two", 0, 7)
        self.assertIsNone(self.look(
            self.watch(), lambda: self.write(one[1], 2),
            lambda: self.write(two[1], 1), one[2].close))

    def test_no_second_one_before_the_first_is_gone(self):
        one = self.job("One", 0, 8, place=0)
        two = self.job("Two", 0, 7, place=1)
        watch = self.watch()
        self.assertEqual(self.look(watch, lambda: self.write(one[1], 1)),
                         one[0])
        # Whoever acts next, and however much the other writes.
        later = self.watch()

        def again():
            with mock.patch.object(later, "choose") as choose:
                choose.return_value = None, None
                later.look()
            return choose.called, later.read().get("ticket")
        self.assertEqual(again(), (False, one[0]))
        # Its folder is free, its place isn't.
        one[2].close()
        self.assertEqual(again(), (False, one[0]))
        # It was killed, and docker can't end what it left.
        one[3].close()
        self.running((ONE, "left"))
        with open(os.path.join(self.dir, "docker.fails"), "w"):
            pass
        with self.assertRaises(fp.Broken):
            again()
        self.assertEqual(later.read()["ticket"], one[0])
        os.unlink(os.path.join(self.dir, "docker.fails"))
        # Its containers are ended, then its folder goes: room enough.
        self.assertEqual(again(), (False, None))
        self.assertIn("rm --force --volumes " + ONE, self.docker_calls())
        self.assertEqual(self.text("state/places/0"), "")
        self.assertFalse(os.path.exists(one[1]))
        self.assertTrue(os.path.exists(two[1]))

    def test_a_folder_still_in_use_keeps_it_too(self):
        one = self.job("One", 0, 13)
        watch = self.watch()
        self.assertEqual(self.look(watch, lambda: self.write(one[1], 1)),
                         one[0])
        self.assertFalse(watch.gone(one[0]))
        one[2].close()
        self.assertTrue(watch.gone(one[0]))

    def test_a_killed_ones_scope_is_ended_too(self):
        self.save(job_memory_gb=1)
        one = self.job("One", 0, 1, place=0)
        for handle in one[2:]:
            handle.close()
        with mock.patch.object(fp, "end_scope") as ended:
            self.assertTrue(self.watch().gone(one[0]))
        ended.assert_called_once_with(one[0])

    def test_a_place_that_was_taken_anew_meanwhile_is_left_alone(self):
        one = self.job("One", 0, 1, place=0)
        for handle in one[2:]:
            handle.close()
        watch, real = self.watch(), fp.lock

        def taken(path, wait=True):
            held = real(path, wait)
            if os.path.dirname(path).endswith("places"):
                fp.mark(held, TICKET)
            return held
        with mock.patch.object(fp, "lock", taken):
            self.assertTrue(watch.gone(one[0]))
        self.assertEqual(self.text("state/places/0"), TICKET)
        self.assertEqual(self.docker_calls(), [])

    def test_a_job_that_starts_meets_no_lock_of_its_own(self):
        """A folder's lock is only tried under clear.lock, for which a
        job waits before it takes every folder to be in use."""
        self.job("One", 0, 1)
        watch, seen = self.watch(), []
        asks = threading.Thread(target=lambda: seen.append(watch.in_use()))
        with fp.lock(os.path.join(self.state, "clear.lock")):
            asks.start()
            asks.join(0.3)
            self.assertEqual(seen, [])
        asks.join(30)
        self.assertEqual(len(seen[0]), 1)

    def test_room_made_meanwhile_ends_nobody(self):
        one, watch = self.job("One", 0, 13), self.watch()
        real, calls = watch.measure, []

        def measure(*args, **how):
            got = real(*args, **how)
            calls.append(1)
            if len(calls) == 1:
                self.write(one[1], 1)
            else:
                self.other = -5
            return got
        with mock.patch.object(watch, "measure", measure):
            watch.look()
        self.assertEqual((len(calls), watch.read()), (2, {}))

    def test_the_end_of_the_job_ends_a_measurement(self):
        one, watch = self.job("One", 0, 1), self.watch()
        began = time.monotonic()
        with mock.patch.object(fp, "folder_size", lambda path, until, halt: (
                halt.wait(30), False)):
            threading.Timer(0.1, watch.over.set).start()
            self.assertTrue(watch.measure({one[0]: one[1]})[one[0]][1])
        self.assertLess(time.monotonic() - began, 20)
        halt = threading.Event()
        halt.set()
        self.assertEqual(fp.folder_size(one[1], time.monotonic() + 60, halt),
                         (0, False))

    def test_a_full_disk_doesnt_stop_it(self):
        def full(text):
            raise OSError(28, "No space left on device")
        fp.DiskWatch(self.load(), TICKET, full).say("x")

    def test_a_job_says_whether_it_reads_the_file(self):
        listens = ["sh", "-c", 'grep -o "listens.: [a-z]*" '
                   '"$FORGE_PLACE_CACHE.lock"']
        self.assertEqual(self.go(*listens), 0)
        del self.settings["stop_free_gb"]
        self.save()
        self.assertEqual(self.go(*listens), 0)
        self.assertEqual(self.sunk.decode().splitlines(), [
            'listens": true', 'listens": false'])

    def test_nothing_looks_any_more_when_the_job_is_over(self):
        made, real = [], fp.DiskWatch

        def watch(*args):
            made.append(real(*args))
            return made[-1]
        with mock.patch.object(fp, "DiskWatch", watch):
            self.assertEqual(self.go("true"), 0)
        made[0].thread.join(10)
        self.assertFalse(made[0].thread.is_alive())

    def test_it_must_be_under_the_other_limit(self):
        for wrong in (10, 11, 0, 1.5, "8", True, None):
            self.save(stop_free_gb=wrong)
            with self.assertRaisesRegex(fp.Broken, "stop_free_gb"):
                self.load()

    def test_one_acts_at_a_time(self):
        one = self.job("One", 0, 13)
        mine, other = self.watch(), self.watch()
        seen = []

        def meanwhile():
            with mock.patch.object(other, "choose") as choose:
                other.look()
                seen.append(choose.called)
            self.write(one[1], 1)
        self.assertEqual(self.look(mine, meanwhile), one[0])
        self.assertEqual(seen, [False])

    def test_the_file_takes_no_more_room_later(self):
        watch = self.watch()
        path = os.path.join(self.state, "disk.json")
        size = os.path.getsize(path)
        inode = os.stat(path).st_ino
        watch.write({"ticket": TICKET, "text": "x" * 300})
        self.assertEqual((os.path.getsize(path), os.stat(path).st_ino),
                         (size, inode))
        self.assertEqual(watch.asked(), "x" * 300)
        # A later job finds it, and leaves what it says.
        self.assertEqual(self.watch().asked(), "x" * 300)
        for damaged in (b"{", b"[]", b""):
            with open(path, "wb") as handle:
                handle.write(damaged)
            self.assertIsNone(watch.asked())

    def test_the_job_itself(self):
        """Its own forge-place may be the one that ends it."""
        self.running((ONE, "its"))
        stays = self.job("Two", 0, 1)
        code = self.go(sys.executable, "-uc", (
            "import os, time\nprint('began')\n"
            "for n in range(400):\n"
            "    open(os.path.join(os.environ['FORGE_PLACE_CACHE'], "
            "str(n)), 'wb').write(os.urandom(100000))\n"
            "    time.sleep(0.02)"))
        self.assertEqual(code, fp.NO_DISK)
        self.assertEqual(self.sunk, b"began\n")
        self.assertIn("ended because the disk was nearly full",
                      self.note()["text"])
        self.assertEqual(self.lines[-1],
                         "forge-place: " + self.note()["text"])
        # Its folder went before that was written, as it had to.
        self.assertIn("forge-place: deleted the kept folder One/0 to make "
                      "room", self.lines[:-1])
        self.assertTrue(os.path.exists(stays[1]))
        self.assertIn("rm --force --volumes " + ONE, self.docker_calls())
        # The next starts as ever, and isn't the one that is meant.
        other = self.environ["FORGE_QUEUE_TICKET"] = next(self.JOBS)
        os.makedirs(os.path.join(self.state, "queue", "build", other))
        self.assertEqual(self.go("sleep", "0.3"), 0)

    def measuring(self, *command):
        """`command` in a job whose folder takes long to measure, started
        so that it can see {dir}/measuring when that has begun."""
        real = fp.folder_size
        self.other = 15

        def slow(path, until, halt=None):
            if halt is None:
                return real(path, until)
            with open(os.path.join(self.dir, "measuring"), "w"):
                pass
            halt.wait(30)
            return 0, False
        began = time.monotonic()
        with mock.patch.object(fp, "folder_size", slow):
            code = self.go("sh", "-c", 'while ! [ -e "%s/measuring" ]; do '
                           'sleep 0.05; done; echo told; %s' % (
                               self.dir, " ".join(command)))
        self.assertLess(time.monotonic() - began, 20)
        return code

    def test_the_log_and_the_end_dont_wait_for_it(self):
        self.assertEqual(self.measuring("exit 4"), 4)
        self.assertEqual(self.sunk, b"told\n")

    def test_nor_does_the_time_limit(self):
        self.save(limit_minutes=1)
        real = fp.load_settings
        with mock.patch.object(fp, "load_settings", lambda path: dict(
                real(path), limit_minutes=0.03)):
            self.assertEqual(self.measuring("exec sleep 60"),
                             fp.ENDED_EARLY)
        self.assertIn("time limit", self.note()["text"])

    def test_nor_does_a_cancel(self):
        old = signal.signal(signal.SIGTERM, fp.stopped)
        self.addCleanup(signal.signal, signal.SIGTERM, old)
        self.assertEqual(self.measuring("kill -TERM %d; exec sleep 60"
                                        % os.getpid()),
                         128 + signal.SIGTERM)

    def test_what_goes_wrong_is_said_once_and_tried_again(self):
        watch, looks = self.watch(), []

        def look():
            looks.append(1)
            if len(looks) == 4:
                watch.over.set()
            if len(looks) == 2:
                raise KeyError(1)
            raise fp.Broken("docker ps: no daemon")
        with mock.patch.object(watch, "look", look):
            watch.run()
        self.assertEqual((len(looks), self.lines), (4, [
            "forge-place: can't look after the disk: Broken: docker ps: no "
            "daemon", "forge-place: can't look after the disk: KeyError: 1"]))

    def test_a_thread_that_cant_start_is_said(self):
        with mock.patch.object(threading.Thread, "start",
                               side_effect=RuntimeError("no more")):
            self.assertEqual(self.go("true"), 0)
        self.assertEqual(self.lines, [
            "forge-place: can't look after the disk: no more"])

    def test_files_that_come_and_go_dont_change_the_size(self):
        folder = self.folder("One", 0, 1)
        for n in range(300):
            self.write(folder, 0.01)
        still = fp.folder_size(folder, time.monotonic() + 60)
        self.assertTrue(still[1])
        over = threading.Event()

        def build():
            while not over.is_set():
                names = [os.path.join(folder, "tmp%d" % n)
                         for n in range(50)]
                for name in names:
                    open(name, "w").close()
                for name in names:
                    os.unlink(name)
        builds = threading.Thread(target=build)
        builds.start()
        try:
            for _ in range(30):
                size = fp.folder_size(folder, time.monotonic() + 60)[0]
                self.assertLess(abs(size - still[0]), 100000)
        finally:
            over.set()
            builds.join()

    def test_one_that_vanished_hides_nothing_and_one_unreadable_says_so(
            self):
        folder = self.folder("One", 0, 1)
        real = os.scandir

        class Entry:
            def __init__(self, entry):
                self.entry, self.path = entry, entry.path

            def stat(self, **how):
                if self.entry.name.startswith("f"):
                    raise error
                return self.entry.stat(**how)

        def scandir(path):
            found = sorted(real(path), key=lambda e: e.name)
            return contextlib.nullcontext([Entry(e) for e in found])
        self.write(folder, 1)
        with open(os.path.join(folder, "g"), "wb") as handle:
            handle.write(os.urandom(1000000))
        for error, whole in ((FileNotFoundError(), True),
                             (PermissionError(), False)):
            with mock.patch.object(fp.os, "scandir", scandir):
                size, all_of_it = fp.folder_size(folder,
                                                 time.monotonic() + 60)
            self.assertIs(all_of_it, whole)
            self.assertTrue(1000000 <= size < 1100000, size)
        # A folder that is gone, and one that isn't there at all.
        with mock.patch.object(fp.os, "scandir", lambda path: real(
                path if path == folder else "/nonexistent")):
            self.assertIs(fp.folder_size(folder, time.monotonic() + 60)[1],
                          True)
        self.assertEqual(fp.folder_size("/nonexistent",
                                        time.monotonic() + 60), (0, False))

    def test_without_the_setting_nobody_looks(self):
        del self.settings["stop_free_gb"]
        self.save()
        with mock.patch.object(fp, "DiskWatch") as watch:
            self.assertEqual(self.go("true"), 0)
        watch.assert_not_called()
        self.assertFalse(os.path.exists(os.path.join(self.state,
                                                     "disk.json")))

    def test_two_real_ones(self):
        """Each in a process of its own: the one that fills the disk is
        ended, by whichever looks first, and the other ends well."""
        wrapper = os.path.join(self.dir, "wrapper.py")
        with open(wrapper, "w") as handle:
            handle.write(
                "import importlib.machinery, importlib.util, os, sys, time\n"
                "loader = importlib.machinery.SourceFileLoader('fp', %r)\n"
                "fp = importlib.util.module_from_spec("
                "importlib.util.spec_from_loader('fp', loader))\n"
                "loader.exec_module(fp)\n"
                "fp.GB, fp.LOOK_S, fp.APART_S = 1e6, 0.05, 0.2\n"
                "fp.PEEK_S, fp.CRAMPED_GB = 0.02, 2\n"
                "fp.free_gb = lambda path: 20 - fp.folder_size(%r, "
                "time.monotonic() + 60)[0] / 1e6\n"
                "sys.exit(fp.main())\n" % (
                    str(ROOT / "bin" / "forge-place"),
                    os.path.join(self.state, "kept")))
        fill = ("import os, sys, time\nfor n in range(int(sys.argv[1])):\n"
                "    open(os.path.join(os.environ['FORGE_PLACE_CACHE'], "
                "str(n)), 'wb').write(os.urandom(int(sys.argv[2])))\n"
                "    time.sleep(0.02)")
        # clear_disk's default is the real free space: enough here.
        self.save(pause="none")
        found = {}
        for agent, size in (("One", "1000"), ("Two", "100000")):
            ticket = next(self.JOBS)
            os.makedirs(os.path.join(self.state, "queue", "build", ticket))
            found[agent] = ticket, subprocess.Popen(
                [sys.executable, wrapper, "--settings", self.path, "run",
                 "--", sys.executable, "-c", fill, "400", size],
                env=dict(self.environ, FORGE_QUEUE_TICKET=ticket,
                         FORGE_AGENT=agent),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        said = {agent: (job.communicate(timeout=90)[0], job.returncode)
                for agent, (_, job) in found.items()}
        self.assertEqual({a: code for a, (_, code) in said.items()},
                         {"One": 0, "Two": fp.NO_DISK}, said)
        self.assertIn("its folder had grown most", said["Two"][0])


class Room(Job):
    """`job_disk_gb`: a job starts only if the disk has room for what it
    and the running ones will still write."""

    def setUp(self):
        super().setUp()
        self.free, self.count = 410, 0
        for name, value in (("free_gb", lambda _: self.free),
                            ("NOTE_WAIT_S", 0)):
            patch = mock.patch.object(fp, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.queue["queue"]["queues"]["build"]["may_start"] = [
            "/bin/forge-place", "room"]
        self.save(min_free_gb=400, job_disk_gb=100)

    def kept(self, agent, n, gb=None, ticket=None):
        folder = self.folder(agent, n, n + 1)
        with open(folder + ".lock", "w") as handle:
            json.dump({k: v for k, v in (
                ("ticket", ticket), ("bytes", gb and int(gb * 1e9)))
                if v is not None}, handle)
        return folder

    def job(self, agent, disk=None, state="running", lives=True):
        """A job as forge-queue's files show it."""
        self.count += 1
        ticket = "build-20261231T080000Z-%04d" % self.count
        base = os.path.join(self.state, "queue", "build", ticket)
        os.makedirs(base)
        fp.write_json(base + ".json", {
            "ticket": ticket, "agent": agent, "command": [
                "forge-place", "run",
                *(["--disk", str(disk)] if disk else []), "--", "x",
                "--disk", "7"]})
        fp.write_json(base + "/status.json", {
            "state": state, "started": "%04d" % self.count})
        if lives:
            self.addCleanup(fp.lock(base + ".json").close)
        return ticket

    def room(self, ticket):
        del self.lines[:]
        return fp.room(self.load(), ticket, self.lines.append)

    def test_two_that_fit_one_by_one_but_not_together(self):
        self.free = 510
        first = self.job("One")
        second = self.job("Two", state="waiting")
        self.assertEqual(self.room(second), fp.NOT_YET)
        self.assertEqual(self.lines, [
            "waits for disk space: it may write 100.0 GB more, and 10.0 GB "
            "are there for it"])
        # One that fits starts, and the second once the first has written.
        self.assertEqual(self.room(self.job("Two", 10, "waiting")), 0)
        self.assertEqual(self.room(self.job("Two", 11, "waiting")),
                         fp.NOT_YET)
        self.kept("One", 0, 100, first)
        self.assertEqual(self.room(second), 0)

    def test_what_its_folder_holds_counts_as_written(self):
        self.job("Two", 1)
        mine = self.job("One", state="waiting")
        self.assertEqual(self.room(mine), fp.NOT_YET)
        self.kept("One", 0, 95)
        self.assertEqual(self.room(mine), 0)

    def test_its_own_folder_isnt_room_another_unused_one_is(self):
        self.kept("Two", 0, 1, self.job("Two", 1))
        mine = self.job("One", state="waiting")
        self.kept("One", 0, 80)
        self.assertEqual(self.room(mine), fp.NOT_YET)
        self.kept("One", 1, 20)
        self.assertEqual(self.room(mine), 0)

    def test_it_gets_its_agents_first_folder_that_is_free(self):
        self.kept("One", 0, 50, self.job("One", 50))
        self.kept("One", 1, 95)
        self.assertEqual(self.room(self.job("One", state="waiting")), 0)
        # One that has only just started has noted none yet, and gets it.
        self.free = 420
        self.job("One", 10)
        self.assertEqual(self.room(self.job("One", state="waiting")),
                         fp.NOT_YET)

    def test_a_running_jobs_folder_is_no_room(self):
        self.kept("Two", 0, 500, self.job("Two", 1))
        mine = self.job("One", state="waiting")
        self.assertEqual(self.room(mine), fp.NOT_YET)

    def test_one_that_writes_more_than_it_said_writes_nothing_more(self):
        self.kept("Two", 0, 300, self.job("Two", 1))
        self.assertEqual(self.room(self.job("One", 10, "waiting")), 0)
        self.assertEqual(self.room(self.job("One", 11, "waiting")),
                         fp.NOT_YET)

    def test_alone_on_the_machine_it_may_start(self):
        self.free = 1
        for state, lives in (("done", True), ("waiting", True),
                             ("running", False)):
            self.job("Two", state=state, lives=lives)
        mine = self.job("One", 999, "waiting")
        self.assertEqual(self.room(mine), 0)
        self.job("Two")
        self.assertEqual(self.room(mine), fp.NOT_YET)
        self.assertIn(", and 0.0 GB are there", self.lines[0])

    def test_it_only_reads(self):
        self.job("Two")
        self.kept("Two", 0, 20)
        mine = self.job("One", state="waiting")

        def tree():
            return sorted((p, os.stat(p).st_mtime_ns) for p in (
                os.path.join(d, n) for d, ds, fs in os.walk(self.state)
                for n in ds + fs))
        before = tree()
        self.room(mine)
        self.assertEqual(tree(), before)

    def test_a_note_just_being_written_is_read_again(self):
        """Cut short, it has no size, and an empty file is no note."""
        folder = self.kept("One", 0, 95)
        good = self.text("state/kept/One/0.lock")
        with open(folder + ".lock", "w"):
            pass

        def written(_):
            with open(folder + ".lock", "w") as handle:
                handle.write(good)
        with mock.patch.object(fp.time, "sleep", written):
            self.assertEqual(fp.kept_sizes(self.load()),
                             {("One", 0): (95, None)})

    def test_a_ticket_there_is_none_of_is_a_failure_not_a_no(self):
        self.job("Two")
        with self.assertRaisesRegex(fp.Broken, "no ticket"):
            self.room(TICKET)

    def test_folders_go_only_as_far_as_needed(self):
        self.job("Two", 30)
        mine = self.job("One", 50)
        gone = [self.kept("Two", 1, 40), self.kept("Two", 2, 40),
                self.kept("Two", 3, 40)]
        sizes, real = {path: 40 for path in gone}, fp.clear_disk

        def clear(settings, out):
            return real(settings, out, lambda _: self.free + sum(
                gb for path, gb in sizes.items() if not os.path.exists(path)))
        with mock.patch.object(fp, "clear_disk", clear):
            self.assertTrue(fp.make_room(self.load(), mine,
                                         self.lines.append))
        # 410 and two of them are 490: 400, and 80 that will be written.
        self.assertEqual([os.path.exists(path) for path in gone],
                         [False, False, True])

    def test_what_cant_be_had_and_alone_it_is_min_free_gb_as_today(self):
        mine, wanted = self.job("One", 50), []

        def clear(settings, out):
            wanted.append(settings["min_free_gb"])
            return True
        with mock.patch.object(fp, "clear_disk", clear):
            self.free = 480
            fp.make_room(self.load(), mine, self.lines.append)
            self.free = 410
            self.job("Two", 30)
            fp.make_room(self.load(), mine, self.lines.append)
            self.free = 480
            fp.make_room(self.load(), mine, self.lines.append)
        self.assertEqual(wanted, [400, 400, 480, 400])

    def test_alone_with_less_than_min_free_gb_it_ends_unstarted(self):
        fp.write_json(os.path.join(self.state, "queue", "build",
                                   TICKET + ".json"),
                      {"agent": "One", "command": ["run", "--", "x"]})
        with mock.patch.object(fp, "clear_disk", return_value=False):
            self.assertEqual(self.go("echo", "ran"), fp.NOT_STARTED)
        self.assertEqual(self.sunk, b"")
        self.assertIn("less than 400 GB are free", self.note()["text"])

    def test_a_running_job_notes_its_folders_size(self):
        lock = os.path.join(self.state, "kept", "One", "0.lock")
        script = ("import json, os, sys, time\n"
                  "with open(os.environ['FORGE_PLACE_CACHE'] + '/f', 'wb')"
                  " as f: f.write(b'x' * 3000000)\n"
                  "for _ in range(400):\n"
                  "    try: note = json.load(open(%r))\n"
                  "    except ValueError: note = {}\n"
                  "    if note.get('bytes', 0) >= 3000000: sys.exit(5)\n"
                  "    time.sleep(0.02)\n" % lock)
        with mock.patch.object(fp, "SIZE_EVERY_S", 0.02), \
                mock.patch.object(fp, "clear_disk", return_value=True):
            self.assertEqual(self.go(sys.executable, "-c", script), 5)
            self.assertEqual(json.loads(self.text("state/kept/One/0.lock"))[
                "ticket"], TICKET)
            # Without the setting only the end is noted.
            del self.settings["job_disk_gb"]
            del self.queue["queue"]["queues"]["build"]["may_start"]
            self.save()
            fp.remove_tree(os.path.join(self.state, "kept"))
            self.assertEqual(self.go(sys.executable, "-c", script.replace(
                "400", "20")), 0)

    def test_a_size_cut_short_doesnt_replace_a_larger_one(self):
        with fp.lock(os.path.join(self.state, "x")) as held:
            for size, cut, wanted in (
                    (5, True, 5), (3, True, 5), (3, False, 3), (9, True, 9)):
                fp.note_size(held, size, not cut, cut, self.now)
                self.assertEqual(fp.folder_note(held)["bytes"], wanted)

    def test_nothing_is_noted_once_it_has_been_stopped(self):
        measuring, go_on = threading.Event(), threading.Event()

        def size(*_):
            measuring.set()
            go_on.wait(10)
            return 5, True
        with fp.lock(os.path.join(self.state, "x")) as held, \
                mock.patch.object(fp, "SIZE_EVERY_S", 0), \
                mock.patch.object(fp, "folder_size", size):
            before = threading.active_count()
            notes = fp.SizeNotes(held, self.state, lambda: self.now)
            self.assertTrue(measuring.wait(10))
            notes.stop()
            go_on.set()
            while threading.active_count() > before:
                time.sleep(0.01)
            self.assertEqual(fp.folder_note(held), {})

    def test_one_setting_without_the_other_is_refused(self):
        self.load()
        build = self.queue["queue"]["queues"]["build"]
        for words, gb, why in ((None, 100, "go together"),
                               (["/x", "room"], None, "go together"),
                               (["/x", "true"], 100, "isn't this program's"),
                               ("room", 100, "isn't this program's")):
            self.settings.pop("job_disk_gb", None)
            build.pop("may_start", None)
            if words:
                build["may_start"] = words
            self.save(**({"job_disk_gb": gb} if gb else {}))
            with self.subTest(words=words, gb=gb), \
                    self.assertRaisesRegex(fp.Broken, why):
                self.load()

    def test_a_usual_size_the_disk_cant_hold_fails_the_check(self):
        most = fp.most_disk(dict(self.settings, min_free_gb=1))
        for gb, wanted in ((most, 0), (most + 1, fp.BROKEN)):
            self.save(min_free_gb=1, job_disk_gb=gb)
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(fp.main(["--settings", self.path, "check"]),
                                 wanted, err.getvalue())
        self.assertIn("more than the disk can ever", err.getvalue())


class RoomGate(Gate):
    """The same through the gate, with forge-queue and `room` as they
    are, on this host's own disk."""

    def setUp(self):
        super().setUp()
        self.queue["queue"]["queues"]["build"]["may_start"] = [
            str(ROOT / "bin" / "forge-place"), "--settings", self.path,
            "room"]
        self.save(job_disk_gb=1)

    def test_a_job_waits_for_the_disk_and_a_running_one_makes_it(self):
        most = fp.most_disk(self.settings)
        go = os.path.join(self.dir, "go")
        script = ("while ! [ -e %s ]; do sleep 0.05; done" % go)
        first = self.submit("sh", "-c", script, disk=most)
        second = self.submit("true", agent="Two")
        queue = [sys.executable, self.settings["queue_program"],
                 "--state-dir", os.path.join(self.state, "queue"), "run"]
        for ticket in (first, second):
            child = subprocess.Popen([*queue, ticket], env=self.environ,
                                     stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
            self.addCleanup(child.wait)
            self.addCleanup(child.kill)
            for _ in range(600):
                got = json.loads(self.gate("log " + ticket)[0])
                if got["state"] == "running" or got.get("note"):
                    break
                time.sleep(0.05)
        self.assertEqual((got["state"], got["note"]), (
            "waiting", "waits for disk space; `list` says how much"))
        line = next(l for l in self.gate("list") if second in l)
        self.assertRegex(line, r"; waits for disk space: it may write 1\.0 "
                         r"GB more, and 0\.0 GB are there for it$")
        with open(go, "w"):
            pass
        self.assertEqual(json.loads(self.gate("log " + first)[0])["agent"],
                         "One")

    def test_what_it_said_goes_with_the_job(self):
        ticket = self.submit("true", "--disk", "9", disk=2)
        with open(os.path.join(self.state, "queue", "build",
                               ticket + ".json")) as handle:
            command = json.load(handle)["command"]
        self.assertEqual(command[5:], ["run", "--disk", "2", "--", "true",
                                       "--disk", "9"])
        self.assertEqual(self.run_queued(ticket)["exit"], 0)

    def test_a_number_that_is_none_or_too_large_is_refused(self):
        good = {"repo": "widget", "commit": self.head, "command": ["true"]}
        for gb in (0, -1, 1.5, True, "5", None):
            self.refused("whole number of GB", "submit", dict(good, disk=gb))
        most = fp.most_disk(self.settings)
        self.refused("more than the disk", "submit", dict(
            good, disk=most + 1))
        self.submit(disk=most)
        self.save(job_disk_gb=most + 1)
        with self.assertRaisesRegex(fp.Refused, "more than the disk"):
            self.submit()

    def test_without_the_setting_it_is_refused(self):
        del self.settings["job_disk_gb"]
        del self.queue["queue"]["queues"]["build"]["may_start"]
        self.save()
        self.refused("takes no --disk", "submit", {
            "repo": "widget", "commit": self.head, "command": ["true"],
            "disk": 5})
        self.submit()


class Memory(Run):
    """A job with a memory limit; systemd is a stand-in. Every test of a
    job without one is run again, as nothing else may change."""

    def setUp(self):
        super().setUp()
        self.script("systemd-run", FAKE_SCOPE)
        self.script("systemctl", FAKE_SYSTEMCTL)
        path = mock.patch.dict(os.environ, PATH="%s/bin:%s" % (
            self.dir, os.environ["PATH"]))
        path.start()
        self.addCleanup(path.stop)
        self.environ["PATH"] = os.environ["PATH"]
        self.save(job_memory_gb=3)

    def put(self, name, text=""):
        with open(os.path.join(self.dir, name), "w") as handle:
            handle.write(text)

    def calls(self):
        return self.text("systemctl.log").splitlines()

    def test_the_command_runs_in_a_scope_with_the_limit(self):
        self.assertEqual(self.go(
            "sh", "-c", 'echo "$0 $1 $FORGE_PLACE_MEMORY"; exit 7', "a b",
            "--"), 7)
        self.assertEqual(self.sunk, b"a b -- 3g\n")
        got = self.text("scopes")
        for part in ("--user --scope ", "--unit=%s " % fp.scope_of(TICKET),
                     "-p MemoryMax=%d " % (3 * 2 ** 30),
                     "-p MemorySwapMax=0 ", "-p OOMPolicy=kill ",
                     "-p TimeoutStopSec=3 ", " inside %d " % (3 * 2 ** 30)):
            self.assertIn(part, got)
        self.assertEqual(self.calls()[-2:], [
            "--user %s %s" % (what, fp.scope_of(TICKET))
            for what in ("stop", "reset-failed")])
        self.assertEqual(self.note()["text"], "")

    def check(self, *more):
        out, err = io.StringIO(), []
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()) as said, \
                mock.patch.object(fp.os, "write", side_effect=lambda fd, d:
                                  err.append(d) or len(d)):
            code = fp.main(["--settings", self.path, "check", *more])
        return code, out.getvalue(), said.getvalue(), b"".join(err)

    def test_check_tries_a_limit_before_it_is_a_setting(self):
        del self.settings["job_memory_gb"]
        self.save()
        code, out, said, _ = self.check("--memory", "5")
        self.assertEqual((code, said), (0, ""))
        self.assertIn("a job can be held to 5 GB here\n", out)
        got = self.text("scopes")
        self.assertIn("-p MemoryMax=%d " % (5 * 2 ** 30), got)
        unit = re.search("--unit=(\\S+)", got).group(1)
        self.assertRegex(unit, "^forge-place-%s[.]scope$" % fp.TICKET)
        # Nothing of it stays.
        self.assertEqual(self.calls()[-1], "--user reset-failed " + unit)

    def test_check_says_when_a_limit_doesnt_hold(self):
        self.script("systemd-run", "#!/bin/sh\necho no manager\nexit 1\n")
        code, out, said, log = self.check("--memory", "5")
        self.assertEqual((code, out), (fp.BROKEN, ""))
        self.assertIn("its memory can't be limited to 5 GB", said)
        self.assertEqual(log, b"no manager\n")
        with mock.patch.object(fp, "supervise", return_value=(9, None)):
            code, _, said, _ = self.check("--memory", "5")
        self.assertEqual(code, fp.BROKEN)
        self.assertIn("didn't run: exit 9", said)
        code, out, said, _ = self.check("--memory", "0")
        self.assertEqual((code, out), (fp.BROKEN, ""))
        self.assertIn("above 0", said)
        # Without the option nothing is tried, as where an image is made.
        self.assertEqual(self.check()[0], 0)

    def test_without_the_setting_there_is_no_scope(self):
        del self.settings["job_memory_gb"]
        self.save()
        self.assertEqual(self.go("sh", "-c",
                                 'echo "${FORGE_PLACE_MEMORY-none}"'), 0)
        self.assertEqual(self.sunk, b"none\n")
        self.assertEqual((self.text("scopes"), self.calls()), ("", []))

    def test_one_that_takes_too_much_says_so_and_has_its_own_status(self):
        for first, second in (("ActiveState=failed\nResult=oom-kill\n", ""),
                              ("ActiveState=active\nResult=success\n",
                               "ActiveState=failed\nResult=oom-kill\n")):
            for script in ("exit 0", "kill -9 $$"):
                with self.subTest(first=first, script=script):
                    self.lines.clear()
                    self.put("show", first)
                    self.put("show.next", second)
                    self.assertEqual(self.go("sh", "-c", script), 123)
                    self.assertEqual(self.note()["text"], NO_MEMORY)
                    self.assertIn("forge-place: " + NO_MEMORY, self.lines)
        self.put("show", "ActiveState=failed\nResult=signal\n")
        self.assertEqual(self.go("sh", "-c", "exit 9"), 9)

    def test_one_ended_at_its_time_limit_keeps_that_reason(self):
        self.put("show", "ActiveState=failed\nResult=oom-kill\n")
        with mock.patch.object(fp, "supervise",
                               return_value=(124, "ended at its limit")):
            self.assertEqual(self.go("true"), 124)
        self.assertEqual(self.note()["text"], "ended at its limit")

    def test_a_limit_that_is_none_is_refused(self):
        for wrong in (0, -1, "40", 1.5, None, True):
            with self.subTest(wrong=wrong):
                self.save(job_memory_gb=wrong)
                with self.assertRaisesRegex(fp.Broken, "job_memory_gb"):
                    self.load()

    def test_a_systemd_that_doesnt_answer_changes_no_status(self):
        with mock.patch.object(fp, "SETTLE_S", 0):
            self.put("show", "ActiveState=active\nResult=success\n")
            self.assertEqual(self.go("sh", "-c", "exit 9"), 9)
        with mock.patch.object(fp, "systemctl",
                               side_effect=fp.Broken("no answer")):
            self.assertEqual(self.go("sh", "-c", "exit 9"), 9)
        self.assertIn("forge-place: the job's scope may be left: no answer",
                      self.lines)

    def test_without_the_limit_the_job_doesnt_start(self):
        self.put("scope.fails")
        self.assertEqual(self.go("touch", os.path.join(self.dir, "ran")), 125)
        self.assertEqual(self.sunk, b"no bus here\n")
        self.assertIn("not started: its memory can't be limited to 3 GB",
                      self.note()["text"])
        os.unlink(os.path.join(self.dir, "bin", "systemd-run"))
        self.environ["PATH"] = os.path.join(self.dir, "bin")
        self.assertEqual(self.go("touch", os.path.join(self.dir, "ran")), 125)
        self.assertIn("not started: its memory can't be limited",
                      self.note()["text"])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "ran")))

    def test_a_killed_jobs_scope_goes_before_the_next_starts(self):
        place = os.path.join(self.state, "places", "0")
        os.makedirs(os.path.dirname(place), exist_ok=True)

        def before():
            with open(place, "w") as handle:
                handle.write(OLDER)
        before()
        self.assertEqual(self.go("sh", "-c", "echo ran"), 0)
        self.assertEqual(self.calls()[0],
                         "--user stop forge-place-%s.scope" % OLDER)
        self.sunk = b""
        before()
        self.put("stop.fails")
        self.assertEqual(self.go("sh", "-c", "echo ran"), 125)
        self.assertEqual(self.sunk, b"")

    def test_a_scope_that_wont_end_keeps_its_ticket_in_the_place(self):
        # The place's next job then tries again, and doesn't start before.
        place = os.path.join(self.state, "places", "0")
        self.put("stop.fails")
        self.assertEqual(self.go("sh", "-c", "exit 0"), 0)
        self.assertEqual(self.text(place), TICKET)
        os.unlink(os.path.join(self.dir, "stop.fails"))
        self.assertEqual(self.go("sh", "-c", "exit 0"), 0)
        self.assertEqual(self.text(place), "")

    def test_the_pause_tries_every_scope_though_one_wont_end(self):
        places = os.path.join(self.state, "places")
        os.makedirs(places, exist_ok=True)
        for n, ticket in enumerate((TICKET, OLDER)):
            with open(os.path.join(places, str(n)), "w") as handle:
                handle.write(ticket)
        self.put("stop.fails")
        with self.assertRaises(fp.Broken) as caught:
            fp.close(self.path, self.lines.append, lambda: at("03:10"))
        for ticket in (TICKET, OLDER):
            self.assertIn("--user stop " + fp.scope_of(ticket), self.calls())
            self.assertIn(fp.scope_of(ticket), str(caught.exception))

    def test_the_pause_ends_what_is_left_and_no_running_jobs_scope(self):
        places = os.path.join(self.state, "places")
        os.makedirs(places, exist_ok=True)
        held = fp.lock(os.path.join(places, "0"))
        self.addCleanup(held.close)
        fp.mark(held, TICKET)
        with open(os.path.join(places, "1"), "w") as handle:
            handle.write(OLDER)
        fp.close(self.path, self.lines.append, lambda: at("03:10"))
        self.assertEqual(self.calls(), [
            "--user %s forge-place-%s.scope" % (what, OLDER)
            for what in ("stop", "reset-failed")])
        self.put("docker.fails")
        self.put("systemctl.log")
        with mock.patch.object(fp, "END_WAIT_S", 0), \
                self.assertRaises(fp.Broken):
            fp.close(self.path, self.lines.append, lambda: at("03:10"))
        self.assertEqual(len(self.calls()), 2)


class Inside(Place):
    """The first step in the scope."""

    def group(self, limit):
        own = os.path.join(self.dir, "cgroup")
        with open(own, "w") as handle:
            handle.write("0::/a.scope\n")
        os.makedirs(os.path.join(self.dir, "a.scope"), exist_ok=True)
        with open(os.path.join(self.dir, "a.scope", "memory.max"),
                  "w") as handle:
            handle.write(limit + "\n")
        return own, self.dir

    def first_step(self, limit, *command):
        """(exit status, what the starter was told, output)"""
        ready, tell = os.pipe()
        try:
            got = subprocess.run(
                [sys.executable, "-I", "-c",
                 "import sys; from importlib.machinery import "
                 "SourceFileLoader as L; import importlib.util as u\n"
                 "l = L('fp', sys.argv[1]); m = u.module_from_spec("
                 "u.spec_from_loader('fp', l)); l.exec_module(m)\n"
                 "sys.exit(m.inside(1000, int(sys.argv[2]), sys.argv[5:], "
                 "*sys.argv[3:5]))", str(ROOT / "bin" / "forge-place"),
                 str(tell), *self.group(limit), *command],
                pass_fds=(tell,), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True)
        finally:
            os.close(tell)
        with open(ready, "rb") as handle:
            return got.returncode, handle.read(), got.stdout

    def test_it_becomes_the_command_when_the_limit_holds(self):
        self.assertEqual(self.first_step(
            "1000", "sh", "-c", 'echo "$0"; exit 7', "a b"),
            (7, b"1", "a b\n"))

    def test_with_another_limit_or_none_the_command_doesnt_start(self):
        for limit in ("999", "max", ""):
            with self.subTest(limit=limit):
                code, told, said = self.first_step(limit, "echo", "ran")
                self.assertEqual((code, told), (125, b""))
                self.assertIn("the memory limit doesn't hold", said)
                self.assertNotIn("ran", said)

    def test_a_command_there_is_none_of(self):
        code, told, said = self.first_step("1000", "/no/such/program")
        self.assertEqual((code, told), (127, b"1"))
        self.assertIn("/no/such/program", said)

    def test_the_command_gets_the_signals_as_they_should_be(self):
        code, _, said = self.first_step(
            "1000", "grep", "^SigIgn", "/proc/self/status")
        ignored = int(said.split()[1], 16)
        for each in (signal.SIGPIPE, signal.SIGXFSZ):
            self.assertFalse(ignored >> (each - 1) & 1, each)


class RealScope(Run):
    """The same with systemd itself, where there is one."""

    HOG = "b = [bytearray(b'x' * 5000000) for _ in range(300)]"

    def setUp(self):
        if not scopes_work():
            self.skipTest("no systemd user manager that limits memory")
        # The host's scopes are shared by all tests that run at once.
        number = int.from_bytes(os.urandom(5), "big")
        own = mock.patch.dict(globals(), TICKET="build-2026%04dT%06dZ-%04x" % (
            number % 10000, number // 10000 % 1000000, number >> 16 & 0xffff))
        own.start()
        self.addCleanup(own.stop)
        super().setUp()
        self.save(job_memory_gb=1)

    def test_one_that_takes_too_much_ends_whole_and_this_goes_on(self):
        self.assertEqual(self.go(
            "sh", "-c", "sleep 300 & echo $!; %s -c \"%s\"; echo went on"
            % (sys.executable, self.HOG)), 123)
        pid = self.sunk.split()[0]
        self.assertEqual(self.sunk, pid + b"\n")
        self.assertFalse(lives(int(pid)))
        self.assertIn("more than its limit of 1 GB", self.note()["text"])
        got = subprocess.run(
            ["systemctl", "--user", "show", "-p", "LoadState",
             fp.scope_of(TICKET)],
            env=fp.bus_env(os.environ), stdout=subprocess.PIPE, text=True)
        self.assertEqual(got.stdout.strip(), "LoadState=not-found")

    def test_one_that_keeps_to_it_is_as_any_other(self):
        self.assertEqual(self.go("sh", "-c", "echo hello; exit 7"), 7)
        self.assertEqual((self.sunk, self.note()["text"]), (b"hello\n", ""))

    def test_a_killed_jobs_command_is_ended_by_its_scopes_name(self):
        child = self.start("echo $$; exec sleep 300")
        pid = int(child.stdout.readline())
        child.kill()
        child.wait()
        self.assertTrue(lives(pid))
        fp.end_scope(TICKET)
        self.assertFalse(lives(pid))


class Close(Place):

    def close(self, when):
        return fp.close(self.path, self.lines.append, lambda: at(when))

    def test_it_ends_all_but_those_the_settings_keep(self):
        self.save(keep_containers=["lasting"])
        self.running((ONE, "stray"), (TWO, "lasting"))
        self.assertEqual(self.close("03:10"), 0)
        self.assertEqual(self.docker_calls()[-1], "kill " + ONE)
        self.assertEqual(self.lines, ["forge-place: ended stray"])

    def test_it_ends_nothing_while_the_places_are_open(self):
        self.running((ONE, "stray"))
        for when in ("03:09", "08:00", "12:00"):
            with self.assertRaisesRegex(fp.Refused, "nothing is ended"):
                self.close(when)
        self.save(pause="none")
        with self.assertRaises(fp.Refused):
            self.close("04:00")
        self.assertEqual(self.docker_calls(), [])

    def test_an_empty_list_of_containers_ends_nothing(self):
        self.close("04:00")
        self.assertEqual(len(self.docker_calls()), 1)
        self.assertEqual(self.lines, ["forge-place: ended no container"])

    def test_an_empty_list_of_those_to_keep_ends_nothing(self):
        self.running((ONE, "stray"))
        self.save(keep_containers=[])
        with self.assertRaisesRegex(fp.Broken, "keep_containers"):
            self.close("04:00")
        self.assertEqual(self.docker_calls(), [])


class Clear(Place):
    """`forge-place clear`, which no job runs."""

    def clear(self, *room, gb=None):
        room = iter(room)
        return fp.clear(self.path, gb, self.lines.append,
                        lambda path: next(room))

    def test_it_makes_the_room_a_start_would(self):
        busy, old, new = (self.folder(*one) for one in (
            ("One", 0, 1), ("Two", 0, 2), ("One", 1, 3)))
        in_use = fp.lock(busy + ".lock")
        self.addCleanup(in_use.close)
        self.assertEqual(self.clear(0.5, 1.5, 1.5), 0)
        self.assertEqual([os.path.exists(p) for p in (busy, old, new)],
                         [True, False, True])
        self.assertEqual(self.lines, [
            "forge-place: deleted the kept folder Two/0 to make room",
            "forge-place: 2 GB free"])

    def test_a_deletion_cut_off_leaves_nothing_a_job_would_start_in(self):
        """A job's thread deletes too, and goes when the job ends."""
        old, kept = self.folder("One", 0, 1), self.folder("Two", 0, 2)
        aside = []

        def cut(path):
            aside.append(path)
            raise KeyboardInterrupt()
        with mock.patch.object(fp, "remove_tree", cut), \
                self.assertRaises(KeyboardInterrupt):
            self.clear(0.5)
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(aside[0]))
        held, folder = fp.kept_folder(self.load(), "One")
        held.close()
        self.assertEqual((folder, os.listdir(folder)), (old, []))
        # It is no folder to `list`, and goes first, room or no room.
        said = fp.folder_lines(self.load(), ())
        self.assertEqual(len(said), 4)
        name = os.path.relpath(aside[0], os.path.join(self.state, "kept"))
        self.assertEqual(said[2], "left       %s  being deleted, or what "
                         "couldn't be" % name)
        # What can't be deleted is said each time.
        for _ in range(2):
            del self.lines[:]
            with mock.patch.object(fp, "remove_tree", return_value=False):
                self.assertEqual(self.clear(1, 1), 0)
            self.assertEqual(self.lines[0], "forge-place: %s can't be deleted "
                             "whole, and still takes room" % name)
        del self.lines[:]
        self.assertEqual(self.clear(1, 1), 0)
        self.assertEqual(self.lines, ["forge-place: 1 GB free"])
        self.assertFalse(os.path.exists(aside[0]))
        self.assertTrue(os.path.exists(kept))

    def test_a_full_disk_that_takes_no_log_line_is_cleared(self):
        one, two = self.folder("One", 0, 1), self.folder("Two", 0, 2)
        left = one + ".gone-0123abcd"
        os.rename(one, left)
        three, said, real = self.folder("One", 1, 3), [], fp.remove_tree

        def full(text):
            said.append(text)
            raise OSError(28, "No space left on device")
        room = iter((0.5, 0.5, 1.5))
        with mock.patch.object(fp, "remove_tree", lambda path: (
                path != left and real(path))):
            self.assertTrue(fp.clear_disk(self.load(), full,
                                          lambda path: next(room)))
        self.assertEqual(len(said), 3)
        self.assertEqual([os.path.exists(p) for p in (left, two, three)],
                         [True, False, False])

    def test_with_enough_free_nothing_goes(self):
        kept = self.folder("One", 0, 1)
        self.assertEqual(self.clear(1, 1), 0)
        self.assertTrue(os.path.exists(kept))

    def test_by_hand_it_goes_beyond_the_setting(self):
        old, new = self.folder("One", 0, 1), self.folder("Two", 0, 2)
        self.assertEqual(self.clear(5, 9, 9, gb=8), 0)
        self.assertEqual([os.path.exists(p) for p in (old, new)],
                         [False, True])
        with self.assertRaisesRegex(fp.Broken, "above 0"):
            self.clear(gb=0)
        self.assertTrue(os.path.exists(new))

    def test_it_fails_when_the_room_cannot_be_made(self):
        busy = self.folder("One", 0, 1)
        in_use = fp.lock(busy + ".lock")
        self.addCleanup(in_use.close)
        with self.assertRaisesRegex(fp.Broken, "less than 1 GB are free"):
            self.clear(0.5)
        self.assertTrue(os.path.exists(busy))

    def test_before_the_first_job_there_is_nothing_to_delete(self):
        self.assertEqual(self.clear(2, 2), 0)
        with self.assertRaisesRegex(fp.Broken, "less than 1 GB"):
            self.clear(0.5)
        self.assertFalse(os.path.exists(os.path.join(self.state,
                                                     "clear.lock")))

    def test_another_user_is_refused_before_a_lock_is_made(self):
        kept = self.folder("One", 0, 1)
        with mock.patch.object(fp.os, "geteuid",
                               lambda: os.getuid() + 1):
            with self.assertRaisesRegex(fp.Refused, "the user the jobs"):
                self.clear(0)
        self.assertTrue(os.path.exists(kept))
        self.assertFalse(os.path.exists(os.path.join(self.state,
                                                     "clear.lock")))

    def test_a_job_waits_for_a_folder_that_is_being_deleted(self):
        got = self.load()
        clearing = fp.lock(os.path.join(self.state, "clear.lock"))
        used = fp.kept_folder(got, "One")[0]
        self.addCleanup(used.close)
        going = fp.lock(os.path.join(self.state, "kept", "One", "1.lock"))

        def done():
            going.close()
            clearing.close()
        timer = threading.Timer(0.5, done)
        timer.start()
        self.addCleanup(timer.join)
        held, folder = fp.kept_folder(got, "One")
        self.addCleanup(held.close)
        self.assertTrue(folder.endswith("One/1"))
        with self.assertRaisesRegex(fp.Broken, "every kept folder"):
            fp.kept_folder(got, "One")

    def test_the_command_itself(self):
        kept = self.folder("One", 0, 1)

        def run(*args):
            return subprocess.run(
                [str(ROOT / "bin" / "forge-place"), "--settings", self.path,
                 "clear", *args], stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True)
        got = run("--free", "999999")
        self.assertEqual(got.returncode, fp.BROKEN)
        self.assertIn("less than 999999 GB are free", got.stderr)
        self.assertFalse(os.path.exists(kept))

    def test_no_key_reaches_it(self):
        for asked in ("clear", "clear --free 5"):
            self.assertIsNone(fp.REQUEST_RE.fullmatch(asked))


class Client(unittest.TestCase):
    """The agent's side, with a script in the place of ssh."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        path = os.path.join(self.dir, "ssh")
        with open(path, "w") as handle:
            handle.write(
                "#!%s\nimport os, sys\nd = %r\n"
                "open(d + '/asked', 'a').write(repr((sys.argv[1:], "
                "sys.stdin.read())) + '\\n')\n"
                "n = len(open(d + '/asked').readlines())\n"
                "p = d + '/%%d' %% n\n"
                "code, text = open(p).read().split('\\n', 1)\n"
                "sys.stdout.write(text)\nsys.exit(int(code))\n"
                % (sys.executable, self.dir))
        os.chmod(path, 0o755)
        patch = mock.patch.dict(os.environ, {
            "PATH": self.dir + os.pathsep + os.environ["PATH"],
            "FORGE_PLACE": "builds"})
        patch.start()
        os.environ.pop("FORGE_PLACE_SSH_CONFIG", None)
        self.addCleanup(patch.stop)
        self.answers = 0

    def answer(self, code, text=""):
        self.answers += 1
        with open(os.path.join(self.dir, str(self.answers)), "w") as handle:
            handle.write("%d\n%s" % (code, text))

    def asked(self):
        with open(os.path.join(self.dir, "asked")) as handle:
            return [eval(line) for line in handle]  # noqa: S307

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = fp.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def state(self, state, over=False, **more):
        return json.dumps(dict({"state": state, "over": over,
                                "ticket": TICKET}, **more)) + "\n"

    def test_submit_sends_the_full_commit_and_the_words(self):
        subprocess.run(["git", "init", "-q", self.dir + "/repo"],
                       check=True)
        repo = self.dir + "/repo"
        subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c",
                        "user.email=t@example.org", "commit", "-q",
                        "--allow-empty", "-m", "x"], check=True)
        head = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
        self.answer(0, TICKET + "\n")
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(repo)
        code, out, _ = self.main("submit", "widget", "--name", "n", "--disk",
                                 "40", "--", "make", "--", "-k", "a b")
        self.assertEqual((code, out), (0, TICKET + "\n"))
        (argv, body), = self.asked()
        self.assertEqual(argv[-3:], ["--", "builds", "submit"])
        # A machine that goes away mid-request ends it, with 255.
        for option in ("ConnectTimeout=", "ServerAliveInterval=",
                       "ServerAliveCountMax="):
            self.assertRegex(" ".join(argv), "-o %s[0-9]+ " % option)
        self.assertEqual(json.loads(body), {
            "repo": "widget", "commit": head, "name": "n", "disk": 40,
            "command": ["make", "--", "-k", "a b"]})
        for argv in (("submit", "widget"),
                     ("submit", "widget", "--at", "nope", "--", "x")):
            self.assertEqual(self.main(*argv)[0], fp.REFUSED)
        self.assertEqual(len(self.asked()), 1)

    def test_wait_ends_with_the_jobs_own_exit_status(self):
        self.answer(0, self.state("waiting"))
        self.answer(255)
        self.answer(0, self.state("running"))
        self.answer(0, self.state("done", True, exit=7))
        self.answer(0, self.state("done", True, exit=7) + "the\x1b end\n")
        code, out, err = self.main("wait", TICKET, "--tail", "5",
                                   "--every", "0")
        self.assertEqual(code, 7)
        self.assertIn("the\\x1b end\n", out)
        self.assertIn(TICKET + " running", err)
        self.assertEqual([a[0][-1] for a in self.asked()],
                         ["log %s 0" % TICKET] * 4 + ["log %s 5" % TICKET])

    def test_a_job_that_didnt_run_to_its_end_is_never_a_success(self):
        for state, ended, wanted in (
                ("done", 0, 0), ("done", -9, 137), ("cancelled", None, 1),
                ("cancelled", 0, 1), ("cancelled", -15, 143), ("lost", 0, 1),
                ("timed-out", 143, 143), ("done", None, 1)):
            with self.subTest(state=state, ended=ended):
                with contextlib.suppress(OSError):
                    os.unlink(os.path.join(self.dir, "asked"))
                self.answers = 0
                for _ in range(2):
                    self.answer(0, self.state(state, True, exit=ended))
                self.assertEqual(self.main("wait", TICKET, "--every", "0")[0], wanted)

    def test_wait_gives_up_on_a_refusal_and_on_a_dead_machine(self):
        self.answer(2)
        self.assertEqual(self.main("wait", TICKET, "--every", "0")[0], 2)
        os.unlink(os.path.join(self.dir, "asked"))
        self.answers = 0
        for _ in range(fp.WAIT_FAILURES):
            self.answer(255)
        self.assertEqual(self.main("wait", TICKET, "--every", "0")[0], fp.BROKEN)
        self.assertEqual(len(self.asked()), fp.WAIT_FAILURES)

    def test_the_other_requests(self):
        for argv, wanted in ((["list"], "list"),
                             (["list", "--done"], "list --done"),
                             (["log", TICKET], "log " + TICKET),
                             (["log", TICKET, "--tail", "3"],
                              "log %s 3" % TICKET),
                             (["cancel", TICKET], "cancel " + TICKET)):
            self.answer(0, "said\n")
            self.assertEqual(self.main(*argv)[:2], (0, "said\n"))
            self.assertEqual(self.asked()[-1][0][-1], wanted)
            self.assertRegex(wanted, fp.REQUEST_RE)
        self.assertEqual(self.main("list", "--to=-oProxyCommand=x")[0],
                         fp.REFUSED)
        with self.assertRaises(SystemExit):
            self.main("log", "x; id")
        for argv in (("list", "--", "x"), ("wait", TICKET, "--every=-1"),
                     ("log", TICKET, "--tail=-1")):
            with self.assertRaises(SystemExit):
                self.main(*argv)

    def test_ssh_can_be_given_a_configuration_of_its_own(self):
        own = os.path.join(self.dir, "a config")
        with open(own, "w"):
            pass
        for argv, env in ((["--ssh-config", own], {}),
                          ([], {"FORGE_PLACE_SSH_CONFIG": own})):
            self.answer(0)
            with mock.patch.dict(os.environ, env):
                self.main("list", *argv)
            self.assertEqual(self.asked()[-1][0][:2], ["-F", own])
        for env in ({}, {"FORGE_PLACE_SSH_CONFIG": ""}):
            self.answer(0)
            with mock.patch.dict(os.environ, env):
                self.main("list")
            self.assertNotIn("-F", self.asked()[-1][0])
        # A wrong path is said at once, and not asked forty times.
        self.assertEqual(self.main("wait", TICKET, "--ssh-config",
                                   own + "x")[0], fp.REFUSED)
        self.assertEqual(len(self.asked()), 4)

    def test_an_error_is_shown_not_obeyed(self):
        with mock.patch.object(fp, "client_submit",
                               side_effect=fp.Broken("a\033[2Jb")):
            self.assertEqual(self.main("submit", "x", "--", "y")[2],
                             "forge-place: a\\x1b[2Jb\n")

    def test_it_loads_nothing_beside_itself(self):
        # A build machine takes this one file.
        copy = shutil.copy(str(ROOT / "bin" / "forge-place"), self.dir)
        with open(os.path.join(self.dir, "json.py"), "w") as handle:
            handle.write("raise SystemExit('a build left this')\n")
        got = subprocess.run([copy, "--help"], capture_output=True,
                             text=True, cwd=self.dir, env=dict(
                                 os.environ, PYTHONPATH=self.dir))
        self.assertEqual((got.returncode, got.stderr), (0, ""))


if __name__ == "__main__":
    unittest.main()

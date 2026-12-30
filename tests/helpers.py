"""What several test files share."""
import copy
import functools
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from agent_forge import trace
from agent_forge.proc import sh

ROOT = pathlib.Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "config.json"


def example():
    """A fresh copy of the example configuration."""
    return copy.deepcopy(json.loads(EXAMPLE.read_text()))


@functools.lru_cache(maxsize=None)
def tracer_problem(run=sh):
    """Why this host can't build the preload tracer, "" when it can: not
    Linux, no C compiler, or no C headers for it (agent-forge #999).
    Found with a program of one line, not with the tracer itself, so
    that a mistake in lib/forge-trace.c fails the tests."""
    if not sys.platform.startswith("linux"):
        return "it is for Linux"
    problems = []
    with tempfile.TemporaryDirectory() as folder:
        probe = os.path.join(folder, "probe.c")
        with open(probe, "w") as handle:
            handle.write("#include <dirent.h>\n")
        trace.build(folder, run, probe, problems)
    return "; ".join(problems)


def needs_tracer(tests):
    """Skip `tests`, a class or one test, where the tracer can't be
    built, with the reason."""
    return unittest.skipIf(tracer_problem(), "the tracer can't be built "
                           "here: " + tracer_problem())(tests)


def done(args, rc=0, out="", err=""):
    return subprocess.CompletedProcess(args, rc, out, err)


def load_tool(name):
    """bin/<name>, an extensionless script, as a module."""
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader(
        name.replace("-", "_"), str(ROOT / "bin" / name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Repo:
    """Throwaway git repositories, with the user's own git config kept
    out of them."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.env = dict(os.environ, HOME=tmp.name,
                        GIT_CONFIG_GLOBAL=os.path.join(tmp.name, "gitconfig"),
                        GIT_CONFIG_NOSYSTEM="1")
        # The last two are forge-cron-run's, which a build check runs
        # under: a test of git's stall limit sets its own.
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                    "GIT_HTTP_LOW_SPEED_LIMIT", "GIT_HTTP_LOW_SPEED_TIME"):
            self.env.pop(key, None)

    def git(self, cwd, *args, check=True, input=None):
        got = subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                             text=True, env=self.env, input=input)
        if check and got.returncode != 0:
            raise AssertionError("git %s: %s" % (" ".join(args), got.stderr))
        return got

    def run(self, cwd):
        """A `run` for tools, in `cwd`, with this environment."""
        def run(args, cwd_=None, env=None, timeout=None, **_):
            return subprocess.run(args, cwd=cwd_ or cwd, capture_output=True,
                                  text=True, env=env or self.env,
                                  timeout=timeout)
        return run

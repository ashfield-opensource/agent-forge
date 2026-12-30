"""Tests for agent_forge.github. GitHub is faked through `call`; signing
uses a key generated for the test, never one kept in the tree."""
import base64
import io
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from agent_forge import config, github
from tests.helpers import example


def fake_sign(key_path, message):
    return b"sig-of-" + key_path.encode()


class FakeGitHub:
    def __init__(self, slug="leaddevwidgetagent", app=200, tokens=201,
                 installation=200):
        self.slug, self.app, self.tokens, self.installation = \
            slug, app, tokens, installation
        self.calls = []

    def __call__(self, url, token, scheme="Bearer", method="GET", body=None):
        self.calls.append((method, url, scheme, body))
        if url.endswith("/app"):
            return self.app, ({"slug": self.slug} if self.app == 200 else
                              {"message": "no"})
        if url.endswith("/access_tokens"):
            return self.tokens, ({"token": "ghs_x", "expires_at": "later"}
                                 if self.tokens == 201 else {})
        if "/app/installations/" in url:
            return self.installation, {"account": {"login": "example"}}
        return 200, {"url": url}


class Case(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        data = example()
        data["key_dir"] = self.tmp.name
        self.project = config.Project(data, "/p/.agent-forge/config.json")
        for name in ("LeadDev", "Helper"):
            with open(self.project.key_path(name), "w") as handle:
                handle.write("not a key\n")


class MovedGitHub(FakeGitHub):
    """GitHub after the repository moved: LeadDev's installation 201 is
    gone, `found` answers for the repository's number, and installation
    301 gives a token (`second`)."""

    def __init__(self, first=404, found=(200, {"id": 301}), second=201,
                 number=77):
        super().__init__()
        self.first, self.found, self.second = first, found, second
        self.number = number

    def __call__(self, url, token, scheme="Bearer", method="GET", body=None):
        plain = super().__call__(url, token, scheme, method, body)
        if url.endswith("/201/access_tokens"):
            return (201, {"token": "ghs_old"}) if self.first == 201 \
                else (self.first, {})
        if url.endswith("/301/access_tokens"):
            return self.second, ({"token": "ghs_new"}
                                 if self.second == 201 else {})
        if url.endswith("/installation"):
            return self.found
        if url.endswith("/app/installations/201"):
            return (200 if self.first == 201 else 404), {}
        if "/repos/" in url:
            return 200, {"id": self.number}
        return plain


class Moved(Case):
    """designs/0082: an installation id GitHub no longer knows."""

    def setUp(self):
        super().setUp()
        self.project.repo_id = 77
        self.said = []

    def mint(self, gh):
        return github.mint(self.project, "LeadDev", gh, fake_sign,
                           self.said.append)

    def refused(self, gh, calls, status=github.REFUSED, why="(404)"):
        with self.assertRaises(github.MintError) as caught:
            self.mint(gh)
        self.assertEqual(caught.exception.status, status)
        self.assertIn(why, str(caught.exception))
        self.assertEqual(len(gh.calls), calls)
        self.assertEqual(self.said, [])

    def test_the_apps_installation_on_the_repositorys_number(self):
        gh = MovedGitHub()
        self.assertEqual(self.mint(gh)["token"], "ghs_new")
        self.assertEqual([(m, u.split(".com")[1], b)
                          for m, u, _, b in gh.calls], [
            ("GET", "/app", None),
            ("POST", "/app/installations/201/access_tokens", None),
            ("GET", "/repositories/77/installation", None),
            ("POST", "/app/installations/301/access_tokens",
             {"repository_ids": [77]})])
        self.assertEqual({scheme for _, _, scheme, _ in gh.calls},
                         {"Bearer"})
        self.assertEqual(self.said, [
            "STALE-INSTALLATION LeadDev: the configuration says 201, "
            "GitHub 301"])

    def test_an_ordinary_token_is_asked_for_as_before(self):
        gh = MovedGitHub(first=201)
        self.assertEqual(self.mint(gh)["token"], "ghs_old")
        self.assertEqual(gh.calls[-1][3], None)
        self.assertEqual((len(gh.calls), self.said), (2, []))

    def test_without_repo_id_it_fails_as_before(self):
        self.project.repo_id = None
        self.refused(MovedGitHub(), 2)

    def test_only_a_404_says_the_installation_isnt_there(self):
        for status in (401, 403, 422, 500):
            self.refused(MovedGitHub(first=status), 2, why="(%d)" % status)
        self.refused(MovedGitHub(first=0), 2, github.UNREACHABLE,
                     "could not reach")

    def test_no_other_installation(self):
        for found in ((404, {}), (0, {}), (200, {"id": 201}), (200, {}),
                      (403, {"id": 301})):
            self.refused(MovedGitHub(found=found), 3)

    def test_a_refusal_there_is_todays_failure(self):
        for status in (403, 404, 0):
            self.refused(MovedGitHub(second=status), 4)

    def test_the_line_goes_to_stderr(self):
        with mock.patch.object(github.sys, "stderr", io.StringIO()) as err:
            self.assertEqual(github.token(
                self.project, "LeadDev", MovedGitHub(), fake_sign),
                "ghs_new")
        self.assertIn("STALE-INSTALLATION LeadDev", err.getvalue())
        self.assertNotIn("ghs_", err.getvalue())

    def test_check_still_fails_on_the_stale_id(self):
        self.assertEqual(github.check(
            self.project, "LeadDev", MovedGitHub(), fake_sign),
            ("installation 201 refused (404)", False))

    def test_check_of_the_number(self):
        def line(repo_id, gh, names=("UIReviewer", "LeadDev")):
            self.project.repo_id = repo_id
            return github.check_repo_id(self.project, names, gh, fake_sign)
        there = MovedGitHub(first=201)
        self.assertEqual(line(77, there), ("77 is example/widget", True))
        self.assertEqual(line(78, there), (
            "78 is wrong: example/widget is number 77", False))
        self.assertEqual(line(None, there), (
            "example/widget is number 77; repo_id is not set", True))
        self.assertEqual(line(77, MovedGitHub()),
                         ("77 is example/widget", True))
        for repo_id in (77, None):      # no App with a token
            self.assertEqual(line(repo_id, there, ["UIReviewer"]), (
                "no App could read the number of example/widget",
                repo_id is None))


class Jwt(unittest.TestCase):

    def test_a_real_rs256_assertion_that_openssl_verifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = os.path.join(tmp, "k.pem")
            pub = os.path.join(tmp, "k.pub")
            subprocess.run(["openssl", "genrsa", "-out", key, "2048"],
                           check=True, capture_output=True)
            subprocess.run(["openssl", "rsa", "-in", key, "-pubout", "-out",
                            pub], check=True, capture_output=True)
            jwt = github.make_jwt(42, key, now=1_000_000)
            head, claims, sig = jwt.split(".")

            def decode(part):
                return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
            self.assertEqual(json.loads(decode(head)),
                             {"alg": "RS256", "typ": "JWT"})
            self.assertEqual(json.loads(decode(claims)),
                             {"iat": 999_940, "exp": 1_000_540, "iss": "42"})
            sigfile = os.path.join(tmp, "sig")
            with open(sigfile, "wb") as handle:
                handle.write(decode(sig))
            verified = subprocess.run(
                ["openssl", "dgst", "-sha256", "-verify", pub, "-signature",
                 sigfile], input=("%s.%s" % (head, claims)).encode(),
                capture_output=True)
            self.assertEqual(verified.returncode, 0, verified.stderr)

    def test_a_key_openssl_cannot_use_is_an_oserror(self):
        with tempfile.NamedTemporaryFile("w", suffix=".pem") as bad:
            bad.write("not a key\n")
            bad.flush()
            with self.assertRaises(OSError):
                github.make_jwt(1, bad.name)


class Mint(Case):

    def test_mints_after_checking_the_slug(self):
        gh = FakeGitHub()
        tok = github.mint(self.project, "LeadDev", gh, fake_sign)
        self.assertEqual(tok["token"], "ghs_x")
        self.assertEqual([c[0] for c in gh.calls], ["GET", "POST"])
        self.assertTrue(gh.calls[1][1].endswith(
            "/app/installations/201/access_tokens"))

    def test_mints_nothing_when_the_key_names_another_app(self):
        gh = FakeGitHub(slug="reviewerwidgetagent")
        with self.assertRaises(github.MintError) as caught:
            github.mint(self.project, "LeadDev", gh, fake_sign)
        self.assertEqual(caught.exception.status, github.REFUSED)
        self.assertIn("belongs to reviewerwidgetagent, not leaddevwidgetagent",
                      str(caught.exception))
        self.assertEqual(len(gh.calls), 1)

    def test_a_named_slug_is_the_one_expected(self):
        tok = github.mint(self.project, "Helper", FakeGitHub(slug="helperbot"),
                          fake_sign)
        self.assertEqual(tok["token"], "ghs_x")

    def statuses(self, name, gh):
        with self.assertRaises(github.MintError) as caught:
            github.mint(self.project, name, gh, fake_sign)
        return caught.exception.status, str(caught.exception)

    def test_each_failure_has_its_status(self):
        self.assertEqual(self.statuses("Nobody", FakeGitHub())[0],
                         github.NO_SUCH_APP)
        status, message = self.statuses("UIReviewer", FakeGitHub())
        self.assertEqual(status, github.NOT_MADE)
        self.assertIn("app_id and installation_id is null", message)
        self.assertEqual(self.statuses("UIDev", FakeGitHub())[0],
                         github.UNREADABLE)
        self.assertEqual(self.statuses("LeadDev", FakeGitHub(app=0))[0],
                         github.UNREACHABLE)
        self.assertEqual(self.statuses("LeadDev", FakeGitHub(app=401))[0],
                         github.REFUSED)
        self.assertEqual(self.statuses("LeadDev", FakeGitHub(tokens=0))[0],
                         github.UNREACHABLE)
        self.assertEqual(self.statuses("LeadDev", FakeGitHub(tokens=404))[0],
                         github.REFUSED)

    def test_an_app_not_made_is_refused_before_its_key_is_read(self):
        def sign(*args):
            raise AssertionError("signed")
        with self.assertRaises(github.MintError):
            github.mint(self.project, "UIReviewer", FakeGitHub(), sign)

    def test_no_key_dir(self):
        del self.project.data["key_dir"]
        self.assertEqual(self.statuses("LeadDev", FakeGitHub())[0],
                         github.UNREADABLE)

    def test_missing_ids(self):
        self.assertEqual(github.missing_ids({"app_id": True,
                                             "installation_id": 3}),
                         ["app_id"])
        self.assertEqual(github.missing_ids({"app_id": 0}),
                         ["app_id", "installation_id"])


class Check(Case):

    def test_good(self):
        line, ok = github.check(self.project, "LeadDev", FakeGitHub(),
                                fake_sign)
        self.assertTrue(ok)
        self.assertEqual(line, "app 101 slug leaddevwidgetagent installation "
                               "201 on example")

    def test_installation_refused(self):
        line, ok = github.check(self.project, "LeadDev",
                                FakeGitHub(installation=404), fake_sign)
        self.assertFalse(ok)
        self.assertEqual(line, "installation 201 refused (404)")

    def test_a_mint_failure_is_the_line(self):
        line, ok = github.check(self.project, "UIReviewer", FakeGitHub(),
                                fake_sign)
        self.assertFalse(ok)
        self.assertIn("not made yet", line)


class GitLogin(unittest.TestCase):
    OWN = {"PATH": "/b", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "a.b",
           "GIT_CONFIG_VALUE_0": "c"}

    def test_it_is_added_once_and_taken_out_whole(self):
        once = github.git_login(self.OWN, "one")
        self.assertEqual((once["GIT_CONFIG_COUNT"], once["GH_TOKEN"]),
                         ("3", "one"))
        again = github.git_login(once, "two")
        self.assertEqual(again, dict(once, GH_TOKEN="two"))
        self.assertEqual(github.without_git_login(again), self.OWN)
        self.assertEqual(github.without_git_login(
            github.git_login({"PATH": "/b"}, "x")), {"PATH": "/b"})

    def test_settings_added_after_it_stay(self):
        env = dict(github.git_login({}, "x"), GIT_CONFIG_COUNT="3",
                   GIT_CONFIG_KEY_2="a.b", GIT_CONFIG_VALUE_2="c")
        self.assertEqual(github.without_git_login(env), {
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "a.b",
            "GIT_CONFIG_VALUE_0": "c"})


class Calls(unittest.TestCase):

    def test_rest_and_graphql_as_an_installation(self):
        gh = FakeGitHub()
        github.rest("t", "PATCH", "/repos/o/r/pulls/1", {"title": "x"}, gh)
        github.graphql("t", "query{viewer{login}}", {"a": 1}, gh)
        self.assertEqual(gh.calls, [
            ("PATCH", "https://api.github.com/repos/o/r/pulls/1", "token",
             {"title": "x"}),
            ("POST", "https://api.github.com/graphql", "token",
             {"query": "query{viewer{login}}", "variables": {"a": 1}})])

    def test_no_answer_is_status_0(self):
        status, body = github.api_call("http://127.0.0.1:9/", "t")
        self.assertEqual(status, 0)
        self.assertIn("message", body)


if __name__ == "__main__":
    unittest.main()

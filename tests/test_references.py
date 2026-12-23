"""agent_forge.references: only this repository's issues are its own."""

import unittest

from agent_forge import references

REPO = "example/widget"
URL = "https://github.com/%s/issues/%d"


class Named(unittest.TestCase):
    def named(self, text):
        return references.named(text, REPO)

    def test_bare_numbers(self):
        self.assertEqual(self.named("#7, (#8) and x#9, &#10; #11a"), {7, 8})
        self.assertEqual(self.named(None), set())

    def test_only_this_repositorys_address_in_any_case(self):
        self.assertEqual(self.named(URL % ("Example/Widget", 7)), {7})
        for other in ("example/other", "other/widget", "my-example/widget",
                      "example/widget-two"):
            with self.subTest(other=other):
                self.assertEqual(self.named(URL % (other, 7)), set())

    def test_a_body_with_both_names_only_its_own(self):
        self.assertEqual(self.named("%s and %s, for #9" % (
            URL % ("example/other", 7), URL % (REPO, 8))), {8, 9})

    def test_other_repositorys_short_form(self):
        self.assertEqual(self.named("example/other#7"), set())

    def test_a_link_goes_by_its_address(self):
        self.assertEqual(self.named(
            "[#7](%s)" % (URL % ("example/other", 7))), set())
        self.assertEqual(self.named("[#7](%s)" % (URL % (REPO, 7))), {7})


class Closing(unittest.TestCase):
    def test_another_repositorys_issue_is_left_out(self):
        nodes = [{"number": 7, "repository": {"nameWithOwner": home}}
                 for home in ("example/other",)] + [
            {"number": 8, "repository": {"nameWithOwner": "Example/Widget"}},
            {"number": 9}, {}, None]
        self.assertEqual(references.closing(
            {"closingIssuesReferences": {"nodes": nodes}}, REPO), {8, 9})
        self.assertEqual(references.closing({}, REPO), set())

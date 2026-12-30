#!/usr/bin/env python3
"""Unit tests for scripts/update_readme.py."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

import update_readme as ur


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURE = os.path.join(REPO_ROOT, "fixtures", "sample.json")


class UpdateReadmeTests(unittest.TestCase):
    def test_category_classification(self) -> None:
        self.assertEqual(ur.category("Software Engineer, Full Stack - New College Grad 2027"), "tech")
        self.assertEqual(ur.category("AI FDE (Forward Deployed Engineer), New Grad (2027)"), "tech")
        self.assertEqual(ur.category("2027 Technology Development Program - Cloud"), "tech")
        self.assertEqual(ur.category("Quantitative Researcher - Entry Level 2027"), "tech")
        self.assertEqual(ur.category("2027 Business Banking Rotational Development Program"), "business")
        self.assertEqual(ur.category("Tax and Audit Associate - Summer 2027"), "business")
        self.assertEqual(ur.category("Brand Marketing Associate - New Grad 2027"), "marketing")
        self.assertEqual(ur.category("Associate Bioprocess Scientist (2027 Graduates)"), "science")
        self.assertEqual(ur.category("NEW GRAD - Recruiting Coordinator"), "other")

    def test_offline_fixture_render(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            readme = os.path.join(tmp, "README.md")
            rc = ur.main(["--from", FIXTURE, "--readme", readme])
            self.assertEqual(rc, 0)
            content = ur.read_text(readme)
            self.assertIsNotNone(content)
            assert content is not None
            self.assertIn("2027 New Grad Tech &amp; Early Career Roles", content)
            self.assertIn("<b>5 open US 2027 new grad roles</b>", content)
            self.assertIn("https://github.com/jobbie-bot/Summer-2027-Tech-Internships", content)
            self.assertIn("https://api.jobbie.bot/public/new-grad.json", content)
            self.assertIn(
                "https://getajob.now/register?job=10000000-0000-4000-8000-000000000001"
                "&utm_source=github&utm_medium=readme&utm_campaign=new_grad_2027_list&utm_content=row_apply",
                content,
            )
            self.assertIn("$135K – $185K/yr", content)
            # Non-Jobbie row must be dropped.
            self.assertNotIn("evil.example", content)
            self.assertNotIn("Row with a non-Jobbie link is dropped", content)

    def test_304_and_errors_never_touch_readme(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            readme = os.path.join(tmp, "README.md")
            etag = os.path.join(tmp, "etag")
            ur.write_text(readme, "EXISTING README\n")
            ur.write_text(etag, f'{ur.RENDER_VERSION} "abc123"\n')

            with mock.patch.object(ur, "fetch", return_value=(304, b"", '"abc123"')) as m:
                rc = ur.main(["--readme", readme, "--etag-file", etag])
                self.assertEqual(rc, 0)
                m.assert_called_once_with(ur.DEFAULT_URL, '"abc123"')
            self.assertEqual(ur.read_text(readme), "EXISTING README\n")

            with mock.patch.object(ur, "fetch", return_value=(503, b"", None)):
                rc = ur.main(["--readme", readme, "--etag-file", etag])
                self.assertEqual(rc, 0)
            self.assertEqual(ur.read_text(readme), "EXISTING README\n")

            empty = json.dumps({"generated_at": "2026-12-30T17:00:00Z", "count": 0, "jobs": []}).encode()
            with mock.patch.object(ur, "fetch", return_value=(200, empty, '"empty"')):
                rc = ur.main(["--readme", readme, "--etag-file", etag])
                self.assertEqual(rc, 0)
            self.assertEqual(ur.read_text(readme), "EXISTING README\n")

    def test_render_version_invalidates_old_etag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            readme = os.path.join(tmp, "README.md")
            etag = os.path.join(tmp, "etag")
            ur.write_text(etag, '0 "oldtag"\n')
            with open(FIXTURE, "rb") as fh:
                payload = fh.read()
            with mock.patch.object(ur, "fetch", return_value=(200, payload, '"newtag"')) as m:
                rc = ur.main(["--readme", readme, "--etag-file", etag])
                self.assertEqual(rc, 0)
                m.assert_called_once_with(ur.DEFAULT_URL, None)
            self.assertEqual(ur.read_text(etag), f'{ur.RENDER_VERSION} "newtag"\n')
            self.assertIn("Example Compute", ur.read_text(readme) or "")

    def test_large_feed_stays_under_github_512kb_limit(self) -> None:
        jobs = [
            {
                "id": f"10000000-0000-4000-8000-{i:012d}",
                "title": f"Software Engineer New Grad 2027 - Team {i}",
                "company": f"Example Tech Corp {i}",
                "location": "San Francisco, California, United States",
                "posted_at": "2026-12-30T12:00:00Z",
                "url": f"https://jobbie.bot/discover/example-{i}",
                "apply_url": f"https://boards.greenhouse.io/example/jobs/{1000000 + i}",
                "salary": "$140K – $180K/yr",
            }
            for i in range(2000)
        ]
        cleaned = ur.clean_jobs({"jobs": jobs})
        out = ur.render({"generated_at": "2026-12-30T12:00:00Z"}, cleaned, ur.DEFAULT_URL)
        self.assertLessEqual(len(out.encode("utf-8")), ur.MAX_README_BYTES)
        self.assertIn("## FAQ", out)


if __name__ == "__main__":
    unittest.main()

"""Golden tests for the Hiring Signal Monitor.

Three cases that the paid Actor must not regress:
  1. a normal board parses and summarises to known numbers;
  2. the second run reports exactly which roles are new and which closed;
  3. a company with no supported board fails cleanly instead of emitting junk.

No network: the parsers are fed fixed payloads and the resolver is stubbed.
Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.main import (  # noqa: E402
    Board,
    Scanner,
    board_from_url,
    compute_delta,
    momentum_label,
    read_greenhouse,
    summarise_jobs,
)

GREENHOUSE_BOARD = json.dumps({
    "jobs": [
        {"id": 101, "title": "Senior Backend Engineer",
         "absolute_url": "https://boards.greenhouse.io/acme/jobs/101",
         "location": {"name": "Remote - US"},
         "departments": [{"name": "Engineering"}],
         "metadata": [{"name": "Employment Type", "value": "Full-time"}],
         "first_published": "2026-12-10T09:00:00-05:00",
         "content": "&lt;p&gt;Build the API. $140,000 - $170,000 a year.&lt;/p&gt;"},
        {"id": 102, "title": "Product Designer",
         "absolute_url": "https://boards.greenhouse.io/acme/jobs/102",
         "location": {"name": "New York, NY"},
         "departments": [{"name": "Design"}],
         "first_published": "2026-11-20T09:00:00-05:00",
         "content": "&lt;p&gt;Design the editor.&lt;/p&gt;"},
        {"id": 103, "title": "Support Lead",
         "absolute_url": "https://boards.greenhouse.io/acme/jobs/103",
         "location": {"name": "Remote - EU"},
         "departments": [{"name": "Support"}],
         "first_published": "2026-12-01T09:00:00-05:00",
         "content": ""},
    ]
})


class GoldenBoardTest(unittest.TestCase):
    def test_normal_board_parses_and_summarises(self):
        name, jobs = read_greenhouse(GREENHOUSE_BOARD)
        self.assertEqual(name, "")
        self.assertEqual(len(jobs), 3)
        backend = next(j for j in jobs if j["jobId"] == "101")
        self.assertEqual(backend["department"], "Engineering")
        self.assertEqual(backend["employmentType"], "Full-time")
        self.assertTrue(backend["isRemote"])
        self.assertEqual(backend["salaryMin"], 140000)
        self.assertEqual(backend["salaryMax"], 170000)
        self.assertEqual(backend["salaryPeriod"], "YEAR")

        summary = summarise_jobs(jobs, new_ids={"101"})
        self.assertEqual(summary["openRoles"], 3)
        self.assertEqual(summary["departments"]["Engineering"], 1)
        self.assertEqual(summary["remoteRoles"], 2)
        self.assertEqual(summary["remoteShare"], 0.667)
        self.assertEqual(summary["salaryDisclosedRoles"], 1)
        self.assertEqual(summary["newRoleIds"], 1)
        self.assertEqual(momentum_label(3, 1, 0), "steady hiring")


class GoldenDeltaTest(unittest.TestCase):
    def test_second_run_reports_new_and_closed_roles(self):
        _, jobs = read_greenhouse(GREENHOUSE_BOARD)
        previous = {"101": "2026-12-11T00:00:00+00:00",
                    "102": "2026-12-11T00:00:00+00:00",
                    "999": "2026-12-11T00:00:00+00:00"}
        new_ids, first_seen, closed, scanned_at = compute_delta(
            jobs, previous, has_previous=True, new_within_days=14
        )
        self.assertEqual(new_ids, {"103"})
        self.assertEqual(closed, ["999"])
        self.assertEqual(set(first_seen), {"101", "102", "103"})
        self.assertEqual(first_seen["101"], "2026-12-11T00:00:00+00:00")
        self.assertTrue(scanned_at)
        self.assertEqual(momentum_label(3, 1, 1), "steady hiring")
        self.assertEqual(momentum_label(3, 0, 2), "cooling")

    def test_cold_start_only_counts_recent_postings(self):
        jobs = [
            {"jobId": "a", "postedAt": "2026-12-13T00:00:00+00:00"},
            {"jobId": "b", "postedAt": "2026-01-01T00:00:00+00:00"},
            {"jobId": "c", "postedAt": None},
        ]
        new_ids, first_seen, closed, _ = compute_delta(
            jobs, {}, has_previous=False, new_within_days=14
        )
        self.assertEqual(new_ids, {"a"})
        self.assertEqual(closed, [])
        self.assertEqual(len(first_seen), 3)


class GoldenUnsupportedBoardTest(unittest.TestCase):
    def test_plain_careers_url_is_not_a_board(self):
        self.assertIsNone(board_from_url("https://example.com/careers"))
        self.assertEqual(board_from_url("https://jobs.lever.co/acme").ats, "lever")

    def test_scan_returns_a_clean_error_when_no_board_answers(self):
        scanner = Scanner(fetcher=None, cfg={
            "detectAts": False, "includeDescriptions": False,
            "maxJobsPerCompany": 100, "newWithinDays": 14, "onlyNewSinceLastRun": False,
        })

        class NoBoard:
            async def resolve(self, raw_input):  # noqa: ANN001
                return None, ["no ATS link on the page"]

        scanner.resolver = NoBoard()
        record, jobs = asyncio.run(scanner.scan("https://example.com"))
        self.assertEqual(record["status"], "error")
        self.assertIn("no public job board found", record["error"])
        self.assertEqual(record["openRoles"], 0)
        self.assertEqual(jobs, [])


if __name__ == "__main__":
    unittest.main()

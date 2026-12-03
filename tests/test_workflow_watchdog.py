"""Tests for the workflow watchdog (L135)."""
import datetime as dt
import unittest
import urllib.error

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import workflow_watchdog as w  # noqa: E402

NOW = dt.datetime(2026, 12, 3, 13, 17, tzinfo=dt.timezone.utc)
WATCHED = [("sync.yml", 26, "Daily sync")]


def run(hours_ago, conclusion="success", status="completed"):
    created = (NOW - dt.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"created_at": created, "conclusion": conclusion, "status": status}


class Fake:
    def __init__(self, runs, fail_get=False, fail_post=False):
        self.runs, self.fail_get, self.fail_post, self.posts = runs, fail_get, fail_post, []

    def __call__(self, method, path, token, body=None):
        if method == "GET":
            if self.fail_get:
                raise urllib.error.URLError("down")
            return {"workflow_runs": self.runs}
        if self.fail_post:
            raise urllib.error.URLError("refused")
        self.posts.append((path, body))
        return {}


class WatchdogTests(unittest.TestCase):
    def test_a_recent_success_is_left_alone(self):
        fake = Fake([run(11)])
        lines, restarted = w.check("o/r", "t", WATCHED, NOW, send=fake)
        self.assertEqual(restarted, [])
        self.assertEqual(fake.posts, [])
        self.assertIn("last success 11 h ago", lines[0])

    def test_a_dropped_day_is_restarted_once_with_a_warning(self):
        # 2 Dec 02:25 UTC success, nothing on 3 Dec: 35 h at 13:17.
        fake = Fake([run(35), run(60, "failure")])
        lines, restarted = w.check("o/r", "t", WATCHED, NOW, send=fake)
        self.assertEqual(restarted, ["sync.yml"])
        self.assertEqual(fake.posts, [("/repos/o/r/actions/workflows/sync.yml/dispatches", {"ref": "main"})])
        self.assertTrue(lines[0].startswith("Warning: Daily sync last succeeded 35 h ago"))

    def test_a_queued_or_running_job_is_not_started_again(self):
        for status in ("queued", "in_progress"):
            fake = Fake([run(1, None, status), run(35)])
            _, restarted = w.check("o/r", "t", WATCHED, NOW, send=fake)
            self.assertEqual(restarted, [])
            self.assertEqual(fake.posts, [])

    def test_failures_only_count_when_nothing_succeeded(self):
        fake = Fake([run(2, "failure"), run(3, "cancelled")])
        lines, restarted = w.check("o/r", "t", WATCHED, NOW, send=fake)
        self.assertEqual(restarted, ["sync.yml"])
        self.assertIn("never in the last 30 runs", lines[0])

    def test_dry_run_and_errors_never_crash(self):
        fake = Fake([run(35)])
        lines, restarted = w.check("o/r", "t", WATCHED, NOW, dry_run=True, send=fake)
        self.assertEqual((restarted, fake.posts), ([], []))
        self.assertIn("would restart it", lines[0])
        lines, _ = w.check("o/r", "t", WATCHED, NOW, send=Fake([], fail_get=True))
        self.assertTrue(lines[0].startswith("Warning: watchdog could not read Daily sync"))
        lines, restarted = w.check("o/r", "t", WATCHED, NOW, send=Fake([run(35)], fail_post=True))
        self.assertEqual(restarted, [])
        self.assertIn("could not restart it", lines[0])


    def test_one_restart_per_concurrency_group_and_inputs_are_sent(self):
        watched = [("a.yml", 26, "A", "refresh", None), ("b.yml", 26, "B", "refresh", None),
                   ("c.yml", 26, "C", "hand-dates", {"mode": "daily"})]
        fake = Fake([run(40)])
        lines, restarted = w.check("o/r", "t", watched, NOW, send=fake)
        self.assertEqual(restarted, ["a.yml", "c.yml"])
        self.assertIn("waiting for the next watchdog run", lines[1])
        self.assertEqual(fake.posts[1], ("/repos/o/r/actions/workflows/c.yml/dispatches",
                                         {"ref": "main", "inputs": {"mode": "daily"}}))


class RepositoryListTests(unittest.TestCase):
    def test_every_watched_workflow_exists_and_can_be_started_by_hand(self):
        root = Path(__file__).resolve().parents[1]
        for workflow, hours, _, group, inputs in w.WATCHED:
            text = (root / ".github/workflows" / workflow).read_text(encoding="utf-8")
            self.assertIn("workflow_dispatch:", text, workflow)
            # C133: started by the Cloudflare scheduler Worker; a GitHub cron line would run the job twice.
            self.assertIn("focalnull-scheduler", text, workflow)
            self.assertNotIn("\n  schedule:", text, workflow)
            self.assertIn(group, text, workflow)
            for name in inputs or {}:
                self.assertIn(f"{name}:", text)


if __name__ == "__main__":
    unittest.main()

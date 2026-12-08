"""Every workflow_dispatch input default must agree with its own `|| fallback` (L178).

The scheduler Worker (focalnull-web workers/scheduler/schedule.mjs, C133) starts these
workflows by `workflow_dispatch`, and for a dispatch GitHub substitutes the input's
declared default *before* the expression is evaluated. So `${{ inputs.x || '0' }}`
never reaches its fallback on a dispatch — the declared default wins. The fallback only
ever applied to a `schedule` event, and the cron lines were removed on 3 Dec 2026.

Three jobs had silently shrunk because of it, measured from their own run logs:

    refresh.yml    29 Nov (schedule) LIMIT 0  -> 141,969 games   6 Dec (dispatch) LIMIT 500     -> 500
    details.yml    29 Nov (schedule) all 1000 buckets            6 Dec (dispatch) BUCKETS 10    -> 867 games
    pageviews.yml  29 Nov (schedule) LIMIT 0  -> 28,042 games    6 Dec (dispatch) LIMIT 500     -> 500

This test is the general guard rather than three literals, so the same mistake in any
future workflow fails here instead of on a run nobody reads.
"""
import re
import unittest
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
FALLBACK = re.compile(r"\$\{\{\s*inputs\.(\w+)\s*\|\|\s*'([^']*)'\s*\}\}")


def pairs():
    """Yield (file, input name, declared default, fallback) for every guarded expression."""
    for path in sorted(WORKFLOWS.glob("*.yml")):
        text = path.read_text()
        spec = yaml.safe_load(text)
        # PyYAML reads the `on:` key as the boolean True.
        triggers = spec.get("on") or spec.get(True) or {}
        dispatch = (triggers.get("workflow_dispatch") or {}) if isinstance(triggers, dict) else {}
        declared = (dispatch.get("inputs") or {}) if isinstance(dispatch, dict) else {}
        for name, fallback in FALLBACK.findall(text):
            yield path.name, name, declared.get(name, {}).get("default"), fallback


class WorkflowInputTests(unittest.TestCase):
    def test_a_default_is_never_different_from_its_own_fallback(self):
        found = list(pairs())
        self.assertTrue(found, "no `inputs.x || 'y'` expressions found — has the pattern moved?")
        for file, name, default, fallback in found:
            with self.subTest(workflow=file, input=name):
                self.assertIsNotNone(
                    default,
                    f"{file}: `{name}` is read with a `|| '{fallback}'` fallback but declares no "
                    f"default. State it explicitly, so a dispatch and a schedule agree.",
                )
                self.assertEqual(
                    str(default),
                    fallback,
                    f"{file}: `{name}` declares default {default!r} but its expression falls back "
                    f"to {fallback!r}. GitHub fills the default in on a workflow_dispatch, so the "
                    f"default is what actually runs and the fallback is dead code (L178).",
                )

    def test_the_three_full_pass_jobs_really_do_ask_for_everything(self):
        """The regression itself: these three must run over the whole catalogue."""
        defaults = {(f, n): d for f, n, d, _ in pairs()}
        for file, name in [("refresh.yml", "limit"), ("details.yml", "buckets"),
                           ("pageviews.yml", "limit")]:
            with self.subTest(workflow=file):
                self.assertEqual(str(defaults[(file, name)]), "0")


if __name__ == "__main__":
    unittest.main()

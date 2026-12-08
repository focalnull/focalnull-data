"""Every workflow_dispatch input default must agree with its own `|| fallback` (L178).

The scheduler Worker (focalnull-web workers/scheduler/schedule.mjs, C133) starts these
workflows by `workflow_dispatch`, and for a dispatch GitHub substitutes the input's
declared default *before* the step's expression is evaluated. So `${{ inputs.x || '0' }}`
never reaches its fallback on a dispatch — the declared default wins. The fallback only
ever applied to a `schedule` event, and the cron lines were removed on 3 Dec 2026.

Three jobs had silently shrunk because of it, measured from their own run logs:

    refresh.yml    29 Nov (schedule) LIMIT 0 -> 141,969 games  6 Dec (dispatch) LIMIT 500   -> 500
    details.yml    29 Nov (schedule) all 1000 buckets          6 Dec (dispatch) BUCKETS 10  -> 867 games
    pageviews.yml  29 Nov (schedule) LIMIT 0 -> 28,042 games   6 Dec (dispatch) LIMIT 500   -> 500

This checks every workflow rather than those three literals, so the same mistake in a
future workflow fails here instead of on a run nobody reads.

Standard library only, deliberately: this repository has no third-party dependencies and
no install step in `tests.yml`, and two strings out of a YAML file are not worth adding
either. The reader below handles the shape these files actually use — a flat `inputs:`
block of `name:` keys, each with scalar fields — and raises rather than guessing if it
meets anything else.
"""
import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
FALLBACK = re.compile(r"\$\{\{\s*inputs\.(\w+)\s*\|\|\s*'([^']*)'\s*\}\}")
KEY = re.compile(r"^(\s*)([\w-]+):\s*(.*?)\s*$")


def indent_of(line):
    return len(line) - len(line.lstrip(" "))


def skip(line):
    """Blank lines and whole-line comments carry no indentation meaning."""
    return not line.strip() or line.lstrip().startswith("#")


def declared_inputs(text):
    """{input name: default (str) or None} for the workflow_dispatch block of one file."""
    lines = text.split("\n")
    start = None
    for i, line in enumerate(lines):
        m = KEY.match(line)
        if m and m.group(2) == "inputs" and not m.group(3):
            # Only the inputs block that belongs to workflow_dispatch.
            for prev in range(i - 1, -1, -1):
                if skip(lines[prev]):
                    continue
                p = KEY.match(lines[prev])
                if p and indent_of(lines[prev]) < indent_of(line):
                    if p.group(2) == "workflow_dispatch":
                        start = i
                    break
                if indent_of(lines[prev]) <= indent_of(line):
                    break
        if start is not None:
            break
    if start is None:
        return {}

    base = indent_of(lines[start])
    found, name, name_indent = {}, None, None
    for line in lines[start + 1:]:
        if skip(line):
            continue
        here = indent_of(line)
        if here <= base:
            break
        m = KEY.match(line)
        if not m:
            raise AssertionError(f"unexpected line inside an inputs block: {line!r}")
        key, value = m.group(2), m.group(3)
        if name is None or here < name_indent:
            name, name_indent, found[key] = key, here, None
            if value:
                raise AssertionError(f"input {key!r} is not a block — this reader cannot parse it")
        elif here == name_indent:
            name, found[key] = key, None
        elif key == "default":
            found[name] = value.strip().strip('"').strip("'")
    return found


def guarded():
    """(file, input, declared default, fallback) for every `inputs.x || 'y'` expression."""
    for path in sorted(WORKFLOWS.glob("*.yml")):
        text = path.read_text()
        declared = declared_inputs(text)
        for name, fallback in FALLBACK.findall(text):
            yield path.name, name, declared.get(name), fallback


class WorkflowInputTests(unittest.TestCase):
    def test_the_reader_finds_the_inputs_these_files_declare(self):
        """Guard the guard: if the reader silently found nothing, every test below passes."""
        found = declared_inputs((WORKFLOWS / "dates.yml").read_text())
        self.assertEqual(found, {"mode": "weekly", "limit": "0"})

    def test_a_default_is_never_different_from_its_own_fallback(self):
        rows = list(guarded())
        self.assertTrue(rows, "no `inputs.x || 'y'` expressions found — has the pattern moved?")
        for file, name, default, fallback in rows:
            with self.subTest(workflow=file, input=name):
                self.assertIsNotNone(
                    default,
                    f"{file}: `{name}` is read with a `|| '{fallback}'` fallback but declares no "
                    f"default. State it explicitly, so a dispatch and a schedule agree.",
                )
                self.assertEqual(
                    default,
                    fallback,
                    f"{file}: `{name}` declares default {default!r} but its expression falls back "
                    f"to {fallback!r}. GitHub fills the default in on a workflow_dispatch, so the "
                    f"default is what actually runs and the fallback is dead code (L178).",
                )

    def test_the_three_full_pass_jobs_really_do_ask_for_everything(self):
        """The regression itself: these three must run over the whole catalogue."""
        defaults = {(f, n): d for f, n, d, _ in guarded()}
        for file, name in [("refresh.yml", "limit"), ("details.yml", "buckets"),
                           ("pageviews.yml", "limit")]:
            with self.subTest(workflow=file):
                self.assertEqual(defaults[(file, name)], "0")


if __name__ == "__main__":
    unittest.main()

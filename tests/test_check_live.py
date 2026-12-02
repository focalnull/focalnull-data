import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import check_live as c  # noqa: E402

NOW = dt.datetime(2026, 12, 2, 20, 0, tzinfo=dt.timezone.utc)


def live(**changes):
    # Shapes copied from the live files on 2 Dec 2026.
    files = {f"details/{n:03x}.json": {} for n in range(512)}
    data = {
        c.CATALOGUE + "current.json": (200, {"version": "v1", "details_buckets": 512}),
        c.CATALOGUE + "v1/manifest.json": (200, {"schema_version": 14, "generated_at": "2026-12-02T02:53:13Z",
                                                  "rows_read": 460957, "files": files,
                                                  "counts": {"games": 10974, "files": len(files)}}),
        c.IMAGES + "covers.json": (200, {"Q1": {"url": "https://images.focalnull.com/001/Q1-abc.webp"}}),
        c.IMAGES + "posters/index.json": (200, {"schema": 1, "count": 4063, "sheets": ["a"] * 64}),
        c.IMAGES + "studios.json": (200, {"Q2": {}}),
    }
    data.update(changes)
    return lambda url: (*data.get(url, (404, None)), {})


class LiveCheckTests(unittest.TestCase):
    def test_healthy_live_files_pass(self):
        problems, warnings, facts = c.check(NOW, live())
        self.assertEqual((problems, warnings), ([], []))
        self.assertIn("Export rows read: 460,957 of 2,000,000 (77% left)", facts)

    def test_missing_poster_index_is_a_problem(self):  # L124
        problems, _, _ = c.check(NOW, live(**{c.IMAGES + "posters/index.json": (404, None)}))
        self.assertTrue(any("posters/index.json" in p for p in problems))

    def test_stale_snapshot_is_a_problem(self):
        manifest = live()(c.CATALOGUE + "v1/manifest.json")[1]
        manifest = {**manifest, "generated_at": "2026-11-30T02:00:00Z"}
        problems, _, _ = c.check(NOW, live(**{c.CATALOGUE + "v1/manifest.json": (200, manifest)}))
        self.assertTrue(any("did not publish" in p for p in problems))

    def test_details_names_outside_the_pattern_are_a_problem(self):  # L125
        manifest = live()(c.CATALOGUE + "v1/manifest.json")[1]
        manifest = {**manifest, "files": {**manifest["files"], "details/q1.json": {}}}
        problems, _, _ = c.check(NOW, live(**{c.CATALOGUE + "v1/manifest.json": (200, manifest)}))
        self.assertTrue(any("pattern" in p for p in problems))

    def test_low_rows_read_margin_and_empty_studios_are_warnings(self):
        manifest = live()(c.CATALOGUE + "v1/manifest.json")[1]
        manifest = {**manifest, "rows_read": 1_700_000}
        problems, warnings, _ = c.check(NOW, live(**{c.CATALOGUE + "v1/manifest.json": (200, manifest),
                                                     c.IMAGES + "studios.json": (200, {})}))
        self.assertEqual(problems, [])
        self.assertEqual(len(warnings), 2)

    def test_cover_outside_our_host_is_a_problem(self):
        problems, _, _ = c.check(NOW, live(**{c.IMAGES + "covers.json": (200, {"Q1": {"url": "https://example.com/x.jpg"}})}))
        self.assertTrue(any("outside" in p for p in problems))


if __name__ == "__main__":
    unittest.main()

"""C153 soundtrack albums: GTA VI (Q23648408) is the fixture, with its two albums as checked live
on 10 Dec 2026 — The Album has a YouTube playlist on Wikidata, the Original Score has none."""
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_soundtracks as f  # noqa: E402

ALBUM, SCORE, GAME = "Q141489183", "Q141919840", "Q23648408"
MBID = "0b3a3b52-7f0e-4c25-9b1e-1c2d3e4f5a6b"


def claim(value, rank="normal"):
    return {"rank": rank, "mainsnak": {"datavalue": {"value": value}}}


ENTITIES = {
    ALBUM: {"labels": {"en": {"value": "Grand Theft Auto VI: The Album"}}, "claims": {
        "P4300": [claim("PLdg0nPcr3qrwabcdef")], "P2205": [claim("5BYKG4MHfySZthe2W6r7n4")],
        "P2281": [claim("1234567890")], "P264": [claim({"id": "Q202440"})],
        "P577": [claim({"time": "+2026-11-20T00:00:00Z"})]}},
    SCORE: {"labels": {"en": {"value": "Grand Theft Auto VI: Original Score"}}, "claims": {
        "P2205": [claim("3G4n0KMaVN3qVpUpk5Ln9B")], "P436": [claim(MBID)]}},
}
LABELS = {"Q202440": "Atlantic Records"}
ALBUM_GAMES = {ALBUM: [GAME], SCORE: [GAME]}


def musicbrainz_with_playlist(mbid):
    assert mbid == MBID
    return {"relations": [
        {"url": {"resource": "https://music.youtube.com/playlist?list=OLAK5uy_score12345"}},
        {"url": {"resource": "https://open.spotify.com/album/0000000000000000000000"}},
        {"url": {"resource": "https://example.com/playlist?list=nottaken123"}}]}


class SoundtrackTests(unittest.TestCase):
    def test_details_files_give_albums_per_game_and_skip_non_games(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "000.json").write_text(json.dumps([
                {"id": GAME, "soundtracks": [ALBUM, SCORE]},
                {"id": "Q1", "is_game": False, "soundtracks": ["Q2"]},
                {"id": "Q3", "soundtracks": ["not-a-qid", ALBUM]}]))
            self.assertEqual(f.games_with_albums(Path(folder)), {ALBUM: [GAME, "Q3"], SCORE: [GAME]})

    def test_gta_vi_albums_with_musicbrainz_filling_the_gap(self):
        checked = []

        def oembed(playlist):
            checked.append(playlist)
            return "playable"
        result, notes = f.run({}, ALBUM_GAMES, ENTITIES, LABELS, musicbrainz_with_playlist, oembed, "2026-12-10")
        album, score = result["albums"][ALBUM], result["albums"][SCORE]
        self.assertEqual((album["title"], album["label"], album["year"]),
                         ("Grand Theft Auto VI: The Album", "Atlantic Records", 2026))
        self.assertEqual((album["youtube_playlist"], album["spotify_album"], album["apple_music"]),
                         ("PLdg0nPcr3qrwabcdef", "5BYKG4MHfySZthe2W6r7n4", "1234567890"))
        self.assertEqual(album["filled_from"], [])
        # The score had no playlist on Wikidata: MusicBrainz fills it; Wikidata's Spotify ID is never replaced.
        self.assertEqual(score["youtube_playlist"], "OLAK5uy_score12345")
        self.assertEqual(score["spotify_album"], "3G4n0KMaVN3qVpUpk5Ln9B")
        self.assertEqual(score["filled_from"], ["youtube_playlist:musicbrainz"])
        self.assertEqual(checked, ["PLdg0nPcr3qrwabcdef", "OLAK5uy_score12345"])
        self.assertEqual(album["playable"], "playable")
        self.assertEqual(result["games"], {GAME: [ALBUM, SCORE]})
        self.assertEqual(notes, [])

    def test_a_failed_check_keeps_the_previous_answer(self):
        # L156: a request that failed is not an answer about the playlist.
        first, _ = f.run({}, ALBUM_GAMES, ENTITIES, LABELS, musicbrainz_with_playlist, lambda p: "playable", "2026-12-10")
        second, notes = f.run(first, ALBUM_GAMES, ENTITIES, LABELS, musicbrainz_with_playlist, lambda p: None, "2026-12-17")
        self.assertEqual(second["albums"][ALBUM]["playable"], "playable")
        self.assertEqual(second["albums"][ALBUM]["playable_checked"], "2026-12-10")
        self.assertTrue(any("previous result kept" in note for note in notes))

    def test_a_changed_playlist_forgets_the_old_answer(self):
        first, _ = f.run({}, ALBUM_GAMES, ENTITIES, LABELS, musicbrainz_with_playlist, lambda p: "playable", "2026-12-10")
        changed = json.loads(json.dumps(ENTITIES))
        changed[ALBUM]["claims"]["P4300"] = [claim("PLnewplaylist12345")]
        second, _ = f.run(first, ALBUM_GAMES, changed, LABELS, musicbrainz_with_playlist, lambda p: None, "2026-12-17")
        self.assertNotIn("playable", second["albums"][ALBUM])

    def test_musicbrainz_unreachable_only_warns_and_deprecated_values_are_ignored(self):
        entities = json.loads(json.dumps(ENTITIES))
        entities[ALBUM]["claims"]["P2205"] = [claim("1111111111111111111111", "deprecated"),
                                              claim("2222222222222222222222")]

        def down(mbid):
            raise urllib.error.URLError("offline")
        result, notes = f.run({}, ALBUM_GAMES, entities, LABELS, down, lambda p: "gone", "2026-12-10")
        self.assertEqual(result["albums"][ALBUM]["spotify_album"], "2222222222222222222222")
        self.assertIsNone(result["albums"][SCORE]["youtube_playlist"])
        self.assertTrue(any("MusicBrainz not reached" in note for note in notes))
        self.assertEqual(result["albums"][ALBUM]["playable"], "gone")

    def test_oembed_status_reads_http_codes(self):
        def failing(code):
            def fetch(url):
                self.assertIn("playlist%3Flist%3DPLx", url)
                raise urllib.error.HTTPError(url, code, "x", {}, None)
            return fetch
        self.assertEqual(f.oembed_status("PLx", lambda url: {}), "playable")
        self.assertEqual(f.oembed_status("PLx", failing(401)), "not_embeddable")
        self.assertEqual(f.oembed_status("PLx", failing(403)), "not_embeddable")
        self.assertEqual(f.oembed_status("PLx", failing(404)), "gone")
        self.assertIsNone(f.oembed_status("PLx", failing(500)))

    def test_summary_counts(self):
        result, notes = f.run({}, ALBUM_GAMES, ENTITIES, LABELS, musicbrainz_with_playlist, lambda p: "playable", "2026-12-10")
        text = "\n".join(f.summary(result, notes))
        self.assertIn("Soundtracks: 2 albums for 1 games.", text)
        self.assertIn("YouTube playlist: 2 (playable 2", text)
        self.assertIn("filled from MusicBrainz: 1", text)


if __name__ == "__main__":
    unittest.main()

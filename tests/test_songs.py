"""C247 (Vic, 11 Dec 2026): the hand-kept list of official soundtrack songs on YouTube stays well formed."""
import json
import re
import unittest
from datetime import date
from pathlib import Path

SONGS = Path(__file__).resolve().parent.parent / "sources" / "soundtracks" / "songs.json"
QID = re.compile(r"^Q[1-9][0-9]*$")
YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
ROLES = {"game", "studio", "publisher", "artist", "label"}   # official uploads only (C153, C247)
FIELDS = {"game", "youtube_id", "song", "artist", "channel", "role", "added", "note"}


class SongsFileTests(unittest.TestCase):
    def setUp(self):
        with open(SONGS, encoding="utf-8") as handle:
            self.data = json.load(handle)

    def test_shape(self):
        self.assertEqual(self.data.get("format"), 1)
        self.assertIsInstance(self.data.get("about"), str)
        self.assertIsInstance(self.data.get("songs"), list)

    def test_every_song_is_complete_official_and_explained(self):
        seen = set()
        for song in self.data["songs"]:
            with self.subTest(song=song.get("youtube_id")):
                self.assertEqual(set(song), FIELDS)
                self.assertRegex(song["game"], QID)
                self.assertRegex(song["youtube_id"], YOUTUBE_ID)
                self.assertIn(song["role"], ROLES)
                self.assertTrue(song["channel"].startswith("@") or song["channel"].startswith("UC"))
                for key in ("song", "artist", "note"):
                    self.assertTrue(song[key].strip())
                date.fromisoformat(song["added"])
                key = (song["game"], song["youtube_id"])
                self.assertNotIn(key, seen, "a song is listed once per game")
                seen.add(key)


if __name__ == "__main__":
    unittest.main()

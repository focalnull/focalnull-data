import datetime as dt
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fetch_youtube_feeds as f  # noqa: E402

NOW = dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.timezone.utc)

# The shape of YouTube's public channel feed (feeds/videos.xml), cut to the fields we read.
def feed(name, entries):
    items = "".join(f"""
 <entry>
  <id>yt:video:{vid}</id><yt:videoId>{vid}</yt:videoId><yt:channelId>UCx</yt:channelId>
  <title>{title}</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v={vid}"/>
  <author><name>{name}</name><uri>https://www.youtube.com/channel/UCx</uri></author>
  <published>{day}T15:00:11+00:00</published><updated>{day}T16:00:00+00:00</updated>
  <media:group><media:title>{title}</media:title><media:description>text we never read</media:description></media:group>
 </entry>""" for vid, title, day in entries)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
 <link rel="self" href="http://www.youtube.com/feeds/videos.xml?channel_id=UCx"/>
 <id>yt:channel:x</id><yt:channelId>x</yt:channelId><title>{name}</title>
 <author><name>{name}</name><uri>https://www.youtube.com/channel/UCx</uri></author>
 <published>2006-09-19T02:04:51+00:00</published>{items}
</feed>"""


GAMES = {
    "Q1": {"id": "Q1", "is_game": True, "labels": {"en": "Hades"}, "developers": ["Q900"], "publishers": ["Q900"]},
    "Q2": {"id": "Q2", "is_game": True, "labels": {"en": "Hades II"}, "aliases": {"en": ["Hades 2"]}, "developers": ["Q900"]},
    "Q3": {"id": "Q3", "is_game": True, "labels": {"en": "Doom"}},
    "Q4": {"id": "Q4", "is_game": True, "labels": {"en": "Doom"}},
    "Q5": {"id": "Q5", "is_game": True, "labels": {"en": "Baldur's Gate 3"}},
    "Q6": {"id": "Q6", "is_game": True, "labels": {"mul": "Pokémon Legends: Z-A"}},
    "Q7": {"id": "Q7", "is_game": True, "labels": {"en": "Control"}},
    "Q8": {"id": "Q8", "is_game": True, "labels": {"en": "Control"}},          # little-known namesake
    "Q9": {"id": "Q9", "is_game": False, "labels": {"en": "Hades: The Expansion"}},
    "Q10": {"id": "Q10", "is_game": True, "labels": {"en": "Halo"}},
}
INDEX = f.build_index(GAMES)
KNOWN = {"Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7", "Q10"}
IGN = "UCKy1dAqELo0zrOtPkf0eTMw"
STUDIO = "UC" + "s" * 22


def match(title, parts=False):
    """(game, candidates) — the pair these tests were written against, before C168 added a reason."""
    game, candidates, _ = f.match_game(title, INDEX, KNOWN, parts)
    return game, candidates


def why(title, parts=False):
    """C168: which gate refused, or None when the title matched one game."""
    return f.match_game(title, INDEX, KNOWN, parts)[2]


class WhyTests(unittest.TestCase):
    """C168: an unsure video says which gate refused it, in our own words — never the video's (B101).

    Every title below is one an existing MatchTests case already pins, so these name the reason for a
    behaviour that is already specified rather than inventing new matcher behaviour.
    """

    def test_no_game_name_at_all(self):
        self.assertEqual(match("The Best Games of 2026"), (None, []))
        self.assertEqual(why("The Best Games of 2026"), f.NO_NAME)

    def test_a_sequel_we_do_not_hold_reads_as_no_name_not_as_a_namesake(self):
        """Worth pinning: the matcher never strips a trailing number unless "part" or "trailer" is in
        front of it, so "Hades 3" produces no candidate that is in the index at all. The fix for these
        is a Wikidata item or an alias, not a looser matcher."""
        self.assertEqual(match("Hades 3 - Reveal Trailer"), (None, []))
        self.assertEqual(why("Hades 3 - Reveal Trailer"), f.NO_NAME)

    def test_a_name_several_known_games_answer_to(self):
        self.assertEqual(match("Doom - Official Trailer"), (None, ["Q3", "Q4"]))
        self.assertEqual(why("Doom - Official Trailer"), f.SEVERAL_GAMES)

    def test_one_game_owns_the_name_but_the_title_carries_more(self):
        self.assertEqual(match("THIS GAME IS TERRIFYING | Hades - Part 3", parts=True), (None, ["Q1"]))
        self.assertEqual(why("THIS GAME IS TERRIFYING | Hades - Part 3", parts=True), f.EXTRA_WORDS)
        self.assertEqual(why("Halo - Campaign Evolved - Official Trailer"), f.EXTRA_WORDS)

    def test_the_same_title_can_change_reason_with_parts_allowed(self):
        """A reviewer's "Hades - Part 3" is extra words; the same title on a playthrough channel is a
        match. The reason is a property of the gate that refused, not of the title alone."""
        self.assertEqual(why("Hades - Part 3"), f.EXTRA_WORDS)
        self.assertIsNone(why("Hades - Part 3", parts=True))

    def test_a_matched_title_carries_no_reason(self):
        self.assertEqual(match("Hades II Review"), ("Q2", []))
        self.assertIsNone(why("Hades II Review"))

    def test_the_entry_carries_the_reason_and_still_no_title(self):
        video = {"id": "aaaaaaaaaaa", "title": "The Best Games of 2026", "published": "2026-12-05"}
        entry = f.sort_video(video, {"id": GAB, "role": "playthrough", "name": "Gab Smolders"},
                             INDEX, KNOWN, GAMES, "2026-12-05")
        self.assertEqual(entry["match"], "unsure")
        self.assertEqual(entry["why"], f.NO_NAME)
        self.assertIn(entry["why"], f.WHY)
        self.assertNotIn("title", entry)        # B101: our words, never the video's

    def test_resolving_an_entry_strips_the_reason_with_the_candidates(self):
        """The L154 shape: a derived key left behind outlives the state it described."""
        pool = {"v1": {"channel": GAB, "role": "playthrough", "kind": "playthrough",
                       "published": "2026-12-01", "match": "unsure", "series": "k",
                       "candidates": ["Q1"], "why": f.EXTRA_WORDS},
                "v2": {"channel": GAB, "role": "playthrough", "kind": "playthrough",
                       "published": "2026-12-02", "match": "exact", "game": "Q1", "series": "k"}}
        f.follow_series(pool)
        self.assertEqual(pool["v1"]["match"], "series")
        self.assertNotIn("why", pool["v1"])
        self.assertNotIn("candidates", pool["v1"])


class FeedTests(unittest.TestCase):
    def test_reads_ids_titles_and_days_and_the_channel_name(self):
        name, videos = f.parse_feed(feed("IGN", [("abcdefghijk", "Hades II Review", "2026-12-01"),
                                                 ("bad id", "x", "2026-12-01")]))
        self.assertEqual(name, "IGN")
        self.assertEqual(videos, [{"id": "abcdefghijk", "title": "Hades II Review", "published": "2026-12-01"}])

    def test_a_page_that_is_not_a_feed_is_a_passing_error(self):
        for text in ("<html><body>Before you continue to YouTube</body></html>", "not xml at all",
                     '<?xml version="1.0"?><!DOCTYPE feed [<!ENTITY a "b">]><feed/>'):
            with self.assertRaises(f.Transient):
                f.parse_feed(text)

    def test_channel_id_comes_from_the_page_itself(self):
        page = '<head><link rel="canonical" href="https://www.youtube.com/channel/UCK9_x2DsoJs_ZRlvrbTLIvg"></head>'
        self.assertEqual(f.channel_id_from_page(page), "UCK9_x2DsoJs_ZRlvrbTLIvg")
        self.assertEqual(f.channel_id_from_page('{"externalId":"UCK9_x2DsoJs_ZRlvrbTLIvg"}'), "UCK9_x2DsoJs_ZRlvrbTLIvg")
        self.assertIsNone(f.channel_id_from_page("<html>consent page</html>"))


class MatchTests(unittest.TestCase):
    def test_title_that_names_one_game_exactly(self):
        self.assertEqual(match("Hades II - Official Launch Trailer"), ("Q2", []))
        self.assertEqual(match("Hades 2 Review"), ("Q2", []))                      # English alias
        self.assertEqual(match("Baldur's Gate 3 - Before You Buy"), ("Q5", []))
        self.assertEqual(match('Baldur’s Gate 3 Review "Buy, Wait for Sale, Never Touch?"'), ("Q5", []))
        self.assertEqual(match("Honest Game Trailers | Hades"), ("Q1", []))
        self.assertEqual(match("Pokemon Legends Z-A – Gameplay Trailer | Nintendo Switch"), ("Q6", []))
        self.assertEqual(match("Hades II Trailer 2"), ("Q2", []))

    def test_a_sequel_we_do_not_know_is_never_filed_under_the_first_game(self):
        self.assertEqual(match("Hades 3 - Reveal Trailer"), (None, []))
        self.assertEqual(match("Hades II Part III - Teaser"), (None, []))
        self.assertEqual(match("Halo - Campaign Evolved - Official Trailer"), (None, ["Q10"]))

    def test_same_named_games_wait_unless_only_one_is_well_known(self):
        self.assertEqual(match("Doom - Official Trailer"), (None, ["Q3", "Q4"]))
        self.assertEqual(match("Control - Launch Trailer"), ("Q7", []))

    def test_words_around_the_name_make_it_unsure_with_the_game_as_a_candidate(self):
        self.assertEqual(match("THIS GAME IS TERRIFYING | Hades - Part 3", parts=True), (None, ["Q1"]))
        self.assertEqual(match("The Best Games of 2026"), (None, []))

    def test_part_numbers_count_only_for_playthroughs(self):
        self.assertEqual(match("Hades - Part 3", parts=True), ("Q1", []))
        self.assertEqual(match("Hades - Part 3"), (None, ["Q1"]))
        self.assertEqual(f.part_number("Hades - Part 12 - The End"), 12)
        self.assertEqual(f.part_number("Hades | Episode 4"), 4)
        self.assertEqual(f.part_number("Hades #7"), 7)
        self.assertIsNone(f.part_number("Hades II"))

    def test_expansions_are_not_games(self):
        self.assertEqual(match("Hades: The Expansion - Trailer"), (None, []))


class ClassifyTests(unittest.TestCase):
    def test_official_channels(self):
        c = lambda t: f.classify("official", t)  # noqa: E731
        self.assertEqual(c("Hades II - Launch Trailer"), "trailer")
        self.assertEqual(c("Hades II - Behind the Scenes Trailer"), "behind_the_scenes")
        self.assertEqual(c("Hades II Developer Diary #3"), "behind_the_scenes")
        self.assertEqual(c("Hades II Original Soundtrack - Full Album"), "soundtrack")
        self.assertEqual(c("Hades II - 12 Minutes of Gameplay"), "clip")
        self.assertIsNone(c("We're hiring!"))

    def test_ign_keeps_trailers_and_reviews_only(self):
        c = lambda t: f.classify("ign", t)  # noqa: E731
        self.assertEqual(c("Hades II - Official Trailer"), "trailer")
        self.assertEqual(c("Hades II Review"), "review")
        self.assertIsNone(c("Hades II Review in Progress"))
        self.assertIsNone(c("Daily Fix: the news"))

    def test_hand_picked_channels_use_their_own_pattern(self):
        byb = re.compile("before you buy", re.I)
        self.assertEqual(f.classify("reviewer", "Hades II - Before You Buy", byb), "review")
        self.assertIsNone(f.classify("reviewer", "10 Things Hades II Doesn't Tell You", byb))
        self.assertEqual(f.classify("reviewer", "Hades II Review"), "review")
        self.assertEqual(f.classify("playthrough", "anything at all"), "playthrough")
        self.assertEqual(f.classify("discussion", "anything at all"), "discussion")
        honest = re.compile("honest game trailers", re.I)
        self.assertEqual(f.classify("spoiler", "Honest Game Trailers | Hades", honest), "spoiler_trailer")
        self.assertIsNone(f.classify("spoiler", "Top 10 lists", honest))


class RunTests(unittest.TestCase):
    def pages(self, table):
        calls = []

        def get(url):
            calls.append(url)
            for key, value in table.items():
                if key in url:
                    if isinstance(value, Exception):
                        raise value
                    return value
            raise LookupError("404")
        get.calls = calls
        return get

    def test_a_run_sorts_matches_and_resolves_a_handle(self):
        channels = [
            {"id": IGN, "name": "IGN", "role": "ign"},
            {"handle": "gabsmolders", "name": "Gab Smolders", "role": "playthrough"},
        ]
        gab = "UC" + "g" * 22
        get = self.pages({
            f"channel_id={IGN}": feed("IGN", [("ign00000001", "Hades II - Official Trailer", "2026-12-02"),
                                              ("ign00000002", "Doom - Official Trailer", "2026-12-02"),
                                              ("ign00000003", "Daily Fix", "2026-12-02"),
                                              ("ign00000004", "Starfall 9 - Official Trailer", "2026-12-02")]),
            "/@gabsmolders": f'<link rel="canonical" href="https://www.youtube.com/channel/{gab}">',
            f"channel_id={gab}": feed("Gab Smolders", [("gab00000001", "Hades - Part 2", "2026-12-01"),
                                                       ("gab00000002", "I CAN'T LOOK", "2026-12-02")]),
            f"channel_id={STUDIO}": feed("Supergiant Games", [("sup00000001", "Hades II - Launch Trailer", "2026-11-30"),
                                                              ("sup00000002", "Studio holiday message", "2026-11-30")]),
        })
        pool, channels, lines = f.run(channels, {STUDIO: ["Q900"]}, GAMES, INDEX, KNOWN, {}, NOW, get=get, check=None, shorts=None)
        self.assertEqual(pool["ign00000001"], {"channel": IGN, "role": "ign", "kind": "trailer", "via": "IGN",
                                               "published": "2026-12-02", "match": "unsure",
                                               "ign_pending": ["exact", "Q2"], "why": "ign_trailer",
                                               "candidates": ["Q2"], "first_seen": "2026-12-03"})
        self.assertEqual(pool["ign00000002"]["match"], "unsure")
        self.assertEqual(pool["ign00000002"]["candidates"], ["Q3", "Q4"])
        self.assertNotIn("ign00000003", pool)          # not a trailer or review
        self.assertNotIn("ign00000004", pool)          # names no game we know
        self.assertEqual(pool["gab00000001"]["game"], "Q1")
        self.assertEqual(pool["gab00000001"]["part"], 2)
        self.assertEqual(pool["gab00000002"]["match"], "unsure")   # hand-picked: waits for Vic
        self.assertEqual(pool["sup00000001"]["studio"], True)
        self.assertNotIn("sup00000002", pool)
        self.assertEqual(channels[1]["id"], gab)
        self.assertEqual(channels[1]["resolved"], "2026-12-03")
        self.assertTrue(lines[0].startswith("Channels read: 3"))
        self.assertTrue(any(line.startswith("Resolved @gabsmolders") for line in lines))
        # C168: the old wording split the two by whether they had candidates, then printed a role
        # breakdown counted over BOTH after the second number — a parenthetical that summed to the
        # total while claiming to describe half of it. The breakdown now stands on its own total.
        self.assertIn("Waiting for Vic: 3 new (ign 2, playthrough 1).", lines)
        self.assertIn("Unsure by reason: ign trailer 1, no name 1, several games 1.", lines)
        self.assertIn("New videos: 5 (2 matched to one game, 3 waiting for Vic, "
                      "0 news round-ups or award shows, which need none). Pool: 5 videos.", lines)
        for entry in pool.values():
            self.assertNotIn("title", entry)           # titles are never stored

    def test_a_feed_with_another_name_is_not_used_and_a_handle_is_not_saved(self):
        other = "UC" + "o" * 22
        channels = [{"id": IGN, "name": "IGN", "role": "ign"},
                    {"handle": "marzz", "name": "Marz", "role": "playthrough"}]
        get = self.pages({
            f"channel_id={IGN}": feed("Some Other Channel", [("ign00000001", "Hades II - Official Trailer", "2026-12-02")]),
            "/@marzz": f'<link rel="canonical" href="https://www.youtube.com/channel/{other}">',
            f"channel_id={other}": feed("Completely Different", []),
        })
        pool, channels, lines = f.run(channels, {}, GAMES, INDEX, KNOWN, {}, NOW, get=get, check=None, shorts=None)
        self.assertEqual(pool, {})
        self.assertNotIn("id", channels[1])
        self.assertEqual(sum(1 for line in lines if line.startswith("Warning:")), 2)

    def test_failures_are_warnings_and_keep_what_is_stored(self):
        stored = {"old00000001": {"channel": IGN, "role": "ign", "kind": "review", "published": "2026-11-01",
                                  "match": "exact", "game": "Q1", "first_seen": "2026-11-01"}}
        get = self.pages({f"channel_id={IGN}": f.Transient("HTTP 503"), "/@acgreviews": f.Transient("HTTP 429")})
        pool, _, lines = f.run([{"id": IGN, "name": "IGN", "role": "ign"},
                                {"handle": "acgreviews", "name": "ACG", "role": "reviewer"}],
                               {}, GAMES, INDEX, KNOWN, stored, NOW, get=get, check=None, shorts=None)
        self.assertEqual(pool, stored)
        self.assertEqual(sum(1 for line in lines if line.startswith("Warning:")), 2)

    def test_a_run_stops_early_when_youtube_is_not_answering(self):
        channels = [{"id": "UC" + f"{n:022d}", "name": f"Channel {n}", "role": "discussion"} for n in range(9)]
        get = self.pages({"channel_id=": f.Transient("HTTP 503")})
        pool, _, lines = f.run(channels, {STUDIO: ["Q900"]}, GAMES, INDEX, KNOWN, {}, NOW, get=get, check=None, shorts=None)
        self.assertEqual(len(get.calls), f.GIVE_UP_AFTER)
        self.assertEqual(pool, {})
        self.assertTrue(any("stopped early" in line for line in lines))

    def test_merge_keeps_first_seen_and_exact_matches_and_drops_old_unsure_ones(self):
        today = NOW.date()
        stored = {
            "a" * 11: {"match": "exact", "game": "Q1", "kind": "trailer", "first_seen": "2026-01-01"},
            "b" * 11: {"match": "unsure", "kind": "playthrough", "first_seen": "2026-07-01"},
            "c" * 11: {"match": "unsure", "kind": "playthrough", "first_seen": "2026-11-20"},
        }
        fresh = {"a" * 11: {"match": "unsure", "kind": "trailer", "first_seen": "2026-12-03"},
                 "c" * 11: {"match": "exact", "game": "Q2", "kind": "playthrough", "first_seen": "2026-12-03"}}
        pool = f.merge(stored, fresh, today)
        self.assertEqual(pool["a" * 11]["game"], "Q1")
        self.assertNotIn("b" * 11, pool)
        self.assertEqual(pool["c" * 11], {"match": "exact", "game": "Q2", "kind": "playthrough", "first_seen": "2026-11-20"})

    def test_studio_channels_take_turns_and_all_get_one(self):
        ids = ["UC" + f"{n:022d}" for n in range(1000)]
        due, cycle = f.due_official(ids, 0, per_run=300)
        self.assertEqual(cycle, 4)
        seen = set()
        for slot in range(cycle):
            seen.update(f.due_official(ids, slot, per_run=300)[0])
        self.assertEqual(seen, set(ids))
        self.assertEqual(f.due_official(ids[:10], 7, per_run=300), (ids[:10], 1))

    def test_official_channels_come_from_companies_of_our_games_only(self):
        labels = {"items": {"Q900": {"en": "Supergiant Games", "youtube": STUDIO},
                            "Q901": {"en": "Unrelated", "youtube": "UC" + "u" * 22},
                            "Q902": {"en": "Bad", "youtube": "not-an-id"}}}
        self.assertEqual(f.official_channels(labels, GAMES), {STUDIO: ["Q900"]})
        self.assertEqual(f.official_channels({}, GAMES), {})



class SeriesAndPlayableTests(unittest.TestCase):
    def test_series_key_is_the_title_part_before_the_number_and_holds_no_text(self):
        a = f.series_key("UCgab", "THIS GAME IS TERRIFYING | Silent Hill f - Part 3")
        b = f.series_key("UCgab", "I CAN'T BREATHE | Silent Hill f - Part 4")
        self.assertEqual(a, b)
        self.assertRegex(a, r"^[0-9a-f]{12}$")
        self.assertNotEqual(a, f.series_key("UCjack", "Silent Hill f - Part 3"))   # other channel
        self.assertIsNone(f.series_key("UCgab", "THIS GAME IS TERRIFYING"))         # no part number

    def test_vague_parts_follow_an_exactly_matched_part_of_the_same_series(self):
        key = f.series_key("UCgab", "Hades - Part 1")
        pool = {
            "p1": {"match": "exact", "game": "Q1", "series": key, "kind": "playthrough"},
            "p2": {"match": "unsure", "series": key, "kind": "playthrough", "candidates": ["Q1"]},
            "p3": {"match": "unsure", "series": "other", "kind": "playthrough"},
        }
        self.assertEqual(f.follow_series(pool), 1)
        self.assertEqual(pool["p2"], {"match": "series", "game": "Q1", "series": key, "kind": "playthrough"})
        self.assertEqual(pool["p3"]["match"], "unsure")

    def test_two_games_in_one_series_key_follow_nothing(self):
        pool = {"a": {"match": "exact", "game": "Q1", "series": "k"}, "b": {"match": "exact", "game": "Q2", "series": "k"},
                "c": {"match": "unsure", "series": "k"}}
        self.assertEqual(f.follow_series(pool), 0)

    def test_playable_check_hides_dead_videos_and_brings_them_back(self):
        today = NOW.date()
        pool = {"new00000001": {"first_seen": "2026-12-03"},
                "old00000001": {"first_seen": "2026-11-01", "checked": "2026-11-20", "playable": True},
                "old00000002": {"first_seen": "2026-11-01", "checked": "2026-11-20", "playable": False, "dead": "private"},
                "fresh000001": {"first_seen": "2026-11-01", "checked": "2026-12-01", "playable": True}}
        answers = {"new00000001": 404, "old00000001": 403, "old00000002": 200}
        asked = []
        lines = f.check_playable(pool, today, status=lambda v: asked.append(v) or answers[v])
        self.assertNotIn("fresh000001", asked)                       # checked 2 days ago: not due
        self.assertEqual(asked[0], "new00000001")                    # new videos first
        self.assertEqual(pool["new00000001"], {"first_seen": "2026-12-03", "checked": "2026-12-03",
                                               "playable": False, "dead": "deleted"})
        self.assertEqual(pool["old00000001"]["dead"], "private")
        self.assertEqual(pool["old00000002"]["playable"], True)
        self.assertNotIn("dead", pool["old00000002"])
        self.assertEqual(lines[0], "Playable check: 3 checked (3 were due), 2 newly hidden as private or deleted, 1 back again.")

    def test_new_videos_are_checked_newest_first_whatever_their_id(self):
        # C188 (Vic, 9 Dec 2026): C185 brought in ~4,100 old playthrough parts at once. Checked in id order, a
        # trailer uploaded today could wait about two days behind them; newest-published first, it goes next.
        pool = {"aaaaaaaaaa1": {"first_seen": "2026-12-09", "published": "2019-03-01"},   # old part, sorts first by id
                "aaaaaaaaaa2": {"first_seen": "2026-12-09", "published": "2021-06-01"},
                "zzzzzzzzzz1": {"first_seen": "2026-12-09", "published": "2026-12-09"},   # today's trailer
                "mmmmmmmmmm1": {"first_seen": "2026-12-01", "checked": "2026-11-20", "playable": True}}   # recheck
        asked = []
        f.check_playable(pool, NOW.date(), status=lambda v: asked.append(v) or 200, limit=2)
        self.assertEqual(asked, ["zzzzzzzzzz1", "aaaaaaaaaa2"])
        asked.clear()
        f.check_playable(pool, NOW.date(), status=lambda v: asked.append(v) or 200, limit=5)
        self.assertEqual(asked, ["aaaaaaaaaa1", "mmmmmmmmmm1"])        # the oldest new one, then the weekly recheck

    def test_no_answer_is_retried_and_a_silent_youtube_stops_the_checks(self):
        pool = {f"v{n:010d}": {"first_seen": "2026-12-03"} for n in range(9)}
        asked = []
        lines = f.check_playable(pool, NOW.date(), status=lambda v: asked.append(v) and None)
        self.assertEqual(len(asked), f.GIVE_UP_AFTER)
        self.assertTrue(all("checked" not in e for e in pool.values()))
        self.assertTrue(lines[-1].startswith("Warning:"))

    def test_merge_keeps_the_check_and_never_downgrades_a_series_match(self):
        stored = {"v": {"match": "series", "game": "Q1", "first_seen": "2026-12-01", "checked": "2026-12-01", "playable": True}}
        fresh = {"v": {"match": "unsure", "first_seen": "2026-12-03"}}
        self.assertEqual(f.merge(stored, fresh, NOW.date()), stored)
        stored["v"]["match"] = "unsure"
        fresh["v"] = {"match": "exact", "game": "Q1", "first_seen": "2026-12-03"}
        merged = f.merge(stored, fresh, NOW.date())["v"]
        self.assertEqual((merged["match"], merged["first_seen"], merged["checked"]), ("exact", "2026-12-01", "2026-12-01"))

GAB = "UC" + "g" * 22


def fake_api(playlists=None, items=None, videos=None, fail=()):
    """A stand-in for the YouTube Data API: playlists per channel, items per playlist, snippets per video."""
    calls = []

    def api(endpoint, params):
        calls.append((endpoint, dict(params)))
        if endpoint in fail:
            raise f.Transient("API answered with an error")
        if endpoint == "playlists":
            rows = (playlists or {}).get(params["channelId"], [])
            return {"items": [{"id": pid, "snippet": {"title": title}} for pid, title in rows]}
        if endpoint == "playlistItems":
            rows = (items or {}).get(params["playlistId"], [])
            return {"items": [{"contentDetails": {"videoId": vid, "videoPublishedAt": f"{day}T10:00:00Z"},
                               "snippet": {"title": title, "position": n}} for n, (vid, title, day) in enumerate(rows)]}
        if endpoint == "videos":
            return {"items": [{"id": vid, "snippet": (videos or {}).get(vid, {})} for vid in params["id"].split(",")]}
        raise AssertionError(endpoint)
    api.calls = calls
    return api


class PlaylistAndTagTests(unittest.TestCase):
    """Vic, 4 Dec 2026 17:17 + 17:23: a channel's one-game playlists, then the uploader's tags."""

    def run_with(self, api, stored=None, cache=None, feeds=None):
        channels = [{"id": GAB, "name": "Gab Smolders", "role": "playthrough"}]
        pages = feeds or {f"channel_id={GAB}": feed("Gab Smolders", [("gab00000002", "I CAN'T LOOK", "2026-12-02"),
                                                                   ("gab00000003", "WHAT IS THIS", "2026-12-02")])}

        def get(url):
            for key, text in pages.items():
                if key in url:
                    return text
            raise LookupError("404")
        cache = {} if cache is None else cache
        pool, _, lines = f.run(channels, {}, GAMES, INDEX, KNOWN, stored or {}, NOW, get=get, check=None, shorts=None,
                               playlists=cache, api=api)
        return pool, cache, lines

    def test_a_one_game_playlist_names_the_game_and_brings_in_earlier_parts(self):
        api = fake_api(playlists={GAB: [("PLhades00001", "Hades Full Playthrough"), ("PLmixed00001", "Scary games!"),
                                        ("PLdoom000001", "Doom")]},
                       videos={"gab00000001": {"title": "THE END?? Part 1"}},
                       items={"PLhades00001": [("gab00000001", "THE END?? Part 1", "2026-11-20"),
                                               ("gab00000002", "I CAN'T LOOK", "2026-12-02")]})
        pool, cache, lines = self.run_with(api)
        self.assertEqual((pool["gab00000002"]["match"], pool["gab00000002"]["game"]), ("playlist", "Q1"))
        self.assertEqual(pool["gab00000001"], {"channel": GAB, "role": "playthrough", "kind": "playthrough",
                                               "series": f.series_key(GAB, "THE END?? Part 1"),
                                               "published": "2026-11-20", "match": "playlist", "game": "Q1",
                                               "first_seen": "2026-12-03", "part": 1, "position": 0,
                                               "feed_rule": f.FEED_RULE,     # C212: its title was read once
                                               "series_rule": f.SERIES_RULE,  # C216: and its series key
                                               "category_attempt": "2026-12-03", "category_checked": "2026-12-03",
                                               "reaction_rule": f.REACTION_RULE})  # C250: and asked for a reaction
        self.assertEqual(pool["gab00000003"]["match"], "unsure")
        # only the one-game playlist is kept (Doom has two games, the mixed one none); no titles stored
        self.assertEqual(list(cache[GAB]["playlists"]), ["PLhades00001"])
        # C175: the fourth column is the video's own place in the playlist, the only exact part order.
        self.assertEqual(cache[GAB]["playlists"]["PLhades00001"]["videos"][0], ["gab00000001", "2026-11-20", 1, 0])
        self.assertEqual(cache[GAB]["playlists"]["PLhades00001"]["videos"][1][3], 1)
        self.assertNotIn("Hades Full Playthrough", json.dumps(cache))
        self.assertIn("Playlists matched 0 waiting videos and brought in 1 earlier playthrough parts.", lines)   # the feed video took it while sorted

    def test_every_playthrough_brings_in_all_of_its_parts(self):
        # C183 (Vic, 9 Dec 2026) replaces the 4 Dec rule that only a series played in the last 60 days counted:
        # a 2019 playthrough now brings in its parts too, and a part already in the pool stays.
        api = fake_api(playlists={GAB: [("PLhades00001", "Hades"), ("PLhalo000001", "Halo Playthrough")]},
                       items={"PLhades00001": [("gab00000001", "Part 1", "2026-11-20"), ("gab00000004", "Part 2", "2026-11-21")],
                              "PLhalo000001": [("gab00000005", "Part 1", "2019-03-01"), ("gab00000006", "Part 2", "2019-03-02")]})
        pool, _, lines = self.run_with(api)
        self.assertIn("gab00000004", pool)
        self.assertIn("gab00000005", pool)
        self.assertIn("gab00000006", pool)
        self.assertTrue(any(line.startswith("By match: ") for line in lines))
        stored = {"gab00000005": {"channel": GAB, "role": "playthrough", "kind": "playthrough", "published": "2019-03-01",
                                  "match": "playlist", "game": "Q10", "first_seen": "2026-12-03"}}
        pool, _, _ = self.run_with(api, stored=stored)
        self.assertIn("gab00000005", pool)

    def test_an_exact_title_match_is_never_changed_by_a_playlist(self):
        stored = {"gab00000009": {"channel": GAB, "role": "playthrough", "kind": "playthrough", "published": "2026-11-01",
                                  "match": "exact", "game": "Q5", "first_seen": "2026-11-01"}}
        api = fake_api(playlists={GAB: [("PLhades00001", "Hades")]}, items={"PLhades00001": [("gab00000009", "x", "2026-11-01")]})
        pool, _, _ = self.run_with(api, stored=stored)
        self.assertEqual((pool["gab00000009"]["match"], pool["gab00000009"]["game"]), ("exact", "Q5"))

    def test_playlists_are_read_weekly_and_a_failure_keeps_what_is_stored(self):
        cache = {GAB: {"checked": "2026-12-01", "playlists": {"PLhades00001": {"game": "Q1", "videos": [["gab00000002", "2026-12-02", None]]}}}}
        api = fake_api(fail=("playlists",))
        pool, cache, lines = self.run_with(api, cache=cache)
        self.assertFalse([c for c in api.calls if c[0] == "playlists"])     # read 2 days ago: not due
        self.assertEqual(pool["gab00000002"]["match"], "playlist")          # the stored playlist still counts
        old = {GAB: {"checked": "2026-11-20", "playlists": cache[GAB]["playlists"]}}
        pool, cache, lines = self.run_with(api, cache=old)
        self.assertEqual(cache[GAB]["checked"], "2026-11-20")
        self.assertTrue(any(line.startswith("Warning: the playlists of 1 channels") for line in lines))

    def test_without_a_key_nothing_is_asked_and_stored_playlists_still_count(self):
        cache = {GAB: {"checked": "2026-11-01", "playlists": {"PLhades00001": {"game": "Q1", "videos": [["gab00000003", "2026-12-02", None]]}}}}
        pool, _, lines = self.run_with(None, cache=cache)
        self.assertEqual(pool["gab00000003"]["match"], "playlist")
        self.assertIn("Playlists: not read (no YOUTUBE_API_KEY); stored playlists still used.", lines)

    def test_tags_and_hashtags_that_name_one_game_match_once(self):
        api = fake_api(videos={"gab00000002": {"tags": ["gab smolders", "baldur's gate 3", "horror"]},
                               "gab00000003": {"tags": ["Hades", "Halo"], "description": "#letsplay"}})
        pool, _, lines = self.run_with(api)
        self.assertEqual((pool["gab00000002"]["match"], pool["gab00000002"]["game"]), ("tags", "Q5"))
        self.assertEqual(pool["gab00000003"]["match"], "unsure")              # two games named: not used
        self.assertEqual(pool["gab00000003"]["tags_checked"], "2026-12-03")
        self.assertIn("Tags: 2 waiting videos asked, 1 matched to one game by their tags or hashtags.", lines)
        self.assertNotIn("tags", pool["gab00000002"])                         # tags are never stored
        # asked once only
        again = fake_api()
        self.run_with(again, stored=pool)
        self.assertFalse([c for c in again.calls if c[0] == "videos" and "gab00000003" in c[1]["id"]
                          and c[1].get("part") != "player"])   # C175's shape check uses videos.list too

    def test_hashtags_without_spaces_find_the_game(self):
        squeezed = f.tag_index(INDEX)
        self.assertEqual(f.game_from_tags(f.HASHTAG.findall("Playing #BaldursGate3 tonight #gaming"), squeezed, KNOWN), "Q5")
        self.assertIsNone(f.game_from_tags(["Doom"], squeezed, KNOWN))     # two Dooms, both well known
        self.assertEqual(f.game_from_tags(["Control"], squeezed, KNOWN), "Q7")   # only one well-known Control

    def test_the_api_key_never_appears_in_an_error(self):
        def get(url):
            raise f.Transient("HTTP 403")
        with self.assertRaises(f.Transient) as caught:
            f.api_get("playlists", {"channelId": GAB}, "SECRET-KEY", get=get)
        self.assertNotIn("SECRET-KEY", str(caught.exception))


class ChannelFileTests(unittest.TestCase):
    def test_the_committed_channel_list_is_valid(self):
        channels = f.read_channels()
        self.assertGreaterEqual(len(channels), 12)
        self.assertEqual(len({c.get("id") or c["handle"] for c in channels}), len(channels))
        self.assertTrue(all(c["role"] in f.ROLES and c["role"] != "official" for c in channels))

    def test_the_committed_pool_is_valid(self):
        data = json.loads(f.OUT.read_text(encoding="utf-8"))
        self.assertEqual(data["format"], 1)
        for video, entry in data["videos"].items():
            self.assertRegex(video, f.VIDEO_ID)
            # "news" is a real match that DropSlate does not show yet, so it is not in STRONG (data #30).
            # C140 added "awards" rows to the committed pool and this list was never told; read the
            # gameless kinds from the one constant that defines them, so the next one cannot do the same.
            self.assertIn(entry["match"], (*f.STRONG, "unsure", *f.GAMELESS.values(), f.REACTION_KINDS[1]))
            self.assertNotIn("title", entry)

    def test_the_workflow_is_watched(self):
        import workflow_watchdog as w
        self.assertIn("youtube-feeds.yml", [entry[0] for entry in w.WATCHED])



class ShortsCheck(unittest.TestCase):
    """C143 (Vic, 5 Dec 2026): a 15-second vertical Short was showing on DropSlate as a playthrough."""

    def test_status_reads_the_redirect(self):
        """YouTube keeps /shorts/<id> for a Short and redirects it for anything else."""
        import urllib.error

        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False

        self.assertIs(f.shorts_status("a", opener=lambda *a, **k: Response(), sleep=lambda *_: None), True)

        def redirects(*a, **k):
            raise urllib.error.HTTPError("u", 303, "See Other", {}, None)
        self.assertIs(f.shorts_status("b", opener=redirects, sleep=lambda *_: None), False)

        def gone(*a, **k):
            raise urllib.error.HTTPError("u", 404, "Not Found", {}, None)
        self.assertIsNone(f.shorts_status("c", opener=gone, sleep=lambda *_: None))

    def test_marks_each_video_once_in_the_playable_order(self):
        pool = {
            "new": {"first_seen": "2026-12-05"},
            "old": {"first_seen": "2026-11-01"},
            "done": {"first_seen": "2026-10-01", "short": False, "short_checked": "2026-12-01"},
        }
        asked = []

        def status(video):
            asked.append(video)
            return video == "old"

        lines = f.check_shorts(pool, dt.date(2026, 12, 5), status=status)
        # C199: newest first, in the playable check's order (it used to be oldest first, which let a
        # new Short be published before it was asked); a video already answered is never asked again.
        self.assertEqual(asked, ["new", "old"])
        self.assertIs(pool["old"]["short"], True)
        self.assertIs(pool["new"]["short"], False)
        self.assertEqual(pool["done"]["short_checked"], "2026-12-01")
        self.assertIn("2 checked, 1 are Shorts", lines[0])

    def test_no_answer_leaves_it_for_next_run_and_only_warns(self):
        pool = {"a": {"first_seen": "2026-11-01"}, "b": {"first_seen": "2026-11-02"}}
        lines = f.check_shorts(pool, dt.date(2026, 12, 5), status=lambda video: None)
        self.assertNotIn("short", pool["a"])
        self.assertTrue(any(line.startswith("Warning:") for line in lines))

    def test_the_cap_leaves_a_backlog(self):
        pool = {f"v{i}": {"first_seen": f"2026-11-{i + 1:02d}"} for i in range(5)}
        lines = f.check_shorts(pool, dt.date(2026, 12, 5), status=lambda video: False, limit=2)
        self.assertEqual(sum(1 for e in pool.values() if "short" in e), 2)
        self.assertIn("3 Shorts checks wait for the next run", " ".join(lines))

    def test_a_video_seen_again_keeps_its_mark(self):
        stored = {"a": {"first_seen": "2026-11-01", "match": "exact", "short": True, "short_checked": "2026-12-01"}}
        fresh = {"a": {"first_seen": "2026-12-05", "match": "exact"}}
        merged = f.merge(stored, fresh, dt.date(2026, 12, 5))
        self.assertIs(merged["a"]["short"], True)
        self.assertEqual(merged["a"]["short_checked"], "2026-12-01")


class NewsRole(unittest.TestCase):
    """C145 (Vic, 6 Dec 2026): gaming news round-ups from GameLinked and Spawn Wave's "News Wave"."""

    def test_a_whole_channel_or_only_its_news_videos(self):
        self.assertEqual(f.classify("news", "Nintendo Direct reaction and more"), "news")
        pattern = re.compile("news wave", re.I)
        self.assertEqual(f.classify("news", "Big Sale Goes Live | News Wave", pattern), "news")
        # Spawn Wave uploads plenty that is not news; only his News Wave videos are kept.
        self.assertIsNone(f.classify("news", "Unboxing the new handheld", pattern))

    def test_a_news_video_is_never_tied_to_one_game(self):
        channel = {"id": IGN, "role": "news", "name": "GameLinked"}
        video = {"id": "news0000001", "title": "Hades II sells well and more news", "published": "2026-12-05"}
        entry = f.sort_video(video, channel, INDEX, KNOWN, GAMES, "2026-12-05")
        # The title names a game we know, and it still must not become that game's video.
        self.assertEqual(entry["match"], "news")
        self.assertEqual(entry["kind"], "news")
        self.assertNotIn("game", entry)
        self.assertNotIn("candidates", entry)
        self.assertNotIn("why", entry)   # C168: a reason is for a video a human must resolve

    def test_a_news_round_up_is_not_counted_as_waiting_for_vic(self):
        """C168, the bug this fixes: on 8 Dec the 18:20 run reported 252 waiting where 60 were true,
        because every new video that was not a STRONG match was counted as waiting — and 192 of them
        were news round-ups, which are kept deliberately with no game and need nothing from Vic."""
        news = {"id": "news0000002", "title": "Three things happened and more news",
                "published": "2026-12-05"}
        entry = f.sort_video(news, {"id": IGN, "role": "news", "name": "GameLinked"},
                             INDEX, KNOWN, GAMES, "2026-12-05")
        self.assertEqual(entry["match"], "news")
        self.assertNotIn(entry["match"], f.STRONG)   # so "not STRONG" must not mean "waiting"


    def test_the_tags_give_a_rough_list_of_games_mentioned(self):
        squeezed = f.tag_index(INDEX)
        found = f.games_from_tags(["Hades II", "Baldur's Gate 3", "nonsense tag"], squeezed, KNOWN)
        # Two different games in one round-up is the normal case, and both are listed.
        self.assertEqual(found, {"Q2", "Q5"})
        # The single-game matcher still behaves as before: several different games means no match.
        self.assertIsNone(f.game_from_tags(["totally unknown"], squeezed, KNOWN))

    def test_the_mention_list_is_capped_and_survives_a_merge(self):
        stored = {"n1": {"first_seen": "2026-12-01", "match": "news", "games": ["Q1", "Q2"]}}
        fresh = {"n1": {"first_seen": "2026-12-05", "match": "news"}}
        merged = f.merge(stored, fresh, dt.date(2026, 12, 5))
        self.assertEqual(merged["n1"]["games"], ["Q1", "Q2"])
        self.assertLessEqual(f.NEWS_GAMES, 12)

    def test_news_is_an_allowed_role_and_the_two_channels_are_configured(self):
        self.assertIn("news", f.ROLES)
        data = json.loads((f.FOLDER / "channels.json").read_text(encoding="utf-8"))
        news = [c for c in data["channels"] if c.get("role") == "news"]
        self.assertEqual({c["name"] for c in news}, {"GameLinked", "Spawn Wave"})
        spawn = next(c for c in news if c["name"] == "Spawn Wave")
        self.assertEqual(spawn["title_pattern"], "news wave")
        # GameLinked is news throughout, so it must not carry a pattern.
        self.assertNotIn("title_pattern", next(c for c in news if c["name"] == "GameLinked"))

class AwardsRole(unittest.TestCase):
    """C140 (Vic, 4 + 9 Dec 2026): an awards show's own ceremony stream, kept with no game, dated by the
    day the show was held in its own time zone. Titles below are The Game Awards' real feed of 9 Dec."""

    TGA = "UCqDS7KWjAPKv-7ZSlro9OiQ"
    STREAM = "THE GAME AWARDS 2026: Official 4K60 Livestream (Thursday, Dec 10 - 7:30p ET/4:30p PT/12:30a GMT)"

    def channel(self):
        return next(c for c in f.read_channels() if c.get("role") == f.AWARDS)

    def test_the_game_awards_is_configured_with_its_zone_and_pattern(self):
        tga = self.channel()
        self.assertEqual((tga["id"], tga["name"], tga["time_zone"]), (self.TGA, "The Game Awards", "America/Los_Angeles"))
        self.assertIn(f.AWARDS, f.ROLES)

    def test_only_the_ceremony_stream_is_kept_from_the_channel(self):
        tga = self.channel()
        self.assertEqual(f.choose_role(tga, self.STREAM), (f.AWARDS, f.AWARDS))
        self.assertEqual(f.choose_role(tga, "The Game Awards 2024: Official 4K Livestream"), (f.AWARDS, f.AWARDS))
        # Everything else the channel posted that week, read from the live feed on 9 Dec 2026.
        for title in ("The Game Awards 2026: Live Thursday!", "Day of the Devs: The Game Awards Edition",
                      "Hype Trailer: The Game Awards 2026", "THE GAME AWARDS: 2026 Nominee Reveal! (Game of the Year)",
                      "Wholesome Snack 2026 (The Game Awards Edition)", "#TheGameAwards: Live, Thursday December 10",
                      "Latin American Games Showcase Awards 2026", "DIABLO V Teaser - Announcement for Spring 2029 from Blizzcon"):
            self.assertIsNone(f.choose_role(tga, title), title)

    def test_a_red_dot_before_the_name_does_not_hide_the_ceremony(self):
        # Vic, 10 Dec 2026: The Game Awards 2024's main stream, real title read through oEmbed.
        tga = self.channel()
        title = "🔴 The Game Awards 2024: Official 4K Livestream - The Witcher 4, Snoop Dogg, Twenty One Pilots"
        self.assertEqual(f.choose_role(tga, title), (f.AWARDS, f.AWARDS))
        self.assertIsNone(f.choose_role(tga, "🔴 Hype Trailer: The Game Awards 2026"))

    def test_an_awards_channel_walks_its_uploads_again_once(self):
        tga = {**self.channel()}
        uu = f.uploads_playlist(self.TGA)
        rows = [("LfnUQ-qKsdQ", "🔴 The Game Awards 2024: Official 4K Livestream - The Witcher 4", "2024-12-13"),
                ("UFONsXYNzKA", "The Game Awards 2024: Official Vertical Livestream", "2024-12-13"),
                ("oHdX5pxrWYU", "The Game Awards 2024: Official Descriptive Audio Livestream", "2024-12-13"),
                ("eqOVJw4Hi6A", "The Game Awards 2024: Official ASL Livestream - Live, Thursday, December 12", "2024-12-13")]
        state = {self.TGA: {"checked": "2026-12-10", "cursor": "deep", "done": True, "rounds": 1}}
        found, _lines = f.refresh_uploads(state, [tga], paging_api({uu: [rows]}), INDEX, KNOWN, GAMES, "2026-12-11")
        self.assertEqual(sorted(found), ["LfnUQ-qKsdQ"])           # the main stream only
        self.assertEqual(state[self.TGA]["awards_rule"], f.AWARDS_UPLOADS_RULE)
        self.assertTrue(state[self.TGA]["done"])
        again, _ = f.refresh_uploads(state, [tga], paging_api({uu: [rows]}), INDEX, KNOWN, GAMES, "2026-12-12")
        self.assertEqual(again, {})                                 # once only: the walk is finished

    def test_an_awards_channel_with_no_pattern_keeps_nothing(self):
        self.assertIsNone(f.classify(f.AWARDS, self.STREAM))

    def test_the_loader_refuses_an_awards_channel_without_a_pattern_or_with_a_bad_zone(self):
        for row in ({"id": self.TGA, "name": "The Game Awards", "role": "awards"},
                    {"id": self.TGA, "name": "The Game Awards", "role": "awards", "title_pattern": "x",
                     "time_zone": "Pacific Time"}):
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "channels.json"
                path.write_text(json.dumps({"format": 1, "channels": [row]}), encoding="utf-8")
                with self.assertRaises(SystemExit):
                    f.read_channels(path)

    def test_a_ceremony_is_kept_with_no_game_and_its_match_equals_its_kind(self):
        video = {"id": "2BzzL39yxYU", "title": self.STREAM, "published": "2026-10-20"}
        entry = f.sort_video(video, self.channel(), INDEX, KNOWN, GAMES, "2026-12-09")
        # focalnull-web's video_pool.py drops an entry whose kind and match disagree.
        self.assertEqual((entry["kind"], entry["match"]), ("awards", "awards"))
        for key in ("game", "candidates", "why"):
            self.assertNotIn(key, entry)

    def test_a_ceremony_survives_the_unsure_sweep_and_keeps_its_day(self):
        stored = {"v": {"match": "awards", "kind": "awards", "first_seen": "2025-01-01", "published": "2025-12-11",
                        "held": "2025-12-11", "held_from": "actual", "held_checked": "2025-12-12"}}
        # The feed sends the stream page's creation date again on every run.
        fresh = {"v": {"match": "awards", "kind": "awards", "first_seen": "2026-12-09", "published": "2025-10-01"}}
        merged = f.merge(stored, fresh, dt.date(2026, 12, 9))
        self.assertEqual(merged["v"]["published"], "2025-12-11")
        self.assertEqual(merged["v"]["held_from"], "actual")
        # And a year-old ceremony is not swept like an old unsure video.
        self.assertIn("v", f.merge(stored, {}, dt.date(2027, 6, 1)))

    def test_the_feed_name_thegameawards_is_accepted_and_others_still_refused(self):
        self.assertTrue(f.same_name("The Game Awards", "thegameawards"))
        self.assertFalse(f.same_name("The Game Awards", "IGN"))
        self.assertFalse(f.same_name("GameLinked", "Game Link Daily"))
        self.assertTrue(f.same_name("Hollow", "Hollow"))

    def test_the_day_is_the_show_s_local_day_not_the_utc_day(self):
        # 7:30 pm ET on Thursday 10 December is 00:30 UTC on Friday 11 December.
        self.assertEqual(f.local_day("2026-12-11T00:30:00Z", "America/Los_Angeles"), ("2026-12-10", True))
        self.assertEqual(f.local_day("2026-12-11T00:30:00Z", None), ("2026-12-11", False))
        self.assertEqual(f.local_day("2026-12-11T00:30:00Z", "Nowhere/Atlantis"), ("2026-12-11", False))

    def pool(self):
        return {"sched000001": {"match": "awards", "channel": self.TGA, "published": "2026-10-20"},
                "actual00001": {"match": "awards", "channel": self.TGA, "published": "2024-10-01"},
                "upload00001": {"match": "awards", "channel": self.TGA, "published": "2026-12-12"},
                "missing0001": {"match": "awards", "channel": self.TGA, "published": "2026-01-01"},
                "other000001": {"match": "exact", "game": "Q1", "published": "2026-10-20"}}

    def test_ceremonies_are_dated_settled_or_asked_again(self):
        pool, asked = self.pool(), []

        def starts(batch, api):
            asked.append(list(batch))
            return {"sched000001": ("2026-12-11T00:30:00Z", "scheduled"),
                    "actual00001": ("2024-12-13T00:37:12Z", "actual"),
                    "upload00001": ("", "upload")}

        lines = f.date_ceremonies(pool, dt.date(2026, 12, 9), object(), {self.TGA: "America/Los_Angeles"}, starts)
        self.assertNotIn("other000001", asked[0])
        self.assertEqual((pool["sched000001"]["published"], pool["sched000001"]["held_from"]), ("2026-12-10", "scheduled"))
        self.assertEqual(pool["actual00001"]["published"], "2024-12-12")
        self.assertEqual(pool["upload00001"]["published"], "2026-12-12")   # an ordinary upload keeps its date
        self.assertNotIn("held", pool["upload00001"])
        self.assertNotIn("held_from", pool["missing0001"])                  # no answer: asked next run
        self.assertTrue(any("1 ceremony dates got no answer" in line for line in lines))
        # Next run: only the not-yet-started show and the unanswered one are asked again.
        f.date_ceremonies(pool, dt.date(2026, 12, 10), object(), {self.TGA: "America/Los_Angeles"}, starts)
        self.assertEqual(sorted(asked[1]), ["missing0001", "sched000001"])

    def test_no_key_or_a_failed_call_only_warns(self):
        pool = self.pool()
        lines = f.date_ceremonies(pool, dt.date(2026, 12, 9), None, {})
        self.assertTrue(lines[0].startswith("Warning: 4 awards videos have no ceremony day"))

        def broken(batch, api):
            raise f.Transient("503")
        lines = f.date_ceremonies(pool, dt.date(2026, 12, 9), object(), {}, broken)
        self.assertTrue(any(line.startswith("Warning: 4 ceremony dates got no answer") for line in lines))
        self.assertEqual(pool["sched000001"]["published"], "2026-10-20")

    def test_ceremony_starts_reads_the_api_answer(self):
        def api(endpoint, params):
            self.assertEqual((endpoint, params["part"]), ("videos", "liveStreamingDetails"))
            return {"items": [
                {"id": "aaaaaaaaaaa", "liveStreamingDetails": {"scheduledStartTime": "2026-12-11T00:30:00Z"}},
                {"id": "bbbbbbbbbbb", "liveStreamingDetails": {"scheduledStartTime": "2025-12-12T00:30:00Z",
                                                                "actualStartTime": "2025-12-12T00:31:05Z"}},
                {"id": "ccccccccccc"}]}
        self.assertEqual(f.ceremony_starts(["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"], api),
                         {"aaaaaaaaaaa": ("2026-12-11T00:30:00Z", "scheduled"),
                          "bbbbbbbbbbb": ("2025-12-12T00:31:05Z", "actual"),
                          "ccccccccccc": ("", "upload")})


class MultiRoleChannel(unittest.TestCase):
    """C147 (Vic, 6 Dec 2026): HollowPoiint — playthroughs yes, trailer reactions no, discussions to
    Discussions. One channel, two roles and an exclude, read once per run."""

    def compiled(self):
        """The committed HollowPoiint entry, compiled by the real loader."""
        return next(c for c in f.read_channels() if c.get("handle") == "hollowpoiint")

    def test_the_committed_entry_splits_his_uploads_three_ways(self):
        channel = self.compiled()
        self.assertEqual(f.choose_role(channel, "Silksong Part 4 - the bell beast"),
                         ("playthrough", "playthrough"))
        self.assertEqual(f.choose_role(channel, "Why Hollow Knight still works"),
                         ("discussion", "discussion"))
        # C250 (Vic, 11 Dec 2026): his reactions are no longer dropped; sort_video() moves them to Reactions.
        self.assertIsNone(channel.get("exclude"))
        entry = f.sort_video({"id": "react000001", "title": "My thoughts on the new trailer - reacting live",
                              "published": "2026-12-06"}, channel, INDEX, KNOWN, GAMES, "2026-12-06")
        self.assertEqual((entry["role"], entry["kind"]), ("playthrough", "reaction"))

    def test_the_exclude_beats_every_rule_and_the_last_rule_catches_the_rest(self):
        channel = dict(self.compiled(), exclude=__import__("re").compile("reaction", __import__("re").I))
        # No pattern matches "discussion", so the catch-all playthrough rule takes it.
        self.assertEqual(f.choose_role(channel, "Blasphemous II blind run day 2")[0], "playthrough")
        # An exclude is checked before the rules, so order inside `rules` cannot let a match through.
        self.assertIsNone(f.choose_role(channel, "Reaction: the Silksong discussion everyone is having"))

    def test_a_discussion_keeps_no_part_number_and_no_series(self):
        channel = self.compiled()
        video = {"id": "disc0000001", "title": "Why Hades II is the one to beat", "published": "2026-12-06"}
        entry = f.sort_video(video, channel, INDEX, KNOWN, GAMES, "2026-12-06")
        self.assertEqual(entry["role"], "discussion")
        self.assertEqual(entry["kind"], "discussion")
        # part/series belong to playthroughs only; a discussion must not pick them up.
        self.assertNotIn("part", entry)
        self.assertNotIn("series", entry)

    def test_the_channel_is_listed_once_so_its_feed_is_read_once(self):
        channels = f.read_channels()
        ids = [c.get("id") for c in channels if c.get("id")]
        self.assertEqual(len(ids), len(set(ids)))
        # `roles` is keyed by channel ID, so a channel listed twice would lose a role silently.
        roles = {c["id"]: c["role"] for c in channels if c.get("id")}
        self.assertEqual(roles[self.compiled()["id"]], "playthrough")

    def test_the_loader_refuses_a_rules_list_that_cannot_work(self):
        def load(rules, **extra):
            row = {"id": IGN, "name": "X", "role": "playthrough", "rules": rules, **extra}
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
                json.dump({"channels": [row], "format": 1}, handle)
                path = Path(handle.name)
            self.addCleanup(path.unlink)
            return path

        for rules, why in (
            ([], "an empty list says nothing"),
            ([{"role": "discussion"}, {"role": "playthrough"}], "two catch-alls: the second is unreachable"),
            ([{"role": "playthrough", "title_pattern": "x"}], "no catch-all, so most uploads fall through"),
            ([{"role": "discussion", "title_pattern": "x"}, {"role": "discussion"}],
             "no rule uses the channel's own role, which the playlist step reads"),
            ([{"role": "official"}], "official is not hand-picked"),
            ([{"role": "nonsense"}], "unknown role"),
            ("not a list", "rules must be a list"),
        ):
            with self.subTest(why=why):
                with self.assertRaises(SystemExit):
                    f.read_channels(load(rules))
        # A broken exclude_pattern stops the run too, rather than silently keeping everything.
        with self.assertRaises(SystemExit):
            f.read_channels(load([{"role": "playthrough"}], exclude_pattern="("))

    def test_every_other_channel_is_untouched(self):
        for channel in f.read_channels():
            # C226: The Game Awards' channel also streams Summer Game Fest, so it carries rules too.
            # C267: Mystic keeps his named LTPS podcast.
            # C276: ACG keeps reviews, reactions and discussions.
            # C243: Spawn Wave keeps its Spawncast episodes as podcasts beside its News Wave.
            if channel.get("handle") in ("hollowpoiint", "nemesislacroix", "thegameawards", "MysticRyan", "acgreviews", "spawnwave"):
                continue
            self.assertIsNone(channel["compiled_rules"], channel["name"])
            self.assertIsNone(channel["exclude"], channel["name"])
            # Same answer as the old single-role path.
            for title in ("Official Launch Trailer", "Before You Buy", "News Wave", "Part 3"):
                kind = f.classify(channel["role"], title, channel.get("pattern"))
                chosen = f.choose_role(channel, title)
                self.assertEqual(chosen, (channel["role"], kind) if kind else None, channel["name"])


class ChannelWriteBack(unittest.TestCase):
    """L154 (6 Dec 2026): read_channels() derives compiled patterns, and the run saves the channel rows back
    to channels.json whenever it resolved a handle that day. That path had never run until HollowPoiint was
    added, and it died on `TypeError: Object of type Pattern is not JSON serializable`. These tests walk the
    real write-back, not a copy of it."""

    def rows(self):
        return f.channel_rows_for_file(f.read_channels())

    def source(self):
        return json.loads(f.CHANNELS.read_text(encoding="utf-8"))["channels"]

    def test_the_rows_saved_back_are_json(self):
        # The exact call the run makes on a day it resolved a channel.
        json.dumps({"format": 1, "channels": self.rows()}, ensure_ascii=False, indent=1, sort_keys=True)

    def test_a_row_read_and_saved_again_is_unchanged(self):
        # No derived key survives, and no source field is dropped — saving must not edit the file's meaning.
        self.assertEqual(self.rows(), self.source())

    def test_a_hand_written_rules_list_is_never_replaced_by_the_compiled_one(self):
        source = {c["name"]: c for c in self.source()}
        checked = 0
        for row in self.rows():
            if "rules" not in row:
                continue
            checked += 1
            self.assertEqual(row["rules"], source[row["name"]]["rules"], row["name"])
            for rule in row["rules"]:
                self.assertNotIn("pattern", rule, row["name"])
                self.assertIsInstance(rule.get("title_pattern", ""), str, row["name"])
        self.assertTrue(checked, "no channel carries a rules list, so this test proves nothing")

    def test_every_derived_key_is_named_in_the_constant(self):
        # A key derived in future is stripped only if it is added to DERIVED_CHANNEL_KEYS.
        source_keys = {k for row in self.source() for k in row}
        derived = {k for c in f.read_channels() for k in c} - source_keys
        self.assertEqual(derived, set(f.DERIVED_CHANNEL_KEYS) - source_keys)



class TagMatchGuardTests(unittest.TestCase):
    """C157 / L161: a franchise hashtag must not overturn a refusal the title matcher already made.

    The real case: IGN's "Final Fantasy 14 - Official Evercold Benchmark Trailer" was left unsure on
    purpose -- the bare "14" after "final fantasy" means a different game -- and was then matched to
    Final Fantasy (1987, Q1415970) on the single hashtag "Final Fantasy", because the first game of a
    series carries the series' name.
    """

    def setUp(self):
        # Q1415970 = Final Fantasy (1987); Q1417 = a game whose name is not in the title at all.
        self.index = {
            "final fantasy": {"Q1415970"},
            "final fantasy xiv": {"Q1414444"},
            "evercold": {"Q1417"},
        }

    def test_the_real_final_fantasy_case_is_refused(self):
        title = "Final Fantasy 14 - Official Evercold Benchmark Trailer"
        self.assertFalse(f.tag_match_allowed(title, "Q1415970", self.index))

    def test_the_title_matcher_really_does_refuse_that_title(self):
        # The guard is only worth anything because this is a refusal, not an oversight.
        self.assertFalse(f.names_only_the_game(f.fold(title := "Final Fantasy 14 Official Trailer"), "final fantasy", False))
        self.assertTrue(title)

    def test_roman_numerals_are_refused_too(self):
        self.assertFalse(f.tag_match_allowed("Final Fantasy XIV - Official Trailer", "Q1415970", self.index))

    def test_a_tag_still_fills_a_gap_when_the_name_is_not_in_the_title(self):
        # This is the whole point of the tags step and must keep working.
        self.assertTrue(f.tag_match_allowed("EVERCOLD Benchmark - Official Trailer", "Q1414444", self.index))

    def test_a_plain_title_naming_only_the_game_is_still_allowed(self):
        self.assertTrue(f.tag_match_allowed("Final Fantasy - Official Trailer", "Q1415970", self.index))

    def test_a_missing_title_never_blocks_a_match(self):
        self.assertTrue(f.tag_match_allowed("", "Q1415970", self.index))

    def test_title_contains_name_matches_whole_words_only(self):
        self.assertTrue(f.title_contains_name("Final Fantasy 14 trailer", "final fantasy"))
        self.assertFalse(f.title_contains_name("Finality Fantasying trailer", "final fantasy"))

    def test_names_of_game_finds_every_name_the_index_knows(self):
        self.assertEqual(f.names_of_game(self.index, "Q1415970"), ["final fantasy"])


class ResetOldTagMatchesTests(unittest.TestCase):
    """The matches made before the guard existed are asked again, once."""

    def test_an_old_tag_match_goes_back_to_waiting(self):
        pool = {"v1": {"match": "tags", "game": "Q1415970", "tags_checked": "2026-12-04"}}
        self.assertEqual(f.reset_old_tag_matches(pool), 1)
        self.assertEqual(pool["v1"]["match"], "unsure")
        self.assertNotIn("game", pool["v1"])
        self.assertNotIn("tags_checked", pool["v1"])

    def test_a_match_made_under_the_new_rule_is_left_alone(self):
        pool = {"v1": {"match": "tags", "game": "Q1", "tags_checked": "2026-12-08", "tags_rule": f.TAGS_RULE}}
        self.assertEqual(f.reset_old_tag_matches(pool), 0)
        self.assertEqual(pool["v1"]["match"], "tags")

    def test_other_kinds_of_match_are_never_touched(self):
        pool = {
            "a": {"match": "exact", "game": "Q1"},
            "b": {"match": "playlist", "game": "Q2"},
            "c": {"match": "series", "game": "Q3"},
            "d": {"match": "news"},
        }
        self.assertEqual(f.reset_old_tag_matches(pool), 0)
        self.assertEqual([e.get("game") for e in pool.values()], ["Q1", "Q2", "Q3", None])

    def test_it_runs_only_once(self):
        pool = {"v1": {"match": "tags", "game": "Q1", "tags_checked": "2026-12-04"}}
        f.reset_old_tag_matches(pool)
        pool["v1"].update(match="tags", game="Q1", tags_rule=f.TAGS_RULE)
        self.assertEqual(f.reset_old_tag_matches(pool), 0)


class ChannelNames(unittest.TestCase):
    """C161 (7 Dec 2026): DropSlate threw away 45 of the 7 Dec hub's 432 videos — 37 of the 40 official
    trailers and every soundtrack, clip and behind-the-scenes — because it could not name the channel.
    The Atom feed already answered with the name on every run and read_feed() dropped it."""

    def pages(self, table):
        def get(url):
            for key, value in table.items():
                if key in url:
                    if isinstance(value, Exception):
                        raise value
                    return value
            raise LookupError("404")
        return get

    def run_with(self, table, names, channels=None, official=None, stored=None):
        get = self.pages(table)
        pool, _, lines = f.run(channels if channels is not None else [],
                               official if official is not None else {STUDIO: ["Q900"]},
                               GAMES, INDEX, KNOWN, stored or {}, NOW,
                               get=get, check=None, shorts=None, names=names)
        return pool, lines

    def test_a_discovered_studio_channel_is_named_from_its_own_feed(self):
        names = {}
        pool, lines = self.run_with(
            {f"channel_id={STUDIO}": feed("Supergiant Games",
                                          [("sup00000001", "Hades II - Launch Trailer", "2026-11-30")])},
            names)
        self.assertEqual(names, {STUDIO: "Supergiant Games"})
        self.assertEqual(pool["sup00000001"]["channel"], STUDIO)
        self.assertIn("Channel names: 1 known (1 new).", lines)

    def test_a_hand_picked_channel_with_the_wrong_feed_name_is_never_recorded(self):
        # The HollowPoiint failure (L157): he renamed himself and the guard skipped him every run. The
        # name must not be learned from the feed here, or the warning would be silently papered over.
        names = {}
        _, lines = self.run_with(
            {f"channel_id={IGN}": feed("Some Other Channel",
                                       [("ign00000001", "Hades II - Official Trailer", "2026-12-02")])},
            names, channels=[{"id": IGN, "name": "IGN", "role": "ign"}], official={})
        self.assertEqual(names, {})
        self.assertTrue(any(line.startswith("Warning:") and "Some Other Channel" in line for line in lines))

    def test_a_hand_picked_channel_whose_name_matches_is_recorded(self):
        names = {}
        self.run_with({f"channel_id={IGN}": feed("IGN", [("ign00000001", "Hades II - Official Trailer",
                                                          "2026-12-02")])},
                      names, channels=[{"id": IGN, "name": "IGN", "role": "ign"}], official={})
        self.assertEqual(names, {IGN: "IGN"})

    def test_a_renamed_channel_gets_its_new_name_and_the_line_says_so(self):
        names = {STUDIO: "Supergiant"}
        _, lines = self.run_with(
            {f"channel_id={STUDIO}": feed("Supergiant Games",
                                          [("sup00000001", "Hades II - Launch Trailer", "2026-11-30")])},
            names)
        self.assertEqual(names, {STUDIO: "Supergiant Games"})
        self.assertIn("Channel names: 1 known (1 changed).", lines)

    def test_a_channel_we_no_longer_follow_is_forgotten_but_an_unread_one_is_kept(self):
        gone, quiet = "UC" + "z" * 22, "UC" + "q" * 22
        names = {STUDIO: "Supergiant Games", gone: "Dropped Studio", quiet: "Quiet Studio"}
        # `quiet` is still a studio channel but its feed fails this run; `gone` is in neither list.
        _, lines = self.run_with(
            {f"channel_id={STUDIO}": feed("Supergiant Games", []),
             f"channel_id={quiet}": f.Transient("HTTP 503")},
            names, official={STUDIO: ["Q900"], quiet: ["Q901"]})
        self.assertEqual(names, {STUDIO: "Supergiant Games", quiet: "Quiet Studio"})
        self.assertIn("Channel names: 2 known (1 no longer followed).", lines)

    def test_a_name_is_cut_to_the_stored_limit_and_stripped(self):
        names = {}
        self.run_with({f"channel_id={STUDIO}": feed("  " + "N" * 200 + "  ", [])}, names)
        self.assertEqual(names[STUDIO], "N" * f.MAX_NAME)

    def test_a_feed_with_no_name_records_nothing_and_does_not_lose_the_old_one(self):
        blank = feed("Supergiant Games", []).replace("<author><name>Supergiant Games</name>",
                                                     "<author><name></name>")
        names = {STUDIO: "Supergiant Games"}
        self.run_with({f"channel_id={STUDIO}": blank}, names)
        self.assertEqual(names, {STUDIO: "Supergiant Games"})

    def test_the_run_still_works_with_no_name_map_at_all(self):
        # A missing or unreadable channel-names.json must cost the names and nothing else (L30).
        get = self.pages({f"channel_id={STUDIO}": feed("Supergiant Games",
                                                       [("sup00000001", "Hades II - Launch Trailer",
                                                         "2026-11-30")])})
        pool, _, lines = f.run([], {STUDIO: ["Q900"]}, GAMES, INDEX, KNOWN, {}, NOW,
                               get=get, check=None, shorts=None)
        self.assertIn("sup00000001", pool)
        self.assertIn("Channel names: 1 known (1 new).", lines)

    def test_the_committed_name_file_is_valid_if_it_exists(self):
        if not f.NAMES.exists():
            self.skipTest("channel-names.json is written by the first run after this merge")
        data = json.loads(f.NAMES.read_text(encoding="utf-8"))
        self.assertEqual(data["format"], 1)
        for channel, name in data["channels"].items():
            self.assertRegex(channel, f.CHANNEL_ID)
            self.assertIsInstance(name, str)
            self.assertTrue(name.strip())
            self.assertLessEqual(len(name), f.MAX_NAME)


def paging_api(pages_by_playlist, fail=()):
    """A YouTube Data API stand-in that pages: {playlist: [[(id, title, day), ...], ...]} one list a page."""
    calls = []

    def api(endpoint, params):
        calls.append((endpoint, dict(params)))
        if endpoint in fail:
            raise f.Transient("API answered with an error")
        if endpoint == "playlists":
            return {"items": []}
        if endpoint == "playlistItems":
            pages = pages_by_playlist.get(params["playlistId"], [])
            at = int(params.get("pageToken") or 0)
            rows = pages[at] if at < len(pages) else []
            out = {"items": [{"contentDetails": {"videoId": vid, "videoPublishedAt": f"{day}T10:00:00Z"},
                              "snippet": {"title": title, "position": n}}
                             for n, (vid, title, day) in enumerate(rows)]}
            if at + 1 < len(pages):
                out["nextPageToken"] = str(at + 1)
            return out
        if endpoint == "videos":
            return {"items": []}
        raise AssertionError(endpoint)
    api.calls = calls
    return api


class UploadsBackfillTests(unittest.TestCase):
    """C164 (8 Dec 2026): the Atom feed stops at a channel's 15 newest uploads, so a channel's back
    catalogue is reached through its uploads playlist, a few capped pages a run."""

    CHANNELS = [{"id": GAB, "name": "Gab Smolders", "role": "playthrough"}]

    def refresh(self, api, state, pages=2, per_run=4):
        return f.refresh_uploads(state, self.CHANNELS, api, INDEX, KNOWN, GAMES, "2026-12-08",
                                 per_run=per_run, pages=pages)

    def test_the_uploads_playlist_is_the_channel_id_with_uu(self):
        self.assertEqual(f.uploads_playlist(GAB), "UU" + GAB[2:])
        self.assertEqual(f.uploads_playlist(GAB)[2:], GAB[2:], "only the prefix changes")
        for bad in ("", "UUg", "PLhades00001", None):
            with self.assertRaises(ValueError):
                f.uploads_playlist(bad)

    def test_the_backfill_is_capped_per_run_and_resumes_where_it_stopped(self):
        uu = f.uploads_playlist(GAB)
        api = paging_api({uu: [[("gab0000000a", "Hades", "2026-12-01")],
                               [("gab0000000b", "Doom", "2026-11-01")],
                               [("gab0000000c", "Halo", "2026-10-01")]]})
        state = {}
        found, lines = self.refresh(api, state, pages=2)
        self.assertEqual(len(api.calls), 2, "the cap is two pages, not the whole catalogue")
        self.assertEqual(state[GAB]["cursor"], "2", "the cursor is kept so the next run carries on")
        self.assertFalse(state[GAB]["done"])
        self.assertIn("gab0000000a", found)
        self.assertTrue(any("1 channels read past the feed's 15" in line for line in lines))
        self.assertTrue(any("1 still to go" in line for line in lines))

        again = paging_api({uu: [[("gab0000000a", "Hades", "2026-12-01")],
                                 [("gab0000000b", "Doom", "2026-11-01")],
                                 [("gab0000000c", "Halo", "2026-10-01")]]})
        found, lines = self.refresh(again, state, pages=2)
        self.assertEqual(again.calls[0][1].get("pageToken"), "2", "it resumes, it does not start again")
        self.assertEqual(len(again.calls), 1, "one page was left")
        self.assertTrue(state[GAB]["done"])
        self.assertEqual(state[GAB]["rounds"], 2)
        self.assertIn("gab0000000c", found)
        self.assertTrue(any("0 still to go" in line for line in lines))

    def test_a_finished_channel_is_never_read_again(self):
        state = {GAB: {"checked": "2026-12-01", "cursor": "", "done": True, "rounds": 3}}
        api = paging_api({f.uploads_playlist(GAB): [[("gab0000000a", "Hades", "2026-12-01")]]})
        found, lines = self.refresh(api, state)
        self.assertEqual(api.calls, [], "the 3-hourly feed carries everything newer, so this costs nothing")
        self.assertEqual(found, {})
        self.assertTrue(any("0 channels read past the feed's 15" in line for line in lines))

    def test_a_channel_that_fails_keeps_what_it_had_and_is_tried_again(self):
        state = {GAB: {"checked": "2026-12-01", "cursor": "2", "done": False, "rounds": 1}}
        api = paging_api({}, fail=("playlistItems",))
        found, lines = self.refresh(api, state)
        self.assertEqual(found, {})
        self.assertEqual(state[GAB]["cursor"], "2", "the cursor survives a failure")
        self.assertFalse(state[GAB]["done"], "a failure never counts as finished")
        self.assertTrue(any(line.startswith("Warning: the uploads playlist of 1 channels") for line in lines))

    def test_the_run_summary_states_the_quota_it_spent(self):
        channels = [{"id": GAB, "name": "Gab Smolders", "role": "playthrough"}]
        pages = {f"channel_id={GAB}": feed("Gab Smolders", [("gab00000002", "I CAN'T LOOK", "2026-12-02")])}
        api = paging_api({f.uploads_playlist(GAB): [[("gab0000000a", "Hades", "2026-12-01")]]})
        _, _, lines = f.run(channels, {}, GAMES, INDEX, KNOWN, {}, NOW,
                            get=lambda url: next(t for k, t in pages.items() if k in url),
                            check=None, shorts=None, playlists={}, api=api, uploads={})
        quota = [line for line in lines if line.startswith("YouTube API:")]
        self.assertEqual(len(quota), 1, "exactly one quota line, every run with a key")
        self.assertRegex(quota[0], r"^YouTube API: \d+ units this run, about \d+ a day at \d+ runs - \d+% "
                                   r"of the free 10,000 a day\.$")
        self.assertFalse([line for line in lines if line.startswith("Warning: the YouTube API quota")],
                         "a handful of units a run is nowhere near the free quota")


class DerivedNameTests(unittest.TestCase):
    """C168 follow-up, 8 Dec 2026: 27 of 40 unmatched titles named a game DropSlate already held, under a
    name the index could not see. These names are derived from each game's own label and only ADDED to the
    index, so a name held by several games still falls out as several_games rather than a wrong match."""

    GAMES = {
        "Q1": {"id": "Q1", "is_game": True, "labels": {"en": "The Planet Crafter"}},
        "Q2": {"id": "Q2", "is_game": True, "labels": {"en": "inKONBINI: One Store. Many Stories"}},
        "Q3": {"id": "Q3", "is_game": True, "labels": {"en": "Death Stranding 2: On the Beach"}},
        "Q4": {"id": "Q4", "is_game": True, "labels": {"en": "The Legend of Zelda: Ocarina of Time"}},
        "Q5": {"id": "Q5", "is_game": True, "labels": {"en": "The Legend of Zelda: Breath of the Wild"}},
        "Q6": {"id": "Q6", "is_game": True, "labels": {"en": "R.E.P.O."}},
        "Q7": {"id": "Q7", "is_game": True, "labels": {"mul": "Pokémon Legends: Z-A"}},
    }

    def setUp(self):
        self.index = f.build_index(self.GAMES)

    def key(self, name):
        return sorted(self.index.get(f.fold(name), set()))

    def test_a_leading_the_may_be_dropped(self):
        self.assertEqual(self.key("Planet Crafter"), ["Q1"])
        self.assertEqual(self.key("The Planet Crafter"), ["Q1"])

    def test_a_subtitle_may_be_left_off(self):
        self.assertEqual(self.key("inKONBINI"), ["Q2"])
        self.assertEqual(self.key("Death Stranding 2"), ["Q3"])

    def test_a_series_prefix_may_be_left_off_only_when_it_is_a_series(self):
        # "The Legend of Zelda" names two games here, so the part after it is a real short name.
        self.assertEqual(self.key("Ocarina of Time"), ["Q4"])
        self.assertEqual(self.key("Breath of the Wild"), ["Q5"])
        # "Death Stranding 2" names one game, so its subtitle must NOT become a name of its own:
        # a video called "On the Beach" has nothing to do with it.
        self.assertEqual(self.key("On the Beach"), [])

    def test_an_initialism_also_answers_without_its_full_stops(self):
        self.assertEqual(self.key("REPO"), ["Q6"])
        self.assertEqual(self.key("R.E.P.O."), ["Q6"])

    def test_a_short_or_meaningless_part_is_never_a_name(self):
        self.assertEqual(self.key("Z-A"), [])          # from "Pokémon Legends: Z-A"
        self.assertEqual(self.key("Legends"), [])      # single short word

    def test_a_derived_name_shared_by_two_games_asks_rather_than_guesses(self):
        self.assertEqual(self.key("Legend of Zelda"), ["Q4", "Q5"])

    def test_nothing_the_index_already_had_is_lost(self):
        plain = f.build_index(GAMES)
        self.assertEqual(sorted(plain.get(f.fold("Hades"), set())), ["Q1"])
        self.assertEqual(sorted(plain.get(f.fold("Hades 2"), set())), ["Q2"])


class NumeralNameTests(unittest.TestCase):
    """C211 (Vic, 10 Dec 2026): "jacksepticye's playthrough of GTA 6 is missing". The catalogue writes
    "Grand Theft Auto VI"; his 13 parts and his playlist say "Grand Theft Auto 6", and nothing equated the
    two. The playlist "Grand Theft Auto 6 (FULL GAME)" was read on 4 Dec and dropped as naming no game."""

    GAMES = {
        "Q23648408": {"id": "Q23648408", "is_game": True, "labels": {"en": "Grand Theft Auto VI"}},
        "Q2": {"id": "Q2", "is_game": True, "labels": {"en": "Hades 2"}},
        "Q3": {"id": "Q3", "is_game": True, "labels": {"en": "Mega Man X"}},
        "Q4": {"id": "Q4", "is_game": True, "labels": {"en": "Shadow Saga VI"}},
        "Q5": {"id": "Q5", "is_game": True, "labels": {"en": "Shadow Saga 6"}},
    }

    def setUp(self):
        self.index = f.build_index(self.GAMES)

    def key(self, name):
        return sorted(self.index.get(f.fold(name), set()))

    def test_roman_numerals_answer_to_digits(self):
        self.assertEqual(self.key("Grand Theft Auto 6"), ["Q23648408"])
        self.assertEqual(self.key("Grand Theft Auto VI"), ["Q23648408"])

    def test_digits_answer_to_roman_numerals(self):
        self.assertEqual(self.key("Hades II"), ["Q2"])

    def test_the_real_playlist_title_now_names_the_game(self):
        title = f.playlist_match_title("Grand Theft Auto 6 (FULL GAME)", ["jacksepticeye"])
        game, _, why = f.match_game(title, self.index, set(), parts_allowed=True)
        self.assertEqual((game, why), ("Q23648408", None))

    def test_single_letters_are_never_converted(self):
        # "X" is a name on its own (Mega Man X, Final Fantasy X); "Mega Man 10" is a different game.
        self.assertEqual(self.key("Mega Man 10"), [])
        self.assertEqual(self.key("Mega Man X"), ["Q3"])

    def test_a_variant_held_by_two_games_asks_rather_than_guesses(self):
        self.assertEqual(self.key("Shadow Saga 6"), ["Q4", "Q5"])
        game, candidates, why = f.match_game("Shadow Saga 6 - Part 1", self.index, set(), parts_allowed=True)
        self.assertIsNone(game)
        self.assertEqual((sorted(candidates), why), (["Q4", "Q5"], f.SEVERAL_GAMES))

    def test_the_extra_words_gate_is_unchanged(self):
        # The episode hook before the bar still counts as more than describing words. Deliberate: the
        # playlist route above brings these parts in, so the gate that stops "Hades 3" matching "Hades"
        # was not loosened for C211.
        game, _, why = f.match_game("IT'S FINALLY HERE | Grand Theft Auto 6 - Part 1", self.index, set(),
                                    parts_allowed=True)
        self.assertEqual((game, why), (None, f.EXTRA_WORDS))

    def test_years_and_large_numbers_are_left_alone(self):
        self.assertEqual(f.numeral_variants("football manager 2024"), [])
        self.assertEqual(f.numeral_variants("grand theft auto vi"), ["grand theft auto 6"])
        self.assertEqual(f.numeral_variants("hades 2"), ["hades ii"])


class ResetTitleChecksTests(unittest.TestCase):
    """C211: every unsure video is asked once more under the numeral names, and only once."""

    def test_an_unsure_video_goes_back_in_the_queue(self):
        pool = {"v1": {"match": "unsure", "why": "no_name", "tags_checked": "2026-12-04"}}
        self.assertEqual(f.reset_title_checks(pool), 1)
        self.assertNotIn("tags_checked", pool["v1"])
        self.assertEqual(pool["v1"]["why"], "no_name")      # the verdict stays until it is asked again

    def test_a_video_already_asked_under_the_rule_is_left_alone(self):
        pool = {"v1": {"match": "unsure", "tags_checked": "2026-12-10", "title_rule": f.TITLE_RULE}}
        self.assertEqual(f.reset_title_checks(pool), 0)
        self.assertEqual(pool["v1"]["tags_checked"], "2026-12-10")

    def test_matched_videos_are_never_touched(self):
        pool = {k: {"match": k, "game": "Q1", "tags_checked": "2026-12-04"}
                for k in ("exact", "playlist", "series", "tags")}
        pool["n"] = {"match": "news", "tags_checked": "2026-12-04"}
        self.assertEqual(f.reset_title_checks(pool), 0)
        self.assertTrue(all("tags_checked" in e for e in pool.values()))


class TitleRematchTests(unittest.TestCase):
    """C211: match_by_tags() asks the title again before the tags, with the index as it is now."""

    GAMES = NumeralNameTests.GAMES

    def setUp(self):
        self.index = f.build_index(self.GAMES)

    def test_a_waiting_video_whose_title_now_names_one_game_is_matched_exactly(self):
        pool = {"gta00000001": {"match": "unsure", "why": "no_name", "role": "playthrough",
                                "first_seen": "2026-12-03"}}
        api = fake_api(videos={"gta00000001": {"title": "Grand Theft Auto 6 - Part 1"}})
        lines = f.match_by_tags(pool, api, self.index, set(), self.GAMES, "2026-12-10")
        entry = pool["gta00000001"]
        self.assertEqual((entry["match"], entry["game"]), ("exact", "Q23648408"))
        self.assertNotIn("why", entry)
        self.assertNotIn("title_rule", entry)                # only waiting videos carry the marker
        self.assertIn("Titles: 1 waiting videos now name a game the index holds (C211).", lines)

    def test_a_video_still_waiting_records_todays_reason_and_is_not_asked_again(self):
        pool = {"v1": {"match": "unsure", "why": "no_name", "role": "playthrough", "first_seen": "2026-12-03"}}
        api = fake_api(videos={"v1": {"title": "IT'S FINALLY HERE | Grand Theft Auto 6 - Part 1"}})
        f.match_by_tags(pool, api, self.index, set(), self.GAMES, "2026-12-10")
        self.assertEqual(pool["v1"]["match"], "unsure")
        self.assertEqual(pool["v1"]["why"], f.EXTRA_WORDS)     # the reason of today's index, not 4 Dec's
        self.assertEqual(pool["v1"]["title_rule"], f.TITLE_RULE)
        self.assertEqual(f.reset_title_checks(pool), 0)

    def test_the_cap_is_large_enough_to_clear_the_backlog_within_a_day(self):
        # 7,318 videos were waiting on 10 Dec 2026; 8 runs a day must get through them.
        self.assertGreaterEqual(f.TAG_CHECKS_PER_RUN * f.RUNS_A_DAY, 7_318)
        # ...while one run stays a small share of the free quota (50 ids per unit).
        self.assertLessEqual(f.TAG_CHECKS_PER_RUN // 50 * f.RUNS_A_DAY, f.DAILY_QUOTA * 0.05)


class HookAndFeedTests(unittest.TestCase):
    """C212 (Vic, 10 Dec 2026): playthrough hooks, #N parts, one-word tags and second feeds. Titles are real
    ones from the hand-picked channels' newest uploads, replayed on the full catalogue: 30 found, 0 wrong."""

    GAMES = {
        "Q23648408": {"id": "Q23648408", "is_game": True, "labels": {"en": "Grand Theft Auto VI"},
                      "release_dates": [{"time": "2026-11-19T00:00:00Z"}]},
        "Q213911": {"id": "Q213911", "is_game": True, "labels": {"en": "The Legend of Zelda: Ocarina of Time"},
                    "release_dates": [{"time": "1998-11-21T00:00:00Z"}, {"time": "+2011-06-16T00:00:00Z"}]},
        "Q9": {"id": "Q9", "is_game": True, "labels": {"en": "Azurael's Circle: Chapter 5"},
               "release_dates": [{"time": "2026-01-01T00:00:00Z"}]},
        "Q10": {"id": "Q10", "is_game": True, "labels": {"en": "SKIP"}, "release_dates": []},
    }

    def setUp(self):
        self.index = f.build_index(self.GAMES)

    def title(self, text, published="2026-11-25"):
        return f.match_title(text, self.index, set(), "playthrough", ["AGirlAndAGame"], published, self.GAMES)

    def test_hash_numbers_are_parts(self):
        self.assertEqual(self.title("GTA 6 #3")[0], None)            # "GTA 6" is no label in this toy index
        f_index = f.build_index(self.GAMES, {"GTA 6": "Q23648408"})
        self.assertEqual(f.match_game("GTA 6 #3", f_index, set(), parts_allowed=True)[0], "Q23648408")

    def test_a_hook_before_the_game_segment_is_allowed(self):
        for text in ("So I Met Mandy... | Grand Theft Auto VI Part 2 | First Playthrough | AGirlAndAGame",
                     "IT'S FINALLY HERE | Grand Theft Auto 6 - Part 1", "Here we GO! | Grand Theft Auto 6 (Pt. 1)"):
            self.assertEqual(self.title(text)[0], "Q23648408", text)

    def test_a_segment_that_is_only_numbers_and_dividing_words_names_nothing(self):
        text = "Playing Telltale's The Walking Dead: Season Two For The First Time!! (Chapter 5) FINALE"
        self.assertIsNone(self.title(text)[0])

    def test_a_game_far_from_any_release_is_not_hooked(self):
        # Marz's 2026 Ocarina of Time *Remake* playthrough; the Remake has no English label yet.
        text = "I LOVED this game | The Legend of Zelda: Ocarina of Time (ENDING)  | Live"
        self.assertIsNone(self.title(text, "2026-11-19")[0])
        self.assertEqual(self.title(text, "2012-03-01")[0], "Q213911")   # within 3 years of the 3DS release

    def test_two_segments_naming_games_ask_vic(self):
        self.assertIsNone(self.title("Grand Theft Auto VI | The Legend of Zelda: Ocarina of Time")[0])

    def test_only_playthroughs_use_the_hook_rule(self):
        game = f.match_title("UTTER CHAOS | Grand Theft Auto VI", self.index, set(), "reviewer", [], "2026-11-25",
                             self.GAMES)[0]
        self.assertIsNone(game)

    def test_a_short_one_word_tag_needs_a_well_known_game(self):
        squeezed = f.tag_index(self.index)
        self.assertEqual(f.games_from_tags(["skip"], squeezed, set()), set())
        self.assertEqual(f.games_from_tags(["skip"], squeezed, {"Q10"}), {"Q10"})
        self.assertEqual(f.games_from_tags(["#GrandTheftAutoVI"], squeezed, set()), {"Q23648408"})

    def test_second_feeds_are_recognised_including_the_vertical_stream(self):
        self.assertTrue(f.ALT_FEED.search("The Game Awards 2024: Official ASL Livestream - Live, Thursday, December 12"))
        self.assertTrue(f.ALT_FEED.search("The Game Awards 2024: Official Descriptive Audio Livestream"))
        self.assertTrue(f.ALT_FEED.search("Trailer (Audio Described)"))
        # Vic, 10 Dec 2026: only the normal stream of a show, so the vertical one goes too (real title).
        self.assertTrue(f.ALT_FEED.search("The Game Awards 2024: Official Vertical Livestream"))
        self.assertFalse(f.ALT_FEED.search("🔴 The Game Awards 2024: Official 4K Livestream - The Witcher 4, Snoop Dogg, Twenty One Pilots"))
        self.assertFalse(f.ALT_FEED.search("Vertical Slice | Hades II Developer Diary"))   # not a stream
        self.assertFalse(f.ALT_FEED.search("Haslam's last stand | Basel"))      # no whole-word match

    def test_recheck_drops_second_feeds_once(self):
        pool = {"asl": {"match": "awards", "kind": "awards", "first_seen": "2026-12-10"},
                "main": {"match": "awards", "kind": "awards", "first_seen": "2026-12-10"},
                "old": {"match": "exact", "game": "Q1", "first_seen": "2026-01-01", "feed_rule": f.FEED_RULE}}
        api = fake_api(videos={"asl": {"title": "The Game Awards 2024: Official ASL Livestream"},
                               "main": {"title": "The Game Awards 2024: Official Livestream"}})
        lines = f.recheck_alt_feeds(pool, api)
        self.assertNotIn("asl", pool)
        self.assertEqual(pool["main"]["feed_rule"], f.FEED_RULE)
        self.assertEqual(lines, ["Second feeds: 2 kept videos checked, 1 sign-language or audio-described dropped."])

    def test_award_shows_are_shape_checked_first(self):
        pool = {"old": {"match": "exact", "first_seen": "2020-01-01"},
                "show": {"match": "awards", "kind": "awards", "first_seen": "2026-12-10"}}
        seen = []
        f.check_shapes(pool, dt.date(2026, 12, 10), api=object(), limit=1,
                       shapes=lambda videos, api: (seen.extend(videos), {v: (640, 360) for v in videos})[1])
        self.assertEqual(seen[0], "show")                       # batches of 50; the order is the point

    def test_merge_carries_the_feed_marker(self):
        self.assertIn('"feed_rule"', Path(f.__file__).read_text(encoding="utf-8").split("def merge", 1)[1][:2000])


class VideoShapeTests(unittest.TestCase):
    """C175 (Vic, 9 Dec 2026): drop vertical videos, whether or not YouTube calls them Shorts.

    The Shorts flag only ever answered "is this a registered Short", so a tall upload that is not one
    reached DropSlate — the Nemesis Lacroix review in Vic's screenshot of 9 Dec. videos.list with
    part=player and a maxWidth returns the player sized to the video's own shape, so the numbers it
    sends back are the answer. Vic's rule: taller than wide and nothing else, so a square or a 4:3
    upload is never caught by mistake."""

    def shape_api(self, sizes, fail=False):
        calls = []

        def api(endpoint, params):
            calls.append((endpoint, dict(params)))
            if fail:
                raise f.Transient("API answered with an error")
            self.assertEqual(endpoint, "videos")
            self.assertEqual(params["part"], "player")
            ids = params["id"].split(",")
            self.assertLessEqual(len(ids), f.SHAPE_BATCH)
            return {"items": [{"id": v, "player": {"embedWidth": w, "embedHeight": h}}
                              for v in ids if (size := sizes.get(v)) for w, h in [size]]}
        api.calls = calls
        return api

    def test_taller_than_wide_is_vertical_and_nothing_else_is(self):
        pool = {"vid00000001": {"first_seen": "2026-12-01"}, "vid00000002": {"first_seen": "2026-12-02"},
                "vid00000003": {"first_seen": "2026-12-03"}, "vid00000004": {"first_seen": "2026-12-04"}}
        api = self.shape_api({"vid00000001": (640, 1138), "vid00000002": (640, 360), "vid00000003": (640, 640), "vid00000004": (640, 480)})
        lines = f.check_shapes(pool, dt.date(2026, 12, 9), api)
        self.assertTrue(pool["vid00000001"]["vertical"])   # 9:16, the one to drop
        self.assertFalse(pool["vid00000002"]["vertical"])  # 16:9
        self.assertFalse(pool["vid00000003"]["vertical"])  # square stays (Vic, 9 Dec)
        self.assertFalse(pool["vid00000004"]["vertical"])  # 4:3 stays
        for video in pool:
            self.assertEqual(pool[video]["shape_checked"], "2026-12-09")
        self.assertIn("Shapes check: 4 checked, 1 are taller than wide (4 were unmarked).", lines)

    def test_one_call_per_fifty_and_only_the_unmarked_oldest_first(self):
        pool = {f"vid{n:08d}": {"first_seen": f"2026-11-{n % 28 + 1:02d}"} for n in range(120)}
        pool["vid00000000"]["vertical"] = True                 # already answered: never asked again
        api = self.shape_api({v: (640, 360) for v in pool})
        f.check_shapes(pool, dt.date(2026, 12, 9), api)
        self.assertEqual(len(api.calls), 3)             # 119 unmarked over batches of 50
        asked = [v for call in api.calls for v in call[1]["id"].split(",")]
        self.assertNotIn("vid00000000", asked)
        self.assertEqual(len(asked), 119)
        self.assertEqual(asked, sorted(asked, key=lambda v: (pool[v].get("first_seen", ""), v)))

    def test_no_answer_leaves_it_unmarked_for_the_next_run_and_never_stops_the_run(self):
        pool = {"vid00000001": {"first_seen": "2026-12-01"}, "vid00000002": {"first_seen": "2026-12-02"}}
        lines = f.check_shapes(pool, dt.date(2026, 12, 9), self.shape_api({"vid00000001": (640, 360)}))
        self.assertFalse(pool["vid00000001"]["vertical"])
        self.assertNotIn("vertical", pool["vid00000002"])         # the API did not return it: asked again later
        self.assertTrue(any(line.startswith("Warning: 1 shape checks got no answer") for line in lines))
        # A whole call failing warns and leaves everything unmarked (L30).
        pool = {"vid00000001": {"first_seen": "2026-12-01"}}
        lines = f.check_shapes(pool, dt.date(2026, 12, 9), self.shape_api({}, fail=True))
        self.assertNotIn("vertical", pool["vid00000001"])
        self.assertTrue(any(line.startswith("Warning:") for line in lines))
        # Without a key the step is skipped, like every other API step here.
        lines = f.check_shapes(pool, dt.date(2026, 12, 9), None)
        self.assertNotIn("vertical", pool["vid00000001"])
        self.assertIn("Shapes: not checked (no YOUTUBE_API_KEY); videos keep the marks they had.", lines)

    def test_a_size_that_is_not_a_number_is_no_answer_rather_than_a_guess(self):
        calls = []

        def api(endpoint, params):
            calls.append(params)
            return {"items": [{"id": "vid00000001", "player": {"embedWidth": "640", "embedHeight": "1138"}},
                              {"id": "vid00000002", "player": {"embedWidth": None, "embedHeight": 360}},
                              {"id": "vid00000003", "player": {}},
                              {"id": "vid00000004", "player": {"embedWidth": 0, "embedHeight": 0}}]}
        pool = {f"vid{n:08d}": {"first_seen": "2026-12-01"} for n in range(1, 5)}
        f.check_shapes(pool, dt.date(2026, 12, 9), api)
        self.assertTrue(pool["vid00000001"]["vertical"])   # strings are accepted
        for n in range(2, 5):
            self.assertNotIn("vertical", pool[f"vid{n:08d}"])  # anything else is asked again, never guessed


class ReviewPatternGuard(unittest.TestCase):
    """C175: NOT_A_REVIEW applies whatever decided an upload is a reviewer's.

    It used to be checked only where the channel had no `title_pattern`, so gameranx's "before you buy"
    and Girlfriend Reviews' "." — which matches every title — let "year in review" and "review in
    progress" through as reviews."""

    def test_a_pattern_no_longer_skips_the_guard(self):
        for pattern in (None, re.compile("review", re.I), re.compile(".")):
            self.assertIsNone(f.classify("reviewer", "Our year in review", pattern), pattern)
            self.assertIsNone(f.classify("reviewer", "Review in progress: Mika", pattern), pattern)
        self.assertEqual(f.classify("reviewer", "Mika review", re.compile("review", re.I)), "review")
        self.assertEqual(f.classify("reviewer", "Mika review", None), "review")
        # gameranx keeps working: "Before You Buy" holds no review word for the guard to catch.
        self.assertEqual(f.classify("reviewer", "Before You Buy - Mika", re.compile("before you buy", re.I)), "review")

    def test_nemesis_reviews_stop_being_playthroughs(self):
        channel = [c for c in f.read_channels() if c.get("handle") == "nemesislacroix"][0]
        self.assertEqual(f.choose_role(channel, "Review - Mika and The Witch's Mountain"), ("reviewer", "review"))
        self.assertEqual(f.choose_role(channel, "Mika and the Witch's Mountain part 3"), ("playthrough", "playthrough"))
        self.assertIsNone(f.choose_role(channel, "Year in review 2026"))


class AbbreviationTests(unittest.TestCase):
    """C169 (Vic, 8 Dec 2026): hand-kept abbreviations the index cannot derive from any label.

    Measured against the real catalogue on 9 Dec 2026: of 30 common abbreviations, 14 already resolve
    through an existing alias (FNAF, MGS, BOTW, TOTK, RDR2, FF7 …) and **16 do not** — GTA, OoT, TLOU,
    BG3, MK1 and the rest. The ones people abbreviate are also the ambiguous ones, which is why a value
    may be a Q-id and not only a label: "Ocarina of Time" names 2 games, "Resident Evil 4" names 4 and
    "God of War" names 8."""

    GAMES = {
        "Q1": {"labels": {"en": "Grand Theft Auto V"}},
        "Q2": {"labels": {"en": "The Legend of Zelda: Ocarina of Time"}},
        "Q3": {"labels": {"en": "The Legend of Zelda: Ocarina of Time"}},   # the remake, same label
        "Q4": {"labels": {"en": "Baldur's Gate 3"}},
        "Q5": {"labels": {"en": "Hades"}, "is_game": False},
    }

    def index(self, abbreviations):
        warn: list[str] = []
        return f.build_index(self.GAMES, abbreviations, warn), warn

    def test_a_label_that_names_one_game_becomes_a_key(self):
        index, warn = self.index({"GTA": "Grand Theft Auto V"})
        self.assertEqual(index["gta"], {"Q1"})
        self.assertEqual(warn, [])

    def test_a_q_id_says_which_game_when_the_label_cannot(self):
        index, warn = self.index({"OoT": "Q2"})
        self.assertEqual(index["oot"], {"Q2"})
        self.assertEqual(warn, [])
        # The same abbreviation by label is refused, because the label names two games.
        index, warn = self.index({"OoT": "The Legend of Zelda: Ocarina of Time"})
        self.assertNotIn("oot", index)
        self.assertTrue(any("2 games answer to" in line and "give a Q-id" in line for line in warn), warn)

    def test_a_q_id_may_take_a_key_another_name_derived_and_always_says_so(self):
        plain = f.build_index(self.GAMES)
        self.assertEqual(plain["baldurs gate 3"], {"Q4"})
        index, warn = self.index({"Baldurs Gate 3": "Q1"})      # deliberately pointed elsewhere
        self.assertEqual(index["baldurs gate 3"], {"Q1"})
        self.assertTrue(any("now names Q1 alone" in line for line in warn), warn)
        # A label never takes a key that already names something else.
        index, warn = self.index({"Baldurs Gate 3": "Grand Theft Auto V"})
        self.assertEqual(index["baldurs gate 3"], {"Q4"})
        self.assertTrue(any("already answers to" in line for line in warn), warn)

    def test_everything_that_cannot_be_used_warns_and_is_skipped(self):
        index, warn = self.index({
            "ER": "Q1",                       # two characters: under the floor, on purpose
            "ZZZ": "Q999",                    # not in the catalogue
            "YYY": "Q5",                      # in the catalogue but is_game False
            "XXX": "No Such Game",            # no label matches
            "WWW": 7,                         # not a string
        })
        for key in ("er", "zzz", "yyy", "xxx", "www"):
            self.assertNotIn(key, index, key)
        self.assertEqual(len(warn), 5, warn)
        self.assertTrue(any("under 3 characters" in line for line in warn), warn)
        self.assertTrue(any("not a game in the catalogue" in line for line in warn), warn)
        self.assertTrue(any("in no catalogue label" in line for line in warn), warn)
        self.assertTrue(any("not two strings" in line for line in warn), warn)

    def test_no_file_means_exactly_the_index_there_was_before(self):
        self.assertEqual(f.build_index(self.GAMES), self.index({})[0])
        self.assertEqual(f.build_index(self.GAMES), self.index(None)[0])

    def test_the_shipped_file_is_well_formed_and_every_entry_is_used(self):
        rows = json.loads((f.FOLDER / "abbreviations.json").read_text(encoding="utf-8"))
        self.assertEqual(rows["format"], 1)
        entries = rows["abbreviations"]
        self.assertTrue(entries)
        for short, value in entries.items():
            self.assertIsInstance(short, str)
            self.assertIsInstance(value, str)
            self.assertGreaterEqual(len(f.fold(short)), f.ABBREVIATION_FLOOR, short)
            self.assertTrue(value.strip(), short)
class NotAGameTests(unittest.TestCase):
    """C170 (Vic, 8 Dec 2026): Vic's verdict that a video names no game in this catalogue.

    The verdict has two traps in merge(), both found by reading the code rather than by running it: a
    stored verdict would be overwritten by the next run's fresh `unsure`, and then dropped by the
    UNSURE_DAYS sweep, because both tested `match in STRONG`. KEEP covers both while NOT_A_GAME stays
    out of STRONG, which means "matches DropSlate may show"."""

    def entry(self, **extra):
        return {"channel": GAB, "role": "playthrough", "kind": "playthrough", "match": "unsure",
                "published": "2026-12-01", "first_seen": "2026-12-01", **extra}

    def test_the_verdict_is_never_a_match_dropslate_may_show(self):
        self.assertNotIn(f.NOT_A_GAME, f.STRONG)
        self.assertIn(f.NOT_A_GAME, f.KEEP)
        for match in f.STRONG:
            self.assertIn(match, f.KEEP)

    def test_only_a_waiting_video_takes_the_verdict(self):
        pool = {"gab00000001": self.entry(why="no_name", candidates=["Q1"]),
                "gab00000002": self.entry(match="exact", game="Q1"),
                "gab00000003": self.entry(match=f.NOT_A_GAME)}
        lines = f.apply_not_a_game(pool, ["gab00000001", "gab00000002", "gab00000003", "gab00000009"])
        self.assertEqual(pool["gab00000001"]["match"], f.NOT_A_GAME)
        # The reason and the candidate list were about being unsure; the verdict settles it.
        self.assertNotIn("why", pool["gab00000001"])
        self.assertNotIn("candidates", pool["gab00000001"])
        # A video that has since matched is left alone and reported, because the match is the newer fact.
        self.assertEqual(pool["gab00000002"]["match"], "exact")
        self.assertTrue(any("have since matched a game" in line for line in lines), lines)
        # An id the pool no longer holds is not an error.
        self.assertIn("Not a game: 2 videos held as Vic's verdict (4 on the list).", lines)

    def test_the_verdict_survives_a_fresh_unsure_and_the_unsure_sweep(self):
        today = dt.date(2026, 12, 9)
        stored = {"gab00000001": self.entry(match=f.NOT_A_GAME, first_seen="2026-01-01")}
        # A later run sees the same video again and calls it unsure, as it always will.
        pool = f.merge(stored, {"gab00000001": self.entry()}, today)
        self.assertEqual(pool["gab00000001"]["match"], f.NOT_A_GAME, "not overwritten by a fresh unsure")
        # And first_seen is far older than UNSURE_DAYS, which drops a plain unsure.
        self.assertIn("gab00000001", pool, "not dropped by the UNSURE_DAYS sweep")
        plain = f.merge({"gab00000002": self.entry(first_seen="2026-01-01")}, {}, today)
        self.assertNotIn("gab00000002", plain, "a plain unsure of the same age still leaves")

    def test_the_three_public_checks_stop_spending_time_on_it(self):
        pool = {"gab00000001": self.entry(match=f.NOT_A_GAME),
                "gab00000002": self.entry()}
        asked = []
        f.check_shorts(pool, dt.date(2026, 12, 9), status=lambda v: asked.append(("short", v)) or False)
        f.check_playable(pool, dt.date(2026, 12, 9), status=lambda v: asked.append(("playable", v)) or 200)
        f.check_shapes(pool, dt.date(2026, 12, 9), lambda endpoint, params: (
            asked.extend(("shape", v) for v in params["id"].split(",")) or {"items": []}))
        self.assertTrue(asked, "the ordinary video is still checked")
        self.assertFalse([a for a in asked if a[1] == "gab00000001"], asked)

    def test_a_broken_or_missing_list_costs_only_the_verdicts(self):
        pool = {"gab00000001": self.entry()}
        self.assertTrue(any(line.startswith("Warning:") for line in f.apply_not_a_game(pool, "nope")))
        self.assertEqual(pool["gab00000001"]["match"], "unsure")
        lines = f.apply_not_a_game(pool, ["not an id", 7, "gab00000001"])
        self.assertEqual(pool["gab00000001"]["match"], f.NOT_A_GAME)
        self.assertTrue(any("are not video ids" in line for line in lines), lines)

    def test_the_shipped_file_is_well_formed(self):
        rows = json.loads((f.FOLDER / "not-a-game.json").read_text(encoding="utf-8"))
        self.assertEqual(rows["format"], 1)
        self.assertIsInstance(rows["videos"], list)
        for video in rows["videos"]:
            self.assertRegex(video, f.VIDEO_ID)


class PlaylistOwnerNameTests(unittest.TestCase):
    """C183 (Vic, 9 Dec 2026): a playlist's own channel tag is not part of the game's name. Measured on six
    channels' playlist pages: AGirlAndAGame ends every title with "| AGirlAndAGame", so ~20 single-game
    playlists, her current one among them, were refused as extra words and their parts never arrived."""

    def test_the_channels_own_name_is_left_out(self):
        self.assertEqual(f.playlist_match_title("Clair Obscur: Expedition 33 | AGirlAndAGame", ["AGirlAndAGame"]),
                         "Clair Obscur: Expedition 33")
        self.assertEqual(f.playlist_match_title("God Of War Ragnarok [CoryxKenshin]", ["CoryxKenshin"]),
                         "God Of War Ragnarok")
        self.assertEqual(f.playlist_match_title("Sifu | CoryxKenshin Gameplay", ["CoryxKenshin", "coryxkenshin"]), "Sifu")
        self.assertEqual(f.playlist_match_title("Doom | Gab Smolders", ["Gab Smolders"]), "Doom")

    def test_a_game_that_starts_with_the_channels_name_is_never_touched(self):
        self.assertEqual(f.playlist_match_title("Hollow Knight", ["Hollow"]), "Hollow Knight")
        self.assertEqual(f.playlist_match_title("Hollow Knight | Hollow", ["Hollow"]), "Hollow Knight")

    def test_a_year_stays_because_it_can_name_the_version(self):
        # "Modern Warfare 2 (2022)" with the year dropped matched the 2009 game.
        self.assertIn("2022", f.playlist_match_title("Modern Warfare 2 (2022)", ["Hollow"]))

    def test_nothing_left_means_the_title_as_it_was_and_no_owner_means_no_change(self):
        self.assertEqual(f.playlist_match_title("AGirlAndAGame", ["AGirlAndAGame"]), "AGirlAndAGame")
        self.assertEqual(f.playlist_match_title("Dispatch | AGirlAndAGame", None), "Dispatch | AGirlAndAGame")


class FastKindsFirst(unittest.TestCase):
    """C199 (Vic, 9 Dec 2026): news, trailers and award shows are never slowed down by a backlog."""

    def test_new_trailers_and_news_are_checked_before_a_newer_backlog_of_parts(self):
        pool = {f"part{n:07d}": {"kind": "playthrough", "published": "2026-12-09", "match": "playlist"} for n in range(5)}
        pool["trail000001"] = {"kind": "trailer", "published": "2026-12-01", "match": "exact"}
        pool["news0000001"] = {"kind": "news", "published": "2026-11-30", "match": "news"}
        asked = []

        def status(video, **_):
            asked.append(video)
            return 200
        f.check_playable(pool, dt.date(2026, 12, 9), status=status, limit=2)
        self.assertEqual(asked, ["trail000001", "news0000001"])

    def test_the_fast_kinds_are_the_ones_vic_named(self):
        # C226 (10 Dec 2026): showcases are shows too, so they jump the queue with awards.
        self.assertEqual(set(f.FAST_KINDS), {"news", "trailer", "awards", "showcase"})


class ChecksKeepUp(unittest.TestCase):
    """C199: the two checks move in step and in the same order, inside the job's time limit."""

    def test_playable_and_shorts_caps_match_and_fit_the_job_limit(self):
        self.assertEqual(f.CHECK_PER_RUN, f.SHORTS_PER_RUN)
        text = (Path(f.__file__).resolve().parents[1] / ".github/workflows/youtube-feeds.yml").read_text(encoding="utf-8")
        limit = int(re.search(r"timeout-minutes: (\d+)", text).group(1))
        # ~0.5 s a check, two checks a video, plus up to 14 min measured for everything else.
        self.assertLess((f.CHECK_PER_RUN * 2 * 0.5) / 60 + 14, limit - 10)
        self.assertLessEqual(limit, 120)       # never near the 3-hour gap between runs

    def test_shorts_are_asked_in_the_playable_order(self):
        pool = {"old00000001": {"kind": "playthrough", "published": "2020-01-01", "first_seen": "2026-12-01"},
                "news0000001": {"kind": "news", "published": "2026-12-09", "first_seen": "2026-12-09"}}
        asked = []
        f.check_shorts(pool, dt.date(2026, 12, 9), status=lambda v, **_: asked.append(v) or False, limit=1)
        self.assertEqual(asked, ["news0000001"])

class SeriesFillerTests(unittest.TestCase):
    """C216 (Vic, 10 Dec 2026): Nemesis Lacroix's Marvel Rivals card held The Devil in Me parts, because
    "Stream Replay #N" was read as the series name of both."""
    CHANNEL = "UC-2rqtDXf3rPG_S8AqvWhCA"

    def test_format_words_never_name_a_series(self):
        key = lambda title: f.series_key(self.CHANNEL, title)  # noqa: E731
        self.assertNotEqual(key("Marvel Rivals - Stream Replay #1"),
                            key("The Dark Pictures Anthology: The Devil In Me (Stream Replay #1)"))
        self.assertEqual(key("Marvel Rivals - Stream Replay #1"), key("Marvel Rivals - Part 7"))
        self.assertEqual(key("Silent Hill f Blind Playthrough Part 2"), key("Silent Hill f - Part 3"))
        self.assertEqual(key("THIS GAME IS TERRIFYING | Silent Hill f - Part 3"), key("Silent Hill f - Part 3"))
        self.assertIsNone(key("Stream Replay #4"))
        self.assertIsNone(key("Live #3"))
        # A game whose name ends in a common word keeps it: only format words are trailing filler.
        self.assertNotEqual(key("A Hat in Time - Part 1"), key("A Hat in - Part 1"))

    def test_rekey_moves_wrong_series_parts_back_to_waiting_once(self):
        wrong = f.series_key(self.CHANNEL, "Stream Replay #9")  # what the old rule gave both: any shared key
        old_key = "6a09eeb36c39"
        pool = {
            "devil0000001": {"channel": self.CHANNEL, "kind": "playthrough", "match": "series", "game": "Q125175413",
                             "series": old_key, "part": 1, "first_seen": "2026-12-01", "tags_checked": "2026-12-02",
                             "title_rule": f.TITLE_RULE},
            "rivals000001": {"channel": self.CHANNEL, "kind": "playthrough", "match": "playlist", "game": "Q125175413",
                             "series": old_key, "part": 1, "first_seen": "2026-12-01"},
            "gone00000001": {"channel": self.CHANNEL, "kind": "playthrough", "match": "unsure", "series": old_key,
                             "first_seen": "2026-12-01"},
            "trailer00001": {"channel": self.CHANNEL, "kind": "trailer", "match": "exact", "game": "Q1",
                             "first_seen": "2026-12-01"},
        }
        titles = {"devil0000001": "The Dark Pictures Anthology: The Devil In Me (Stream Replay #1)",
                  "rivals000001": "Marvel Rivals - Stream Replay #1"}
        calls = []

        def api(resource, params):
            calls.append(params["id"])
            return {"items": [{"id": v, "snippet": {"title": titles[v]}} for v in params["id"].split(",") if v in titles]}
        lines = f.rekey_series(pool, api)
        self.assertIsNone(wrong)
        devil, rivals = pool["devil0000001"], pool["rivals000001"]
        self.assertEqual(devil["match"], "unsure")
        self.assertNotIn("game", devil)
        self.assertNotIn("tags_checked", devil)          # asked again by match_by_tags in the same run
        self.assertNotIn("title_rule", devil)
        self.assertNotEqual(devil["series"], rivals["series"])
        self.assertEqual((rivals["match"], rivals["game"]), ("playlist", "Q125175413"))
        self.assertEqual(pool["gone00000001"]["series"], old_key)   # no title to read: left as it was
        self.assertNotIn("series_rule", pool["trailer00001"])
        self.assertIn("1 put back to waiting", lines[0])
        # Once per video: a second run asks nothing.
        self.assertEqual(f.rekey_series(pool, api), [])
        self.assertEqual(len(calls), 1)
        # follow_series can no longer give the Devil in Me part Marvel Rivals.
        f.follow_series(pool)
        self.assertEqual(pool["devil0000001"]["match"], "unsure")

    def test_a_failed_call_defers(self):
        pool = {"v0000000001": {"channel": self.CHANNEL, "kind": "playthrough", "match": "unsure", "first_seen": "x"}}

        def broken(resource, params):
            raise OSError("offline")
        self.assertIn("stopped", f.rekey_series(pool, broken)[0])
        self.assertNotIn("series_rule", pool["v0000000001"])

    def test_merge_carries_the_marker(self):
        stored = {"v0000000001": {"match": "unsure", "first_seen": "2026-12-01", "series_rule": f.SERIES_RULE}}
        fresh = {"v0000000001": {"match": "unsure", "first_seen": "2026-12-10", "published": "2026-12-01"}}
        self.assertEqual(f.merge(stored, fresh, f.dt.date(2026, 12, 10))["v0000000001"]["series_rule"], f.SERIES_RULE)


class IgnTrailerTests(unittest.TestCase):
    def trailer(self, **changes):
        return dict({"role": "ign", "kind": "trailer", "match": "exact", "game": "Q1"}, **changes)

    def test_existing_and_new_matches(self):
        pool = {"film": self.trailer(), "animation": self.trailer(), "tv": self.trailer(),
                "game": self.trailer(), "family": self.trailer(match="tags"),
                "named": self.trailer(match="tags"), "manual": self.trailer(assigned="vic"),
                "review": self.trailer(kind="review"), "studio": self.trailer(role="official")}
        examples = {"film": ("1", "Family - Official Trailer"), "tv": ("24", "Family - Trailer"),
                    "animation": ("20", "Family - Animated Trailer"),
                    "game": ("24", "Family - Gameplay Trailer"),
                    "family": ("20", "Other - Trailer"), "named": ("20", "Family - Official Trailer")}

        def api(endpoint, params):
            self.assertEqual(set(params["id"].split(",")), set(examples))
            return {"items": [{"id": vid, "snippet": {"categoryId": cat, "title": title}}
                              for vid, (cat, title) in examples.items()]}

        f.screen_ign(pool, {"family": self.trailer(match="tags")}, api, {"family": {"Q1"}})
        for vid, entry in pool.items():
            if vid in ("film", "family", "tv"):
                self.assertEqual(entry["match"], "unsure")
                self.assertNotIn("game", entry)
            else:
                self.assertEqual(entry["game"], "Q1")
        merged = f.merge(pool, {"film": self.trailer()}, NOW.date())
        f.screen_ign(merged, pool, self.fail, {})
        self.assertEqual(merged["film"]["match"], "unsure")

    def test_outage_and_retry(self):
        pool = {"old": self.trailer(), "new": self.trailer()}

        def outage(*args):
            raise f.Transient("unavailable")

        f.screen_ign(pool, {"old": self.trailer()}, outage, {})
        self.assertEqual(pool["old"]["match"], "exact")
        self.assertEqual(pool["new"]["match"], "unsure")
        f.screen_ign(pool, {}, lambda *_: {"items": [
            {"id": vid, "snippet": {"categoryId": "20", "title": "Family - Trailer"}} for vid in pool]}, {})
        self.assertEqual(pool["new"]["game"], "Q1")
        self.assertNotIn("ign_pending", pool["new"])


if __name__ == "__main__":
    unittest.main()


class EventNamedGames(unittest.TestCase):
    """Vic, 10 Dec 2026: Q126696958 is a real 2024 game called "The Game Awards"; ceremony videos are never it."""

    def test_videos_held_for_an_event_named_game_go_back_to_waiting(self):
        pool = {
            "aaaaaaaaaaa": {"game": "Q126696958", "match": "playlist", "kind": "playthrough", "candidates": ["x"]},
            "bbbbbbbbbbb": {"game": "Q126696958", "match": "exact", "kind": "spoiler_trailer"},
            "ccccccccccc": {"game": "Q1", "match": "exact", "kind": "trailer"},
            "ddddddddddd": {"match": "not_a_game"},
        }
        self.assertEqual(f.release_event_named(pool), 2)
        self.assertEqual(pool["aaaaaaaaaaa"], {"match": "unsure", "kind": "playthrough"})
        self.assertEqual(pool["bbbbbbbbbbb"]["match"], "unsure")
        self.assertEqual(pool["ccccccccccc"]["game"], "Q1")
        self.assertEqual(f.release_event_named(pool), 0, "running again changes nothing")

    def test_main_takes_event_named_games_out_before_the_index_is_built(self):
        source = (Path(__file__).resolve().parents[1] / "scripts" / "fetch_youtube_feeds.py").read_text(encoding="utf-8")
        main = source[source.index("def main("):]
        self.assertLess(main.index("for qid in NAMED_AFTER_AN_EVENT"), main.index("build_index(games"))
        self.assertIn("Q126696958", f.NAMED_AFTER_AN_EVENT)
        games = {"Q126696958": {"labels": {"en": "The Game Awards"}}, "Q2": {"labels": {"en": "Other Game"}}}
        for qid in f.NAMED_AFTER_AN_EVENT:
            games.pop(qid, None)
        self.assertNotIn("the game awards", f.build_index(games))


class ShowsAndPlatforms(unittest.TestCase):
    """C225/C226/C228/C231 (Vic, 10 Dec 2026). Every title below is a real one, read on 10 Dec 2026 from the
    channels' own Live tabs (L280: anchored patterns are tested with real titles, decorations included)."""

    TGA = "UCqDS7KWjAPKv-7ZSlro9OiQ"
    GR = "UCk2ipH2l8RvLG0dr-rsBiZw"

    def channels(self):
        return {c.get("id"): c for c in f.read_channels()}

    def test_the_game_awards_channel_keeps_the_ceremony_and_summer_game_fest_and_nothing_else(self):
        tga = self.channels()[self.TGA]
        keep = {
            "THE GAME AWARDS 2026: Official 4K60 Livestream (TODAY - 7:30p ET/4:30p PT/12:30a GMT)": ("awards", "The Game Awards"),
            "🔴 The Game Awards 2024: Official 4K Livestream - The Witcher 4, Snoop Dogg": ("awards", "The Game Awards"),
            "SUMMER GAME FEST 2026: Official 4K60FPS Livestream, (Resident Evil Veronica, FINAL FANTASY": ("showcase", "Summer Game Fest"),
        }
        for title, (kind, show) in keep.items():
            self.assertEqual(f.choose_role(tga, title), (kind, kind), title)
            entry = f.sort_video({"id": "x" * 11, "title": title, "published": "2026-06-05"}, tga, INDEX, KNOWN, GAMES, "2026-12-10")
            self.assertEqual((entry["kind"], entry["match"], entry["show"]), (kind, kind, show), title)
            self.assertNotIn("game", entry)
        for title in ("#TheGameAwards: 2026 Official Vertical Livestream", "Descriptive Audio Feed - The Game Awards 2026",
                      "Official ASL Feed: The Game Awards 2026", "THE GAME AWARDS: 2026 Nominee Reveal! (Game of the Year)",
                      "SUMMER GAME FEST 2026: Vertical Live Feed (9x16 Aspect)", "SUMMER GAME FEST 2026: Mandarin Live Stream",
                      "SUMMER GAME FEST 2026: ASL Livestream (Live Today)",
                      "SUMMER GAME FEST: XBOX Games Showcase 2026 (4K60FPS) - Live Now!",
                      "🔴 gamescom Opening Night Live 2026 ONL Official Feed (Final Fantasy VII Revelation, The W"):
            entry = f.sort_video({"id": "y" * 11, "title": title, "published": "2026-06-05"}, tga, INDEX, KNOWN, GAMES, "2026-12-10")
            self.assertIsNone(entry, title)

    def test_golden_joysticks_come_from_gamesradar_with_their_own_name(self):
        gr = self.channels()[self.GR]
        self.assertEqual((gr["role"], gr["show"], gr["time_zone"]), ("awards", "Golden Joystick Awards", "Europe/London"))
        for title in ("Golden Joystick Awards 2026", "The Golden Joystick Awards 2020 - LiveStream",
                      "Golden Joystick Awards 2019 - full show", "Golden Joystick Awards 2016 - Livestream"):
            entry = f.sort_video({"id": "g" * 11, "title": title, "published": "2026-11-11"}, gr, INDEX, KNOWN, GAMES, "2026-12-10")
            self.assertEqual((entry["kind"], entry["show"]), ("awards", "Golden Joystick Awards"), title)
        for title in ("Golden Joystick Awards 2026 nominees revealed", "Golden Joystick Awards 2026 winners: every award",
                      "The Witcher 4 trailer"):
            self.assertIsNone(f.sort_video({"id": "h" * 11, "title": title, "published": "2026-11-11"}, gr,
                                           INDEX, KNOWN, GAMES, "2026-12-10"), title)

    def test_platform_channels_give_trailers_via_their_name_and_are_never_backfilled(self):
        rows = {c["handle"]: c for c in f.read_channels() if c.get("role") == f.PLATFORM}
        self.assertEqual(sorted(rows), ["NintendoUK", "PlayStation", "Xbox"])
        self.assertEqual(f.classify(f.PLATFORM, "Hades II - Launch Trailer | PS5 Games"), "trailer")
        self.assertIsNone(f.classify(f.PLATFORM, "State of Play | September 2026"))
        entry = f.sort_video({"id": "p" * 11, "title": "Hades - Launch Trailer", "published": "2026-12-01"},
                             rows["PlayStation"], INDEX, KNOWN, GAMES, "2026-12-10")
        self.assertEqual((entry["kind"], entry["match"], entry["game"], entry["via"]), ("trailer", "exact", "Q1", "PlayStation"))
        # A platform trailer that names no game, or several, is dropped, never queued for Vic.
        self.assertIsNone(f.sort_video({"id": "q" * 11, "title": "Some Unknown Game - Reveal Trailer", "published": "2026-12-01"},
                                       rows["PlayStation"], INDEX, KNOWN, GAMES, "2026-12-10"))
        state = {}
        found, lines = f.refresh_uploads(state, list(rows.values()), api=None, index=INDEX, known=KNOWN, games=GAMES,
                                         today="2026-12-10")
        self.assertEqual(found, {})
        self.assertEqual(state, {}, "platform channels are read from their feed only")

    def test_c242_the_game_awards_premiere_trailers_are_a_fallback_named_after_the_show(self):
        """C242 (Vic, 11 Dec 2026). Titles in the shape the channel used on 10-11 Dec 2026 (read via oEmbed)."""
        tga = self.channels()[self.TGA]
        entry = f.sort_video({"id": "t" * 11, "title": "Hades II World Premiere Trailer from The Game Awards 2026",
                              "published": "2026-12-11"}, tga, INDEX, KNOWN, GAMES, "2026-12-11")
        self.assertEqual((entry["kind"], entry["match"], entry["game"], entry["via"], entry["role"]),
                         ("trailer", "exact", "Q2", "The Game Awards", f.PLATFORM))
        # A premiere for a game we do not hold yet is dropped, never queued for Vic (the C228 rule).
        for title in ("C2135 World Premiere Trailer from The Game Awards 2026",
                      "Street Fighter 6 with Tifa World Premiere Trailer from The Game Awards 2026"):
            self.assertIsNone(f.sort_video({"id": "u" * 11, "title": title, "published": "2026-12-11"},
                                           tga, INDEX, KNOWN, GAMES, "2026-12-11"), title)
        # The ceremony is still the ceremony, and nothing else on the channel is kept.
        self.assertEqual(f.choose_role(tga, "THE GAME AWARDS 2026: Official 4K60 Livestream (TODAY - 7:30p ET/4:30p PT/12:30a GMT)"),
                         ("awards", "awards"))
        self.assertIsNone(f.choose_role(tga, "THE GAME AWARDS: 2026 Nominee Reveal! (Game of the Year)"))
        self.assertEqual(f.AWARDS_UPLOADS_RULE, 2, "the channel walks its uploads once more to read last night's premieres")

    def test_the_main_stream_list_is_valid_and_every_row_is_kept_with_its_show_and_day(self):
        rows = f.read_main_streams()
        ids = [r["id"] for r in rows]
        self.assertEqual(len(ids), len(set(ids)))
        tga_years = sorted(r["held"][:4] for r in rows if r["show"] == "The Game Awards")
        self.assertEqual(tga_years, [str(y) for y in range(2014, 2027)], "one main stream for every TGA year")
        self.assertIn("LfnUQ-qKsdQ", ids)
        for copy in ("eqOVJw4Hi6A", "UFONsXYNzKA", "oHdX5pxrWYU", "JwnIia1VOjw", "rjkrsislSxA"):
            self.assertNotIn(copy, ids, "never an ASL, vertical or audio-described copy")
        pool = {"LfnUQ-qKsdQ": {"match": "awards", "kind": "awards", "channel": self.TGA, "published": "2024-12-12",
                                "first_seen": "2026-12-10", "playable": True, "held_from": "actual"}}
        lines = f.apply_main_streams(pool, rows, "2026-12-10")
        self.assertTrue(lines[0].startswith("Main streams (C231):"))
        self.assertEqual(pool["LfnUQ-qKsdQ"]["show"], "The Game Awards")
        self.assertTrue(pool["LfnUQ-qKsdQ"]["playable"], "an existing check is kept")
        old = pool["KlLvCLP2h84"]
        self.assertEqual((old["kind"], old["match"], old["published"], old["held_from"]), ("awards", "awards", "2014-12-05", "list"))
        self.assertNotIn("playable", old, "a listed video is still oEmbed-checked before DropSlate shows it")
        sgf = pool["QdNmVWXuYec"]
        self.assertEqual((sgf["kind"], sgf["match"], sgf["show"]), ("showcase", "showcase", "Summer Game Fest"))
        # A listed day is final: the ceremony step never asks YouTube again.
        self.assertEqual(f.date_ceremonies({"KlLvCLP2h84": old}, dt.date(2026, 12, 10), api=None, zones={}), [])
        # And a listed entry survives the next merge with its show and day.
        merged = f.merge(pool, {"KlLvCLP2h84": {"match": "awards", "kind": "awards", "first_seen": "2026-12-11",
                                               "published": "2014-12-01"}}, dt.date(2026, 12, 11))
        self.assertEqual((merged["KlLvCLP2h84"]["published"], merged["KlLvCLP2h84"]["show"]), ("2014-12-05", "The Game Awards"))


class CategoryAudit(unittest.TestCase):
    def test_external_trailer_review_uses_the_existing_date_request(self):
        calls, lines = [], []
        def api(path, params):
            calls.append(params)
            return {"items": [{"id": "aaaaaaaaaaa", "statistics": {"viewCount": "12"},
                               "snippet": {"title": "Hades II trailer reaction",
                                           "publishedAt": "2026-01-03T02:01:00Z"}}]}
        dates, counts = f.trailer_published(["aaaaaaaaaaa"], api, reviews=lines)
        self.assertEqual(len(calls), 1)
        self.assertEqual(dates["aaaaaaaaaaa"], "2026-01-03T02:01:00Z")
        self.assertEqual(counts["aaaaaaaaaaa"], 12)
        self.assertEqual(lines, ["Category review: aaaaaaaaaaa (Wikidata trailer, response wording)."])


    def test_explicit_responses_and_playthroughs_in_both_directions(self):
        for kind in ("clip", "trailer", "discussion", "playthrough", "review"):
            self.assertTrue(f.category_conflict(kind, "Hades II", "Gameplay walkthrough reaction."))
        self.assertTrue(f.category_conflict("reaction", "Hades II Part 4", ""))
        self.assertIsNone(f.category_conflict("reaction", "Trailer reaction #2", ""))
        self.assertIsNone(f.category_conflict("clip", "Hades II", "Watch my previous trailer reaction"))
        self.assertTrue(f.is_reaction_title("Reacting to Hades II gameplay walkthrough"))
        self.assertFalse(f.is_reaction_title("Hades II Gameplay Walkthrough Part 2", True))

    def test_official_format_conflict_is_reviewed_without_relabelling(self):
        pool = {"a": {"kind": "clip", "role": "official"}}
        def api(*args):
            return {"items": [{"id": "a", "snippet": {"title": "Hades II Official Launch Trailer"}}]}
        f.audit_categories(pool, NOW.date(), api)
        self.assertEqual(pool["a"]["category_review"], "title suggests trailer")
        self.assertEqual(pool["a"]["kind"], "clip")
        merged = f.merge(pool, {"a": {"kind": "clip", "role": "official"}}, NOW.date())
        self.assertEqual(merged["a"]["category_review"], "title suggests trailer")

    def test_partial_results_quota_privacy_and_rotation(self):
        pool = {str(i): {"kind": "clip"} for i in range(60)}
        calls = []
        def api(path, params):
            ids = params["id"].split(",")
            calls.append(len(ids))
            return {"items": [{"id": v, "snippet": {"title": "Private gameplay reaction"}}
                              for v in ids if v != "0"]}
        today = NOW.date()
        lines = f.audit_categories(pool, today, api, limit=51)
        self.assertEqual(calls, [50, 1])
        self.assertNotIn("Private", str(lines) + str(pool))
        self.assertNotIn("category_checked", pool["0"])
        self.assertEqual(pool["1"]["kind"], "clip")
        self.assertIn("category_review", pool["1"])
        f.audit_categories(pool, today, api)
        self.assertEqual(calls, [50, 1, 9])
        f.audit_categories(pool, today + dt.timedelta(days=7), api)
        self.assertEqual(calls[-1], 1)
        f.audit_categories(pool, today + dt.timedelta(days=30), api)
        self.assertEqual(calls[-2:], [50, 10])

    def test_failure_does_not_clear_a_cue_or_log_credentials(self):
        pool = {"a": {"kind": "reaction", "category_review": "episode wording"}}
        def fail(*args):
            raise f.Transient("secret")
        lines = f.audit_categories(pool, NOW.date(), fail)
        self.assertNotIn("secret", str(lines))
        self.assertIn("category_review", pool["a"])
        self.assertNotIn("category_checked", pool["a"])

    def test_feed_change_drops_stale_episode_position_and_review(self):
        old = {"a": {"kind": "playthrough", "position": 3, "reaction_rule": 2,
                     "category_checked": "2026-12-01", "category_review": "response wording"}}
        fresh = {"a": {"kind": "reaction", "reaction_rule": f.REACTION_RULE}}
        entry = f.merge(old, fresh, NOW.date())["a"]
        self.assertFalse({"position", "category_review", "category_checked"} & entry.keys())
        self.assertEqual(entry["reaction_rule"], f.REACTION_RULE)


class Reactions(unittest.TestCase):
    """C250 (Vic, 11 Dec 2026, cards 19:2x): a let's-play channel's reactions leave Playthroughs. A reaction
    naming one game keeps the game; a reaction to a whole show joins the show with no game."""

    def sort(self, title, role="playthrough"):
        channel = {"id": GAB, "role": role, "name": "Gab Smolders"}
        return f.sort_video({"id": "react000009", "title": title, "published": "2026-12-11"},
                            channel, INDEX, KNOWN, GAMES, "2026-12-11")

    def test_missing_title_waits_for_a_later_recheck(self):
        pool = {"react000001": {"kind": "playthrough", "reaction_rule": 2}}
        f.recheck_reactions(pool, lambda *args: {"items": [{"id": "react000001", "snippet": {}}]})
        self.assertEqual(pool["react000001"]["reaction_rule"], 2)

    def test_description_signals_from_feed_and_playlist_are_not_stored(self):
        title = "Hades II - This looks incredible"
        text = "Hades II World Reveal Trailer (Reaction)"
        xml = feed("Gab", [("react000009", title, "2026-12-11")]).replace("text we never read", text)
        _, videos = f.parse_feed(xml)
        def api(*args):
            return {"items": [{"snippet": {"title": title, "description": text},
                               "contentDetails": {"videoId": "react000009", "videoPublishedAt": "2026-12-11T00:00:00Z"}}]}
        uploads, _ = f.playlist_page("uploads", api)
        for video in (videos[0], uploads[0]):
            self.assertNotIn(text, str(video))
            for channel in (GAB, "UCmp5y07YIV6i2jPX4x82hVQ"):
                entry = f.sort_video(video, {"id": channel, "role": "playthrough"}, INDEX, KNOWN, GAMES, "2026-12-11")
                self.assertEqual(entry["kind"], "reaction")
                self.assertNotIn(text, str(entry))
                self.assertNotIn(title, str(entry))

    def test_description_versus_gameplay_and_unrelated_links(self):
        self.assertTrue(f.reaction_hint("Trailer 2 just dropped and we look at the new screenshots."))
        self.assertTrue(f.is_reaction_title("Hades II - 63 new screenshots and release details"))
        self.assertFalse(f.reaction_hint("Let's play Hades II!\nWatch my trailer reaction here"))
        self.assertFalse(f.reaction_hint("Watch my previous trailer reaction: https://example.com"))
        self.assertFalse(f.is_reaction_title("Hades II - Part 3 - my reaction to the boss", True))
        self.assertFalse(f.is_reaction_title("Hades II Full Game Walkthrough", True))
        self.assertTrue(f.is_reaction_title("Hades II trailer reaction #2"))

    def test_walkthrough_reactions_need_evidence(self):
        title = "Hades II - New Gameplay Walkthrough"
        hint = f.reaction_hint("Hades II new gameplay walkthrough reaction from the showcase.")
        self.assertTrue(hint)
        self.assertTrue(f.is_reaction_title(title, hint))
        self.assertTrue(f.is_reaction_title(title + " Reaction"))
        self.assertTrue(f.is_reaction_title("Hades II gameplay", f.reaction_hint("Gameplay REACTION.")))
        self.assertFalse(f.is_reaction_title(title))
        self.assertFalse(f.is_reaction_title(title + " Part 2", hint))
        self.assertFalse(f.is_reaction_title("Let's Play " + title, hint))
        self.assertFalse(f.reaction_hint("Today we play.\nSee my gameplay walkthrough reaction"))

    def test_walkthrough_recheck_removes_stale_episode_fields(self):
        entry = {"kind": "playthrough", "channel": GAB, "reaction_rule": 3,
                 "part": 1, "position": 1, "series": "test", "match": "exact", "game": "Q2"}
        def api(*args):
            return {"items": [{"id": "react000001", "snippet": {
                "title": "Hades II gameplay walkthrough",
                "description": "Gameplay walkthrough reaction from the event"}}]}
        f.recheck_reactions({"react000001": entry}, api)
        self.assertEqual((entry["kind"], entry["game"]), ("reaction", "Q2"))
        self.assertFalse({"part", "position", "series"} & entry.keys())

    def test_old_classifications_are_rechecked_in_both_directions(self):
        pool = {key: {"kind": kind, "role": "playthrough", "channel": GAB, "game": "Q2",
                      "match": "exact", "reaction_rule": 2}
                for key, kind in [("react000001", "playthrough"), ("react000002", "reaction")]}
        def api(*args):
            return {"items": [
                {"id": "react000001", "snippet": {"title": "Hades II - Everything new",
                                                 "description": "Hades II Trailer 2 just dropped!"}},
                {"id": "react000002", "snippet": {"title": "Hades II - Part 3 - my reaction to the boss"}}]}
        f.recheck_reactions(pool, api, play_channels={GAB})
        self.assertEqual(pool["react000001"]["kind"], "reaction")
        self.assertEqual(pool["react000002"]["kind"], "playthrough")
        self.assertEqual(pool["react000002"]["part"], 3)
        self.assertEqual(f.recheck_reactions(pool, api, play_channels={GAB}), [])

    def test_a_game_reaction_keeps_its_game(self):
        entry = self.sort("Hades II Trailer Reaction")
        self.assertEqual((entry["kind"], entry["match"], entry["game"]), ("reaction", "exact", "Q2"))
        self.assertNotIn("part", entry)

    def test_a_show_reaction_joins_the_show_with_no_game(self):
        entry = self.sort("REACTING to The Game Awards 2026 LIVE")
        self.assertEqual((entry["kind"], entry["match"], entry["show"]),
                         ("show_reaction", "show_reaction", "The Game Awards"))
        self.assertNotIn("game", entry)
        self.assertEqual(self.sort("Nintendo Direct reaction!")["show"], "Nintendo Direct")

    def test_playthroughs_stay_playthroughs(self):
        for title in ("Hades II Part 4", "Let's Play Hades II - Episode 2", "Hades II blind playthrough day 3"):
            self.assertEqual(self.sort(title)["kind"], "playthrough", title)
        # "Reactor" is not a reaction.
        self.assertEqual(self.sort("Hades II Part 5 - the reactor room")["kind"], "playthrough")

    def test_only_lets_play_channels_split_off_reactions(self):
        self.assertIsNone(self.sort("Hades II reaction", role="official"))

    def test_stored_parts_are_asked_once_and_moved(self):
        pool = {
            "react000001": {"kind": "playthrough", "match": "exact", "game": "Q2", "part": 3, "first_seen": "2026-12-01"},
            "react000002": {"kind": "playthrough", "match": "series", "game": "Q2", "first_seen": "2026-12-01"},
            "react000003": {"kind": "playthrough", "match": "exact", "game": "Q1", "first_seen": "2026-12-01"},
            "react000004": {"kind": "playthrough", "match": "exact", "game": "Q1", "first_seen": "2026-12-01"},
        }
        titles = {"react000001": "Hades II trailer reaction", "react000002": "reacting to this",
                  "react000003": "The Game Awards 2026 reaction", "react000004": "Hades Part 9"}
        calls = []
        def api(path, params):
            calls.append(params["id"])
            return {"items": [{"id": v, "snippet": {"title": titles[v]}} for v in params["id"].split(",")]}
        lines = f.recheck_reactions(pool, api)
        self.assertEqual(pool["react000001"]["kind"], "reaction")
        self.assertEqual(pool["react000001"]["game"], "Q2")
        self.assertNotIn("part", pool["react000001"])
        self.assertEqual((pool["react000002"]["kind"], pool["react000002"]["match"]), ("reaction", "unsure"))
        self.assertNotIn("game", pool["react000002"], "a series game is not the reaction's game")
        self.assertEqual(pool["react000003"]["kind"], "show_reaction")
        self.assertNotIn("game", pool["react000003"])
        self.assertEqual(pool["react000004"]["kind"], "playthrough")
        self.assertTrue(all(e["reaction_rule"] == f.REACTION_RULE for e in pool.values()))
        self.assertIn("3 were reactions", lines[0])
        self.assertEqual(f.recheck_reactions(pool, api), [], "each video is asked once")
        self.assertEqual(len(calls), 1)

    def test_a_reveal_watched_on_a_lets_play_channel_is_a_reaction(self):
        """C276 (Vic, 14 Dec 2026): Hollow's "God of War Laufey NEW GAMEPLAY.." was published as a playthrough."""
        for title in ("Hades II NEW GAMEPLAY..", "Hades II Story Trailer", "Hades II gameplay reveal breakdown",
                      "HADES II ANNOUNCED!!", "Hades II teaser"):
            self.assertEqual(self.sort(title)["kind"], "reaction", title)
        # A let's-play marker always means the channel is playing it, whatever else the title says.
        for title in ("Hades II Gameplay Walkthrough Part 1", "Hades II - NEW GAMEPLAY - Episode 3",
                      "Hades II blind playthrough day 2", "Hades II #4 the trailer park", "Let's Play Hades II"):
            self.assertEqual(self.sort(title)["kind"], "playthrough", title)
        self.assertTrue(f.is_reaction_title("🔴 Hades II trailer"))
        self.assertFalse(f.is_reaction_title("Hades II Part 2"))

    def test_a_discussion_channel_with_reactions_splits_reviews_reactions_and_talk(self):
        """C276: ACG (reviews -> reviews, reactions and discussions) through `rules` + `"reactions": true`."""
        rows = [{"handle": "acgreviews", "id": GAB, "name": "ACG", "role": "reviewer", "reactions": True,
                 "rules": [{"role": "reviewer", "title_pattern": "\\breview\\b"}, {"role": "discussion"}]}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "channels.json"
            path.write_text(json.dumps({"format": 1, "channels": rows}), encoding="utf-8")
            channel = f.read_channels(path)[0]
        def kind(title):
            entry = f.sort_video({"id": "acg00000001", "title": title, "published": "2026-12-11"},
                                 channel, INDEX, KNOWN, GAMES, "2026-12-11")
            return entry and entry["kind"]
        self.assertEqual(kind("Hades II - Review"), "review")
        self.assertEqual(kind("Hades II Trailer Reaction"), "reaction")
        self.assertEqual(kind("Hades II - Should you buy it?"), "discussion")
        self.assertIsNone(kind("Hades II - year in review"), "NOT_A_REVIEW still applies")

    def test_a_widened_channel_walks_its_uploads_again_once(self):
        state = {GAB: {"checked": "2026-12-09", "cursor": "", "done": True, "rounds": 5}}
        channels = [{"id": GAB, "role": "reviewer", "name": "ACG", "rewalk": 1}]
        pages = []
        def api(path, params):
            pages.append(params.get("pageToken"))
            return {"items": [], "nextPageToken": None}
        f.refresh_uploads(state, channels, api, INDEX, KNOWN, GAMES, "2026-12-14")
        self.assertEqual(len(pages), 1, "walked again from the newest")
        self.assertEqual((state[GAB]["rewalk"], state[GAB]["done"]), (1, True))
        f.refresh_uploads(state, channels, api, INDEX, KNOWN, GAMES, "2026-12-15")
        self.assertEqual(len(pages), 1, "and only once")

    def test_the_marker_survives_a_merge(self):
        stored = {"react000001": {"kind": "playthrough", "match": "exact", "game": "Q2",
                                  "first_seen": "2026-12-01", "reaction_rule": f.REACTION_RULE}}
        fresh = {"react000001": {"kind": "playthrough", "match": "exact", "game": "Q2", "first_seen": "2026-12-11"}}
        merged = f.merge(stored, fresh, __import__("datetime").date(2026, 12, 11))
        self.assertEqual(merged["react000001"]["reaction_rule"], f.REACTION_RULE)


class C265MatchingTests(unittest.TestCase):
    """C265 (Vic, 12 Dec 2026): ordinary-word tags, namesakes by date, platform tails, hand verdicts."""

    def setUp(self):
        self.games = {
            "Q213911": {"labels": {"en": "The Legend of Zelda: Ocarina of Time"},
                        "release_dates": [{"time": "1998-11-21T00:00:00Z"}]},
            "Q140140365": {"labels": {"en": "The Legend of Zelda: Ocarina of Time"},
                           "release_dates": [{"time": "+2026-11-05T00:00:00Z"}]},
            "Q122373700": {"labels": {"en": "The Reaction"}, "release_dates": [{"time": "2018-03-17T00:00:00Z"}]},
            "Q30749509": {"labels": {"en": "Metroid Prime 4: Beyond"}, "release_dates": [{"time": "2025-12-04T00:00:00Z"}]},
        }
        self.index = f.build_index(self.games)
        self.known = {"Q213911"}          # the 1998 game is the well-known one

    def test_a_review_after_the_remake_came_out_is_the_remake(self):
        game, _, _ = f.match_title("The Legend of Zelda: Ocarina of Time Review", self.index, self.known,
                                   "ign", published="2026-11-04", games=self.games)
        self.assertEqual(game, "Q140140365")    # 1 day before release: inside the 30-day window

    def test_an_older_video_stays_on_the_original(self):
        game, _, _ = f.match_title("The Legend of Zelda: Ocarina of Time Review", self.index, self.known,
                                   "ign", published="2022-01-06", games=self.games)
        self.assertEqual(game, "Q213911")

    def test_namesakes_need_the_same_label_and_dates(self):
        self.assertIsNone(f.namesake_by_date({"Q213911", "Q122373700"}, "2026-11-10", self.games))
        undated = dict(self.games, Q140140365={"labels": {"en": "The Legend of Zelda: Ocarina of Time"}})
        self.assertIsNone(f.namesake_by_date({"Q213911", "Q140140365"}, "2026-11-10", undated))

    def test_a_stored_match_on_the_older_namesake_is_asked_again(self):
        pool = {"g0ipZ6UoLac": {"match": "exact", "game": "Q213911", "published": "2026-11-04", "tags_checked": "x"},
                "old": {"match": "exact", "game": "Q213911", "published": "2021-01-01"},
                "hand": {"match": "exact", "game": "Q213911", "published": "2026-11-20", "assigned": "vic"}}
        self.assertEqual(f.reset_namesake_matches(pool, self.games), 1)
        self.assertEqual(pool["g0ipZ6UoLac"]["match"], "unsure")
        self.assertNotIn("tags_checked", pool["g0ipZ6UoLac"])
        self.assertEqual(pool["old"]["game"], "Q213911")
        self.assertEqual(pool["hand"]["game"], "Q213911")

    def test_an_ordinary_word_tag_needs_the_title_for_an_obscure_game(self):
        title = "The Fire & Water Temple | The Legend of Zelda: Ocarina of Time Remake (Pt. 4) | Live | Marz"
        self.assertFalse(f.tag_names_known_or_titled(title, "Q122373700", self.index, self.known))
        self.assertTrue(f.tag_names_known_or_titled("The Reaction full game", "Q122373700", self.index, self.known))
        self.assertTrue(f.tag_names_known_or_titled("anything", "Q213911", self.index, self.known))

    def test_old_tag_matches_are_asked_again_under_rule_3(self):
        pool = {"a": {"match": "tags", "game": "Q122373700", "tags_rule": 2}}
        self.assertEqual(f.reset_old_tag_matches(pool), 1)
        self.assertEqual(pool["a"]["match"], "unsure")

    def test_platform_titles_lose_the_machine_at_the_end(self):
        for title in ("Metroid Prime 4: Beyond – Launch Trailer – Nintendo Switch 2",
                      "Metroid Prime 4: Beyond - Launch Trailer | PS5 Games",
                      "Metroid Prime 4: Beyond – Launch Trailer – Xbox Series X|S, PC"):
            clean = f.PLATFORM_TAIL.sub("", title)
            game, _, _ = f.match_title(clean, self.index, set(), "platform", published="2025-12-04", games=self.games)
            self.assertEqual(game, "Q30749509", title)
        self.assertEqual(f.PLATFORM_TAIL.sub("", "Halo: The Master Chief Collection"), "Halo: The Master Chief Collection")

    def test_hand_verdicts_win_and_wait_for_missing_videos(self):
        pool = {"KLICb4ZMAtI": {"match": "tags", "game": "Q122373700", "why": "x"},
                "OOjJGTVdpII": {"match": "unsure", "why": "no_name", "candidates": ["Q1"]}}
        lines = f.apply_assigned(pool, {"KLICb4ZMAtI": "Q140140365", "OOjJGTVdpII": "Q140140365",
                                        "zzzzzzzzzzz": "Q140140365", "bad": "Q1"})
        for video in ("KLICb4ZMAtI", "OOjJGTVdpII"):
            self.assertEqual(pool[video]["game"], "Q140140365")
            self.assertEqual(pool[video]["match"], "exact")
            self.assertEqual(pool[video]["assigned"], "vic")
            self.assertNotIn("why", pool[video])
        self.assertIn("1 listed videos are not in the pool yet", " ".join(lines))
        self.assertIn("Warning: 1 hand-assigned", " ".join(lines))

    def test_the_committed_hand_list_is_valid(self):
        videos = f.read_assigned()
        self.assertIsInstance(videos, dict)
        for video, game in videos.items():
            self.assertRegex(video, f.VIDEO_ID)
            self.assertRegex(game, r"^Q[1-9][0-9]*$")


class C267MysticTests(unittest.TestCase):
    """C267 (Vic, 12 Dec 2026): Mystic's reactions go to Reactions, LTPS to Podcasts, and other discussions to Discussions."""

    def setUp(self):
        self.channel = [c for c in f.read_channels() if c.get("handle") == "MysticRyan"][0]
        self.games = {"Q23648408": {"labels": {"en": "Grand Theft Auto VI"}, "release_dates": [{"time": "2026-11-19T00:00:00Z"}]}}
        self.index = f.build_index(self.games)

    def sort(self, title):
        return f.sort_video({"id": "aaaaaaaaaaa", "title": title, "published": "2026-12-12"}, self.channel,
                            self.index, set(), self.games, "2026-12-12")

    def test_real_titles(self):
        show = self.sort("The Game Awards 2026 Reaction Highlights: This Show Was WILD")
        self.assertEqual((show["kind"], show["show"]), ("show_reaction", "The Game Awards"))
        episode = self.sort("Sony Is Up To Something With The Portal. The Game Awards 2026 Has Huge Reveals. - [LTPS #756]")
        self.assertEqual((episode["kind"], episode["show"], episode["episode"]), ("podcast", "Let\u0027s Talk PlayStation", 756))
        self.assertNotIn("game", episode)
        talk = self.sort("My Impressions of GTA VI After 30 Hours")
        self.assertEqual(talk["kind"], "discussion")
        self.assertEqual(self.sort("Grand Theft Auto VI Trailer Reaction")["kind"], "reaction")

    def test_the_opt_in_is_needed(self):
        plain = dict(self.channel, reactions=None)
        entry = f.sort_video({"id": "aaaaaaaaaaa", "title": "Grand Theft Auto VI Trailer Reaction", "published": "2026-12-12"},
                             plain, self.index, set(), self.games, "2026-12-12")
        self.assertNotEqual((entry or {}).get("kind"), "reaction")


class TrailerDates(unittest.TestCase):
    """C258 (Vic, 12 Dec 2026): Wikidata trailers get their YouTube publish date, 50 per quota unit."""

    today = dt.date(2026, 12, 12)

    def test_wikidata_trailers_reads_every_well_formed_id_once(self):
        games = {"Q1": {"youtube": ["aaaaaaaaaaa", "bad", "bbbbbbbbbbb"]}, "Q2": {"youtube": "aaaaaaaaaaa"},
                 "Q3": {}, "Q4": {"youtube": None}}
        self.assertEqual(f.wikidata_trailers(games), ["aaaaaaaaaaa", "bbbbbbbbbbb"])

    def test_published_reads_snippet_dates_only(self):
        calls = []

        def api(endpoint, params):
            calls.append((endpoint, params))
            return {"items": [{"id": "aaaaaaaaaaa", "snippet": {"publishedAt": "2025-06-07T17:30:01Z", "title": "x"}},
                              {"id": "bbbbbbbbbbb", "snippet": {"publishedAt": "soon"}}, {"id": "nope"}]}
        self.assertEqual(f.trailer_published(["aaaaaaaaaaa", "bbbbbbbbbbb"], api), ({"aaaaaaaaaaa": "2025-06-07T17:30:01Z"}, {}))
        self.assertEqual(calls, [("videos", {"part": "snippet,statistics", "id": "aaaaaaaaaaa,bbbbbbbbbbb"})])

    def test_dates_new_ids_marks_missing_and_never_stores_titles(self):
        def published(batch, api):
            return {v: "2024-01-02T03:04:05Z" for v in batch if v != "ccccccccccc"}, {}
        dates, lines = f.date_trailers({}, ["aaaaaaaaaaa", "ccccccccccc"], self.today, object(), published=published)
        self.assertEqual(dates, {"aaaaaaaaaaa": {"published": "2024-01-02T03:04:05Z", "checked": "2026-12-12"},
                                 "ccccccccccc": {"published": "", "checked": "2026-12-12"}})
        self.assertIn("1 of 2 Wikidata trailers dated", lines[0])

    def test_every_answer_is_asked_again_after_thirty_days_oldest_first(self):
        asked = []

        def published(batch, api):
            asked.extend(batch)
            return {}, {}
        stored = {"aaaaaaaaaaa": {"published": "2024-01-02T03:04:05Z", "checked": "2026-12-01"},
                  "bbbbbbbbbbb": {"published": "", "checked": "2026-12-01"},
                  "ccccccccccc": {"published": "", "checked": "2026-11-01"},
                  "eeeeeeeeeee": {"published": "2023-05-05T00:00:00Z", "checked": "2026-10-01"},
                  "ddddddddddd": {"published": "2020-01-01T00:00:00Z", "checked": "2026-01-01"}}
        dates, lines = f.date_trailers(stored, ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "eeeeeeeeeee"],
                                       self.today, object(), published=published)
        self.assertEqual(asked, ["eeeeeeeeeee", "ccccccccccc"], "only answers older than 30 days, oldest first")
        self.assertEqual(dates["aaaaaaaaaaa"]["published"], "2024-01-02T03:04:05Z", "a recent answer is kept")
        self.assertNotIn("ddddddddddd", dates, "ids no longer on Wikidata are dropped")
        self.assertTrue(any("1 ids no longer on Wikidata" in line for line in lines))

    def test_cap_failure_and_no_key_never_stop_the_run(self):
        ids = [f"{n:011d}" for n in range(120)]

        def broken(batch, api):
            raise f.Transient("503")
        dates, lines = f.date_trailers({}, ids, self.today, object(), published=broken, limit=100)
        self.assertEqual(dates, {})
        self.assertTrue(any(line.startswith("Warning: 100 trailer dates") for line in lines))
        self.assertTrue(any("20 wait for the next run" in line for line in lines))
        dates, lines = f.date_trailers({}, ids, self.today, None)
        self.assertEqual(dates, {})
        self.assertIn("wait for a run with YOUTUBE_API_KEY", lines[0])



class ViewCounts(unittest.TestCase):
    """C258 (Vic, 12 Dec 2026, card): YouTube's own view count on every video DropSlate may show, for Most viewed."""

    today = dt.date(2026, 12, 12)

    def test_counts_are_read_from_statistics(self):
        def api(endpoint, params):
            self.assertEqual(params["part"], "statistics")
            return {"items": [{"id": "aaaaaaaaaaa", "statistics": {"viewCount": "1234"}},
                              {"id": "bbbbbbbbbbb", "statistics": {}}, {"id": "bad", "statistics": {"viewCount": "5"}}]}
        self.assertEqual(f.view_counts(["aaaaaaaaaaa", "bbbbbbbbbbb"], api), {"aaaaaaaaaaa": 1234})

    def test_never_counted_newest_first_then_older_than_30_days_and_never_unsure(self):
        pool = {
            "aaaaaaaaaaa": {"match": "exact", "published": "2026-12-01"},
            "bbbbbbbbbbb": {"match": "exact", "published": "2026-12-10"},
            "ccccccccccc": {"match": "playlist", "views": 9, "views_checked": "2026-11-01"},
            "ddddddddddd": {"match": "exact", "views": 9, "views_checked": "2026-12-01"},
            "eeeeeeeeeee": {"match": "unsure"},
            "fffffffffff": {"match": "news", "published": "2026-12-05"},
        }
        asked = []

        def counts(batch, api):
            asked.extend(batch)
            return {v: 100 for v in batch}
        lines = f.check_views(pool, self.today, object(), counts=counts)
        self.assertEqual(asked, ["bbbbbbbbbbb", "fffffffffff", "aaaaaaaaaaa", "ccccccccccc"])
        self.assertEqual(pool["ccccccccccc"]["views"], 100)
        self.assertEqual(pool["ddddddddddd"]["views"], 9, "a count under 30 days old is kept")
        self.assertNotIn("views", pool["eeeeeeeeeee"])
        self.assertIn("Views: 4 counted", lines[0])

    def test_no_key_and_failures_never_stop_the_run(self):
        pool = {"aaaaaaaaaaa": {"match": "exact"}}
        self.assertIn("no YOUTUBE_API_KEY", f.check_views(pool, self.today, None)[0])

        def broken(batch, api):
            raise f.Transient("503")
        lines = f.check_views(pool, self.today, object(), counts=broken)
        self.assertTrue(any(line.startswith("Warning: 1 view counts") for line in lines))
        self.assertNotIn("views", pool["aaaaaaaaaaa"])

    def test_merge_carries_the_count(self):
        stored = {"aaaaaaaaaaa": {"match": "exact", "game": "Q1", "views": 7, "views_checked": "2026-12-01", "first_seen": "2026-12-01"}}
        fresh = {"aaaaaaaaaaa": {"match": "exact", "game": "Q1", "first_seen": "2026-12-12"}}
        merged = f.merge(stored, fresh, self.today)
        self.assertEqual((merged["aaaaaaaaaaa"]["views"], merged["aaaaaaaaaaa"]["views_checked"]), (7, "2026-12-01"))

    def test_a_trailer_date_call_also_stores_its_views(self):
        def api(endpoint, params):
            return {"items": [{"id": "aaaaaaaaaaa", "snippet": {"publishedAt": "2025-06-07T17:30:01Z"}, "statistics": {"viewCount": "42"}}]}
        dates, _ = f.date_trailers({}, ["aaaaaaaaaaa"], self.today, api)
        self.assertEqual(dates["aaaaaaaaaaa"], {"published": "2025-06-07T17:30:01Z", "checked": "2026-12-12",
                                               "views": 42, "views_checked": "2026-12-12"})


class ViewRetention(unittest.TestCase):
    today = dt.date(2026, 12, 12)
    video = "aaaaaaaaaaa"

    def test_pool_expires_each_reading_even_when_no_statistic_is_available(self):
        def broken(batch, api):
            raise f.Transient("503")

        for api, counts, limit in ((None, None, 1), (object(), broken, 1),
                                   (object(), lambda batch, api: {}, 1), (object(), None, 0)):
            with self.subTest(api=api, counts=counts, limit=limit):
                pool = {
                    self.video: {"match": "exact", "views": 9, "views_checked": "2026-11-11",
                                 "views_before": 0, "views_before_checked": "2026-11-12"},
                    "bbbbbbbbbbb": {"match": "unsure", "views": 5, "views_checked": "2026-11-12",
                                    "views_before": 2, "views_before_checked": "2026-11-31"},
                    "ccccccccccc": {"match": "unsure", "views": 1},
                }
                f.check_views(pool, self.today, api, limit=limit, counts=counts)
                self.assertEqual(pool, {
                    self.video: {"match": "exact", "views_before": 0, "views_before_checked": "2026-11-12"},
                    "bbbbbbbbbbb": {"match": "unsure", "views": 5, "views_checked": "2026-11-12"},
                    "ccccccccccc": {"match": "unsure"},
                })

    def test_refresh_does_not_promote_expired_pool_or_undated_trailer_readings(self):
        pool = {self.video: {"match": "exact", "views": 3, "views_checked": "2026-11-11"}}
        f.check_views(pool, self.today, object(), counts=lambda batch, api: {self.video: 5})
        self.assertEqual(pool[self.video], {"match": "exact", "views": 5, "views_checked": "2026-12-12"})

        stored = {self.video: {"published": "old date", "checked": "2026-11-12", "views": 3}}
        dates, _ = f.date_trailers(stored, [self.video], self.today, object(),
                                   published=lambda batch, api: ({self.video: "new date"}, {self.video: 5}))
        self.assertEqual(dates[self.video], {"published": "new date", "checked": "2026-12-12",
                                             "views": 5, "views_checked": "2026-12-12"})

    def test_trailer_date_refresh_without_statistics_keeps_original_reading_date(self):
        stored = {self.video: {"published": "old date", "checked": "2026-11-01",
                               "views": 9, "views_checked": "2026-11-12",
                               "views_before": 7, "views_before_checked": "2026-11-11"}}
        dates, _ = f.date_trailers(stored, [self.video], self.today, object(),
                                   published=lambda batch, api: ({self.video: "new date"}, {}))
        self.assertEqual(dates[self.video], {"published": "new date", "checked": "2026-12-12",
                                             "views": 9, "views_checked": "2026-11-12"})
        for api, limit in ((None, 1), (object(), 0)):
            expired, _ = f.date_trailers(dates, [self.video], self.today + dt.timedelta(days=1), api, limit=limit)
            self.assertEqual(expired[self.video], {"published": "new date", "checked": "2026-12-12"})


class ViewsHistory(unittest.TestCase):
    """Trending (Vic, 12 Dec 2026): a refresh keeps the previous count so the gain over ~30 days is known."""

    def test_refresh_keeps_one_previous_reading(self):
        pool = {"aaaaaaaaaaa": {"match": "exact", "views": 100, "views_checked": "2026-11-12"}}
        f.check_views(pool, dt.date(2026, 12, 12), object(), counts=lambda batch, api: {"aaaaaaaaaaa": 250})
        self.assertEqual(pool["aaaaaaaaaaa"], {"match": "exact", "views": 250, "views_checked": "2026-12-12",
                                               "views_before": 100, "views_before_checked": "2026-11-12"})

    def test_trailers_keep_one_previous_reading_too(self):
        def api(endpoint, params):
            return {"items": [{"id": "aaaaaaaaaaa", "snippet": {"publishedAt": "2025-06-07T17:30:01Z"}, "statistics": {"viewCount": "90"}}]}
        stored = {"aaaaaaaaaaa": {"published": "2025-06-07T17:30:01Z", "checked": "2026-11-01", "views": 40, "views_checked": "2026-11-12"}}
        dates, _ = f.date_trailers(stored, ["aaaaaaaaaaa"], dt.date(2026, 12, 12), api)
        self.assertEqual(dates["aaaaaaaaaaa"]["views_before"], 40)
        self.assertEqual(dates["aaaaaaaaaaa"]["views_before_checked"], "2026-11-12")
        self.assertEqual(dates["aaaaaaaaaaa"]["views"], 90)


class ACGPodcast(unittest.TestCase):
    def test_the_named_show_is_gameless_even_when_the_title_mentions_a_trailer(self):
        channel = next(c for c in f.read_channels() if c.get("handle") == "acgreviews")
        for title in (
            "Nvidia's Gaming CEO Steps Down, GTA 6 Map Leak & More | ACG Podcast 621",
            "GTA Trailer Breakdown, Metro 2039 hands on, Gamescom Rox, Games ehh Best Gaming Podcast 611",
        ):
            with self.subTest(title=title):
                entry = f.sort_video({"id": "aaaaaaaaaaa", "title": title, "published": "2026-12-15"},
                                     channel, INDEX, KNOWN, GAMES, "2026-12-15")
                self.assertEqual((entry["kind"], entry["show"]), ("podcast", "The Best Gaming Podcast"))
                self.assertNotIn("game", entry)


class SpawncastPodcast(unittest.TestCase):
    """C243 (Vic, 11 Dec 2026, cards): Spawn Wave's weekly Spawncast is a podcast — kept with no game, for
    good, with its episode number — while the channel's News Wave stays news and the rest is still dropped."""

    def compiled(self):
        return next(c for c in f.read_channels() if c.get("handle") == "spawnwave")

    def test_the_committed_entry_splits_spawn_wave_three_ways(self):
        channel = self.compiled()
        self.assertEqual(f.choose_role(channel, "Spawncast #491 - The Game Awards were WILD"), ("podcast", "podcast"))
        self.assertEqual(f.choose_role(channel, "NEWS WAVE! - GTA 6 Trailer 3, Half-Life 3..."), ("news", "news"))
        self.assertIsNone(f.choose_role(channel, "I played 100 hours of Elden Ring Nightreign"), "the rest is dropped")
        self.assertEqual(channel["rewalk"], 1, "its uploads are walked again once so old episodes are found")

    def test_an_episode_is_gameless_named_by_our_rule_and_numbered(self):
        entry = f.sort_video({"id": "spawncast01", "title": "🔴 Spawncast #491 - The Game Awards were WILD",
                              "published": "2026-12-06"}, self.compiled(), INDEX, KNOWN, GAMES, "2026-12-06")
        self.assertEqual((entry["kind"], entry["match"], entry["show"], entry["episode"]), ("podcast", "podcast", "Spawncast", 491))
        self.assertNotIn("game", entry)
        no_number = f.sort_video({"id": "spawncast02", "title": "Spawncast Christmas Special", "published": "2026-12-24"},
                                 self.compiled(), INDEX, KNOWN, GAMES, "2026-12-24")
        self.assertNotIn("episode", no_number)

    def test_podcasts_are_kept_for_good_and_shown(self):
        self.assertIn(f.PODCAST, f.KEEP)
        self.assertIn(f.PODCAST, f.SHOWN)
        self.assertEqual(f.GAMELESS[f.PODCAST], f.PODCAST)
        self.assertNotIn(f.PODCAST, f.FAST_KINDS)

    def test_a_podcast_rule_with_no_pattern_keeps_nothing(self):
        self.assertIsNone(f.classify("podcast", "Anything at all", None))

    def test_a_patterned_last_rule_needs_the_channels_own_pattern(self):
        def load(**row):
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
                json.dump({"channels": [{"id": IGN, "name": "X", **row}], "format": 1}, handle)
                path = Path(handle.name)
            self.addCleanup(path.unlink)
            return path
        rules = [{"role": "podcast", "title_pattern": "cast", "show": "Cast"}, {"role": "news", "title_pattern": "wave"}]
        with self.assertRaises(SystemExit):
            f.read_channels(load(role="news", rules=rules))   # nothing would decide the rest
        channel = f.read_channels(load(role="news", title_pattern="wave", rules=rules))[0]
        self.assertEqual(f.choose_role(channel, "The Cast #3"), ("podcast", "podcast"))
        self.assertEqual(f.choose_role(channel, "News wave"), ("news", "news"))
        self.assertIsNone(f.choose_role(channel, "something else"))

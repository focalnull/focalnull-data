#!/usr/bin/env python3
"""Video pool (DropSlate C70 step 2a): new uploads of chosen YouTube channels, sorted and matched to games.

Every 3 hours this reads each channel's public upload feed
(`https://www.youtube.com/feeds/videos.xml?channel_id=…`: no API key, the newest 15 uploads), gives every
upload a category from its title and the channel's role, and matches it to one game by title.

Channels (sources/youtube-feeds/channels.json, hand-picked by Vic on 20 Nov and 3 Dec 2026) plus every
studio's official channel from Wikidata P2397 (`labels.json` `youtube`):

  role          what is kept                                              category
  official      trailers, gameplay, making-of, soundtrack uploads          trailer / clip / behind_the_scenes / soundtrack
  ign           trailers (fallback, "via IGN") and reviews                 trailer / review
  reviewer      review uploads (each channel's own title pattern)          review
  playthrough   every upload, with its Part / Episode / Day number         playthrough
                (C250: a reaction to a trailer, show or scene -> reaction / show_reaction)  reaction
  spoiler       spoiler trailers                                           spoiler_trailer
  discussion    every upload                                               discussion
  news          gaming news round-ups, never tied to one game              news
  awards        an awards show's own ceremony stream, never tied to a game awards
  podcast       a podcast's episodes (rule pattern + `show`), never tied to a game  podcast

A channel entry carries one `role` and may add `title_pattern` (only uploads whose title matches it are
kept). C147 (Vic, 6 Dec 2026) adds two optional fields for a channel that does more than one thing:
`exclude_pattern`, checked first, drops an upload outright, and `rules`, an ordered list of
`{"role", "title_pattern"?}` where the first matching rule wins and the last one carries no pattern, so it
catches the rest. HollowPoiint uses both: his game discussions go to Discussions, his trailer reactions are
dropped, and everything else is a playthrough. `role` stays the channel's primary role, which is what the
playlist step reads.

Matching (B98, Vic 3 Dec 2026): a video is "exact" only when its title names one game exactly — one part
of the title, with words like "Official Launch Trailer" or "Review" taken off, equals a game's English
name or alias, and only one game answers to it (or only one well-known one). Everything else from the
hand-picked channels is "unsure" and waits for Vic in Studio; an official or IGN upload that names no
game is not kept at all. Nothing here publishes anything: DropSlate reads the pool in step 3.

Output: sources/youtube-feeds/videos.json
  {"format": 1, "as_of": "YYYY-MM-DD",
   "videos": {"<video id>": {"channel", "role", "kind", "published", "match": "exact"|"series"|"unsure",
                             "game"?, "candidates"?, "why"?, "part"?, "series"?, "via"?, "studio"?, "first_seen",
                             "checked"?, "playable"?, "dead"?}}}
"series" = a playthrough part whose title is vague but whose series (same channel, same title before the
part number) already has an exactly matched part. "playlist" (Vic, 4 Dec 2026 17:17) = the video sits in one
of the channel's own playlists whose title names exactly one game (many let's-play channels keep one
playlist per game): a video whose own title names no game takes that game, and a playthrough playlist brings
in its earlier parts too. Playlists come from the YouTube Data API (free key in the YOUTUBE_API_KEY secret;
without it this step is skipped), are read again weekly (the API terms ask for refreshes within 30 days) and
kept in sources/youtube-feeds/playlists.json as IDs and dates only — playlist titles are never stored.
"tags" (Vic, 17:23) = still unsure after that, but the uploader's own tags and the hashtags in its
description name exactly one game (the same API, one unit per 50 videos; each video is asked once,
"tags_checked"; tags and descriptions are never stored). "playable" comes from YouTube's public oEmbed check
(step 2b): new videos the day they arrive, all weekly; false = private or deleted, hidden by DropSlate.
Video titles are read but never stored (they are the channels' own text; this repository holds open
data only): IDs, dates and our own sorting are facts.

Handles are resolved to channel IDs once, from the channel's public page, and saved in channels.json only
when the channel's own feed answers with the expected name. `--dry-run` reads everything and saves
nothing. A channel that fails is a warning and is read again next run; it never stops the run (L30).
Polite: one request at a time, a clear User-Agent, a pause, back-off on 429/5xx.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from report_differences import read_details, read_json, warn  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DETAILS = ROOT / "sources" / "wikidata-details" / "games"
LABELS = ROOT / "sources" / "wikidata-details" / "labels.json"
PAGEVIEWS = ROOT / "sources" / "wikipedia-pageviews" / "pageviews.json"
FOLDER = ROOT / "sources" / "youtube-feeds"
CHANNELS = FOLDER / "channels.json"
# The keys read_channels() derives from a channels.json row. They hold compiled patterns, which are not JSON,
# so they are dropped before the rows are saved back (L154, 6 Dec 2026). The compiled rules live under
# "compiled_rules" and never under "rules", so the write-back cannot replace the hand-written list with them.
DERIVED_CHANNEL_KEYS = ("pattern", "exclude", "compiled_rules")
OUT = FOLDER / "videos.json"
# C161 (7 Dec 2026): DropSlate's card has to name the channel (B101), so a video whose channel it cannot
# name is thrown away — 45 of the 7 Dec hub's 432, among them 37 of the 40 official trailers and every
# soundtrack, clip and behind-the-scenes. channels.json names only Vic's 15 hand-picked channels, while
# the exact and playlist steps collect from the studios' own channels (21 of the 84 in labels.json had a
# video in the pool on 7 Dec). parse_feed() already returns each channel's own Atom title on every run
# and read_feed() used it only to warn about a rename, so the name is free: no API key, no quota, and it
# covers every channel whose feed is read. Kept in its own file rather than as a field on a
# playlists.json channel, because refresh_playlists() replaces that whole entry (cache[channel] = {...})
# and would wipe it — the L154 shape. Keyed on the channel ID; the name is a refreshed label, never a
# key (L157), and never recorded for a hand-picked channel whose feed name does not match channels.json.
NAMES = FOLDER / "channel-names.json"
# C169 (Vic, 8 Dec 2026): abbreviations people type that no rule can derive from a label — GTA, FNAF,
# OoT, MGS. Hand-kept, one abbreviation to one exact catalogue label, resolved in build_index().
ABBREVIATIONS = FOLDER / "abbreviations.json"
# C265 (Vic, 12 Dec 2026): videos Vic has given a game by hand, `{"videos": {"<video id>": "Q…"}}`, edited in
# GitHub's web editor like the not-a-game list. A hand verdict beats every rule, including a wrong tag or
# title match, and is applied after every other step of a run so no later step can undo it.
ASSIGNED_FILE = FOLDER / "assigned.json"
# C170 (Vic, 8 Dec 2026): the videos Vic has judged to name no game in this catalogue. A plain list of
# ids he edits in GitHub's web editor — the script has no hand-resolution route of its own, and the
# obvious one, Studio, lives in focalnull-web, which bills (L202).
NOT_A_GAME_FILE = FOLDER / "not-a-game.json"
MAX_NAME = 80                # a channel name is stored cut to this, the same limit DropSlate shows

FEED = "https://www.youtube.com/feeds/videos.xml?channel_id={id}"
PAGE = "https://www.youtube.com/@{handle}"
USER_AGENT = "focalnull-data/1.0 (+https://github.com/focalnull/focalnull-data; video pool for DropSlate)"
PAUSE = 0.4                  # seconds between requests
MAX_BYTES = 3_000_000        # a feed is ~30 KB, a channel page ~1 MB; anything bigger is not what we asked for
OFFICIAL_PER_RUN = 300       # studio channels read per run; the rest wait for their turn (see due_official)
SLOT_HOURS = 3               # the schedule's interval: one rotation slot per run
MAX_CYCLE_HOURS = 72         # warn when a studio channel would be read less often than this
GIVE_UP_AFTER = 5            # this many unreadable channels in a row: YouTube is not answering, stop the run early
# C199 (Vic, 9 Dec 2026: "the highest amount that would not stop our website and repo and github from
# working"). 400 -> 1,500. Measured on the eight runs of 9 Dec: "Read the feeds" took 452-842 s with 400
# playable + 400 Shorts checks, about 0.5 s a check (PAUSE included), so 1,500 of each adds ~25 min and
# a worst run lands near 40 min, inside the job's 60-minute limit (youtube-feeds.yml) and far inside the
# 3-hour gap between runs. Neither check uses YouTube Data API quota. Raise together with SHORTS_PER_RUN:
# a video checked playable but not yet for Shorts is published, so the two must move in step.
CHECK_PER_RUN = 1_500        # oEmbed checks a run at most (new videos first, then the oldest weekly rechecks)
RECHECK_DAYS = 7             # every pool video is checked again after this many days
OEMBED = "https://www.youtube.com/oembed?format=json&url=https://www.youtube.com/watch%3Fv%3D{id}"
# C143 (Vic, 5 Dec 2026): a 15-second vertical Short was showing on DropSlate as a playthrough.
# YouTube keeps /shorts/<id> for a real Short and redirects it to /watch?v=<id> for anything else,
# so one request with redirects switched off answers it: 200 = Short, 3xx = not a Short. No API key
# and no quota. oEmbed cannot do this: checked on 5 Dec, the Short 73nq4ZiagTM and the ordinary
# video 00ij3qt3t2I both come back 200 x 113 with a 480 x 360 thumbnail.
SHORTS = "https://www.youtube.com/shorts/{id}"
SHORTS_PER_RUN = 1_500       # Shorts checks a run at most, in the playable check's order (C199)
# C175 (Vic, 9 Dec 2026): a vertical video that is not a registered Short still reached DropSlate, so
# the Shorts flag alone was never the right question — "is it vertical" is. The Data API answers it
# outright: videos.list with part=player and a maxWidth returns embedWidth and embedHeight sized to the
# video's own shape, 50 ids for one quota unit. oEmbed cannot (L148: it returns the player's default
# landscape box for a Short and an ordinary video alike). Vic's rule: drop only taller than wide, so a
# square or 4:3 upload is never caught by mistake.
SHAPES_PER_RUN = 1_000       # shape checks a run at most (20 units), oldest backlog first
SHAPE_BATCH = 50             # ids per videos.list call, the API's maximum and one quota unit
SHAPE_WIDTH = 640            # maxWidth for the player; the height comes back in the video's own shape
UNSURE_DAYS = 120            # an unsure video nobody matched is dropped after this long
# C199 (Vic, 9 Dec 2026): the kinds whose freshness matters most. They jump the playable-check queue
# so a backlog of old parts can never hold a new trailer or the day's news back (`awards` once C140 is in).
FAST_KINDS = ("news", "trailer", "awards", "showcase")
API = "https://www.googleapis.com/youtube/v3/"
PLAYLISTS = FOLDER / "playlists.json"
PLAYLIST_DAYS = 7            # a channel's playlists are read again after this many days
PLAYLIST_CHANNELS_PER_RUN = 40   # channels whose playlists are (re)read per run: ~1-3 API units each + items
MAX_PLAYLISTS = 1000         # per channel (C183, Vic 9 Dec 2026: was 200, which left jacksepticeye's Far Cry 4 and
                             # Hollow's Kingdom Hearts 3 unread; 20 pages of 50 = at most 20 quota units a channel a week)
BACKLOG_DAYS = 36500        # C185 (Vic, 9 Dec 2026): EVERY playthrough playlist brings in all of its parts, not only
                            # those with an upload in the last 60 days (the 4 Dec limit). Measured 9 Dec: ~4,100 parts
                            # from the playlists already kept on the 7 playthrough channels. Merge only after DropSlate
                            # loads a playthrough's parts on demand (videos.json would grow from 0.32 MB to ~3 MB).
TAG_CHECKS_PER_RUN = 1_000   # unsure videos whose tags AND title are read per run (50 per API call,
                             # so 20 units). Raised from 200 by C211: the one-off re-ask below puts
                             # every unsure video back in this queue, and at 200 a run the 7,318
                             # waiting on 10 Dec 2026 would have taken 37 runs. videos.list is the
                             # only pass here on the 10,000/day Data API quota; 20 units x 8 runs =
                             # 160 a day, 1.6 % of it, and the run summary states the real figure.
TAGS_RULE = 3                # C157: tag matches made before this rule are asked again (see reset_old_tag_matches)
                             # 3 = C265 (Vic, 12 Dec 2026): a tag names a game that is not well known only when the
                             # title names it too. Measured 12 Dec: 2,688 of the 2,700 tag matches pointed at games
                             # with no page views, led by "The Reaction" (712 videos, from the tag "reaction"),
                             # "Scary Game" (158), "Japanese: A-N" (111), "Asteroids: Multiplayer" (93), "Thug Life"
                             # (92) -- ordinary words that happen to be some obscure game's name.
TITLE_RULE = 2               # C211: every unsure video is asked once more under the numeral names;
                             # C212 raised it to 2 for the #N parts and the hook rule.
FEED_RULE = 1                # C212: every kept video's title is read once for ALT_FEED (recheck_alt_feeds)
FEED_CHECKS_PER_RUN = 1_000  # 20 quota units a run; the ~7,000 kept clear in about 7 runs, a day
                             # (see reset_title_checks). Raise it again only for another index change.
NEWS_GAMES = 8               # at most this many games listed as mentioned by one news video
HASHTAG = re.compile(r"#([^\s#]{2,60})")
MAX_ITEMS = 500              # per playlist
PLAYLIST_ROLES = ("official", "playthrough", "discussion")   # channels whose playlists are read
# C164 (8 Dec 2026): the Atom feed gives only a channel's newest 15 uploads, and refresh_playlists()
# reaches past that solely through playlists whose title names exactly one game -- which reviewer and
# spoiler channels do not have. Honest Game Trailers organises by season, and Jake Baldino is role
# "discussion", already in PLAYLIST_ROLES, and was still stuck at exactly 15. Every channel does have an
# uploads playlist, its ID being the channel's with UC swapped for UU, and playlistItems.list pages it
# 50 at a time for one quota unit a page. The backfill is capped per run and resumable, and a channel
# that has finished is never read again: the 3-hourly feed already carries everything newer.
UPLOADS = FOLDER / "uploads.json"
EPISODE = re.compile(r"(?:#|\bep(?:isode)?\.?\s*)\s*(\d{1,4})\b", re.I)   # C243: "Spawncast #491", "Episode 12"
# C175 (Vic, 9 Dec 2026): the backfill was reaching 4 channels by 4 pages a run, and on 9 Dec only
# 2 of the 15 hand-picked channels were `done` after days of running. That is what makes a playthrough
# look wrong in DropSlate: its parts are ordered oldest-first correctly, but the oldest part we hold is
# already late in the real playthrough, so the card opens near the end. Raised to 6 channels by 10
# pages = 60 units a run, about 480 a day at 8 runs, which the summary states and the warning watches.
UPLOADS_CHANNELS_PER_RUN = 6   # channels backfilled per run
UPLOADS_PAGES_PER_RUN = 10     # pages of 50 per channel per run: 10 units, up to 500 videos
DAILY_QUOTA = 10_000           # the YouTube Data API free quota a day, shared by every step here
RUNS_A_DAY = 24 // SLOT_HOURS  # used only to project this run's units over a day
QUOTA_WARN_SHARE = 0.5         # warn when the projected daily use passes this share of DAILY_QUOTA
STRONG = ("exact", "series", "playlist", "tags")   # matches DropSlate may show
# C170 (Vic, 8 Dec 2026): Vic's verdict that a video names no game in the catalogue and never will — a
# compilation, a podcast, a channel update. It is deliberately NOT in STRONG, which means "matches
# DropSlate may show": a not_a_game video is never published. KEEP is what survives a run, so the
# verdict is not overwritten by the next fresh `unsure` and not dropped by the UNSURE_DAYS sweep.
# The route in is sources/youtube-feeds/not-a-game.json, a plain list of video ids Vic edits in
# GitHub's web editor — the script has no hand-resolution route of its own, and Studio is in
# focalnull-web, which bills (L202).
NOT_A_GAME = "not_a_game"
# Vic (10 Dec 2026, checked live on Wikidata): a few real games are named after an event, so every video
# about the event matched the game. Q126696958 is a genuine 2024 Steam game (app 2819190, P138 "named
# after" The Game Awards Q18642757), and 12 Nemesis Lacroix ceremony streams plus a Fandom video were held
# as playthroughs of it. Wikidata is right, so nothing is fixed there: these games are simply never matched
# from a title, a tag or a playlist name, and videos already held for them go back to waiting.
NAMED_AFTER_AN_EVENT = {
    "Q126696958": "The Game Awards (2024 Steam game named after the ceremony)",
}
# C140 (Vic, 4 + 9 Dec 2026): an awards ceremony names dozens of games, so like a news round-up it is kept
# with no game of its own, and its `match` equals its kind -- focalnull-web's scripts/video_pool.py drops
# an entry whose kind and match disagree. Unlike news, a ceremony is kept for good: it is in KEEP, so the
# UNSURE_DAYS sweep never drops last year's show.
AWARDS = "awards"
# C226 (Vic, 10 Dec 2026): a showcase stream (Summer Game Fest) announces dozens of games, so it is kept
# with no game like an awards ceremony, in its own category. focalnull-web learned the kind in web #409.
SHOWCASE = "showcase"
# C243 (Vic, 11 Dec 2026, cards): a podcast episode (Spawn Wave's weekly Spawncast) talks about many games, so
# it is kept with no game like a showcase, kind and match "podcast", and kept for good. Only titles matching the
# channel rule's own pattern are podcasts, and the rule's `show` names the podcast (our words, never the title).
# DropSlate shows them as a Podcasts row in Discussions, one card per episode ("Spawncast #491 · 6 Dec 2026").
PODCAST = "podcast"
GAMELESS = {"news": "news", AWARDS: AWARDS, SHOWCASE: SHOWCASE, PODCAST: PODCAST}   # role -> the match a gameless entry carries
SHOWS = (AWARDS, SHOWCASE)   # kept for good and dated by the show's own day
# C250 (Vic, 11 Dec 2026, cards 19:2x): a let's-play channel's reaction to a trailer, an awards night or a scene
# from a game is not a playthrough. It is kind "reaction", matched to its game like any title; a reaction to a
# whole show names no single game, so it is kind "show_reaction", kept with no game and joined to the show
# by name (our own words, from SHOW_REACTIONS). Shorts are left out downstream like every other Short.
# focalnull-web learned both kinds in web #427; merging that first avoids one night of "an unwanted kind" warnings.
REACTION = re.compile(r"\breact(?:s|ed|ing|ion|ions)?\b", re.I)
# C276 (Vic, 14 Dec 2026): Hollow's "God of War Laufey NEW GAMEPLAY.." is him watching and breaking down the
# reveal, not playing it, and it was published as a playthrough because the title has no "react". On a reacting
# channel a title that names a reveal (trailer, new gameplay, gameplay reveal, breakdown, announcement) is a
# reaction too -- unless it carries a let's-play marker (part / episode / #N / day N / walkthrough /
# playthrough / let's play / longplay / full game / blind), unless an unnumbered walkthrough has explicit reaction evidence.
REVEAL = re.compile(r"\b(?:trailers?|teasers?|new gameplay|gameplay (?:reveal|trailer|showcase|demo)|breakdown|"
                    r"reveal(?:ed)?|announce(?:d|ment)?)\b", re.I)
STRONG_PLAY = re.compile(r"\b(?:part|pt|episode|ep|day|chapter)\.?\s*\d+|#\s*\d+|\b(?:playthrough|"
                       r"let'?s\s+play|longplay|full\s+game|blind|first\s+time\s+playing|stream\s+replay)\b", re.I)


WALKTHROUGH = re.compile(r"\bwalkthrough\b", re.I)

# Only the opening line can supply a hint. Links, credits and recommended videos
# further down often mention older reactions. Never put description text in the pool.
TRAILER_RESPONSE = re.compile(
    r"\b(?:trailer|teaser|reveal|gameplay(?:\s+walkthrough)?)\s*(?:#?\d+\s*)?[-:–(]*\s*"
    r"(?:reactions?|breakdown|just dropped|just released)\b|"
    r"\breact(?:ing|s)? to\b.{0,60}\b(?:trailer|teaser|reveal|gameplay\s+walkthrough)\b", re.I)
SCREENSHOT_NEWS = re.compile(r"\b\d+ new screenshots\b", re.I)


def reaction_hint(description: str) -> bool:
    opening = str(description or "")[:300].strip().partition("\n")[0]
    return bool(TRAILER_RESPONSE.search(opening)) and not re.search(
        r"\b(?:previous|earlier|also watch|watch my|https?://)\b", opening, re.I)


def is_reaction_title(title: str, hint: bool = False) -> bool:
    """Explicit trailer responses win. Protect real episodes from incidental mentions."""
    title = LEADING_DECOR.sub("", title)
    if TRAILER_RESPONSE.search(title):
        return True
    if STRONG_PLAY.search(title):
        return False
    if WALKTHROUGH.search(title):
        return hint
    return hint or bool(REACTION.search(title) or REVEAL.search(title) or SCREENSHOT_NEWS.search(title))


REACTION_KINDS = ("reaction", "show_reaction")
REACTION_RULE = 4  # recognise responses to gameplay walkthroughs
REACTION_CHECKS_PER_RUN = 2_500
SHOW_REACTIONS = (
    (re.compile(r"\b(?:the\s+)?game\s+awards\b", re.I), "The Game Awards"),
    (re.compile(r"\bgolden\s+joysticks?\b", re.I), "Golden Joystick Awards"),
    (re.compile(r"\bsummer\s+game\s+fest\b", re.I), "Summer Game Fest"),
    (re.compile(r"\bnintendo\s+direct\b", re.I), "Nintendo Direct"),
    (re.compile(r"\bstate\s+of\s+play\b", re.I), "State of Play"),
    (re.compile(r"\bxbox\s+(?:games\s+)?showcase\b", re.I), "Xbox Games Showcase"),
    (re.compile(r"\bopening\s+night\s+live\b", re.I), "Gamescom Opening Night Live"),
)


def reacted_show(title: str) -> str | None:
    """C250: the show a reaction video reacts to, in our own words, or None when it names none."""
    for pattern, name in SHOW_REACTIONS:
        if pattern.search(title):
            return name
    return None
KEEP = STRONG + (NOT_A_GAME, AWARDS, SHOWCASE, PODCAST, "show_reaction")   # C250: a show reaction is kept for good too
# C228 (Vic, 10 Dec 2026): the platform holders' channels (PlayStation, Xbox, Nintendo UK) are the fourth
# trailer source, after Wikidata/Studio, the studio's own channel and IGN. Their trailers carry "via <name>"
# and focalnull-web drops one as soon as a better source has a trailer for the game. Their back catalogues
# are tens of thousands of uploads, so they are never backfilled: only the feed's newest 15 are read.
PLATFORM = "platform"
# C242 (Vic, 11 Dec 2026): The Game Awards re-posts each premiere trailer as "<Game> World Premiere Trailer from The
# Game Awards 2026". Its channel keeps those as a fallback source of the platform kind ("via The Game Awards"),
# which focalnull-web drops once the studio's own upload or any better source has a trailer for the game. The
# show's name at the end is not part of the game's name, so it is taken off before the title is matched.
SHOW_SUFFIX = re.compile(r"\s+(?:from|at)\s+the game awards\s+(?:19|20)\d{2}\s*$", re.I)
# C265 (Vic, 12 Dec 2026): a platform channel ends its titles with the machine ("Metroid Prime 4: Beyond –
# Launch Trailer – Nintendo Switch 2", "… | PS5 Games"), and the "2" of Switch 2 left a number behind, so
# names_only_the_game() refused the title as "a different game". The tail is taken off before matching.
_MACHINE = r"(?:nintendo\s+switch(?:\s*2)?|switch\s*2|ps\s*[45]|playstation\s*[45]|xbox\s+series\s+x\s*[|/]?\s*s|xbox\s+one|pc|steam)"
PLATFORM_TAIL = re.compile(r"\s*[-–—|:]\s*" + _MACHINE + r"(?:\s*(?:[,&/|]|and)\s*" + _MACHINE + r")*(?:\s+games)?\s*$", re.I)
# C140: a live stream's page is often created weeks before the show -- The Game Awards 2026's was
# published on 20 Oct 2026 for a show on 10 Dec -- so the upload date would head the card with the wrong
# day. The ceremony's own start time comes from videos.list part=liveStreamingDetails (one unit per 50
# ids) and is turned into the day in the show's own time zone (`time_zone` in channels.json), because
# the show is billed by its local day: 10 December in Los Angeles is 00:30 UTC on 11 December.
CEREMONY_BATCH = 50

# C168 (8 Dec 2026): why a video was left unsure, in our own words -- never the video's (B101).
# "unsure" alone says a human must look; these say what to fix, and the run summary counts them.
# A gate with no name of its own hides exactly the systemic failures worth seeing (L167).
NO_NAME = "no_name"            # no part of the title is a game name we hold
SEVERAL_GAMES = "several_games"  # the name is held by several games and none is the well-known one
EXTRA_WORDS = "extra_words"      # one game owns the name, but the title carries more than describing
                                 # words -- a leftover number ("Hades 3") or another title
WHY = (NO_NAME, SEVERAL_GAMES, EXTRA_WORDS, "ign_trailer")
# Derived, so every step that resolves an entry strips it in one place (the L154 shape).
RESOLVED_KEYS = ("candidates", "why")
SHRINK_GUARD = 0.9           # never write a pool with fewer than 90 % of the stored videos (R11)
CHANNEL_ID = re.compile(r"^UC[0-9A-Za-z_-]{22}$")
VIDEO_ID = re.compile(r"^[0-9A-Za-z_-]{11}$")
QID = re.compile(r"Q[1-9][0-9]*")              # C169: an abbreviation may name its game by Wikidata id
ROLES = ("official", "ign", "reviewer", "playthrough", "spoiler", "discussion", "news", AWARDS, SHOWCASE, PODCAST, PLATFORM)
ATOM = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}


class Transient(Exception):
    """A reply worth another try next run (network trouble, 429, 5xx, an unexpected page)."""


# --------------------------------------------------------------------------------------------
# Reading YouTube

def http_get(url: str, opener=urllib.request.urlopen, sleep=time.sleep) -> str:
    last = None
    for attempt, wait in enumerate((0, 5, 20)):
        if wait:
            sleep(wait)
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en"})
        try:
            with opener(request, timeout=20) as response:
                body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise Transient("reply larger than expected")
            sleep(PAUSE)
            return body.decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise LookupError("404") from None
            last = f"HTTP {error.code}"
            if error.code not in (429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, OSError, ValueError) as error:
            last = type(error).__name__
    raise Transient(last or "no reply")


def parse_feed(text: str) -> tuple[str, list[dict]]:
    """(channel name, [{"id", "title", "published"}]) from a channel's Atom feed."""
    if "<!DOCTYPE" in text[:2000] or "<!ENTITY" in text:
        raise Transient("feed is not plain Atom")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as error:
        raise Transient(f"feed is not XML ({error})") from None
    if root.tag != f"{{{ATOM['a']}}}feed":
        raise Transient("reply is not an Atom feed")
    name = (root.findtext("a:author/a:name", "", ATOM) or root.findtext("a:title", "", ATOM) or "").strip()
    videos = []
    for entry in root.findall("a:entry", ATOM):
        video = (entry.findtext("yt:videoId", "", ATOM) or "").strip()
        title = (entry.findtext("a:title", "", ATOM) or "").strip()
        published = (entry.findtext("a:published", "", ATOM) or "").strip()
        if VIDEO_ID.match(video) and title and re.match(r"^\d{4}-\d{2}-\d{2}T", published):
            row = {"id": video, "title": title, "published": published[:10]}
            if reaction_hint(entry.findtext("{http://search.yahoo.com/mrss/}group/{http://search.yahoo.com/mrss/}description", "")):
                row["reaction_hint"] = True
            videos.append(row)
    return name, videos


def channel_id_from_page(text: str) -> str | None:
    """The channel ID a channel page names as its own (canonical link first, then the page data)."""
    for pattern in (r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[0-9A-Za-z_-]{22})"',
                    r'"externalId":"(UC[0-9A-Za-z_-]{22})"',
                    r'<meta itemprop="(?:channelId|identifier)" content="(UC[0-9A-Za-z_-]{22})"'):
        found = re.search(pattern, text)
        if found:
            return found.group(1)
    return None


def same_name(expected: str, got: str) -> bool:
    """The feed's channel title contains the name we expect. Compared once as folded words and once with
    the spaces taken out, because some channels title themselves as their handle: The Game Awards' feed
    is called "thegameawards" (read 9 Dec 2026). Still a real check -- a different channel fails both."""
    if not expected:
        return False
    want, have = fold(expected), fold(got)
    return want in have or (len(want) >= 6 and want.replace(" ", "") in have.replace(" ", ""))


# --------------------------------------------------------------------------------------------
# Titles

def fold(text: str) -> str:
    """Compare form: no case, accents, punctuation or trade-mark signs; '&' reads as 'and'."""
    text = unicodedata.normalize("NFKD", text.replace("&", " and "))
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    text = re.sub(r"[™®©]", "", text)
    text = re.sub(r"['’`]", "", text)
    return re.sub(r"[^0-9a-z]+", " ", text).strip()


# Words that describe the video, not the game. They are taken off the ends of a title part before it is
# compared with game names; a part made only of these names nothing.
VIDEO_WORDS = frozenset("""
official trailer trailers teaser reveal announcement announce launch release date gameplay game play video
review reviews preview impressions hands on first look overview showcase deep dive walkthrough playthrough
lets let s play full part episode ep day pt final finale ending endings intro
new the a an of in on for and with from is our my
4k 8k hd uhd 60fps ps5 ps4 xbox switch pc nintendo playstation steam
story mode cinematic extended exclusive world premiere dlc update accolades soundtrack ost original score theme
behind scenes making documentary developer dev diary interview before you buy honest game trailers
buy wait sale never touch livestream live stream blind reaction album games inside studio
should your boyfriend girlfriend
""".split())
SPLIT = re.compile(r"\s+[-–—|]\s+|\s*[|｜]\s*|\s+[•·]\s+|\s*[\[\]()]\s*|\s*[\"“”]\s*")
PART_WORDS = ("part", "episode", "ep", "day", "pt")
# C216 (Vic, 10 Dec 2026): words that name the format of a stream, never its game. "Marvel Rivals - Stream
# Replay #1" and "The Dark Pictures Anthology: The Devil In Me (Stream Replay #1)" both ended in "stream
# replay", so Nemesis Lacroix's two series shared one key and the Devil in Me parts took Marvel Rivals.
SERIES_FILLER = frozenset({"stream", "streams", "replay", "replays", "vod", "vods", "live", "livestream",
                           "playthrough", "walkthrough", "gameplay", "lets", "play", "full", "game",
                           "blind", "first", "time", "longplay", "no", "commentary", "highlights"})
# Trailing format words are also dropped from the end of a game's piece ("Silent Hill f Blind Playthrough
# Part 2" is the same series as "Silent Hill f - Part 3"). Only words that never end a game's name here.
SERIES_TRAILING = frozenset({"stream", "streams", "replay", "replays", "vod", "vods", "livestream",
                             "playthrough", "walkthrough", "gameplay", "blind", "longplay", "highlights"})
SERIES_RULE = 1              # C216: every stored series key is worked out again once from the real title
PART = re.compile(r"(?:\bpart|\bepisode|\bep\.?|\bday|\bpt\.?|#)\s*(\d{1,4})\b", re.I)
# C212 (Vic, 10 Dec 2026): "GTA 6 #3" folded to "gta 6 3", and a bare number after "6" is not a part, so
# CoryxKenshin's parts named no game. "#3" is written as "part 3" first, which the part rule already drops.
HASH_PART = re.compile(r"#\s*(\d{1,4})\b")
# C212: a sign-language or audio-described feed is the same show on a second stream (The Game Awards 2024
# had both). Only the title says so; such a video is never kept, in any category (Vic, card 10 Dec 08:10).
# Vic, 10 Dec 2026 (20:33): "just one main video of the award itself, the normal one" -- the vertical
# livestream is a second feed too, dropped by its title as well as by the shape check (C175).
ALT_FEED = re.compile(r"\b(?:asl|bsl|sign language|descriptive audio|audio[- ]described|audio description|"
                      r"vertical (?:live ?stream|stream|feed|version|cut))\b", re.I)
# Vic, 10 Dec 2026: The Game Awards 2024's main stream is titled "🔴 The Game Awards 2024: Official 4K
# Livestream ...", and the red dot before the name kept it from matching the channel's anchored pattern.
# Leading symbols and emoji are ignored when a title is matched against a channel's patterns.
LEADING_DECOR = re.compile(r"^[^\w]+")
AWARDS_UPLOADS_RULE = 2      # an awards channel whose uploads were walked under an older rule walks again once
# (2 = C242, 11 Dec 2026: The Game Awards' premiere trailers, so last night's ~45 are read, not only the newest 15)
# C212: words that number or divide a game rather than name it. A title segment whose name is only these
# and numbers ("Chapter 5") names no game on its own; "Azurael's Circle: Chapter 5" was matched that way.
STRUCTURE_WORDS = frozenset("chapter chapters season act acts volume vol book part episode ep pt".split())
NAMESAKE_EARLY_DAYS = 30   # C265: a video up to this many days before a namesake's first release may be about it
HOOK_YEARS = 3         # C212: the hook rule names a game only for a video within this many years of one of
                       # its releases. Marz's 2026 Ocarina of Time *Remake* playthrough matched the 1998
                       # game: the Remake has no English label yet, and the title never says "Remake".
SHORT_TAG = 8          # C212: a one-word tag shorter than this matches only a well-known game ("skip")


def title_candidates(title: str) -> list[str]:
    """Folded strings from a video title that may be a game's name, longest first."""
    found: set[str] = set()
    title = HASH_PART.sub(r" part \1", title)
    whole = fold(title)
    parts = [fold(p) for p in SPLIT.split(title) if p and p.strip()]
    for text in [whole, *parts]:
        words = text.split()
        # take describing words off the end, then off the start, remembering every stage
        end = len(words)
        while end > 0:
            start = 0
            while start < end:
                found.add(" ".join(words[start:end]))
                if words[start] in VIDEO_WORDS:
                    start += 1
                else:
                    break
            last = words[end - 1]
            if last in VIDEO_WORDS or (last.isdigit() and end >= 2 and words[end - 2] in (*PART_WORDS, "trailer")):
                end -= 1
            else:
                break
    found = {c for c in found if c and not all(w in VIDEO_WORDS or w.isdigit() for w in c.split())}
    return sorted(found, key=lambda c: (-len(c), c))


LEADING_THE = re.compile(r"^the ")

# C211 (Vic, 10 Dec 2026): the catalogue writes "Grand Theft Auto VI"; almost every playthrough channel
# titles the same game "Grand Theft Auto 6". Nothing equated the two, so jacksepticeye's whole 13-part
# series sat at match "unsure", why "no_name" -- as did 3,275 other videos measured the same day.
# Only numerals of TWO letters or more are converted. "I", "V", "X", "C", "D" and "M" are ordinary
# names on their own ("Mega Man X", "Final Fantasy X", a lone "I"), and converting those would invent
# names that belong to no game. Both directions, because the catalogue holds some sequels in digits.
ROMAN_TO_ARABIC = {
    "ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "xi": "11",
    "xii": "12", "xiii": "13", "xiv": "14", "xv": "15", "xvi": "16", "xvii": "17", "xviii": "18",
    "xix": "19", "xx": "20",
}
ARABIC_TO_ROMAN = {digits: roman for roman, digits in ROMAN_TO_ARABIC.items()}


def numeral_variants(folded: str) -> list[str]:
    """The same folded name with its Roman numerals written in digits, and the other way round."""
    words = folded.split()
    out = []
    for table in (ROMAN_TO_ARABIC, ARABIC_TO_ROMAN):
        swapped = [table.get(word, word) for word in words]
        if swapped != words:
            out.append(" ".join(swapped))
    return out



def usable_name(folded: str) -> bool:
    """A folded name worth putting in the index: either two or more words with some substance in them,
    or one word long enough not to be an everyday one. "z a" (from "Pokemon Legends: Z-A") fails both."""
    words = folded.split()
    if len(words) >= 2:
        return any(len(w) >= 3 for w in words)
    return len(words) == 1 and len(words[0]) >= 6


def derived_names(name: str, series_prefixes: set[str]) -> list[str]:
    """Other names the same game answers to, worked out from its own label. C168 measurement, 8 Dec 2026:
    of 40 unmatched titles, 27 named a game DropSlate already holds under a name the index could not see.

    These are only ever ADDED to the index, and a name held by several games already falls out of
    match_game() as several_games -- so a derived name can never silently pick the wrong game, only ask
    Vic. That is what makes this safe to do in code rather than one Wikidata alias at a time (L182)."""
    folded = fold(name)
    if not folded:
        return []
    out: list[str] = []

    def add(value: str) -> None:
        if value and value != folded and usable_name(value) and value not in out:
            out.append(value)

    # "The Planet Crafter" -> "planet crafter": speakers drop a leading "The".
    add(LEADING_THE.sub("", folded))

    if ":" in name:
        before, _, after = name.partition(":")
        # "Death Stranding 2: On the Beach" -> "death stranding 2": the subtitle is usually left off.
        add(fold(before))
        add(LEADING_THE.sub("", fold(before)))
        # "The Legend of Zelda: Ocarina of Time" -> "ocarina of time", but ONLY when the part before the
        # colon is a series shared by other games. Otherwise a generic subtitle such as "On the Beach"
        # would become a name of its own and catch videos that have nothing to do with the game.
        if fold(before) in series_prefixes:
            add(fold(after))
            add(LEADING_THE.sub("", fold(after)))

    # "Grand Theft Auto VI" -> "grand theft auto 6" and back (C211). Only ever ADDED, so a variant that
    # collides with another game falls out of match_game() as several_games and asks Vic, never guesses.
    for variant in numeral_variants(folded):
        add(variant)
        add(LEADING_THE.sub("", variant))

    # "R.E.P.O." folds to "r e p o"; people type "repo". Only for initialisms -- every word one letter --
    # so ordinary titles are never squeezed into one word.
    words = folded.split()
    if len(words) > 1 and all(len(w) == 1 for w in words):
        squeezed = "".join(words)
        if len(squeezed) >= 3 and squeezed not in out:
            out.append(squeezed)
    return out


ABBREVIATION_FLOOR = 3       # C169: the same floor derived_names() uses for a squeezed initialism


def build_index(games: dict[str, dict], abbreviations: dict | None = None,
                warn: list[str] | None = None) -> dict[str, set[str]]:
    """Folded English / multilingual name or English alias -> the games that answer to it, plus the
    names derived from each by derived_names(), plus the hand-kept abbreviations (C169).

    `abbreviations` maps an abbreviation people type to **one exact catalogue label**; `warn` collects
    a line for each entry that could not be used. Both default to nothing, so a caller that passes
    neither gets exactly the index it got before."""
    index: dict[str, set[str]] = {}
    seen: list[tuple[str, str]] = []
    prefix_games: dict[str, set[str]] = {}
    for qid, game in games.items():
        if game.get("is_game") is False:
            continue
        labels = game.get("labels") if isinstance(game.get("labels"), dict) else {}
        aliases = game.get("aliases") if isinstance(game.get("aliases"), dict) else {}
        names = [labels.get("en"), labels.get("mul"), *(aliases.get("en") or [])]
        for name in names:
            if isinstance(name, str) and len(fold(name)) >= 2:
                index.setdefault(fold(name), set()).add(qid)
                seen.append((qid, name))
                if ":" in name:
                    before = fold(name.partition(":")[0])
                    if usable_name(before):
                        prefix_games.setdefault(before, set()).add(qid)
    # A prefix is a series only when more than one game carries it.
    series_prefixes = {p for p, qids in prefix_games.items() if len(qids) > 1}
    for qid, name in seen:
        for derived in derived_names(name, series_prefixes):
            index.setdefault(derived, set()).add(qid)
    # C169 (Vic, 8 Dec 2026): abbreviations nobody can derive from a label — GTA, OoT, TLOU, BG3.
    # Resolved LAST, against the finished index, so an abbreviation may point at a game through a
    # derived name as well as its own label.
    #
    # A value is **a Q-id or a label**. The label form was the original plan; measured against the real
    # catalogue on 9 Dec 2026 it is not enough on its own, because the labels people abbreviate are the
    # ambiguous ones: "The Legend of Zelda: Ocarina of Time" names 2 games, "Resident Evil 4" names 4,
    # "God of War" names 8. A Q-id says which, and is the only form that can disambiguate.
    #
    # `usable_name()` is deliberately bypassed: it exists to keep accidental two-letter fragments out,
    # and these are vouched for by hand. The one floor kept is three characters, exactly what
    # derived_names() already applies to a squeezed initialism, so "vouched-for short key with a
    # three-character floor" is a rule this file already follows rather than a new exception.
    for short, value in sorted((abbreviations or {}).items()):
        lines = warn if warn is not None else []
        if not isinstance(short, str) or not isinstance(value, str):
            lines.append(f"Warning: abbreviation {short!r} is not two strings; skipped.")
            continue
        key = fold(short)
        if len(key) < ABBREVIATION_FLOOR:
            lines.append(f"Warning: abbreviation {short!r} folds to {key!r}, under {ABBREVIATION_FLOOR} "
                         "characters; skipped.")
            continue
        if QID.fullmatch(value):
            # A Q-id is explicit and vouched for, so it may take a key that something else derived —
            # which is the whole point for an abbreviation that today answers to the wrong game. The
            # swap is always printed, so it can never happen quietly.
            if value not in games or games[value].get("is_game") is False:
                lines.append(f"Warning: abbreviation {short!r} names {value}, which is not a game in "
                             "the catalogue; skipped.")
                continue
            held = index.get(key)
            if held and held != {value}:
                lines.append(f"Abbreviations: {short!r} now names {value} alone "
                             f"(it answered to {len(held)} other game(s)).")
            index[key] = {value}
            continue
        found = index.get(fold(value))
        if not found:
            lines.append(f"Warning: abbreviation {short!r} names {value!r}, which is in no catalogue "
                         "label; skipped.")
            continue
        if len(found) > 1:
            lines.append(f"Warning: abbreviation {short!r} names {value!r}, which {len(found)} games "
                         "answer to; give a Q-id instead; skipped.")
            continue
        # A label never takes a key that already names something else: it carries no evidence of which
        # game was meant, so widening the key would only turn it into match_game()'s several_games.
        held = index.get(key)
        if held and held != found:
            lines.append(f"Warning: abbreviation {short!r} already answers to {len(held)} other "
                         "game(s); give a Q-id to override; skipped.")
            continue
        index.setdefault(key, set()).update(found)
    return index


def names_only_the_game(title: str, name: str, parts_allowed: bool) -> bool:
    """True when the title is the game's name plus nothing but words describing the video. A number left
    over ("Hades 3 trailer" against "Hades") means a different game, except "Trailer 2" and a playthrough's
    part number in digits ("Part 3"; "Part III" may be the game's own name, so it never counts)."""
    words, wanted = fold(title).split(), name.split()
    for start in range(len(words) - len(wanted) + 1):
        if words[start:start + len(wanted)] == wanted:
            rest = words[:start] + ["|"] + words[start + len(wanted):]
            for position, word in enumerate(rest):
                if word == "|" or word in VIDEO_WORDS:
                    continue
                before = rest[position - 1] if position else ""
                if word.isdigit() and (before == "trailer" or (parts_allowed and before in PART_WORDS)):
                    continue
                break
            else:
                return True
    return False


def first_release(game: dict) -> str | None:
    """The game's earliest release date as YYYY-MM-DD, or None when Wikidata gives none."""
    stamps = sorted(str(r.get("time", "")).lstrip("+")[:10] for r in (game or {}).get("release_dates") or []
                    if str(r.get("time", "")).lstrip("+")[:4].isdigit())
    return stamps[0] if stamps else None


def namesake_by_date(qids: set[str], published: str, details: dict | None, early_days: int = NAMESAKE_EARLY_DAYS
                     ) -> str | None:
    """C265 (Vic, 12 Dec 2026): two games with the same English name -- a remake that kept the original's
    title, as The Legend of Zelda: Ocarina of Time (1998, Q213911) and its 2026 remake (Q140140365) -- are
    told apart by the video's own date. The newest namesake already out by then (or out within
    `early_days`, so a launch trailer or a review a few days before release counts) is the one meant.

    Only true namesakes: every game must carry the same English label and a release date, otherwise None
    and the usual rules decide. A video older than every namesake also gives None."""
    if not details or len(qids) < 2 or not published[:10]:
        return None
    labels = {fold(str(((details.get(q) or {}).get("labels") or {}).get("en") or "")) for q in qids}
    if len(labels) != 1 or "" in labels:
        return None
    dated = {q: first_release(details.get(q) or {}) for q in qids}
    if any(d is None for d in dated.values()):
        return None
    try:
        limit = (dt.date.fromisoformat(published[:10]) + dt.timedelta(days=early_days)).isoformat()
    except ValueError:
        return None
    out = sorted((d, q) for q, d in dated.items() if d <= limit)
    if not out:
        return None
    if len(out) > 1 and out[-1][0] == out[-2][0]:
        return None                      # two namesakes out on the same day: nothing to choose by
    return out[-1][1]


def reset_namesake_matches(pool: dict, details: dict) -> int:
    """C265: a video matched to the OLDER of two namesakes although the newer one was already out when the
    video was published (IGN's 4 Nov 2026 review of the Ocarina of Time remake sat on the 1998 game) goes
    back to waiting with its tags unread, so the next run asks its title again under namesake_by_date().
    Only title and tag matches: a playlist or a hand verdict says which game outright. Once re-asked the
    video holds the newer game and the condition is false, so this never loops."""
    by_label: dict[str, list[str]] = {}
    for qid, game in details.items():
        label = fold(str(((game or {}).get("labels") or {}).get("en") or ""))
        if label:
            by_label.setdefault(label, []).append(qid)
    namesakes = {q: qs for qs in by_label.values() if len(qs) > 1 for q in qs}
    reset = 0
    for entry in pool.values():
        game = entry.get("game")
        if entry.get("match") not in ("exact", "tags") or entry.get("assigned") or game not in namesakes:
            continue
        meant = namesake_by_date(set(namesakes[game]), str(entry.get("published", "")), details)
        if meant and meant != game:
            entry["match"] = "unsure"
            entry.pop("game", None)
            entry.pop("tags_checked", None)
            reset += 1
    return reset


def match_game(title: str, index: dict[str, set[str]], known: set[str],
               parts_allowed: bool = False, published: str = "",
               details: dict | None = None) -> tuple[str | None, list[str], str | None]:
    """(game, candidates, why). A game only when the longest name found in the title belongs to one game
    (or to one well-known game — it has English Wikipedia page views — among lesser-known namesakes) AND
    the rest of the title only describes the video. Otherwise the games it might be are returned as
    candidates, and `why` names which of the two gates refused (C168); `why` is None on a match."""
    title = HASH_PART.sub(r" part \1", title)        # C212: "GTA 6 #3" is part 3 for every gate below
    for candidate in title_candidates(title):
        games = index.get(candidate)
        if not games:
            continue
        famous = games & known
        dated = namesake_by_date(games, published, details)
        one = (next(iter(games)) if len(games) == 1 else dated if dated
               else next(iter(famous)) if len(famous) == 1 else None)
        if one and names_only_the_game(title, candidate, parts_allowed):
            return one, [], None
        return None, sorted(famous or games, key=lambda q: int(q[1:]))[:8], (
            EXTRA_WORDS if one else SEVERAL_GAMES)
    return None, [], NO_NAME


# --------------------------------------------------------------------------------------------
# Categories

SOUNDTRACK = re.compile(r"\b(?:soundtrack|ost|original (?:score|soundtrack)|main theme|theme song|full album)\b", re.I)
BEHIND = re.compile(r"\b(?:behind the scenes|making of|dev(?:eloper)?s? diar(?:y|ies)|documentary|interview|"
                    r"developer (?:commentary|insights?)|inside the studio)\b", re.I)
TRAILER = re.compile(r"\b(?:trailer|teaser)\b", re.I)
CLIP = re.compile(r"\b(?:gameplay|walkthrough|showcase|deep dive|overview|first look|\d+ minutes of)\b", re.I)
REVIEW = re.compile(r"\breview\b", re.I)
NOT_A_REVIEW = re.compile(r"\b(?:review in progress|reviews? (?:round ?up|recap)|year in review|in review)\b", re.I)


def classify(role: str, title: str, pattern: re.Pattern | None = None) -> str | None:
    """The video's category, or None when this channel's upload is not one we keep."""
    if role == "official":
        if SOUNDTRACK.search(title):
            return "soundtrack"
        if BEHIND.search(title):
            return "behind_the_scenes"
        if TRAILER.search(title):
            return "trailer"
        if CLIP.search(title):
            return "clip"
        return None
    if role == "ign":
        if TRAILER.search(title):
            return "trailer"
        if REVIEW.search(title) and not NOT_A_REVIEW.search(title):
            return "review"
        return None
    if role == "reviewer":
        # C175 (9 Dec 2026): NOT_A_REVIEW is checked whatever decided this is a reviewer upload. It used
        # to apply only where the channel had no `title_pattern`, so a pattern — gameranx's "before you
        # buy", Girlfriend Reviews' "." which matches every title, and any rule written with one — let
        # "year in review", "review in progress" and review round-ups through as reviews.
        if NOT_A_REVIEW.search(title):
            return None
        if pattern is not None:
            return "review" if pattern.search(title) else None
        return "review" if REVIEW.search(title) else None
    if role == "spoiler":
        return "spoiler_trailer" if pattern is None or pattern.search(title) else None
    if role == "playthrough":
        return "playthrough" if pattern is None or pattern.search(title) else None
    if role == "discussion":
        return "discussion" if pattern is None or pattern.search(title) else None
    # C145 (Vic, 6 Dec 2026): gaming news round-ups. A whole channel can be news (GameLinked), or only
    # the videos whose title matches a pattern ("news wave" for Spawn Wave), the same way gameranx's
    # "before you buy" already works.
    if role == "news":
        return "news" if pattern is None or pattern.search(title) else None
    # C140: an awards show's channel uploads far more than the ceremony -- world-premiere trailers,
    # showcases, nominee reveals -- so only a title matching the channel's pattern is the ceremony, and a
    # channel with no pattern keeps nothing rather than everything.
    if role in SHOWS:
        return role if pattern is not None and pattern.search(title) else None
    # C243: a podcast rule keeps only the episodes its own pattern matches; without a pattern it keeps nothing.
    if role == PODCAST:
        return PODCAST if pattern is not None and pattern.search(title) else None
    if role == PLATFORM:
        return "trailer" if TRAILER.search(title) else None
    return None


def show_name(channel: dict, title: str) -> str | None:
    """C225/C226: the show a gameless stream belongs to, from our own channel rule (`show` on the rule that
    kept it, else on the channel) — one channel can stream several shows. Never from the video's title."""
    title = LEADING_DECOR.sub("", title)
    for rule in channel.get("compiled_rules") or []:
        pattern = rule.get("pattern")
        if pattern is not None and not pattern.search(title):
            continue
        return rule.get("show") or channel.get("show")
    return channel.get("show")


def choose_role(channel: dict, title: str) -> tuple[str, str] | None:
    """C147 (Vic, 6 Dec 2026): the role and category for one upload of one channel, or None when it is not
    kept. A channel used to allow one `role` and one `title_pattern`; HollowPoiint needs two roles from one
    channel (playthroughs and game discussions) and an exclude for his trailer reactions.

    `exclude_pattern` is checked first and drops the upload outright. Then the ordered rules (compiled by
    read_channels() into `compiled_rules`, leaving the source `rules` untouched) are walked and
    the first one whose own pattern matches wins (a rule with no pattern always matches, so it is the
    catch-all and goes last). With no `rules`, the entry's own `role` and `title_pattern` decide, exactly as
    before — every other channel is untouched.
    """
    title = LEADING_DECOR.sub("", title)
    if channel.get("exclude") is not None and channel["exclude"].search(title):
        return None
    for rule in channel.get("compiled_rules") or []:
        pattern = rule.get("pattern")
        if pattern is not None and not pattern.search(title):
            continue
        kind = classify(rule["role"], title, pattern)
        if kind is not None:
            return rule["role"], kind
        return None
    kind = classify(channel["role"], title, channel.get("pattern"))
    return (channel["role"], kind) if kind is not None else None


def series_key(channel: str, title: str) -> str | None:
    """A short fingerprint of "this channel's series of this game": the title part just before the part
    number ("THIS GAME IS TERRIFYING | Silent Hill f - Part 3" -> "silent hill f"), hashed with the channel
    so no title text is stored. None when the title has no part number."""
    found = PART.search(title)
    if not found:
        return None
    pieces = [fold(p) for p in SPLIT.split(title[:found.start()]) if fold(p)]
    # C216: the piece nearest the number names the game unless it is only format words ("Stream Replay");
    # then the piece before it does. A title made only of format words has no series.
    while pieces:
        words = pieces.pop().split()
        if all(word in SERIES_FILLER or word in PART_WORDS for word in words):
            continue
        while words and (words[-1] in PART_WORDS or words[-1] in SERIES_TRAILING):
            words.pop()
        if words:
            return hashlib.sha256(f"{channel}|{' '.join(words)}".encode()).hexdigest()[:12]
    return None


def part_number(title: str) -> int | None:
    found = PART.search(title)
    return int(found.group(1)) if found else None


# --------------------------------------------------------------------------------------------
# Channels

def read_channels(path: Path = CHANNELS) -> list[dict]:
    """Hand-picked channels, each checked: handle or id, a known role, a name, an optional title pattern."""
    data = read_json(path, "Video pool channels")
    rows = data.get("channels") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise SystemExit("sources/youtube-feeds/channels.json has no \"channels\" list")
    channels = []
    for row in rows:
        if not isinstance(row, dict) or row.get("role") not in ROLES or row.get("role") == "official":
            raise SystemExit(f"channels.json: bad entry {row!r} (role must be one of {ROLES[1:]})")
        handle, cid, name = row.get("handle"), row.get("id"), row.get("name")
        if not isinstance(name, str) or not name.strip():
            raise SystemExit(f"channels.json: {row!r} needs a name (it is checked against the feed)")
        if cid is not None and not (isinstance(cid, str) and CHANNEL_ID.match(cid)):
            raise SystemExit(f"channels.json: {name}: id is not a YouTube channel ID")
        if cid is None and not (isinstance(handle, str) and re.match(r"^[0-9A-Za-z._-]{3,30}$", handle)):
            raise SystemExit(f"channels.json: {name}: needs an id or a handle (without @)")
        pattern = row.get("title_pattern")
        try:
            compiled = re.compile(pattern, re.I) if isinstance(pattern, str) and pattern else None
        except re.error as error:
            raise SystemExit(f"channels.json: {name}: title_pattern is not a valid pattern ({error})") from None
        # C147: one channel may carry several roles. `exclude_pattern` drops an upload outright; `rules` are
        # walked in order and the first match wins. A bad pattern or role stops the run rather than quietly
        # filing a video under the wrong category.
        exclude = row.get("exclude_pattern")
        try:
            excluded = re.compile(exclude, re.I) if isinstance(exclude, str) and exclude else None
        except re.error as error:
            raise SystemExit(f"channels.json: {name}: exclude_pattern is not a valid pattern ({error})") from None
        # C140: an awards channel names its show's time zone, so a ceremony is dated by its local day, and
        # it must carry a title pattern -- without one the channel's trailers would be filed as the show.
        zone = row.get("time_zone")
        if zone is not None and not (isinstance(zone, str) and re.match(r"^[A-Za-z_]+(?:/[A-Za-z_+-]+)+$", zone)):
            raise SystemExit(f"channels.json: {name}: time_zone must be an IANA name such as America/Los_Angeles")
        if row.get("role") in SHOWS and compiled is None:
            raise SystemExit(f"channels.json: {name}: an awards channel needs a title_pattern for its ceremony")
        rules = row.get("rules")
        compiled_rules = []
        if rules is not None:
            if not isinstance(rules, list) or not rules:
                raise SystemExit(f"channels.json: {name}: rules must be a non-empty list")
            for rule in rules:
                if not isinstance(rule, dict) or rule.get("role") not in ROLES or rule.get("role") == "official":
                    raise SystemExit(f"channels.json: {name}: bad rule {rule!r} (role must be one of {ROLES[1:]})")
                rule_pattern = rule.get("title_pattern")
                try:
                    rule_compiled = re.compile(rule_pattern, re.I) if isinstance(rule_pattern, str) and rule_pattern else None
                except re.error as error:
                    raise SystemExit(f"channels.json: {name}: rule title_pattern is not a valid pattern ({error})") from None
                compiled_rules.append({**rule, "pattern": rule_compiled})
            # C243: a channel with its own title_pattern may end on a patterned rule; what no rule matches then
            # falls back to the channel's own role and pattern (choose_role), exactly as for a channel without
            # rules, so the rest of its uploads is still dropped rather than filed under the last rule.
            if compiled_rules[-1].get("pattern") is not None and compiled is None:
                raise SystemExit(f"channels.json: {name}: the last rule needs no title_pattern, so it catches the rest")
            if any(r.get("pattern") is None for r in compiled_rules[:-1]):
                raise SystemExit(f"channels.json: {name}: only the last rule may have no title_pattern")
            if not any(r["role"] == row["role"] for r in compiled_rules):
                raise SystemExit(f"channels.json: {name}: one rule must use the channel's own role {row['role']!r}")
        channels.append({**row, "pattern": compiled, "exclude": excluded,
                         "compiled_rules": compiled_rules or None})
    return channels


def channel_rows_for_file(channels: list[dict]) -> list[dict]:
    """The channel rows as they are saved back to channels.json: the source fields only, so a row read and
    written again is unchanged apart from the id and date the run resolved. read_channels() derives compiled
    patterns, and dropping them here rather than at the call site means a newly derived key cannot be
    forgotten there — which is exactly how the feed job broke on 6 Dec 2026 (L154)."""
    return [{k: v for k, v in c.items() if k not in DERIVED_CHANNEL_KEYS} for c in channels]


def official_channels(labels, games: dict[str, dict]) -> dict[str, list[str]]:
    """Channel ID -> the companies (Q-IDs) it belongs to, for companies that make or publish a game here."""
    items = labels.get("items") if isinstance(labels, dict) else None
    if not isinstance(items, dict):
        return {}
    companies: set[str] = set()
    for game in games.values():
        for key in ("developers", "publishers"):
            companies.update(q for q in game.get(key) or [] if isinstance(q, str))
    channels: dict[str, list[str]] = {}
    for qid in sorted(companies, key=lambda q: int(q[1:]) if q[1:].isdigit() else 0):
        entry = items.get(qid)
        cid = entry.get("youtube") if isinstance(entry, dict) else None
        if isinstance(cid, str) and CHANNEL_ID.match(cid):
            channels.setdefault(cid, []).append(qid)
    return channels


def due_official(ids: list[str], slot: int, per_run: int = OFFICIAL_PER_RUN) -> tuple[list[str], int]:
    """(channels to read in this slot, slots in one full round). Each channel has a fixed slot from its ID,
    so nothing has to be remembered between runs and every channel is read once per round."""
    cycle = max(1, -(-len(ids) // per_run))
    due = [c for c in ids if int(hashlib.sha256(c.encode()).hexdigest()[:8], 16) % cycle == slot % cycle]
    return due, cycle


# --------------------------------------------------------------------------------------------
# Playlists (Vic, 4 Dec 2026 17:17): one playlist per game on many channels tells us the game when the
# video titles don't.

def api_get(endpoint: str, params: dict, key: str, get=http_get) -> dict:
    """One YouTube Data API call. Errors never show the URL (it holds the key)."""
    url = f"{API}{endpoint}?{urllib.parse.urlencode({**params, 'key': key})}"
    try:
        text = get(url)
    except LookupError:
        raise Transient("API answered 404") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise Transient("API reply is not JSON") from None
    if not isinstance(data, dict) or "error" in data:
        raise Transient("API answered with an error")
    return data


def channel_playlists(channel: str, api) -> list[tuple[str, str]]:
    """[(playlist id, title)] of a channel's public playlists (titles are used here and never stored)."""
    found, token = [], None
    while len(found) < MAX_PLAYLISTS:
        params = {"part": "snippet", "channelId": channel, "maxResults": 50, **({"pageToken": token} if token else {})}
        data = api("playlists", params)
        for item in data.get("items") or []:
            pid, title = item.get("id"), (item.get("snippet") or {}).get("title")
            if isinstance(pid, str) and re.match(r"^[0-9A-Za-z_-]{10,64}$", pid) and isinstance(title, str) and title.strip():
                found.append((pid, title.strip()))
        token = data.get("nextPageToken")
        if not token:
            break
    return found[:MAX_PLAYLISTS]


def uploads_playlist(channel: str) -> str:
    """A channel's uploads playlist. Every channel has one and its ID is the channel's, UC swapped for UU."""
    if not CHANNEL_ID.match(channel or ""):
        raise ValueError(f"not a channel ID: {channel!r}")
    return "UU" + channel[2:]


def playlist_page(playlist: str, api, token: str | None = None) -> tuple[list[dict], str | None]:
    """One page of a playlist (up to 50 videos, one quota unit) and the token for the next, None at the end."""
    params = {"part": "snippet,contentDetails", "playlistId": playlist, "maxResults": 50,
              **({"pageToken": token} if token else {})}
    data = api("playlistItems", params)
    found = []
    for item in data.get("items") or []:
        details, snippet = item.get("contentDetails") or {}, item.get("snippet") or {}
        video, day = details.get("videoId"), str(details.get("videoPublishedAt") or "")
        if isinstance(video, str) and VIDEO_ID.match(video) and re.match(r"^\d{4}-\d{2}-\d{2}T", day):
            found.append({"id": video, "title": str(snippet.get("title") or ""), "published": day[:10],
                          "position": snippet.get("position")})
            if reaction_hint(snippet.get("description")):
                found[-1]["reaction_hint"] = True
    return found, (data.get("nextPageToken") or None)


def playlist_videos(playlist: str, api) -> list[dict]:
    """[{"id", "title", "published", "position"}] of a playlist's public videos, in playlist order."""
    found, token = [], None
    while len(found) < MAX_ITEMS:
        page, token = playlist_page(playlist, api, token)
        found.extend(page)
        if not token:
            break
    return found[:MAX_ITEMS]


def playlist_match_title(title: str, owner_names) -> str:
    """C183 (Vic, 9 Dec 2026): a playlist title without the segments that only name the channel itself.
    AGirlAndAGame ends every playlist with "| AGirlAndAGame", CoryxKenshin writes "[CoryxKenshin]" or
    "| CoryxKenshin Gameplay" and Gab Smolders adds "(2023)"; matched whole, those words made ~20 single-game
    playlists "extra words", her current Black Flag Resynced among them, so their parts never arrived. A segment
    is left out only when it is the channel's own name followed by nothing but video words, so "Hollow Knight"
    on Hollow's channel is never touched. A year in brackets is NOT dropped: "Modern Warfare 2 (2022)" then
    matched the 2009 game, so a year can name the version and stays for Vic. If nothing would be left, the
    title is used as it was."""
    owners = {fold(n).replace(" ", "") for n in (owner_names or []) if isinstance(n, str) and fold(n)}
    kept = []
    for part in (p for p in SPLIT.split(title) if p and p.strip()):
        words = fold(part).split()
        if not words:
            continue
        owner_words = next((k for k in range(len(words), 0, -1) if "".join(words[:k]) in owners), 0)
        if owner_words and all(w in VIDEO_WORDS for w in words[owner_words:]):
            continue
        kept.append(part.strip())
    return " | ".join(kept) if kept else title


def refresh_playlists(cache: dict, channels: list[str], api, index, known, today: dt.date,
                      per_run: int = PLAYLIST_CHANNELS_PER_RUN, owners: dict | None = None) -> list[str]:
    """Reads the playlists of channels not read for PLAYLIST_DAYS (oldest first, `per_run` a run) and keeps,
    per channel, every playlist whose title names exactly one game: its game and its videos as
    [id, published, part]. A channel that fails keeps what was stored and is tried again next run."""
    due_by = (today - dt.timedelta(days=PLAYLIST_DAYS)).isoformat()
    due = sorted((c for c in channels if (cache.get(c) or {}).get("checked", "") <= due_by),
                 key=lambda c: ((cache.get(c) or {}).get("checked", ""), c))
    read = games = failed = 0
    for channel in due[:per_run]:
        try:
            kept = {}
            for pid, title in channel_playlists(channel, api):
                game, _, _ = match_game(playlist_match_title(title, (owners or {}).get(channel)), index, known,
                                        parts_allowed=True)
                if not game:
                    continue
                videos = playlist_videos(pid, api)
                # C175: the fourth column is the video's place in the playlist, which playlist_page()
                # already reads and this line used to drop. It is the only exact statement of part
                # order we can get: a part number in a title is often missing and an upload date only
                # guesses. Rows written before C175 have three columns and are read as position None.
                kept[pid] = {"game": game,
                             "videos": [[v["id"], v["published"], part_number(v["title"]),
                                         v["position"] if isinstance(v["position"], int) else None]
                                        for v in videos]}
                games += 1
        except Transient as error:
            failed += 1
            if failed >= GIVE_UP_AFTER:
                break
            continue
        cache[channel] = {"checked": today.isoformat(), "playlists": kept}
        read += 1
    lines = [f"Playlists: {read} channels read ({len(due)} were due), {games} playlists that name one game."]
    if len(due) > per_run:
        lines.append(f"{len(due) - per_run} channels' playlists wait for the next run.")
    if failed:
        lines.append(f"Warning: the playlists of {failed} channels could not be read; they are tried again next run.")
    return lines


def refresh_uploads(state: dict, channels: list[dict], api, index, known, games, today: str,
                    listed: dict[str, str] | None = None,
                    per_run: int = UPLOADS_CHANNELS_PER_RUN,
                    pages: int = UPLOADS_PAGES_PER_RUN) -> tuple[dict[str, dict], list[str]]:
    """C164: read a channel's uploads playlist, so its back catalogue is reachable past the 15 newest
    uploads the Atom feed gives. Capped at `pages` pages a channel a run with a stored cursor, so a long
    backfill arrives in batches a person can realistically approve. A channel that has finished is never
    read again -- the 3-hourly feed carries everything newer -- so this spends quota only while catching
    up. Returns (pool entries found, summary lines); `state` is updated in place and a channel that fails
    keeps what it had and is tried again next run."""
    # Vic, 10 Dec 2026: an awards channel walked before its titles were matched emoji-safe walks its
    # uploads again once from the newest, so a ceremony refused for a leading "🔴" is found. Each upload is
    # still kept only by the channel's own pattern, and known videos are merged, never duplicated.
    for channel in channels:
        cid = channel.get("id")
        if cid and channel.get("role") == AWARDS and (state.get(cid) or {}).get("awards_rule") != AWARDS_UPLOADS_RULE:
            state[cid] = {"awards_rule": AWARDS_UPLOADS_RULE}
    # C276 (Vic, 14 Dec 2026): a channel whose roles were widened (ACG: reviews only -> reviews, reactions and
    # discussions) carries `"rewalk": N` in channels.json; when its stored state has another number, its uploads
    # are walked again once from the newest, so the back catalogue its old roles dropped is found. Known videos
    # are merged, never duplicated.
    for channel in channels:
        cid, rewalk = channel.get("id"), channel.get("rewalk")
        if cid and isinstance(rewalk, int) and (state.get(cid) or {}).get("rewalk") != rewalk:
            state[cid] = {"rewalk": rewalk}
    # C228: platform channels are read from their feed only, never backfilled.
    due = [c for c in channels if c.get("id") and c.get("role") != PLATFORM
           and not (state.get(c["id"]) or {}).get("done")]
    due.sort(key=lambda c: ((state.get(c["id"]) or {}).get("checked", ""), c["id"]))
    found: dict[str, dict] = {}
    read = seen = kept = failed = finished = 0
    for channel in due[:per_run]:
        cid = channel["id"]
        was = dict(state.get(cid) or {})
        token = was.get("cursor") or None
        try:
            for _ in range(max(1, pages)):
                videos, token = playlist_page(uploads_playlist(cid), api, token)
                seen += len(videos)
                for video in videos:
                    entry = sort_video(video, channel, index, known, games, today, listed)
                    if entry:
                        found[video["id"]] = entry
                        kept += 1
                if not token:
                    break
        except (Transient, ValueError) as error:
            failed += 1
            state[cid] = {**was, "checked": today, "error": str(error)[:80]}
            continue
        state[cid] = {"checked": today, "cursor": token or "", "done": not token,
                      "rounds": int(was.get("rounds") or 0) + 1,
                      **({"awards_rule": was["awards_rule"]} if "awards_rule" in was else {}),
                      **({"rewalk": was["rewalk"]} if "rewalk" in was else {})}
        read += 1
        finished += 0 if token else 1
    left = sum(1 for c in channels if c.get("id") and c.get("role") != PLATFORM
               and not (state.get(c["id"]) or {}).get("done"))
    lines = [f"Uploads: {read} channels read past the feed's 15, {seen} videos seen, {kept} kept; "
             f"{finished} finished their backfill, {left} still to go."]
    if failed:
        lines.append(f"Warning: the uploads playlist of {failed} channels could not be read; "
                     "they keep what they had and are tried again next run.")
    return found, lines


def tag_index(index: dict[str, set[str]]) -> dict[str, set[str]]:
    """Game names with the spaces taken out, so "#SilentHillF" and the tag "silent hill f" both find them."""
    squeezed: dict[str, set[str]] = {}
    for name, games in index.items():
        squeezed.setdefault(name.replace(" ", ""), set()).update(games)
    return squeezed


def games_from_tags(tags: list[str], squeezed: dict[str, set[str]], known: set[str]) -> set[str]:
    """Every game the uploader's own tags and hashtags name. A tag matching several games counts only
    when exactly one of them is well known, so "resident evil" does not pull in a dozen items."""
    found: set[str] = set()
    for tag in tags:
        key = fold(tag).replace(" ", "")
        games = squeezed.get(key) or set()
        famous = games & known
        if len(key) < SHORT_TAG:
            # C212: 13 ACG reviews matched "SKIP" (a 2024 game) on the common word "skip". A short one-word
            # tag counts only for a well-known game, where it is far more likely to be meant.
            games = famous
        if len(games) == 1:
            found |= games
        elif len(famous) == 1:
            found |= famous
    return found


def title_contains_name(title: str, name: str) -> bool:
    """True when the game's folded name appears in the title as whole words."""
    words, wanted = fold(title).split(), name.split()
    if not wanted:
        return False
    return any(words[i:i + len(wanted)] == wanted for i in range(len(words) - len(wanted) + 1))


def names_of_game(index: dict[str, set[str]], game: str) -> list[str]:
    """Every folded name the index knows for one game."""
    return [name for name, games in index.items() if game in games]


def tag_names_known_or_titled(title: str, game: str, index: dict[str, set[str]], known: set[str]) -> bool:
    """C265 (Vic, 12 Dec 2026): a tag alone names a game only when the game is well known (it has English
    Wikipedia page views). For any other game the title must name it as well, because the tags of the
    playthrough channels are ordinary words -- "reaction", "scary game", "japanese", "multiplayer" -- and
    each of those is also the name of some obscure game in the catalogue."""
    if game in known:
        return True
    return any(title_contains_name(title, name) for name in names_of_game(index, game))


def tag_match_allowed(title: str, game: str, index: dict[str, set[str]]) -> bool:
    """C157 / L161 (Vic, 7 Dec 2026): a tag may fill a gap the title left, but it must never reverse a
    refusal the title matcher already made.

    IGN's "Final Fantasy 14 - Official Evercold Benchmark Trailer" was left unsure on purpose:
    names_only_the_game() saw the bare "14" after "final fantasy" and said, correctly, that this is a
    different game. The tags step then matched it to Final Fantasy (1987) on the single franchise
    hashtag "Final Fantasy", because the first game of a series carries the series' name -- and the
    1987 game got a trailer for a game released 23 years later.

    So: when the matched game's own name IS in the title and the rest of the title does not merely
    describe the video, the title matcher has already said no, and a hashtag does not overturn it.
    When the name is NOT in the title, the tag is adding something the title never had, which is the
    whole point of the step, and it is allowed through as before.
    """
    if not title:
        return True
    for name in names_of_game(index, game):
        if title_contains_name(title, name) and not names_only_the_game(title, name, False):
            return False
    return True


def game_from_tags(tags: list[str], squeezed: dict[str, set[str]], known: set[str]) -> str | None:
    """The one game the uploader's tags and hashtags name, or None (none, or several different games)."""
    found = games_from_tags(tags, squeezed, known)
    return next(iter(found)) if len(found) == 1 else None


def reset_old_tag_matches(pool: dict) -> int:
    """C157, one off: every tag match made before the guard existed is asked again.

    47 videos were matched on their tags alone, with nothing checking the tag against the title, so none
    of them is trustworthy -- the Final Fantasy one was simply the one Vic happened to see. Each goes back
    to "unsure" with its game removed and tags_checked cleared, so the next run asks its tags again under
    the new rule. One videos.list call covers 50 of them, so the whole re-check costs about one unit of
    API quota. Entries already carrying the current TAGS_RULE are left alone, so this runs once.
    """
    reset = 0
    for entry in pool.values():
        if entry.get("match") == "tags" and entry.get("tags_rule") != TAGS_RULE:
            entry["match"] = "unsure"
            entry.pop("game", None)
            entry.pop("tags_checked", None)
            reset += 1
    return reset


def recheck_alt_feeds(pool: dict, api, limit: int = FEED_CHECKS_PER_RUN) -> list[str]:
    """C212, once per video: read the title of every kept video and drop sign-language and audio-described
    feeds, which arrived before ALT_FEED existed. Award shows, news and trailers first, then oldest.
    50 titles per unit of quota. A failed call leaves the rest for the next run (L30, L156)."""
    due = [v for v, e in pool.items()
           if e.get("match") in STRONG + (AWARDS, "news") and e.get("feed_rule") != FEED_RULE]
    due.sort(key=lambda v: (pool[v].get("kind") not in FAST_KINDS, pool[v].get("first_seen", ""), v))
    dropped = asked = 0
    for start in range(0, min(len(due), limit), 50):
        batch = due[start:start + 50]
        try:
            data = api("videos", {"part": "snippet", "id": ",".join(batch), "maxResults": 50})
        except Exception as error:  # noqa: BLE001 -- any failure only defers
            return [f"Warning: second-feed check stopped ({type(error).__name__}); the rest is asked next run."]
        titles = {item.get("id"): (item.get("snippet") or {}).get("title", "") for item in data.get("items") or []}
        for video in batch:
            asked += 1
            if ALT_FEED.search(titles.get(video, "")):
                del pool[video]
                dropped += 1
            else:
                pool[video]["feed_rule"] = FEED_RULE
    left = max(0, len(due) - asked)
    return [f"Second feeds: {asked} kept videos checked, {dropped} sign-language or audio-described dropped"
            + (f", {left} left for later runs." if left else ".")] if asked else []


def category_conflict(kind: str, title: str, description: str) -> str | None:
    """Return a review cue only. A mention alone cannot establish what someone watched."""
    title = LEADING_DECOR.sub("", title)
    response = TRAILER_RESPONSE.search(title) or reaction_hint(description)
    if kind in REACTION_KINDS:
        if STRONG_PLAY.search(title) and not response:
            return "episode wording"
    elif response:
        return "response wording"
    elif kind in ("clip", "trailer", "playthrough") and REACTION.search(title):
        return "reaction wording"
    elif kind in ("clip", "trailer") and STRONG_PLAY.search(title):
        return "playthrough wording"
    return None


def audit_categories(pool: dict, today: dt.date, api, limit: int = 500) -> list[str]:
    """Rotate through every category monthly. Keep only dates and review cues."""
    cutoff = (today - dt.timedelta(days=30)).isoformat()
    retry = (today - dt.timedelta(days=7)).isoformat()
    due = sorted((v for v, e in pool.items() if e.get("category_checked", "") <= cutoff
                  and e.get("category_attempt", "") <= retry),
                 key=lambda v: (pool[v].get("category_attempt", ""), v))
    lines = []
    checked = attempted = 0
    for start in range(0, min(limit, len(due)), 50):
        batch = due[start:min(start + 50, limit)]
        try:
            data = api("videos", {"part": "snippet", "id": ",".join(batch),
                                  "fields": "items(id,snippet(title,description))", "maxResults": 50})
        except Exception as error:  # an optional audit must never prevent publication
            lines.append(f"Warning: category audit deferred ({type(error).__name__}).")
            break
        snippets = {item.get("id"): item.get("snippet") or {} for item in data.get("items") or []}
        for video in batch:
            entry = pool[video]
            entry["category_attempt"] = today.isoformat()
            attempted += 1
            snippet = snippets.get(video, {})
            if not snippet.get("title"):
                continue
            checked += 1
            entry["category_checked"] = today.isoformat()
            cue = category_conflict(entry["kind"], snippet["title"], snippet.get("description", ""))
            if not cue and entry.get("role") in ("official", "ign"):
                expected = classify(entry["role"], snippet["title"])
                if expected and expected != entry["kind"]:
                    cue = f"title suggests {expected}"
            if cue:
                entry["category_review"] = cue
                lines.append(f"Category review: {video} ({entry['kind']}, {cue}).")
            else:
                entry.pop("category_review", None)
    if due:
        lines.append(f"Category audit: {checked} checked, {attempted - checked} unanswered, "
                     f"{len(due) - checked} still due.")
    return lines


def recheck_reactions(pool: dict, api, limit: int = REACTION_CHECKS_PER_RUN, *, play_channels=()) -> list[str]:
    """Check titles and opening description hints once per rule version. Restore episodes only on
    playthrough channels. Keep whole-show reactions separate from game videos. 50 videos per
    unit of quota, oldest first. A failed call leaves the rest for the next run (L30, L156)."""
    due = [v for v, e in pool.items() if e.get("reaction_rule") != REACTION_RULE and (
        e.get("kind") == "playthrough" or
        (e.get("kind") == "reaction" and e.get("channel") in play_channels))]
    restored = 0
    # Handle newly imported playlist rows before the one-time backlog.
    due.sort(key=lambda v: (pool[v].get("reaction_rule") is not None, pool[v].get("first_seen", ""), v))
    moved = shows = asked = 0
    for start in range(0, min(len(due), limit), 50):
        batch = due[start:start + 50]
        try:
            data = api("videos", {"part": "snippet", "id": ",".join(batch), "maxResults": 50})
        except Exception as error:  # noqa: BLE001 -- any failure only defers
            return [f"Warning: reaction check stopped ({type(error).__name__}); the rest is asked next run."]
        snippets = {item.get("id"): item.get("snippet") or {} for item in data.get("items") or []}
        for video in batch:
            snippet = snippets.get(video, {})
            if not snippet.get("title"):
                continue                  # no answer for this one: asked again next run
            asked += 1
            entry = pool[video]
            entry["reaction_rule"] = REACTION_RULE
            title = LEADING_DECOR.sub("", snippet["title"])
            reaction = is_reaction_title(title, reaction_hint(snippet.get("description")))
            restore = not reaction and (STRONG_PLAY.search(title) or WALKTHROUGH.search(title))
            if (entry["kind"] == "playthrough" and reaction) or (entry["kind"] == "reaction" and restore):
                for key in ("category_review", "category_attempt", "category_checked"):
                    entry.pop(key, None)
            if entry["kind"] == "reaction":
                if restore:
                    entry.update(kind="playthrough", series_rule=SERIES_RULE)
                    part = part_number(title)
                    if part is not None:
                        entry["part"] = part
                    key = series_key(entry["channel"], title)
                    if key:
                        entry["series"] = key
                    restored += 1
                continue
            if not reaction:
                continue
            for key in ("part", "series", "series_rule", "position"):
                entry.pop(key, None)
            show = reacted_show(title)
            if show:
                for key in ("game",) + RESOLVED_KEYS:
                    entry.pop(key, None)
                entry.update(kind="show_reaction", match="show_reaction", show=show)
                shows += 1
            else:
                entry["kind"] = "reaction"
                if entry.get("match") == "series":   # its game came only from a playthrough series
                    entry.pop("game", None)
                    entry["match"] = "unsure"
                    entry["why"] = NO_NAME
            moved += 1
    left = max(0, len(due) - asked)
    return [f"Reactions (C250): {asked} videos checked, {moved} were reactions, {restored} returned to playthroughs"
            + (f" ({shows} to a whole show)" if shows else "")
            + (f", {left} left for later runs." if left else ".")] if asked else []


def rekey_series(pool: dict, api, limit: int = 2_500) -> list[str]:
    """C216, once per video: work out each stored playthrough part's series key again from its real title
    under the format-word rule. Titles are never stored, so they are read, 50 per unit of quota. A part
    that took its game only from a series ("series") and now has another key goes back to waiting and is
    asked again; a part matched by its own title or playlist keeps its game. A failed call leaves the rest
    for the next run (L30, L156)."""
    due = [v for v, e in pool.items() if e.get("kind") == "playthrough" and e.get("series_rule") != SERIES_RULE]
    due.sort(key=lambda v: (pool[v].get("first_seen", ""), v))
    moved = reset = asked = 0
    for start in range(0, min(len(due), limit), 50):
        batch = due[start:start + 50]
        try:
            data = api("videos", {"part": "snippet", "id": ",".join(batch), "maxResults": 50})
        except Exception as error:  # noqa: BLE001 -- any failure only defers
            return [f"Warning: series re-key stopped ({type(error).__name__}); the rest is asked next run."]
        titles = {item.get("id"): (item.get("snippet") or {}).get("title") for item in data.get("items") or []}
        for video in batch:
            asked += 1
            entry = pool[video]
            if titles.get(video) is None:          # deleted or private: nothing to read, keep as is
                entry["series_rule"] = SERIES_RULE
                continue
            key = series_key(entry["channel"], titles[video])
            if key != entry.get("series"):
                moved += 1
                if key:
                    entry["series"] = key
                else:
                    entry.pop("series", None)
                if entry.get("match") == "series":
                    entry["match"] = "unsure"
                    entry.pop("game", None)
                    entry.pop("tags_checked", None)
                    entry.pop("title_rule", None)
                    reset += 1
            entry["series_rule"] = SERIES_RULE
    left = max(0, len(due) - asked)
    return [f"Series keys (C216): {asked} parts read, {moved} moved to their own series, {reset} put back to "
            "waiting" + (f", {left} left for later runs." if left else ".")] if asked else []


def reset_title_checks(pool: dict) -> int:
    """C211, one off: every unsure video is asked once more, now that the index knows numeral names.

    A video whose title named no game we held was marked `tags_checked` and never looked at again. The
    index has since changed underneath it, so that verdict is stale, not final -- the same mistake as
    treating a network failure as an answer about the content (L156). Clearing `tags_checked` puts the
    video back in match_by_tags()'s oldest-first queue; `title_rule`, set there, stops a third asking.
    """
    reset = 0
    for entry in pool.values():
        if entry.get("match") == "unsure" and entry.get("title_rule") != TITLE_RULE:
            entry.pop("tags_checked", None)
            reset += 1
    return reset


def match_by_tags(pool: dict, api, index, known, games, today: str, limit: int = TAG_CHECKS_PER_RUN) -> list[str]:
    """Unsure videos not asked before get their title re-matched and their tags and description hashtags
    read once: the title names one game -> "exact" (C211), otherwise the tags name one -> "tags"."""
    due = sorted((v for v, e in pool.items()
                  if e.get("match") in ("unsure", "news") and not e.get("tags_checked")),
                 key=lambda v: (pool[v].get("first_seen", ""), v))[:limit]
    squeezed, matched, failed, mentioned, refused, retitled = tag_index(index), 0, 0, 0, 0, 0
    for start in range(0, len(due), 50):
        batch = due[start:start + 50]
        try:
            data = api("videos", {"part": "snippet", "id": ",".join(batch), "maxResults": 50})
        except Transient:
            failed += len(batch)
            continue
        for item in data.get("items") or []:
            video, snippet = item.get("id"), item.get("snippet") or {}
            if video not in pool:
                continue
            tags = [t for t in snippet.get("tags") or [] if isinstance(t, str)]
            tags += HASHTAG.findall(str(snippet.get("description") or ""))
            if pool[video].get("match") == "news":
                # A rough list of what the round-up talks about, from the uploader's own words. Never a
                # claim that the video is about those games, and it never gives a news item one game.
                named = sorted(g for g in games_from_tags(tags, squeezed, known) if g in games)[:NEWS_GAMES]
                if named:
                    pool[video]["games"] = named
                    mentioned += 1
                continue
            title, entry = str(snippet.get("title") or ""), pool[video]
            # C211: the title is asked again before the tags, because the index may have learnt a name
            # since this video was sorted. Its own verdict is re-recorded either way, so the run summary
            # keeps counting the real reason rather than the reason of an older index.
            again, candidates, why = match_title(title, index, known, entry.get("role") or "",
                                                 published=entry.get("published", ""), games=games)
            if again in games:
                entry.update(game=again, match="exact")
                for key in RESOLVED_KEYS:
                    entry.pop(key, None)
                retitled += 1
                continue
            entry["why"] = why
            if candidates:
                entry["candidates"] = candidates
            else:
                entry.pop("candidates", None)
            game = game_from_tags(tags, squeezed, known)
            if game in games and tag_match_allowed(title, game, index) and \
                    tag_names_known_or_titled(title, game, index, known):
                entry.update(game=game, match="tags", tags_rule=TAGS_RULE)
                for key in RESOLVED_KEYS:
                    entry.pop(key, None)
                matched += 1
            elif game in games:
                refused += 1
        for video in batch:
            pool[video]["tags_checked"] = today
            if pool[video].get("match") == "unsure":
                pool[video]["title_rule"] = TITLE_RULE
    lines = [f"Tags: {len(due) - failed} waiting videos asked, {matched} matched to one game by their tags or hashtags."]
    if retitled:
        lines.append(f"Titles: {retitled} waiting videos now name a game the index holds (C211).")
    if refused:
        lines.append(f"Tags: {refused} tag matches refused because the title already said a different game (C157).")
    if mentioned:
        lines.append(f"News: {mentioned} news videos list the games their tags mention.")
    if failed:
        lines.append(f"Warning: the tags of {failed} videos could not be read; asked again next run.")
    return lines


def listed_games(cache: dict) -> dict[str, str]:
    """Video -> game from the stored playlists; a video in playlists of two different games is left out."""
    seen: dict[str, set[str]] = {}
    for entry in cache.values():
        for playlist in (entry or {}).get("playlists", {}).values():
            for row in playlist.get("videos") or []:
                seen.setdefault(row[0], set()).add(playlist.get("game"))
    return {video: next(iter(games)) for video, games in seen.items() if len(games) == 1 and next(iter(games))}


def apply_playlists(pool: dict, cache: dict, roles: dict[str, str], games, today: str) -> tuple[int, int]:
    """Unsure pool videos found in a one-game playlist take that game ("playlist"); a playthrough channel's
    playlist also brings in its parts the feed no longer shows — but only for a series the channel is
    playing now (a playlist holding a video uploaded in the last BACKLOG_DAYS), not every playthrough the
    channel ever made (the first run brought in 3,586 old parts, Vic 4 Dec 18:01). Exact matches are never
    changed. Returns (videos matched, parts added)."""
    listed = listed_games(cache)
    matched = added = 0
    recent = (dt.date.fromisoformat(today) - dt.timedelta(days=BACKLOG_DAYS)).isoformat()
    for video, entry in pool.items():
        game = listed.get(video)
        if entry.get("match") == "unsure" and game in games:
            entry["game"], entry["match"] = game, "playlist"
            for key in RESOLVED_KEYS:
                entry.pop(key, None)
            matched += 1
    # Clean-up (4 Dec 2026): parts an earlier run brought in from a playlist that is not being played now
    # leave again, so a run made before this limit existed is undone by the next one.
    stale = set()
    for channel, entry in cache.items():
        for playlist in (entry or {}).get("playlists", {}).values():
            rows = playlist.get("videos") or []
            if not any(isinstance(row[1], str) and row[1] >= recent for row in rows):
                stale.update(row[0] for row in rows)
    for video in [v for v, e in pool.items() if v in stale and e.get("match") == "playlist" and e.get("role") == "playthrough"
                  and e.get("published", "") < recent]:
        del pool[video]
    for channel, entry in cache.items():
        if roles.get(channel) != "playthrough":
            continue
        for playlist in (entry or {}).get("playlists", {}).values():
            game = playlist.get("game")
            rows = playlist.get("videos") or []
            if game not in games or not any(isinstance(row[1], str) and row[1] >= recent for row in rows):
                continue
            for row in rows:
                video, published, part = row[0], row[1], row[2]
                position = row[3] if len(row) > 3 else None
                if video in pool or listed.get(video) != game:
                    continue
                pool[video] = {"channel": channel, "role": "playthrough", "kind": "playthrough", "published": published,
                               "match": "playlist", "game": game, "first_seen": today,
                               **({"part": part} if isinstance(part, int) else {}),
                               **({"position": position} if isinstance(position, int) else {})}
                added += 1
    return matched, added


# --------------------------------------------------------------------------------------------
# The run

def sort_video(video: dict, channel: dict, index, known, games, today: str,
               listed: dict[str, str] | None = None) -> dict | None:
    """The pool entry for one upload, or None when it is not kept. `listed` = video -> the game of the
    channel playlist it sits in (one game only)."""
    if ALT_FEED.search(video["title"]):
        return None                      # C212: a sign-language or audio-described second feed
    # C250: on a let's-play channel a reaction leaves Playthroughs for Reactions, before the channel's own
    # rules (Hollow's discussion rule would otherwise take "my thoughts … reacting live").
    # C267 (Vic, 12 Dec 2026): a discussion channel can opt in with `"reactions": true` (Mystic), so its reaction
    # videos go to Reactions while everything else stays a discussion.
    reacts = channel.get("role") == "playthrough" or channel.get("reactions") is True
    chosen = choose_role(channel, video["title"])
    is_podcast = chosen is not None and chosen[0] == PODCAST
    if reacts and not is_podcast and is_reaction_title(video["title"], video.get("reaction_hint", False)):
        show = reacted_show(video["title"])
        if show:
            return {"channel": channel["id"], "role": "playthrough", "kind": "show_reaction",
                    "published": video["published"], "match": "show_reaction", "show": show,
                    "first_seen": today, "reaction_rule": REACTION_RULE}
        chosen = ("playthrough", "reaction")
    if chosen is None:
        return None
    role, kind = chosen
    if role in GAMELESS:
        # A news round-up names many games or none, so it is never matched to one. It is kept with no
        # game at all; the tags step below adds the games it mentions, as a rough list (Vic, 6 Dec 2026).
        # C140: an awards ceremony likewise, and its day is set by date_ceremonies() below.
        entry = {"channel": channel["id"], "role": role, "kind": kind, "published": video["published"],
                 "match": GAMELESS[role], "first_seen": today}
        show = show_name(channel, video["title"]) if role in SHOWS or role == PODCAST else None
        if isinstance(show, str) and show.strip():
            entry["show"] = show.strip()[:80]
        if role == PODCAST:
            # The episode number is a fact the card needs ("Spawncast #491"); nothing else of the title is kept.
            number = EPISODE.search(LEADING_DECOR.sub("", video["title"]))
            if number:
                entry["episode"] = int(number.group(1))
        return entry
    owners = [channel.get("name"), channel.get("handle")]
    title = PLATFORM_TAIL.sub("", SHOW_SUFFIX.sub("", video["title"])) if role == PLATFORM else video["title"]
    game, candidates, why = match_title(title, index, known, role, owners, video["published"], games)
    by_playlist = None
    if game is None and listed and listed.get(video["id"]) in games:
        game = by_playlist = listed[video["id"]]
        candidates = []
    if game is None and role in ("official", "ign") and not candidates:
        return None                      # names no game: not something Vic should have to look at
    if game is None and role == PLATFORM:
        return None                      # C228: a fallback source keeps exact matches only, never a review queue
    entry = {"channel": channel["id"], "role": role, "kind": kind, "published": video["published"],
             "match": ("playlist" if by_playlist else "exact") if game else "unsure", "first_seen": today}
    if game:
        entry["game"] = game
    else:
        entry["why"] = why                    # C168: which gate refused, so the summary can rank them
        if candidates:
            entry["candidates"] = candidates
    if kind == "reaction":
        entry["reaction_rule"] = REACTION_RULE
    if kind == "playthrough":
        entry["reaction_rule"] = REACTION_RULE
        part = part_number(video["title"])
        if part is not None:
            entry["part"] = part
        key = series_key(channel["id"], video["title"])
        if key:
            entry["series"] = key
        entry["series_rule"] = SERIES_RULE
    if role == "ign" and kind == "trailer":
        entry["via"] = "IGN"
    if role == PLATFORM and kind == "trailer":
        entry["via"] = (channel.get("name") or "")[:80]
    if role == "official" and game:
        makers = set(games.get(game, {}).get("developers") or []) | set(games.get(game, {}).get("publishers") or [])
        entry["studio"] = bool(makers & set(channel.get("companies") or []))
    return entry


def match_hooked(title: str, index, known, owners=(), published: str = "", details: dict | None = None) -> str | None:
    """C212 (Vic, 10 Dec 2026): playthrough channels title their parts "<hook> | <game> Part N | <channel>".
    match_game() rightly refuses the whole title (the hook is more than describing words), so AGirlAndAGame,
    Nemesis, Marz and jacksepticeye arrived only through playlists, when they had one. Here each segment is
    matched alone; the title names a game only when exactly one segment names exactly one game, that segment's
    name is more than numbers and dividing words ("Chapter 5" is not a name), and every other segment names
    no game at all (no candidates), so "Elden Ring | Dark Souls" can never pass. Measured on the newest 15
    uploads of all 16 hand-picked channels: 25 found, 0 wrong (the one wrong in the first prototype,
    "Azurael's Circle: Chapter 5", is what the name rule closes)."""
    title = playlist_match_title(HASH_PART.sub(r" part \1", title), list(owners))
    segments = [s for s in SPLIT.split(title) if s and s.strip()]
    if len(segments) < 2:
        return None
    found = None
    for segment in segments:
        game, candidates, why = match_game(segment, index, known, parts_allowed=True,
                                           published=published, details=details)
        if game:
            if found is not None or not substantive_name(segment, game, index):
                return None
            found = game
        elif candidates or why != NO_NAME:
            return None
    return found


def substantive_name(segment: str, game: str, index) -> bool:
    """The part of the segment that named the game holds at least one word that is not a number, a video
    word or a dividing word."""
    for name in names_of_game(index, game):
        if title_contains_name(segment, name):
            if any(w not in VIDEO_WORDS and w not in STRUCTURE_WORDS and not w.isdigit() for w in name.split()):
                return True
    return False


def match_title(title: str, index, known, role: str, owners=(), published: str = "",
                games: dict | None = None) -> tuple[str | None, list, str | None]:
    """match_game(), then the hook rule for playthroughs it refused for extra words (C212)."""
    game, candidates, why = match_game(title, index, known, parts_allowed=role == "playthrough",
                                       published=published, details=games)
    if game is None and role == "playthrough" and why == EXTRA_WORDS:
        hooked = match_hooked(title, index, known, owners, published, games)
        if hooked and near_a_release(hooked, published, games or {}):
            return hooked, [], None
    return game, candidates, why


def near_a_release(game: str, published: str, games: dict) -> bool:
    """True when the video came out within HOOK_YEARS of one of the game's release dates (any platform,
    re-releases included). Unknown dates refuse: the hook rule never guesses."""
    try:
        when = int(published[:4])
    except (TypeError, ValueError):
        return False
    stamps = (str(r.get("time", "")).lstrip("+")[:4] for r in (games.get(game) or {}).get("release_dates") or [])
    years = {int(y) for y in stamps if y.isdigit()}      # Wikidata writes "1998-11-21T…", sometimes "+1998-…"
    return any(year - 1 <= when <= year + HOOK_YEARS for year in years)


def follow_series(pool: dict) -> int:
    """Unsure playthrough parts take the game of their series once any part of it was matched exactly
    (later also by Vic in Studio). They are marked "series", never "exact". Returns how many changed."""
    known: dict[str, set[str]] = {}
    for entry in pool.values():
        if entry.get("series") and entry.get("match") in ("exact", "playlist") and entry.get("game"):
            known.setdefault(entry["series"], set()).add(entry["game"])
    changed = 0
    for entry in pool.values():
        games = known.get(entry.get("series") or "")
        if entry.get("match") == "unsure" and games and len(games) == 1:
            entry["game"], entry["match"] = next(iter(games)), "series"
            for key in RESOLVED_KEYS:
                entry.pop(key, None)
            changed += 1
    return changed


def oembed_status(video: str, opener=urllib.request.urlopen, sleep=time.sleep) -> int | None:
    """200 playable, 401/403 private or not embeddable, 404 deleted; None when YouTube did not answer."""
    request = urllib.request.Request(OEMBED.format(id=video), headers={"User-Agent": USER_AGENT})
    for wait in (0, 5):
        if wait:
            sleep(wait)
        try:
            with opener(request, timeout=15) as response:
                response.read(20_000)
            sleep(PAUSE)
            return 200
        except urllib.error.HTTPError as error:
            if error.code in (401, 403, 404):
                sleep(PAUSE)
                return error.code
            if error.code not in (429, 500, 502, 503, 504):
                return None
        except (urllib.error.URLError, OSError, ValueError):
            pass
    return None


class _KeepRedirect(urllib.request.HTTPRedirectHandler):
    """Reports a redirect as an HTTPError instead of following it, which is the whole signal here."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def shorts_status(video: str, opener=None, sleep=time.sleep) -> bool | None:
    """True when the video is a YouTube Short, False when it is not, None when YouTube did not answer.
    /shorts/<id> stays put for a Short and redirects to /watch?v=<id> for everything else."""
    if opener is None:
        opener = urllib.request.build_opener(_KeepRedirect).open
    request = urllib.request.Request(SHORTS.format(id=video), headers={"User-Agent": USER_AGENT},
                                     method="HEAD")
    for wait in (0, 5):
        if wait:
            sleep(wait)
        try:
            with opener(request, timeout=15) as response:
                code = response.status
            sleep(PAUSE)
            return code == 200
        except urllib.error.HTTPError as error:
            if error.code in (301, 302, 303, 307, 308):
                sleep(PAUSE)
                return False
            if error.code in (401, 403, 404):
                sleep(PAUSE)
                return None          # gone or blocked: the playable check already handles those
            if error.code not in (429, 500, 502, 503, 504):
                return None
        except (urllib.error.URLError, OSError, ValueError):
            pass
    return None


def check_shorts(pool: dict, today: dt.date, status=shorts_status, limit: int = SHORTS_PER_RUN) -> list[str]:
    """C143: mark each video `short` once, oldest backlog first, so DropSlate can leave Shorts out. A video
    is asked about only once; a run that gets no answer leaves it unmarked and it is retried next run.
    Never stops the run, and never changes a video that has already been answered."""
    due = [v for v, e in pool.items() if "short" not in e and e.get("match") != NOT_A_GAME]
    # C199: the same order as the playable check (news, trailers and award shows first, then newest),
    # because DropSlate publishes a playable video whose `short` is still unknown. Oldest-first let a
    # new news Short -- GameLinked posts them -- be checked playable and published before this asked.
    due.sort(key=lambda v: (pool[v].get("kind") in FAST_KINDS,
                            pool[v].get("published") or pool[v].get("first_seen") or "", v), reverse=True)
    checked = shorts = failed = 0
    in_a_row = 0
    for video in due[:limit]:
        if in_a_row >= GIVE_UP_AFTER:
            break
        answer = status(video)
        if answer is None:
            failed += 1
            in_a_row += 1
            continue
        in_a_row = 0
        pool[video]["short"] = answer
        pool[video]["short_checked"] = today.isoformat()
        checked += 1
        shorts += answer
    left = len(due) - checked - failed
    lines = [f"Shorts check: {checked} checked, {shorts} are Shorts ({len(due)} were unmarked)."]
    if left > 0:
        lines.append(f"{left} Shorts checks wait for the next run.")
    if failed:
        lines.append(f"Warning: {failed} Shorts checks got no answer from YouTube; they are retried next run.")
    return lines


def video_shapes(videos: list[str], api) -> dict[str, tuple[int, int]]:
    """{video: (width, height)} from one videos.list call of up to SHAPE_BATCH ids, one quota unit.
    part=player with a maxWidth makes the API size the player to the video's own shape, so the numbers
    it returns are the answer. A video the API does not return (private, gone, region-blocked) simply
    has no entry and is asked again on a later run."""
    params = {"part": "player", "id": ",".join(videos[:SHAPE_BATCH]), "maxWidth": SHAPE_WIDTH}
    data = api("videos", params)
    found = {}
    for item in data.get("items") or []:
        video, player = item.get("id"), item.get("player") or {}
        width, height = player.get("embedWidth"), player.get("embedHeight")
        # The API documents these as longs but has been seen to send them as strings; both are accepted,
        # and anything else is no answer rather than a guess.
        try:
            width, height = int(width), int(height)
        except (TypeError, ValueError):
            continue
        if isinstance(video, str) and VIDEO_ID.match(video) and width > 0 and height > 0:
            found[video] = (width, height)
    return found


def check_shapes(pool: dict, today: dt.date, api, limit: int = SHAPES_PER_RUN,
                 shapes=video_shapes) -> list[str]:
    """C175: mark each video `vertical` once, oldest backlog first, so DropSlate can leave vertical
    videos out whether or not YouTube calls them Shorts. Vic's rule of 9 Dec 2026: taller than wide and
    nothing else, so a square or 4:3 upload stays. A video is asked about once; a run that gets no
    answer leaves it unmarked and it is retried. Never stops the run (L30)."""
    if api is None:
        return ["Shapes: not checked (no YOUTUBE_API_KEY); videos keep the marks they had."]
    due = [v for v, e in pool.items() if "vertical" not in e and e.get("match") != NOT_A_GAME]
    # C212: award shows, news and trailers first, as in the playable queue (C199): The Game Awards' vertical
    # livestream sat behind 4,368 older videos on 10 Dec.
    due.sort(key=lambda v: (pool[v].get("kind") not in FAST_KINDS, pool[v].get("first_seen", ""), v))
    checked = vertical = failed = 0
    for start in range(0, min(len(due), limit), SHAPE_BATCH):
        batch = due[start:start + SHAPE_BATCH]
        try:
            found = shapes(batch, api)
        except Transient:
            failed += len(batch)
            break
        for video in batch:
            size = found.get(video)
            if size is None:
                failed += 1
                continue
            pool[video]["vertical"] = size[1] > size[0]
            pool[video]["shape_checked"] = today.isoformat()
            checked += 1
            vertical += size[1] > size[0]
    left = len(due) - checked - failed
    lines = [f"Shapes check: {checked} checked, {vertical} are taller than wide ({len(due)} were unmarked)."]
    if left > 0:
        lines.append(f"{left} shape checks wait for the next run.")
    if failed:
        lines.append(f"Warning: {failed} shape checks got no answer from YouTube; they are retried next run.")
    return lines


# C258 (Vic, 12 Dec 2026, card: "Fetch view counts"): DropSlate's Videos sections sort by Most viewed, so every
# video DropSlate may show carries YouTube's own view count. videos.list part=statistics, 50 ids for one quota
# unit. The YouTube API Services terms let a statistic be kept for 30 days, so every count is asked again
# after VIEWS_REFRESH_DAYS. Never-asked videos first, newest first (a new trailer gets its count the same
# day), then the oldest counts. Missing or failed refreshes keep readings only within the retention window.
VIEWS_BATCH = 50
VIEWS_PER_RUN = 2_000           # 40 units a run; ~15,500 shown videos counted in a day, ~10 units a day after
VIEWS_REFRESH_DAYS = 30
SHOWN = STRONG + ("news", AWARDS, SHOWCASE, PODCAST, "show_reaction")


def view_counts(videos: list[str], api) -> dict[str, int]:
    """{video: view count} from one videos.list call of up to VIEWS_BATCH ids, one quota unit."""
    data = api("videos", {"part": "statistics", "id": ",".join(videos[:VIEWS_BATCH])})
    found = {}
    for item in data.get("items") or []:
        video, count = item.get("id"), (item.get("statistics") or {}).get("viewCount")
        if isinstance(video, str) and VIDEO_ID.match(video) and isinstance(count, str) and count.isdigit():
            found[video] = int(count)
    return found


def view_reading_date(value) -> dt.date | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return dt.date.fromisoformat(value)
        except ValueError:
            pass
    return None


def expire_views(videos: dict, today: dt.date) -> None:
    """Expire each count using its own reading date, including counts with no usable date."""
    cutoff = today - dt.timedelta(days=VIEWS_REFRESH_DAYS)
    for entry in videos.values():
        if not isinstance(entry, dict):
            continue
        for count, checked in (("views", "views_checked"), ("views_before", "views_before_checked")):
            reading = view_reading_date(entry.get(checked))
            if type(entry.get(count)) is not int or reading is None or not cutoff <= reading <= today:
                entry.pop(count, None)
                entry.pop(checked, None)


def record_views(entry: dict, count: int, today: dt.date) -> None:
    if "views" in entry:
        entry["views_before"] = entry["views"]
        entry["views_before_checked"] = entry["views_checked"]
    entry["views"] = count
    entry["views_checked"] = today.isoformat()


def check_views(pool: dict, today: dt.date, api, limit: int = VIEWS_PER_RUN, counts=view_counts) -> list[str]:
    if api is None:
        expire_views(pool, today)
        return ["Views: not counted (no YOUTUBE_API_KEY)."]
    cutoff = today - dt.timedelta(days=VIEWS_REFRESH_DAYS)
    readings = {v: view_reading_date(e.get("views_checked")) if type(e.get("views")) is int else None
                for v, e in pool.items() if e.get("match") in SHOWN}
    never = sorted((v for v, reading in readings.items() if reading is None or reading > today),
                   key=lambda v: (pool[v].get("published") or pool[v].get("first_seen") or "", v), reverse=True)
    stale = sorted((v for v, reading in readings.items() if reading is not None and reading <= cutoff),
                   key=lambda v: (readings[v], v))
    due = (never + stale)[:limit]
    expire_views(pool, today)
    counted = failed = missing = 0
    for start in range(0, len(due), VIEWS_BATCH):
        batch = due[start:start + VIEWS_BATCH]
        try:
            found = counts(batch, api)
        except Transient:
            failed += len(batch)
            continue
        for video in batch:
            if video in found:
                record_views(pool[video], found[video], today)
                counted += 1
            else:
                missing += 1
    left = len(never) + len(stale) - counted - failed - missing
    lines = [f"Views: {counted} counted ({len(never)} never counted, {len(stale)} older than {VIEWS_REFRESH_DAYS} days before this run)."]
    if left > 0:
        lines.append(f"Views: {left} wait for the next run.")
    if failed:
        lines.append(f"Warning: {failed} view counts got no answer from YouTube; they are asked again next run.")
    return lines


def ceremony_starts(videos: list[str], api) -> dict[str, tuple[str, str]]:
    """{video: (start time, "actual" | "scheduled" | "upload")} from one videos.list call of up to
    CEREMONY_BATCH ids, one quota unit. A video that was never a live stream answers with no
    liveStreamingDetails and is marked "upload"; one the API does not return has no entry and is asked
    again on a later run."""
    data = api("videos", {"part": "liveStreamingDetails", "id": ",".join(videos[:CEREMONY_BATCH])})
    found = {}
    for item in data.get("items") or []:
        video, live = item.get("id"), item.get("liveStreamingDetails")
        if not (isinstance(video, str) and VIDEO_ID.match(video)):
            continue
        if not isinstance(live, dict):
            found[video] = ("", "upload")
            continue
        for key, how in (("actualStartTime", "actual"), ("scheduledStartTime", "scheduled")):
            when = live.get(key)
            if isinstance(when, str) and re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", when):
                found[video] = (when, how)
                break
        else:
            found[video] = ("", "upload")
    return found


def local_day(when: str, zone: str | None) -> tuple[str, bool]:
    """(the day `when` falls on in `zone`, True) -- or its UTC day and False when the zone is missing or
    unknown to this machine, so the caller can warn instead of guessing."""
    moment = dt.datetime.fromisoformat(when.replace("Z", "+00:00"))
    if zone:
        try:
            from zoneinfo import ZoneInfo
            return moment.astimezone(ZoneInfo(zone)).date().isoformat(), True
        except Exception:   # zoneinfo raises several types for an unknown or unavailable zone
            pass
    return moment.astimezone(dt.timezone.utc).date().isoformat(), False


def date_ceremonies(pool: dict, today: dt.date, api, zones: dict[str, str],
                    starts=ceremony_starts) -> list[str]:
    """C140: give every awards video the day its ceremony was held, in the show's own time zone. A show
    that has not started yet is asked again every run, because a schedule can move; one that has started,
    or was never a live stream, is settled and never asked again. Never stops the run (L30)."""
    due = [v for v, e in pool.items() if e.get("match") in SHOWS and e.get("held_from") not in ("actual", "upload", "list")]
    if not due:
        return []
    if api is None:
        return [f"Warning: {len(due)} awards videos have no ceremony day yet and none can be read without "
                "YOUTUBE_API_KEY; their cards carry the upload date until a run with the key."]
    settled = scheduled = failed = 0
    no_zone = set()
    for start in range(0, len(due), CEREMONY_BATCH):
        batch = due[start:start + CEREMONY_BATCH]
        try:
            found = starts(batch, api)
        except Transient:
            failed += len(batch)
            continue
        for video in batch:
            entry = pool[video]
            if video not in found:
                failed += 1
                continue
            when, how = found[video]
            entry["held_checked"] = today.isoformat()
            entry["held_from"] = how
            if how == "upload":
                entry.pop("held", None)    # an ordinary upload keeps its own date
                settled += 1
                continue
            day, zoned = local_day(when, zones.get(entry.get("channel")))
            if not zoned:
                no_zone.add(entry.get("channel"))
            entry["held"] = entry["published"] = day
            settled += how == "actual"
            scheduled += how == "scheduled"
    lines = [f"Awards: {len(due)} ceremony videos dated ({settled} settled, {scheduled} still to start)."]
    if no_zone:
        lines.append(f"Warning: {len(no_zone)} awards channels have no usable time_zone in channels.json; "
                     "their ceremonies are dated by the UTC day.")
    if failed:
        lines.append(f"Warning: {failed} ceremony dates got no answer from YouTube; they are retried next run.")
    return lines


def check_playable(pool: dict, today: dt.date, status=oembed_status, limit: int = CHECK_PER_RUN) -> list[str]:
    """Step 2b (B98): new videos are checked the day they arrive, every video again weekly. A dead video is
    kept with playable false (DropSlate hides it) and comes back by itself when it plays again."""
    due_by = (today - dt.timedelta(days=RECHECK_DAYS)).isoformat()
    due = [v for v, e in pool.items()
           if (not e.get("checked") or e["checked"] <= due_by) and e.get("match") != NOT_A_GAME]
    # C188 (Vic, 9 Dec 2026): videos never checked go first, NEWEST published first. They used to go in
    # video-id order, which is random, so when C185 brought in ~4,100 old playthrough parts at once a trailer
    # uploaded today could wait ~15 runs (about two days) behind them before DropSlate could show it.
    # C199 (Vic, 9 Dec 2026): news round-ups, trailers and award shows are never slowed down by other
    # work. A backfill can bring thousands of old playthrough parts in at once (C185: ~4,100), so these
    # three kinds go to the front of the never-checked queue whatever their date, then newest first.
    fresh = sorted((v for v in due if not pool[v].get("checked")),
                   key=lambda v: (pool[v].get("kind") in FAST_KINDS,
                                  pool[v].get("published") or pool[v].get("first_seen") or "", v), reverse=True)
    rechecks = sorted((v for v in due if pool[v].get("checked")), key=lambda v: (pool[v]["checked"], v))
    due = fresh + rechecks
    checked = dead = back = failed = 0
    in_a_row = 0
    for video in due[:limit]:
        if in_a_row >= GIVE_UP_AFTER:
            break
        code = status(video)
        if code is None:
            failed += 1
            in_a_row += 1
            continue
        in_a_row = 0
        entry, was = pool[video], pool[video].get("playable")
        entry["checked"] = today.isoformat()
        checked += 1
        if code == 200:
            entry["playable"] = True
            entry.pop("dead", None)
            back += was is False
        else:
            entry["playable"] = False
            entry["dead"] = "deleted" if code == 404 else "private"
            dead += was is not False
    lines = [f"Playable check: {checked} checked ({len(due)} were due), {dead} newly hidden as private or deleted, "
             f"{back} back again."]
    if len(due) > limit:
        lines.append(f"{len(due) - limit} checks wait for the next run.")
    if failed:
        lines.append(f"Warning: {failed} playable checks got no answer from YouTube; they are retried next run.")
    return lines


# C231 (Vic, 10 Dec 2026): the main stream of every show year, checked by hand on the show's own channel.
# The Game Awards titled its early streams "Official Stream" or "Full Show", which no pattern for today's
# "Official ... Livestream" titles should accept, and the uploads walk takes days to reach them. Each row is
# kept like a ceremony found by the feed (its kind, its match, its own day) and is still oEmbed-checked.
MAIN_STREAMS_FILE = "sources/youtube-feeds/main-streams.json"
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def read_main_streams(path=None) -> list[dict]:
    path = Path(path or ROOT / MAIN_STREAMS_FILE)
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("streams") if isinstance(data, dict) and data.get("format") == 1 else None
    if not isinstance(rows, list):
        raise SystemExit(f"{MAIN_STREAMS_FILE}: expected format 1 with a streams list")
    for row in rows:
        if not (isinstance(row, dict) and VIDEO_ID.match(str(row.get("id", ""))) and CHANNEL_ID.match(str(row.get("channel", "")))
                and row.get("kind") in SHOWS and DAY.match(str(row.get("held", "")))
                and isinstance(row.get("show"), str) and row["show"].strip() and isinstance(row.get("note"), str)):
            raise SystemExit(f"{MAIN_STREAMS_FILE}: bad row {row!r} (id, channel, kind, show, held, note)")
    return rows


def apply_main_streams(pool: dict, rows: list[dict], today: str) -> list[str]:
    """Every listed main stream is in the pool as its show's video for that day. Nothing else is touched:
    a vertical, ASL or audio-described copy is never listed, so it stays wherever the feed left it."""
    added = 0
    for row in rows:
        old = pool.get(row["id"]) or {}
        entry = {**old, "channel": row["channel"], "role": row["kind"], "kind": row["kind"],
                 "match": GAMELESS[row["kind"]], "published": row["held"], "held": row["held"],
                 "held_from": "list", "show": row["show"].strip()[:80],
                 "first_seen": old.get("first_seen") or today}
        for key in ("game", *RESOLVED_KEYS):
            entry.pop(key, None)
        if entry != old:
            added += 0 if old.get("held_from") == "list" else 1
            pool[row["id"]] = entry
    return [f"Main streams (C231): {len(rows)} listed, {added} added or corrected."] if rows else []


def merge(stored: dict, fresh: dict, today: dt.date) -> dict:
    """Stored pool + this run's entries. An entry keeps its first_seen; an exact match is never replaced
    by a weaker one; unsure entries nobody matched leave after UNSURE_DAYS."""
    pool = {video: dict(entry) for video, entry in stored.items()}
    for video, entry in fresh.items():
        old = pool.get(video)
        if old:
            if old.get("match") in KEEP and entry.get("match") == "unsure":
                continue
            # C211: title_rule rides with tags_checked. Without it, a waiting video still in the feed's
            # newest 15 lost its marker every run and was asked again every 3 hours.
            kept = {k: old[k] for k in ("first_seen", "checked", "playable", "dead", "tags_checked",
                                        "title_rule", "feed_rule", "series_rule", "reaction_rule", "short", "short_checked", "vertical", "shape_checked", "views", "views_checked", "views_before", "views_before_checked",
                                        "ign_pass", "ign_pending", "ign_block", "position", "games", "held", "held_from", "held_checked")
                    if k in old}
            if old.get("kind") == entry.get("kind"):
                for key in ("category_checked", "category_attempt", "category_review"):
                    if key in old:
                        kept[key] = old[key]
            if entry.get("kind") and entry["kind"] != "playthrough":
                kept.pop("position", None)
                kept.pop("series_rule", None)
            if "reaction_rule" in entry:
                kept.pop("reaction_rule", None)
            # C225: a show name comes from today's rule; an older entry keeps its own only if the rule gives none.
            if "show" in old and "show" not in entry:
                kept["show"] = old["show"]
            entry = {**entry, **kept}
        # C140: a ceremony's day replaces the date its stream page was created; the feed sends the
        # creation date again every run, so the stored day is put back here.
        if isinstance(entry.get("held"), str):
            entry["published"] = entry["held"]
        pool[video] = entry
    limit = (today - dt.timedelta(days=UNSURE_DAYS)).isoformat()
    return {v: e for v, e in pool.items() if e.get("match") in KEEP or e.get("first_seen", "9") >= limit}


def release_event_named(pool: dict) -> int:
    """Videos held for a game in NAMED_AFTER_AN_EVENT go back to waiting with their game removed. Runs
    every time (cheap), so a match made by any route before or after this rule is undone."""
    released = 0
    for entry in pool.values():
        if entry.get("game") in NAMED_AFTER_AN_EVENT and entry.get("match") in STRONG:
            entry["match"] = "unsure"
            entry.pop("game", None)
            for key in RESOLVED_KEYS:
                entry.pop(key, None)
            released += 1
    return released


def read_assigned(path: Path | None = None) -> dict | None:
    """The hand-assigned list, or None when the file is missing or broken (that costs only the list, L30)."""
    path = path or ASSIGNED_FILE
    if not path.exists():
        return None
    stored = read_json(path, "Video pool hand-assigned list")
    videos = stored.get("videos") if isinstance(stored, dict) else None
    return videos if isinstance(videos, dict) else None


def apply_assigned(pool: dict, assigned) -> list[str]:
    """C265: give each listed video the game Vic chose. Applied last in a run, so it beats a title, tag or
    playlist match made earlier in the same run. An id the pool does not hold yet is counted, not an error:
    it is applied on the run that brings it in."""
    if not isinstance(assigned, dict):
        return ["Warning: the hand-assigned list is not an object; nothing applied."]
    done = waiting = bad = changed = 0
    for video, game in sorted(assigned.items()):
        if not (isinstance(video, str) and VIDEO_ID.match(video) and isinstance(game, str) and QID.fullmatch(game)):
            bad += 1
            continue
        entry = pool.get(video)
        if entry is None:
            waiting += 1
            continue
        if entry.get("game") != game or entry.get("match") != "exact" or entry.get("assigned") != "vic":
            changed += 1
        entry.update(game=game, match="exact", assigned="vic")
        for key in RESOLVED_KEYS:
            entry.pop(key, None)
        done += 1
    lines = [f"Hand-assigned: {done} videos hold the game Vic gave them ({changed} changed this run)."]
    if waiting:
        lines.append(f"Hand-assigned: {waiting} listed videos are not in the pool yet; applied when they arrive.")
    if bad:
        lines.append(f"Warning: {bad} hand-assigned entries are not a video id and a Q-id; ignored.")
    return lines


def apply_not_a_game(pool: dict, verdicts) -> list[str]:
    """C170: mark the videos Vic has judged to name no game in this catalogue. Applied straight after
    merge() and before the checks, so the same run already stops spending time on them.

    Only a waiting video can be given the verdict: a video that has since matched a game is left alone
    and reported, because the verdict was written when it was unsure and the match is the newer fact.
    An id the pool does not hold is not an error — a video leaves the pool for other reasons, and the
    list is hand-kept."""
    if not isinstance(verdicts, list):
        return ["Warning: not-a-game list is not a list; no verdicts applied."]
    wanted = {v for v in verdicts if isinstance(v, str) and VIDEO_ID.match(v)}
    bad = len(verdicts) - len(wanted)
    marked = matched = 0
    for video in sorted(wanted):
        entry = pool.get(video)
        if entry is None:
            continue
        if entry.get("match") == NOT_A_GAME:
            marked += 1
            continue
        if entry.get("match") != "unsure":
            matched += 1
            continue
        entry["match"] = NOT_A_GAME
        entry.pop("why", None)
        entry.pop("candidates", None)
        marked += 1
    lines = [f"Not a game: {marked} videos held as Vic's verdict ({len(wanted)} on the list)."]
    if matched:
        lines.append(f"Warning: {matched} on the not-a-game list have since matched a game and were "
                     "left as they are; take them off the list.")
    if bad:
        lines.append(f"Warning: {bad} entries on the not-a-game list are not video ids; ignored.")
    return lines


# IGN covers films and television as well as games. Cache only the decision for
# this particular match, never YouTube titles, descriptions or tags.
GAME_CUE = re.compile(r"\b(?:gameplay|video game|PS[45]|Xbox|Nintendo Switch|Steam|PC gaming)\b", re.I)


def screen_ign(pool, stored, api, index):
    """Check automatic IGN trailer matches, including the existing back catalogue."""
    due = {}
    for video, entry in pool.items():
        if entry.get("role") != "ign" or entry.get("kind") != "trailer" or entry.get("assigned"):
            continue
        if entry.get("match") in STRONG:
            proposal = [entry["match"], entry["game"]]
        elif entry.get("match") == "unsure" and entry.get("ign_pending"):
            proposal = entry["ign_pending"]
        else:
            continue
        if entry.get("ign_block") == proposal:
            entry.pop("game", None)
            entry.update(match="unsure", candidates=[proposal[1]], why="ign_trailer")
        elif entry.get("ign_pass") != proposal:
            due[video] = proposal
    if not due:
        return []

    answers = {}
    ids = list(due)
    if api is not None:
        for start in range(0, min(len(ids), 2000), 50):
            batch = ids[start:start + 50]
            try:
                data = api("videos", {"part": "snippet", "id": ",".join(batch), "maxResults": 50})
            except Transient:
                break
            for item in data.get("items") or []:
                if item.get("id") in batch:
                    answers[item["id"]] = item.get("snippet") or {}

    held = pending = 0
    for video, proposal in due.items():
        entry = pool[video]
        method, game = proposal
        entry.pop("ign_block", None)
        snippet = answers.get(video, {})
        category = snippet.get("categoryId")
        title = snippet.get("title") or ""
        if not category or not title:
            pending += 1
            # A temporary outage must not empty previously published pages.
            old = stored.get(video, {})
            if old.get("match") == method and old.get("game") == game:
                continue
            entry["ign_pending"] = proposal
        else:
            entry.pop("ign_pending", None)
            named = any(game in index.get(name, ()) for name in title_candidates(title))
            if (category == "20" or (category == "24" and GAME_CUE.search(title))) and (
                    method != "tags" or named):
                entry.update(match=method, game=game, ign_pass=proposal)
                for key in RESOLVED_KEYS:
                    entry.pop(key, None)
                continue
            entry["ign_block"] = proposal
            held += 1
        entry.pop("game", None)
        entry.pop("ign_pass", None)
        entry.update(match="unsure", candidates=[game], why="ign_trailer")
    return [f"IGN trailers: {held} held for review, {pending} awaiting metadata."]


def run(channels: list[dict], official: dict[str, list[str]], games, index, known, stored: dict,
        now: dt.datetime, get=http_get, check=check_playable, playlists: dict | None = None,
        api=None, shorts=check_shorts, names: dict | None = None,
        uploads: dict | None = None, shapes=check_shapes,
        not_a_game: list | None = None, ceremonies=date_ceremonies,
        main_streams: list | None = None, assigned: dict | None = None, views=check_views) -> tuple[dict, list[dict], list[str]]:
    """(new pool, channels with any newly resolved id, summary lines). `playlists` = the stored playlist
    cache (updated in place); `api` = an API caller, None without a key (the playlist step is skipped);
    `names` = the stored channel-name map (updated in place, C161); `uploads` = the stored uploads-playlist
    backfill state (updated in place, C164)."""
    today, lines, fresh = now.date().isoformat(), [], {}
    cache = playlists if playlists is not None else {}
    found_names = names if names is not None else {}
    named = renamed = 0
    roles = {c["id"]: c["role"] for c in channels if c.get("id")}
    roles.update({cid: "official" for cid in official if cid not in roles})
    playlist_lines = []
    # C164: every YouTube Data API call this run goes through one counter, so the summary can state the
    # quota it spent. playlists.list, playlistItems.list and videos.list are 1 unit each.
    units = [0]
    counted = None
    if api is not None:
        def counted(endpoint, params, _api=api):
            units[0] += 1
            return _api(endpoint, params)
    if api is not None:
        wanted = sorted(c for c, role in roles.items() if role in PLAYLIST_ROLES)
        # hand-picked channels first, so their playlists are never starved by hundreds of studio channels
        wanted.sort(key=lambda c: roles[c] == "official")
        # C183: each channel's own names, so a playlist's "| AGirlAndAGame" tag is not read as part of its title.
        owners = {c["id"]: [c.get("name"), c.get("handle"), found_names.get(c["id"])] for c in channels if c.get("id")}
        playlist_lines = refresh_playlists(cache, wanted, counted, index, known, now.date(), owners=owners)
    elif playlists is not None:
        playlist_lines = ["Playlists: not read (no YOUTUBE_API_KEY); stored playlists still used."]
    listed = listed_games(cache)
    read = failed = in_a_row = 0

    def get_counted(url: str) -> str:
        """One request; counts passing failures in a row so a run stops early when YouTube is not answering."""
        nonlocal in_a_row
        if in_a_row >= GIVE_UP_AFTER:
            raise Transient("skipped: YouTube is not answering")
        try:
            text = get(url)
        except Transient:
            in_a_row += 1
            raise
        in_a_row = 0
        return text

    def read_feed(channel: dict) -> list[dict] | None:
        nonlocal read, failed, named, renamed
        try:
            name, videos = parse_feed(get_counted(FEED.format(id=channel["id"])))
        except LookupError:
            lines.append(f"Warning: {channel.get('name') or channel['id']}: the feed answered 404 (channel gone or renamed).")
            failed += 1
            return None
        except Transient as error:
            lines.append(f"Warning: {channel.get('name') or channel['id']}: feed not read ({error}); again next run.")
            failed += 1
            return None
        if channel.get("name") and not same_name(channel["name"], name):
            lines.append(f"Warning: {channel['name']}: the feed of {channel['id']} is called \"{name}\"; "
                         "not used until channels.json is corrected.")
            failed += 1
            return None
        read += 1
        # C161: the feed's own channel title, recorded only now that the feed has been accepted — a
        # hand-picked channel whose name does not match returned above, so a rename can never be
        # papered over here (L157). It is the only free source that reaches a channel with no public
        # playlists, and the one the playlists and videos API calls both miss.
        if isinstance(name, str) and name.strip():
            label = name.strip()[:MAX_NAME]
            was = found_names.get(channel["id"])
            if was is None:
                named += 1
            elif was != label:
                renamed += 1
            found_names[channel["id"]] = label
        return videos

    # 1. hand-picked channels, every run
    for channel in channels:
        if not channel.get("id"):
            try:
                found = channel_id_from_page(get_counted(PAGE.format(handle=channel["handle"])))
            except (LookupError, Transient) as error:
                lines.append(f"Warning: {channel['name']}: @{channel['handle']} not resolved ({error}); again next run.")
                failed += 1
                continue
            if not found:
                lines.append(f"Warning: {channel['name']}: no channel ID on the page of @{channel['handle']} "
                             "(a consent or error page?); again next run.")
                failed += 1
                continue
            channel["id"], channel["resolved"] = found, today
            videos = read_feed(channel)
            if videos is None:
                channel.pop("id"), channel.pop("resolved")
                continue
            lines.append(f"Resolved @{channel['handle']} → {found} (feed name matches \"{channel['name']}\").")
        else:
            videos = read_feed(channel)
            if videos is None:
                continue
        for video in videos:
            entry = sort_video(video, channel, index, known, games, today, listed)
            if entry:
                fresh[video["id"]] = entry

    # C164: the feed stops at a channel's 15 newest uploads, so the hand-picked channels' back
    # catalogues are reached through their uploads playlist instead, a few pages a run until each is
    # caught up. Studio channels are left out on purpose: their playlists already work, and backfilling
    # 84 of them would bury the Studio approval queue.
    if counted is not None:
        up_found, up_lines = refresh_uploads(uploads if uploads is not None else {}, channels, counted,
                                             index, known, games, today, listed)
        for video_id, entry in up_found.items():
            fresh.setdefault(video_id, entry)
        playlist_lines.extend(up_lines)
    elif uploads is not None:
        playlist_lines.append("Uploads: not read (no YOUTUBE_API_KEY); the feed's newest 15 a channel only.")

    # 2. studios' official channels, a share of them per run
    picked = {c["id"] for c in channels if c.get("id")}
    ids = sorted(c for c in official if c not in picked)
    slot = int(now.timestamp() // (SLOT_HOURS * 3600))
    due, cycle = due_official(ids, slot)
    for cid in due:
        if in_a_row >= GIVE_UP_AFTER:
            break
        channel = {"id": cid, "role": "official", "companies": official[cid]}
        videos = read_feed(channel)
        for video in videos or []:
            entry = sort_video(video, channel, index, known, games, today, listed)
            if entry:
                fresh[video["id"]] = entry

    if in_a_row >= GIVE_UP_AFTER:
        lines.append(f"Warning: {GIVE_UP_AFTER} channels in a row could not be read, so the run stopped early; "
                     "the stored pool is kept and the next run tries again.")
    pool = merge(stored, fresh, now.date())
    if main_streams:
        lines.extend(apply_main_streams(pool, main_streams, today))
    # C170: before anything else reads the pool, so the checks below skip these in this very run.
    if not_a_game is not None:
        lines.extend(apply_not_a_game(pool, not_a_game))
    by_list, parts = apply_playlists(pool, cache, roles, games, today)
    if by_list or parts:
        playlist_lines.append(f"Playlists matched {by_list} waiting videos and brought in {parts} earlier playthrough parts.")
    event_named = release_event_named(pool)
    if event_named:
        playlist_lines.append(f"Event names: {event_named} videos held for a game named after an event "
                              "(e.g. The Game Awards) went back to waiting.")
    namesakes = reset_namesake_matches(pool, games)
    if namesakes:
        playlist_lines.append(f"Namesakes: {namesakes} videos matched to an older game of the same name went "
                              "back to waiting and will be asked again by date (C265).")
    stale_tags = reset_old_tag_matches(pool)
    if stale_tags:
        playlist_lines.append(f"Tags: {stale_tags} matches made before the C157 rule were put back to "
                              "waiting and will be asked again.")
    if api is not None:
        # C211: only with the API, because only match_by_tags() can ask; without a key the line would
        # promise a re-check on every run that never comes.
        # C216: before the title re-ask, so parts that lose a wrong series game are asked in the same run.
        play_channels = {cid for cid, role in roles.items() if role == "playthrough"}
        playlist_lines.extend(recheck_reactions(pool, counted, play_channels=play_channels))
        playlist_lines.extend(rekey_series(pool, counted))
        stale_titles = reset_title_checks(pool)
        if stale_titles:
            playlist_lines.append(f"Titles: {stale_titles} waiting videos are queued to be asked again under "
                                  "the numeral names (C211), oldest first.")
        playlist_lines.extend(match_by_tags(pool, counted, index, known, games, today))
        playlist_lines.extend(recheck_alt_feeds(pool, counted))
    # C140: before the playable check, which takes never-checked videos newest published first.
    if ceremonies:
        zones = {c["id"]: c.get("time_zone") for c in channels if c.get("id") and c.get("role") in SHOWS}
        lines.extend(ceremonies(pool, now.date(), counted, zones))
    playlist_lines.extend(screen_ign(pool, stored, counted, index))
    followed = follow_series(pool)
    if followed:
        lines.append(f"Series: {followed} playthrough parts took the game of an already matched part.")
    lines.extend(check(pool, now.date()) if check else [])
    # C143: mark Shorts so DropSlate can leave them out. Capped and retried like the playable check, and
    # a failure only warns — it never stops the run or the publication.
    lines.extend(shorts(pool, now.date()) if shorts else [])
    # C175: and mark vertical videos, which the Shorts flag alone never caught. Through the same
    # counter as every other API call, so its units show up in the run's quota line.
    lines.extend(shapes(pool, now.date(), counted) if shapes else [])
    # C258: view counts for Most viewed, through the same counter so the quota line includes them.
    lines.extend(views(pool, now.date(), counted) if views else [])
    # Spend at most ten spare units after the normal checks, within the warning threshold.
    if counted is not None:
        spare = int(DAILY_QUOTA * QUOTA_WARN_SHARE / RUNS_A_DAY) - units[0]
        if spare > 0:
            lines.extend(audit_categories(pool, now.date(), counted, min(10, spare) * 50))
    new = [v for v in fresh if v not in stored]
    exact = sum(1 for v in new if pool.get(v, {}).get("match") in STRONG)
    # C168: "everything not matched" is not "waiting for Vic" — a news round-up is kept deliberately
    # with no game and needs nothing from him. Counting it as waiting made the 8 Dec 18:20 run report
    # 252 where 60 were true, because 192 of the new videos were news.
    unsure_new = sum(1 for v in new if pool.get(v, {}).get("match") == "unsure")
    news_new = len(new) - exact - unsure_new   # news round-ups and awards ceremonies (C140)
    lines.insert(0, f"Channels read: {read} ({len(channels)} hand-picked, {len(due)} of {len(ids)} studio "
                    f"channels this run; a full round takes {cycle * SLOT_HOURS} h). Not read: {failed}.")
    lines.insert(1, f"New videos: {len(new)} ({exact} matched to one game, {unsure_new} waiting for Vic, "
                    f"{news_new} news round-ups or award shows, which need none). Pool: {len(pool)} videos.")
    if api is not None:
        projected = units[0] * RUNS_A_DAY
        share = projected / DAILY_QUOTA if DAILY_QUOTA else 0
        playlist_lines.append(f"YouTube API: {units[0]} units this run, about {projected} a day at "
                              f"{RUNS_A_DAY} runs - {share:.0%} of the free {DAILY_QUOTA:,} a day.")
        if share > QUOTA_WARN_SHARE:
            playlist_lines.append(f"Warning: the YouTube API quota is projected at {share:.0%} of the free "
                                  f"{DAILY_QUOTA:,} a day; lower UPLOADS_CHANNELS_PER_RUN or "
                                  "UPLOADS_PAGES_PER_RUN.")
    lines.extend(playlist_lines)
    # C161: forget the name of a channel we no longer follow at all. This is a positive answer ("not in
    # channels.json and not in labels.json"), never a failed or deferred check, so it cannot delete on a
    # bad day the way the studio logos did (L140); a tracked channel whose feed was not read this run
    # keeps the name it had.
    tracked = picked | set(official)
    dropped = [c for c in found_names if c not in tracked]
    for channel in dropped:
        del found_names[channel]
    name_line = f"Channel names: {len(found_names)} known"
    extra = [f"{named} new" if named else "", f"{renamed} changed" if renamed else "",
             f"{len(dropped)} no longer followed" if dropped else ""]
    extra = [part for part in extra if part]
    lines.append(name_line + (f" ({', '.join(extra)})." if extra else "."))
    if not ids:
        lines.append("Studio channels: none yet (labels.json gains them with the Sunday details run).")
    if cycle * SLOT_HOURS > MAX_CYCLE_HOURS:
        lines.append(f"Warning: a full round of studio channels takes {cycle * SLOT_HOURS} h "
                     f"(limit {MAX_CYCLE_HOURS} h): raise OFFICIAL_PER_RUN or narrow the channel list.")
    # C265: last, so no step above can undo Vic's choice in this run.
    if assigned is not None:
        lines.extend(apply_assigned(pool, assigned))
    waiting = [pool[v] for v in fresh if v not in stored and pool.get(v, {}).get("match") == "unsure"]
    if waiting:
        # C168: the role breakdown used to be counted over ALL of `waiting` and printed after the
        # second number, so on 8 Dec it read "30 name no game we know (ign 13, official 1, reviewer 46)"
        # — a parenthetical summing to 60 attached to a 30. It now stands on its own total.
        roles: dict[str, int] = {}
        for e in waiting:
            roles[e["role"]] = roles.get(e["role"], 0) + 1
        lines.append(f"Waiting for Vic: {len(waiting)} new ("
                     + ", ".join(f"{r} {n}" for r, n in sorted(roles.items())) + ").")
    by_match: dict[str, int] = {}
    for entry in pool.values():
        by_match[entry.get("match", "?")] = by_match.get(entry.get("match", "?"), 0) + 1
    lines.append("By match: " + ", ".join(f"{k} {n}" for k, n in sorted(by_match.items())) + ".")
    # C168: the whole backlog split by which gate refused it, so the next fix can be aimed rather than
    # guessed. Entries stored before C168 carry no reason and are counted honestly as unclassified
    # rather than folded into one of the three.
    unsure_why: dict[str, int] = {}
    for entry in pool.values():
        if entry.get("match") == "unsure":
            reason = entry.get("why") if entry.get("why") in WHY else "not yet classified"
            unsure_why[reason] = unsure_why.get(reason, 0) + 1
    if unsure_why:
        ordered = sorted(unsure_why.items(), key=lambda kv: (-kv[1], kv[0]))
        lines.append("Unsure by reason: "
                     + ", ".join(f"{k.replace('_', ' ')} {n}" for k, n in ordered) + ".")
    by_kind: dict[str, int] = {}
    for entry in pool.values():
        by_kind[entry["kind"]] = by_kind.get(entry["kind"], 0) + 1
    if by_kind:
        lines.append("By category: " + ", ".join(f"{k.replace('_', ' ')} {n}" for k, n in sorted(by_kind.items())) + ".")
    return pool, channels, lines


# C258 (Vic, 12 Dec 2026, 12:5x): the official trailers on Wikidata (P1651, "youtube" in the details
# files) carry no date, so DropSlate's Trailers list could not sort them newest first. Their YouTube
# publish time is read here: videos.list part=snippet, 50 ids for one quota unit, so all ~1,050 cost
# about 22 units once and a few units a week after. Kept in its own file because the pool is keyed by
# the feeds and a trailer that only Wikidata knows is not in it. A trailer YouTube does not return
# (deleted or private) is stored with an empty date. Every stored date is asked again after
# TRAILER_RECHECK_DAYS, as the YouTube API Services terms ask (LICENSE-DATA.md): ~22 units a month. A
# failed call leaves the batch for the next run (L30, L156). Only the date and time are stored, never a title.
TRAILER_DATES = FOLDER / "trailer-dates.json"
TRAILER_BATCH = 50              # ids per videos.list call, the API's maximum and one quota unit
TRAILERS_PER_RUN = 600          # 12 units a run: the first ~1,050 are dated in two runs
TRAILER_RECHECK_DAYS = 30       # every stored answer is asked again after this many days (API terms)


def wikidata_trailers(games: dict) -> list[str]:
    """Every well-formed P1651 YouTube id of the games in the details files, sorted, each once."""
    found = set()
    for record in games.values():
        values = record.get("youtube") if isinstance(record, dict) else None
        for value in values if isinstance(values, list) else [values]:
            if isinstance(value, str) and VIDEO_ID.match(value):
                found.add(value)
    return sorted(found)


def trailer_published(videos: list[str], api, *, reviews=None) -> tuple[dict[str, str], dict[str, int]]:
    """Publish times and view counts from one videos.list call of up to TRAILER_BATCH ids."""
    data = api("videos", {"part": "snippet,statistics", "id": ",".join(videos[:TRAILER_BATCH])})
    published, counts = {}, {}
    for item in data.get("items") or []:
        video = item.get("id")
        if not isinstance(video, str) or not VIDEO_ID.match(video):
            continue
        snippet = item.get("snippet") or {}
        if reviews is not None and video in videos and isinstance(snippet.get("title"), str):
            cue = category_conflict("trailer", snippet["title"], snippet.get("description", ""))
            if cue:
                reviews.append(f"Category review: {video} (Wikidata trailer, {cue}).")
        when = snippet.get("publishedAt")
        if isinstance(when, str) and re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", when):
            published[video] = when[:19] + "Z"
        count = (item.get("statistics") or {}).get("viewCount")
        if isinstance(count, str) and count.isdigit():
            counts[video] = int(count)
    return published, counts


def date_trailers(stored: dict, trailers: list[str], today: dt.date, api, published=trailer_published,
                  limit: int = TRAILERS_PER_RUN) -> tuple[dict, list[str]]:
    """(the new {video: {"published", "checked"}} map, summary lines). Never-asked ids first, then every
    stored answer older than TRAILER_RECHECK_DAYS, oldest check first (the API terms' 30-day refresh). A
    failed call keeps the stored answer. Ids no longer on Wikidata are dropped, because the file describes
    today's trailers. Never stops the run (L30)."""
    wanted = set(trailers)
    dates = {v: dict(e) for v, e in stored.items() if v in wanted and isinstance(e, dict)}
    expire_views(dates, today)
    dropped = sum(1 for v in stored if v not in wanted)
    cutoff = (today - dt.timedelta(days=TRAILER_RECHECK_DAYS)).isoformat()
    never = [v for v in trailers if v not in dates]
    again = sorted((v for v, e in dates.items() if str(e.get("checked") or "") <= cutoff),
                   key=lambda v: (str(dates[v].get("checked") or ""), v))
    due = (never + again)[:limit]
    dated = sum(1 for e in dates.values() if e.get("published"))
    if not due:
        return dates, [f"Trailer dates: {dated} of {len(trailers)} Wikidata trailers dated; nothing to ask."]
    if api is None:
        return dates, [f"Trailer dates: {dated} of {len(trailers)} dated; {len(due)} wait for a run with "
                       "YOUTUBE_API_KEY."]
    asked = failed = missing = 0
    for start in range(0, len(due), TRAILER_BATCH):
        batch = due[start:start + TRAILER_BATCH]
        try:
            found, counts = published(batch, api)
        except Transient:
            failed += len(batch)
            continue
        for video in batch:
            asked += 1
            entry = dates.setdefault(video, {})
            entry.update(published=found.get(video, ""), checked=today.isoformat())
            if video in counts:
                record_views(entry, counts[video], today)
            if video not in found:
                missing += 1
    dated = sum(1 for e in dates.values() if e.get("published"))
    left = len(never) + len(again) - asked - failed
    lines = [f"Trailer dates: {asked} asked, {asked - missing} dated, {missing} not on YouTube. {dated} of "
             f"{len(trailers)} Wikidata trailers dated; each is asked again every {TRAILER_RECHECK_DAYS} days."]
    if dropped:
        lines.append(f"Trailer dates: {dropped} ids no longer on Wikidata were dropped.")
    if left > 0:
        lines.append(f"Trailer dates: {left} wait for the next run.")
    if failed:
        lines.append(f"Warning: {failed} trailer dates got no answer from YouTube; they are asked again next run.")
    return dates, lines


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read the video pool's YouTube feeds.")
    parser.add_argument("--dry-run", action="store_true", help="read and report, save nothing")
    args = parser.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)

    channels = read_channels()
    games = read_details(DETAILS)
    # A game named after an event is never matched (NAMED_AFTER_AN_EVENT): out of the index, the playlist
    # step and the tag step alike, because all three read this mapping.
    for qid in NAMED_AFTER_AN_EVENT:
        games.pop(qid, None)
    if not games:
        print("::error::No game details found; the video pool is left as it is.")
        return 1
    labels = read_json(LABELS, "Linked-item names") or {}
    views = read_json(PAGEVIEWS, "Wikipedia page views") or {}
    known = set(views.get("games") or {}) if isinstance(views, dict) else set()
    before = read_json(OUT, "Video pool") if OUT.exists() else None
    stored = before.get("videos") if isinstance(before, dict) and isinstance(before.get("videos"), dict) else {}

    stored_lists = read_json(PLAYLISTS, "Video pool playlists") if PLAYLISTS.exists() else None
    cache = dict(stored_lists.get("channels") or {}) if isinstance(stored_lists, dict) else {}
    before_cache = json.dumps(cache, sort_keys=True)
    # C161: a missing or unreadable name file only costs the extra names, never the run — the same rule
    # the pool itself follows (L30). Only well-formed entries are carried over, so one bad line cannot
    # put a number or a list where DropSlate expects a channel's name.
    # C170: a missing or unreadable file costs only the verdicts, never the run (L30).
    stored_verdicts = read_json(NOT_A_GAME_FILE, "Video pool not-a-game list") if NOT_A_GAME_FILE.exists() else None
    verdicts = stored_verdicts.get("videos") if isinstance(stored_verdicts, dict) else None
    stored_names = read_json(NAMES, "Video pool channel names") if NAMES.exists() else None
    name_map = stored_names.get("channels") if isinstance(stored_names, dict) else None
    names = {c: n.strip()[:MAX_NAME] for c, n in (name_map or {}).items()
             if CHANNEL_ID.match(str(c)) and isinstance(n, str) and n.strip()} if isinstance(name_map, dict) else {}
    before_names = json.dumps(names, sort_keys=True)
    # C164: the backfill state lives in its own file, never inside playlists.json, because
    # refresh_playlists() replaces a channel's whole entry there and would wipe it (the L154 shape).
    stored_uploads = read_json(UPLOADS, "Video pool uploads backfill") if UPLOADS.exists() else None
    upload_map = stored_uploads.get("channels") if isinstance(stored_uploads, dict) else None
    uploads = {c: v for c, v in (upload_map or {}).items()
               if CHANNEL_ID.match(str(c)) and isinstance(v, dict)} if isinstance(upload_map, dict) else {}
    before_uploads = json.dumps(uploads, sort_keys=True)
    key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    api = (lambda endpoint, params: api_get(endpoint, params, key)) if key else None
    # C169: a missing or unreadable file costs only the abbreviations, never the run (L30).
    stored_short = read_json(ABBREVIATIONS, "Video pool abbreviations") if ABBREVIATIONS.exists() else None
    short_names = stored_short.get("abbreviations") if isinstance(stored_short, dict) else None
    short_names = short_names if isinstance(short_names, dict) else {}
    index_warnings: list[str] = []
    index = build_index(games, short_names, index_warnings)
    pool, channels, lines = run(channels, official_channels(labels, games), games, index, known,
                                stored, now, playlists=cache, api=api, names=names, uploads=uploads,
                                not_a_game=verdicts, main_streams=read_main_streams(),
                                assigned=read_assigned())
    # C258: after run(), so its API units are its own; a failure only warns (L30).
    trailer_path = TRAILER_DATES
    stored_trailers = read_json(trailer_path, "Trailer dates") if trailer_path.exists() else None
    trailer_map = stored_trailers.get("videos") if isinstance(stored_trailers, dict) else None
    trailer_map = trailer_map if isinstance(trailer_map, dict) else {}
    try:
        # Reuse the trailer date request for videos outside the channel pool.
        def read_trailers(batch, caller):
            return trailer_published(batch, caller, reviews=lines)

        trailer_dates, trailer_lines = date_trailers(trailer_map, wikidata_trailers(games), now.date(), api,
                                                     published=read_trailers)
    except Exception as error:   # a side report never blocks the pool (L30)
        trailer_dates = {v: dict(e) if isinstance(e, dict) else e for v, e in trailer_map.items()}
        trailer_lines = [f"Warning: trailer dates not read ({type(error).__name__}); stored dates are kept."]
    expire_views(pool, now.date())
    expire_views(trailer_dates, now.date())
    lines.extend(trailer_lines)
    # C169: say how many abbreviations are in use, and warn about every one that is not, so a typo in
    # the hand-kept file reaches the summary instead of failing quietly.
    if short_names:
        used = len(short_names) - len(index_warnings)
        lines.append(f"Abbreviations: {used} of {len(short_names)} in use.")
    lines.extend(index_warnings)
    saved = "nothing saved (dry run)"
    if not args.dry_run:
        # Old playlist parts taken out on purpose (the clean-up above) don't count as shrinking.
        cleaned = sum(1 for v, e in stored.items() if v not in pool and e.get("match") == "playlist")
        if cleaned:
            lines.append(f"Playlists: {cleaned} parts of series not played now left the pool.")
        if len(pool) < (len(stored) - cleaned) * SHRINK_GUARD:
            lines.append(f"Warning: the new pool has {len(pool)} videos, the stored one {len(stored)}; not written.")
            saved = "not saved (shrink guard)"
        else:
            if pool != stored:
                write_json(OUT, {"format": 1, "as_of": now.date().isoformat(), "videos": pool})
            if json.dumps(cache, sort_keys=True) != before_cache:
                write_json(PLAYLISTS, {"format": 1, "channels": cache})
            if json.dumps(names, sort_keys=True) != before_names:
                write_json(NAMES, {"format": 1, "as_of": now.date().isoformat(), "channels": names})
            if json.dumps(uploads, sort_keys=True) != before_uploads:
                write_json(UPLOADS, {"format": 1, "as_of": now.date().isoformat(), "channels": uploads})
            if trailer_dates != trailer_map:
                write_json(trailer_path, {"format": 1, "as_of": now.date().isoformat(), "videos": trailer_dates})
            if any(c.get("resolved") == now.date().isoformat() for c in channels):
                write_json(CHANNELS, {"format": 1, "channels": channel_rows_for_file(channels)})
            saved = "saved" if pool != stored else "no change"
    text = f"## Video pool ({saved})\n\n" + "\n".join(f"- {line}" for line in lines) + "\n"
    print(text)
    for line in lines:
        if line.startswith("Warning:"):
            warn(line[len("Warning: "):])
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

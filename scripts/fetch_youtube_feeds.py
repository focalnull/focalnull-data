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
  spoiler       spoiler trailers                                           spoiler_trailer
  discussion    every upload                                               discussion

Matching (B98, Vic 3 Dec 2026): a video is "exact" only when its title names one game exactly — one part
of the title, with words like "Official Launch Trailer" or "Review" taken off, equals a game's English
name or alias, and only one game answers to it (or only one well-known one). Everything else from the
hand-picked channels is "unsure" and waits for Vic in Studio; an official or IGN upload that names no
game is not kept at all. Nothing here publishes anything: DropSlate reads the pool in step 3.

Output: sources/youtube-feeds/videos.json
  {"format": 1, "as_of": "YYYY-MM-DD",
   "videos": {"<video id>": {"channel", "role", "kind", "published", "match": "exact"|"series"|"unsure",
                             "game"?, "candidates"?, "part"?, "series"?, "via"?, "studio"?, "first_seen",
                             "checked"?, "playable"?, "dead"?}}}
"series" = a playthrough part whose title is vague but whose series (same channel, same title before the
part number) already has an exactly matched part. "playable" comes from YouTube's public oEmbed check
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
OUT = FOLDER / "videos.json"

FEED = "https://www.youtube.com/feeds/videos.xml?channel_id={id}"
PAGE = "https://www.youtube.com/@{handle}"
USER_AGENT = "focalnull-data/1.0 (+https://github.com/focalnull/focalnull-data; video pool for DropSlate)"
PAUSE = 0.4                  # seconds between requests
MAX_BYTES = 3_000_000        # a feed is ~30 KB, a channel page ~1 MB; anything bigger is not what we asked for
OFFICIAL_PER_RUN = 300       # studio channels read per run; the rest wait for their turn (see due_official)
SLOT_HOURS = 3               # the schedule's interval: one rotation slot per run
MAX_CYCLE_HOURS = 72         # warn when a studio channel would be read less often than this
GIVE_UP_AFTER = 5            # this many unreadable channels in a row: YouTube is not answering, stop the run early
CHECK_PER_RUN = 400          # oEmbed checks a run at most (new videos first, then the oldest weekly rechecks)
RECHECK_DAYS = 7             # every pool video is checked again after this many days
OEMBED = "https://www.youtube.com/oembed?format=json&url=https://www.youtube.com/watch%3Fv%3D{id}"
UNSURE_DAYS = 120            # an unsure video nobody matched is dropped after this long
SHRINK_GUARD = 0.9           # never write a pool with fewer than 90 % of the stored videos (R11)
CHANNEL_ID = re.compile(r"^UC[0-9A-Za-z_-]{22}$")
VIDEO_ID = re.compile(r"^[0-9A-Za-z_-]{11}$")
ROLES = ("official", "ign", "reviewer", "playthrough", "spoiler", "discussion")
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
            videos.append({"id": video, "title": title, "published": published[:10]})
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
    return bool(expected) and fold(expected) in fold(got)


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
story cinematic extended exclusive world premiere dlc update accolades soundtrack ost original score theme
behind scenes making documentary developer dev diary interview before you buy honest game trailers
buy wait sale never touch livestream live stream blind reaction album games inside studio
should your boyfriend girlfriend
""".split())
SPLIT = re.compile(r"\s+[-–—|]\s+|\s*[|｜]\s*|\s+[•·]\s+|\s*[\[\]()]\s*|\s*[\"“”]\s*")
PART_WORDS = ("part", "episode", "ep", "day", "pt")
PART = re.compile(r"(?:\bpart|\bepisode|\bep\.?|\bday|\bpt\.?|#)\s*(\d{1,4})\b", re.I)


def title_candidates(title: str) -> list[str]:
    """Folded strings from a video title that may be a game's name, longest first."""
    found: set[str] = set()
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


def build_index(games: dict[str, dict]) -> dict[str, set[str]]:
    """Folded English / multilingual name or English alias -> the games that answer to it."""
    index: dict[str, set[str]] = {}
    for qid, game in games.items():
        if game.get("is_game") is False:
            continue
        labels = game.get("labels") if isinstance(game.get("labels"), dict) else {}
        aliases = game.get("aliases") if isinstance(game.get("aliases"), dict) else {}
        names = [labels.get("en"), labels.get("mul"), *(aliases.get("en") or [])]
        for name in names:
            if isinstance(name, str) and len(fold(name)) >= 2:
                index.setdefault(fold(name), set()).add(qid)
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


def match_game(title: str, index: dict[str, set[str]], known: set[str],
               parts_allowed: bool = False) -> tuple[str | None, list[str]]:
    """(game, candidates). A game only when the longest name found in the title belongs to one game (or to
    one well-known game — it has English Wikipedia page views — among lesser-known namesakes) AND the rest
    of the title only describes the video. Otherwise the games it might be are returned as candidates."""
    for candidate in title_candidates(title):
        games = index.get(candidate)
        if not games:
            continue
        famous = games & known
        one = next(iter(games)) if len(games) == 1 else next(iter(famous)) if len(famous) == 1 else None
        if one and names_only_the_game(title, candidate, parts_allowed):
            return one, []
        return None, sorted(famous or games, key=lambda q: int(q[1:]))[:8]
    return None, []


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
        if pattern is not None:
            return "review" if pattern.search(title) else None
        return "review" if REVIEW.search(title) and not NOT_A_REVIEW.search(title) else None
    if role == "spoiler":
        return "spoiler_trailer" if pattern is None or pattern.search(title) else None
    if role == "playthrough":
        return "playthrough" if pattern is None or pattern.search(title) else None
    if role == "discussion":
        return "discussion" if pattern is None or pattern.search(title) else None
    return None


def series_key(channel: str, title: str) -> str | None:
    """A short fingerprint of "this channel's series of this game": the title part just before the part
    number ("THIS GAME IS TERRIFYING | Silent Hill f - Part 3" -> "silent hill f"), hashed with the channel
    so no title text is stored. None when the title has no part number."""
    found = PART.search(title)
    if not found:
        return None
    pieces = [fold(p) for p in SPLIT.split(title[:found.start()]) if fold(p)]
    if not pieces:
        return None
    words = pieces[-1].split()
    while words and words[-1] in PART_WORDS:
        words.pop()
    if not words:
        return None
    return hashlib.sha256(f"{channel}|{' '.join(words)}".encode()).hexdigest()[:12]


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
        channels.append({**row, "pattern": compiled})
    return channels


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
# The run

def sort_video(video: dict, channel: dict, index, known, games, today: str) -> dict | None:
    """The pool entry for one upload, or None when it is not kept."""
    role = channel["role"]
    kind = classify(role, video["title"], channel.get("pattern"))
    if kind is None:
        return None
    game, candidates = match_game(video["title"], index, known, parts_allowed=role == "playthrough")
    if game is None and role in ("official", "ign") and not candidates:
        return None                      # names no game: not something Vic should have to look at
    entry = {"channel": channel["id"], "role": role, "kind": kind, "published": video["published"],
             "match": "exact" if game else "unsure", "first_seen": today}
    if game:
        entry["game"] = game
    elif candidates:
        entry["candidates"] = candidates
    if kind == "playthrough":
        part = part_number(video["title"])
        if part is not None:
            entry["part"] = part
        key = series_key(channel["id"], video["title"])
        if key:
            entry["series"] = key
    if role == "ign" and kind == "trailer":
        entry["via"] = "IGN"
    if role == "official" and game:
        makers = set(games.get(game, {}).get("developers") or []) | set(games.get(game, {}).get("publishers") or [])
        entry["studio"] = bool(makers & set(channel.get("companies") or []))
    return entry


def follow_series(pool: dict) -> int:
    """Unsure playthrough parts take the game of their series once any part of it was matched exactly
    (later also by Vic in Studio). They are marked "series", never "exact". Returns how many changed."""
    known: dict[str, set[str]] = {}
    for entry in pool.values():
        if entry.get("series") and entry.get("match") == "exact" and entry.get("game"):
            known.setdefault(entry["series"], set()).add(entry["game"])
    changed = 0
    for entry in pool.values():
        games = known.get(entry.get("series") or "")
        if entry.get("match") == "unsure" and games and len(games) == 1:
            entry["game"], entry["match"] = next(iter(games)), "series"
            entry.pop("candidates", None)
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


def check_playable(pool: dict, today: dt.date, status=oembed_status, limit: int = CHECK_PER_RUN) -> list[str]:
    """Step 2b (B98): new videos are checked the day they arrive, every video again weekly. A dead video is
    kept with playable false (DropSlate hides it) and comes back by itself when it plays again."""
    due_by = (today - dt.timedelta(days=RECHECK_DAYS)).isoformat()
    due = [v for v, e in pool.items() if not e.get("checked") or e["checked"] <= due_by]
    due.sort(key=lambda v: (bool(pool[v].get("checked")), pool[v].get("checked", ""), v))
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


def merge(stored: dict, fresh: dict, today: dt.date) -> dict:
    """Stored pool + this run's entries. An entry keeps its first_seen; an exact match is never replaced
    by a weaker one; unsure entries nobody matched leave after UNSURE_DAYS."""
    pool = dict(stored)
    for video, entry in fresh.items():
        old = pool.get(video)
        if old:
            if old.get("match") in ("exact", "series") and entry.get("match") == "unsure":
                continue
            kept = {k: old[k] for k in ("first_seen", "checked", "playable", "dead") if k in old}
            entry = {**entry, **kept}
        pool[video] = entry
    limit = (today - dt.timedelta(days=UNSURE_DAYS)).isoformat()
    return {v: e for v, e in pool.items() if e.get("match") in ("exact", "series") or e.get("first_seen", "9") >= limit}


def run(channels: list[dict], official: dict[str, list[str]], games, index, known, stored: dict,
        now: dt.datetime, get=http_get, check=check_playable) -> tuple[dict, list[dict], list[str]]:
    """(new pool, channels with any newly resolved id, summary lines)."""
    today, lines, fresh = now.date().isoformat(), [], {}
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
        nonlocal read, failed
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
            entry = sort_video(video, channel, index, known, games, today)
            if entry:
                fresh[video["id"]] = entry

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
            entry = sort_video(video, channel, index, known, games, today)
            if entry:
                fresh[video["id"]] = entry

    if in_a_row >= GIVE_UP_AFTER:
        lines.append(f"Warning: {GIVE_UP_AFTER} channels in a row could not be read, so the run stopped early; "
                     "the stored pool is kept and the next run tries again.")
    pool = merge(stored, fresh, now.date())
    followed = follow_series(pool)
    if followed:
        lines.append(f"Series: {followed} playthrough parts took the game of an already matched part.")
    lines.extend(check(pool, now.date()) if check else [])
    new = [v for v in fresh if v not in stored]
    exact = sum(1 for v in new if pool.get(v, {}).get("match") in ("exact", "series"))
    lines.insert(0, f"Channels read: {read} ({len(channels)} hand-picked, {len(due)} of {len(ids)} studio "
                    f"channels this run; a full round takes {cycle * SLOT_HOURS} h). Not read: {failed}.")
    lines.insert(1, f"New videos: {len(new)} ({exact} matched to one game, {len(new) - exact} waiting for Vic). "
                    f"Pool: {len(pool)} videos.")
    if not ids:
        lines.append("Studio channels: none yet (labels.json gains them with the Sunday details run).")
    if cycle * SLOT_HOURS > MAX_CYCLE_HOURS:
        lines.append(f"Warning: a full round of studio channels takes {cycle * SLOT_HOURS} h "
                     f"(limit {MAX_CYCLE_HOURS} h): raise OFFICIAL_PER_RUN or narrow the channel list.")
    waiting = [pool[v] for v in fresh if v not in stored and pool.get(v, {}).get("match") == "unsure"]
    if waiting:
        named = sum(1 for e in waiting if e.get("candidates"))
        roles: dict[str, int] = {}
        for e in waiting:
            roles[e["role"]] = roles.get(e["role"], 0) + 1
        lines.append(f"Waiting for Vic: {named} name a game we know but with other words or a namesake, "
                     f"{len(waiting) - named} name no game we know ("
                     + ", ".join(f"{r} {n}" for r, n in sorted(roles.items())) + ").")
    by_kind: dict[str, int] = {}
    for entry in pool.values():
        by_kind[entry["kind"]] = by_kind.get(entry["kind"], 0) + 1
    if by_kind:
        lines.append("By category: " + ", ".join(f"{k.replace('_', ' ')} {n}" for k, n in sorted(by_kind.items())) + ".")
    return pool, channels, lines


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
    if not games:
        print("::error::No game details found; the video pool is left as it is.")
        return 1
    labels = read_json(LABELS, "Linked-item names") or {}
    views = read_json(PAGEVIEWS, "Wikipedia page views") or {}
    known = set(views.get("games") or {}) if isinstance(views, dict) else set()
    before = read_json(OUT, "Video pool") if OUT.exists() else None
    stored = before.get("videos") if isinstance(before, dict) and isinstance(before.get("videos"), dict) else {}

    pool, channels, lines = run(channels, official_channels(labels, games), games, build_index(games), known,
                                stored, now)
    saved = "nothing saved (dry run)"
    if not args.dry_run:
        if len(pool) < len(stored) * SHRINK_GUARD:
            lines.append(f"Warning: the new pool has {len(pool)} videos, the stored one {len(stored)}; not written.")
            saved = "not saved (shrink guard)"
        else:
            if pool != stored:
                write_json(OUT, {"format": 1, "as_of": now.date().isoformat(), "videos": pool})
            if any(c.get("resolved") == now.date().isoformat() for c in channels):
                rows = [{k: v for k, v in c.items() if k != "pattern"} for c in channels]
                write_json(CHANNELS, {"format": 1, "channels": rows})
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

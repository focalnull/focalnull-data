#!/usr/bin/env python3
"""C153 Music (Vic, 10 Dec 2026): official soundtrack albums for catalogue games.

Which games have an album comes from the weekly details files (Wikidata P406, already
collected by fetch_wikidata_details.py as `soundtracks`). For each album item this job reads,
from Wikidata:

    title (English label) · P4300 YouTube playlist · P2205 Spotify album · P2281 Apple Music album
    P436 MusicBrainz release group · P264 record label · P577 publication date

When Wikidata has no YouTube playlist or Spotify album but has a MusicBrainz release group,
MusicBrainz's URL relations fill the gap (1 request a second, as MusicBrainz asks). Every
YouTube playlist is then checked with YouTube's oEmbed endpoint: 200 = live and embeddable,
401/403 = not embeddable, 404 = gone. A failed request is not an answer (L156): the previous
result is kept and the playlist is checked again next run.

Output: sources/soundtracks/albums.json (Wikidata and MusicBrainz core data are CC0).
No keys, no scraping, no lyrics. Run by hand or by the focalnull-web scheduler Worker.
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_wikidata_ids import API_URL, USER_AGENT, request_json  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DETAILS = ROOT / "sources" / "wikidata-details" / "games"
OUT = ROOT / "sources" / "soundtracks" / "albums.json"
FORMAT = 1
BATCH = 50
MUSICBRAINZ_URL = "https://musicbrainz.org/ws/2/release-group/{id}?inc=url-rels&fmt=json"
MUSICBRAINZ_PER_RUN = 300
OEMBED_URL = "https://www.youtube.com/oembed?format=json&url="
PLAYLIST = re.compile(r"^[A-Za-z0-9_-]{10,64}$")
SPOTIFY = re.compile(r"^[A-Za-z0-9]{22}$")
MBID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
QID = re.compile(r"^Q[1-9]\d*$")
# Fields that come from the album item, so a refresh replaces them; playable_* are kept (L156).
SOURCE_FIELDS = ("title", "youtube_playlist", "spotify_album", "apple_music", "musicbrainz",
                 "label_ids", "year", "filled_from")


def games_with_albums(details_dir: Path = DETAILS) -> dict[str, list[str]]:
    """{album QID: [game QIDs]} from the details files' `soundtracks` (P406)."""
    albums: dict[str, set[str]] = {}
    for path in sorted(glob.glob(str(details_dir / "*.json"))):
        for record in json.loads(Path(path).read_text(encoding="utf-8")):
            if record.get("is_game") is False:
                continue
            for album in record.get("soundtracks") or []:
                if isinstance(album, str) and QID.match(album):
                    albums.setdefault(album, set()).add(record["id"])
    return {album: sorted(games) for album, games in sorted(albums.items())}


def first(claims: dict, prop: str):
    """The first value of a property, preferred rank first, deprecated never."""
    statements = [s for s in claims.get(prop, []) if s.get("rank") != "deprecated"]
    statements.sort(key=lambda s: s.get("rank") != "preferred")
    for statement in statements:
        value = (statement.get("mainsnak") or {}).get("datavalue", {}).get("value")
        if value is not None:
            return value
    return None


def all_items(claims: dict, prop: str) -> list[str]:
    items = []
    for statement in claims.get(prop, []):
        if statement.get("rank") == "deprecated":
            continue
        value = (statement.get("mainsnak") or {}).get("datavalue", {}).get("value")
        if isinstance(value, dict) and QID.match(str(value.get("id", ""))):
            items.append(value["id"])
    return items


def album_record(entity: dict) -> dict:
    claims = entity.get("claims") or {}
    title = ((entity.get("labels") or {}).get("en") or {}).get("value")
    playlist, spotify = first(claims, "P4300"), first(claims, "P2205")
    mbid, apple = first(claims, "P436"), first(claims, "P2281")
    date = first(claims, "P577")
    year = None
    if isinstance(date, dict) and re.match(r"^[+]\d{4}-", str(date.get("time", ""))):
        year = int(date["time"][1:5])
    return {
        "title": title if isinstance(title, str) else None,
        "youtube_playlist": playlist if isinstance(playlist, str) and PLAYLIST.match(playlist) else None,
        "spotify_album": spotify if isinstance(spotify, str) and SPOTIFY.match(spotify) else None,
        "apple_music": apple if isinstance(apple, str) and apple.isdigit() else None,
        "musicbrainz": mbid if isinstance(mbid, str) and MBID.match(mbid) else None,
        "label_ids": all_items(claims, "P264"),
        "year": year,
        "filled_from": [],
    }


def wikidata_entities(ids: list[str], props: str) -> dict:
    entities = {}
    for start in range(0, len(ids), BATCH):
        reply = request_json(API_URL, {
            "action": "wbgetentities", "ids": "|".join(ids[start:start + BATCH]), "format": "json",
            "formatversion": "2", "props": props, "languages": "en",
        })
        if "error" in reply or not isinstance(reply.get("entities"), dict):
            raise SystemExit(f"Wikidata API error: {reply.get('error')}")
        entities.update(reply["entities"])
        time.sleep(0.5)  # polite to Wikimedia: one request at a time, 0.5 s apart
    return entities


def links_from_musicbrainz(payload: dict) -> dict:
    """YouTube playlist and Spotify album IDs from a release group's URL relations."""
    found = {}
    for relation in payload.get("relations") or []:
        url = ((relation.get("url") or {}).get("resource")) or ""
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower()
        if host in ("www.youtube.com", "youtube.com", "music.youtube.com") and parts.path == "/playlist":
            value = urllib.parse.parse_qs(parts.query).get("list", [""])[0]
            if PLAYLIST.match(value):
                found.setdefault("youtube_playlist", value)
        elif host == "open.spotify.com" and parts.path.startswith("/album/"):
            value = parts.path.split("/")[2]
            if SPOTIFY.match(value):
                found.setdefault("spotify_album", value)
    return found


def get_json(url: str, timeout: int = 30) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def oembed_status(playlist: str, fetch=None) -> str | None:
    """'playable', 'not_embeddable', 'gone', or None when the request itself failed (L156)."""
    url = OEMBED_URL + urllib.parse.quote(f"https://www.youtube.com/playlist?list={playlist}", safe="")
    try:
        (fetch or get_json)(url)
        return "playable"
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            return "not_embeddable"
        if error.code == 404:
            return "gone"
        return None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def run(previous: dict, album_games: dict, entities: dict, labels: dict, musicbrainz, oembed,
        today: str, mb_limit: int = MUSICBRAINZ_PER_RUN) -> tuple[dict, list[str]]:
    old = previous.get("albums") or {}
    albums, notes, mb_asked = {}, [], 0
    for album, games in album_games.items():
        entity = entities.get(album) or {}
        if entity.get("missing") is not None or not entity:
            notes.append(f"{album}: not on Wikidata any more; left out.")
            continue
        record = {**{k: v for k, v in (old.get(album) or {}).items() if k not in SOURCE_FIELDS},
                  **album_record(entity), "games": games}
        record["label"] = next((labels[q] for q in record.pop("label_ids") if labels.get(q)), None)
        gaps = not record["youtube_playlist"] or not record["spotify_album"]
        if gaps and record["musicbrainz"] and mb_asked < mb_limit:
            mb_asked += 1
            try:
                for field, value in links_from_musicbrainz(musicbrainz(record["musicbrainz"])).items():
                    if not record[field]:
                        record[field] = value
                        record["filled_from"].append(f"{field}:musicbrainz")
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
                notes.append(f"{album}: MusicBrainz not reached ({type(error).__name__}); retried next run.")
        if record["youtube_playlist"]:
            if record.get("playable_playlist") != record["youtube_playlist"]:
                record.pop("playable", None)
            status = oembed(record["youtube_playlist"])
            if status is None:
                notes.append(f"{album}: YouTube check failed; previous result kept.")
            else:
                record.update(playable=status, playable_playlist=record["youtube_playlist"], playable_checked=today)
        else:
            for key in ("playable", "playable_playlist", "playable_checked"):
                record.pop(key, None)
        albums[album] = record
    games: dict[str, list[str]] = {}
    for album, record in albums.items():
        for game in record["games"]:
            games.setdefault(game, []).append(album)
    return {"format": FORMAT, "updated": today, "albums": albums,
            "games": {game: sorted(items) for game, items in sorted(games.items())}}, notes


def summary(result: dict, notes: list[str]) -> list[str]:
    albums = result["albums"].values()
    count = lambda test: sum(1 for album in albums if test(album))  # noqa: E731
    lines = [
        f"Soundtracks: {len(result['albums'])} albums for {len(result['games'])} games.",
        f"- YouTube playlist: {count(lambda a: a['youtube_playlist'])} "
        f"(playable {count(lambda a: a.get('playable') == 'playable')}, "
        f"not embeddable {count(lambda a: a.get('playable') == 'not_embeddable')}, "
        f"gone {count(lambda a: a.get('playable') == 'gone')}).",
        f"- Spotify: {count(lambda a: a['spotify_album'])} · Apple Music: {count(lambda a: a['apple_music'])} · "
        f"MusicBrainz: {count(lambda a: a['musicbrainz'])} · filled from MusicBrainz: {count(lambda a: a['filled_from'])}.",
    ]
    return lines + [f"Warning: {note}" for note in notes]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--summary", help="Append the run summary to this file (GITHUB_STEP_SUMMARY).")
    args = parser.parse_args(argv)
    album_games = games_with_albums()
    entities = wikidata_entities(list(album_games), "labels|claims")
    label_ids = sorted({q for e in entities.values() for q in all_items(e.get("claims") or {}, "P264")})
    labels = {q: ((e.get("labels") or {}).get("en") or {}).get("value")
              for q, e in (wikidata_entities(label_ids, "labels") if label_ids else {}).items()}
    previous = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}

    def musicbrainz(mbid):
        time.sleep(1.1)  # MusicBrainz: at most one request a second
        return get_json(MUSICBRAINZ_URL.format(id=mbid))

    result, notes = run(previous, album_games, entities, labels, musicbrainz, oembed_status,
                        dt.date.today().isoformat())
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    text = "\n".join(summary(result, notes))
    print(text)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

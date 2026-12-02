#!/usr/bin/env python3
"""Plot paragraphs: the first paragraph of each game's English Wikipedia plot section (DropSlate C101).

For every game in sources/wikidata-details/games/ with an English article (best-known first, by
sources/wikipedia-pageviews/pageviews.json):
  1. One batched `prop=info` request per 50 titles gives each article's newest revision ID and says
     whether the title is missing or only a redirect. Redirects are never followed (L54): a title that
     redirects has no plot of its own here.
  2. Articles whose revision ID is the one we already read are skipped. For the others we read the
     section list (`action=parse&prop=sections`) and look for a top-level section headed Plot,
     Synopsis, Story, Premise, Narrative or a close variant.
  3. When there is one, we read that section's HTML and keep only its first real paragraph as plain
     text (reference markers removed). When there is none, the game is recorded with no text, so the
     article is not asked again until it changes.

Output: sources/wikipedia-plots/plots.json
  {"format": 1, "as_of": "YYYY-MM-DD",
   "games": {"Q123": {"title", "revid", "checked", "heading", "text"}}}   (heading/text only when found)

DropSlate shows the text only behind a spoiler toggle, with the CC BY-SA credit and a link to the full
article (sources/wikipedia-plots/LICENSE-DATA.md). Nothing else from the article is copied.

A run reads at most --limit changed articles (0 = all); the rest wait for the next run, oldest first
(L30). A failing article is reported and retried next run; it never stops the run.

Polite to Wikimedia: one request at a time, a clear User-Agent, a short pause, back-off on 429/5xx,
no maxlag on reads (L50).
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dates_to_update import WIKIPEDIA_API, api_json  # noqa: E402
from report_differences import read_details, read_json, warn  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DETAILS = ROOT / "sources" / "wikidata-details" / "games"
PAGEVIEWS = ROOT / "sources" / "wikipedia-pageviews" / "pageviews.json"
OUT = ROOT / "sources" / "wikipedia-plots" / "plots.json"
BATCH = 50
# Top-level headings that hold the story, from 160 live articles sampled on 29 Nov 2026 (Plot 42,
# Synopsis 7, Story 3, Premise 1; Narrative in Baldur's Gate 3) plus close variants. "Setting" and
# "Characters" alone are not the story, so they are left out.
HEADINGS = ("plot", "synopsis", "story", "premise", "narrative", "plot and characters", "plot summary",
            "storyline", "story and setting", "setting and plot", "plot and setting")
MIN_PARAGRAPH = 60       # shorter <p> blocks are captions, stubs or stray lines, not the paragraph
MAX_PARAGRAPH = 2000     # a very long first paragraph is cut at the last full sentence before this


# --------------------------------------------------------------------------------------------
# Reading the article

def article_info(titles: list[str]) -> dict[str, dict]:
    """Title -> {"revid": int} for real articles, {"skip": "missing"|"redirect"} otherwise."""
    found: dict[str, dict] = {}
    for start in range(0, len(titles), BATCH):
        chunk = titles[start:start + BATCH]
        data = api_json(WIKIPEDIA_API, {"action": "query", "prop": "info", "titles": "|".join(chunk)})
        query = data.get("query")
        if not isinstance(query, dict) or not isinstance(query.get("pages"), list):
            raise ValueError("info reply has no query.pages list")
        back = {t: t for t in chunk}
        for item in query.get("normalized") or []:
            if isinstance(item, dict) and item.get("from") in back:
                back[item["to"]] = back.pop(item["from"])
        for page in query["pages"]:
            if not isinstance(page, dict) or page.get("title") not in back:
                continue
            title = back[page["title"]]
            if page.get("missing") or page.get("invalid"):
                found[title] = {"skip": "missing"}
            elif page.get("redirect"):
                found[title] = {"skip": "redirect"}
            elif isinstance(page.get("lastrevid"), int):
                found[title] = {"revid": page["lastrevid"]}
    return found


def heading_text(line: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", line or "")).strip()


def plot_section(sections: list) -> tuple[str, str] | None:
    """(heading, section index) of the first top-level plot-like section, or None."""
    for section in sections:
        if not isinstance(section, dict) or str(section.get("level")) != "2":
            continue
        heading = heading_text(section.get("line", ""))
        if heading.lower() in HEADINGS:
            return heading, str(section.get("index", ""))
    return None


class _Paragraphs(HTMLParser):
    """Plain text of each top-level <p>, without reference markers, styles or edit links."""

    SKIP = {"sup", "style", "script"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.paragraphs: list[str] = []
        self._in_p = 0
        self._skip = 0
        self._buffer: list[str] = []

    def handle_starttag(self, tag, attrs):
        classes = dict(attrs).get("class") or ""
        if self._skip or tag in self.SKIP or "mw-editsection" in classes or "noprint" in classes:
            if tag not in ("br", "img", "wbr"):
                self._skip += 1
            return
        if tag == "p":
            self._in_p += 1
            self._buffer = []

    def handle_endtag(self, tag):
        if self._skip:
            if tag not in ("br", "img", "wbr"):
                self._skip -= 1
            return
        if tag == "p" and self._in_p:
            self._in_p -= 1
            text = re.sub(r"\s+", " ", "".join(self._buffer)).strip()
            if text:
                self.paragraphs.append(text)

    def handle_data(self, data):
        if self._in_p and not self._skip:
            self._buffer.append(data)


def first_paragraph(section_html: str) -> str:
    parser = _Paragraphs()
    parser.feed(section_html)
    for text in parser.paragraphs:
        if len(text) >= MIN_PARAGRAPH:
            return trim(text)
    return ""


def trim(text: str) -> str:
    if len(text) <= MAX_PARAGRAPH:
        return text
    cut = text[:MAX_PARAGRAPH]
    end = max(cut.rfind(". "), cut.rfind('." '), cut.rfind(".” "))
    return cut[:end + 1] if end > MAX_PARAGRAPH // 2 else cut.rsplit(" ", 1)[0] + " …"


def read_plot(title: str) -> dict:
    """{"revid", "heading", "text"} or {"revid"} when the article has no plot section."""
    data = api_json(WIKIPEDIA_API, {"action": "parse", "page": title, "prop": "sections|revid"})
    # No "redirects" parameter at all: MediaWiki switches redirects on whenever it is present, even as 0.
    parse = data.get("parse")
    if not isinstance(parse, dict) or not isinstance(parse.get("sections"), list):
        raise ValueError("sections reply has no parse.sections list")
    found = plot_section(parse["sections"])
    result: dict = {"revid": parse.get("revid")}
    if not found:
        return result
    heading, index = found
    data = api_json(WIKIPEDIA_API, {"action": "parse", "page": title, "prop": "text", "section": index,
                                    "disablelimitreport": 1, "disableeditsection": 1})
    text = ((data.get("parse") or {}).get("text"))
    if not isinstance(text, str):
        raise ValueError("section reply has no parse.text")
    paragraph = first_paragraph(text)
    if paragraph:
        result.update(heading=heading, text=paragraph)
    return result


# --------------------------------------------------------------------------------------------
# Choosing what to read

def candidates(details: dict[str, dict], views: dict[str, int]) -> list[tuple[str, str]]:
    """(Wikidata ID, English title), best-known first."""
    games = [(qid, game["enwiki"]) for qid, game in details.items()
             if isinstance(game.get("enwiki"), str) and game["enwiki"].strip()]
    return sorted(games, key=lambda item: (-int(views.get(item[0]) or 0), item[0]))


def plan(games: list[tuple[str, str]], info: dict[str, dict], stored: dict[str, dict],
         limit: int) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """Which articles to read this run (never read first, then the longest unchecked), and which
    games to drop (their title is now missing or a redirect)."""
    fresh, stale, dropped = [], [], {}
    for qid, title in games:
        page = info.get(title)
        if page is None:
            continue
        if "skip" in page:
            dropped[qid] = page["skip"]
            continue
        old = stored.get(qid)
        if old is None or old.get("title") != title:
            fresh.append((qid, title))
        elif old.get("revid") != page["revid"]:
            stale.append((old.get("checked", ""), qid, title))
    stale.sort()
    order = fresh + [(qid, title) for _, qid, title in stale]
    return (order[:limit] if limit else order), dropped


# --------------------------------------------------------------------------------------------
# Output

def write(path: Path, games: dict[str, dict], today: str) -> None:
    lines = [f"{json.dumps(qid)}: {json.dumps(games[qid], ensure_ascii=False, sort_keys=True)}"
             for qid in sorted(games, key=lambda q: int(q[1:]) if q[1:].isdigit() else 0)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"format": 1, "as_of": "%s", "games": {\n%s\n}}\n' % (today, ",\n".join(lines)),
                    encoding="utf-8")


def load(path: Path) -> dict[str, dict]:
    data = read_json(path, "Plot paragraphs") if path.exists() else None
    games = data.get("games") if isinstance(data, dict) else None
    return games if isinstance(games, dict) else {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--limit", type=int, default=0, help="read at most N changed articles (0 = all)")
    args = parser.parse_args(argv)
    today = dt.date.today().isoformat()

    details = read_details(DETAILS)
    views_file = read_json(PAGEVIEWS, "Page views") or {}
    views = views_file.get("games") if isinstance(views_file, dict) else {}
    games = candidates(details, views if isinstance(views, dict) else {})
    stored = load(OUT)
    # Audit F17: if the details files were read as nearly empty, dropping every game that is "no longer a
    # candidate" would empty the plot file in one run. Stop instead; ALLOW_SHRINK=1 overrides it on purpose.
    if stored and len(games) < len([q for q in stored if q]) * 0.9 and os.environ.get("ALLOW_SHRINK") != "1":
        raise SystemExit(
            f"Refusing to write: only {len(games):,} candidate games, fewer than 90% of the {len(stored):,} "
            "stored plots. Nothing was changed; check sources/wikidata-details, or set ALLOW_SHRINK=1."
        )
    info = article_info([title for _, title in games])
    todo, dropped = plan(games, info, stored, args.limit)
    for qid in dropped:
        stored.pop(qid, None)
    known = {qid for qid, _ in games}
    for qid in [q for q in stored if q not in known]:
        stored.pop(qid)

    read = found = failed = 0
    for qid, title in todo:
        try:
            result = read_plot(title)
        except Exception as error:  # noqa: BLE001 — one article never stops the run
            failed += 1
            warn(f"{qid} {title}: {type(error).__name__}: {error}; retried next run")
            continue
        read += 1
        found += bool(result.get("text"))
        stored[qid] = {"title": title, "checked": today, **result}

    write(OUT, stored, today)
    with_text = sum(1 for game in stored.values() if game.get("text"))
    waiting = len(todo) - read - failed
    summary = (f"Articles: {len(games)} · read this run: {read} ({found} with a plot paragraph) · "
               f"failed: {failed} · not read yet: {max(0, len(games) - len(stored))} · "
               f"redirect/missing titles: {len(dropped)} · stored with a plot paragraph: {with_text}")
    print(summary)
    if waiting:
        print(f"{waiting} more wait for the next run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

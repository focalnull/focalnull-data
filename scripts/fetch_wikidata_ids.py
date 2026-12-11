#!/usr/bin/env python3
"""Fetch every video game on Wikidata that has a platform and a release date,
with the IDs other sites use for it, and write them to matched/<bucket>.json.

Standard library only. Polite to Wikimedia: one request at a time, a clear
User-Agent, a pause between calls, and back-off on 429/503 (and on maxlag
replies, should Wikidata ever send one). Reads only, so no maxlag parameter:
maxlag is meant for bots that edit, and runners were refused on every call.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = "focalnull-data/0.1 (https://github.com/focalnull/focalnull-data)"
SPARQL_URL = "https://query.wikidata.org/sparql"
API_URL = "https://www.wikidata.org/w/api.php"
ROOT = Path(__file__).resolve().parent.parent
MATCHED = ROOT / "matched"
BATCH = 50

# Wikidata property -> key in our files. These are identifiers (facts), not copied content.
EXTERNAL_IDS = {
    "P1733": "steam",
    "P2725": "gog",
    "P6278": "epic",
    "P5794": "igdb",
    "P11688": "mobygames",
    "P6337": "pcgamingwiki",
    "P2816": "howlongtobeat",
    "P12054": "metacritic",  # Metacritic game ID (P1712 is the older general Metacritic ID, used by ~50 games)
}

LIST_QUERY = """SELECT DISTINCT ?game WHERE {
  ?game wdt:P31 wd:Q7889; wdt:P400 []; wdt:P577 [].
}"""


class Lagged(Exception):
    """Wikidata asked us to wait (maxlag): its replicas are behind."""

    def __init__(self, wait: float):
        super().__init__(f"Wikidata is lagging; asked to wait {wait:.0f} s")
        self.wait = wait


def request_json(url: str, data: dict | None = None, tries: int = 40) -> dict:
    """Fetch JSON, waiting politely when Wikidata is busy.

    maxlag replies are normal when Wikidata is under load: we wait as long as it
    asks (at least 5 s, at most 120 s) and try again, up to `tries` times
    (~20+ minutes in the worst case) before giving up.
    """
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    for attempt in range(1, tries + 1):
        req = urllib.request.Request(url, data=body, headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/sparql-results+json, application/json",
        })
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                payload = json.load(resp)
                retry_after = resp.headers.get("Retry-After")
            error = payload.get("error", {}) if isinstance(payload, dict) else {}
            if error.get("code") == "maxlag":
                raise Lagged(float(retry_after or error.get("lag") or 5))
            return payload
        except Lagged as lagged:
            if attempt == tries:
                raise RuntimeError(f"Gave up after {tries} tries: {lagged}") from None
            wait = min(max(lagged.wait, 5.0), 120.0)
        except urllib.error.HTTPError as err:
            if err.code not in (429, 500, 502, 503, 504) or attempt == tries:
                raise
            header = err.headers.get("Retry-After") if err.headers else None
            wait = min(max(float(header) if header and header.isdigit() else 0, 5.0 * attempt), 120.0)
        except urllib.error.URLError:
            if attempt == tries:
                raise
            wait = min(5.0 * attempt, 120.0)
        print(f"  waiting {wait:.0f} s before retry {attempt + 1}/{tries}", flush=True)
        time.sleep(wait)
    raise RuntimeError("unreachable")


def list_game_ids() -> list[str]:
    result = request_json(SPARQL_URL, {"query": LIST_QUERY, "format": "json"})
    ids = {b["game"]["value"].rsplit("/", 1)[-1] for b in result["results"]["bindings"]}
    return sorted((i for i in ids if i.startswith("Q") and i[1:].isdigit()), key=lambda q: int(q[1:]))


def bucket(qid: str) -> str:
    """Spread games over 1,000 files by the last three digits of the Q-number."""
    return f"{int(qid[1:]) % 1000:03d}"


def first_value(claims: dict, prop: str) -> str | None:
    for claim in claims.get(prop, []):
        if claim.get("rank") == "deprecated":
            continue
        value = claim.get("mainsnak", {}).get("datavalue", {}).get("value")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def record_from_entity(entity: dict) -> dict | None:
    qid = entity.get("id", "")
    if not qid.startswith("Q") or "missing" in entity:
        return None
    claims = entity.get("claims", {})
    record = {"wikidata": qid}
    labels = entity.get("labels", {})
    label = (labels.get("en") or labels.get("mul") or {}).get("value")
    if label:
        record["label_en"] = label
    enwiki = entity.get("sitelinks", {}).get("enwiki", {}).get("title")
    if enwiki:
        record["enwiki"] = enwiki
    ids = {key: value for prop, key in EXTERNAL_IDS.items() if (value := first_value(claims, prop))}
    if ids:
        record["ids"] = ids
    return record


def fetch_entities(qids: list[str]) -> list[dict]:
    payload = request_json(API_URL, {
        "action": "wbgetentities", "ids": "|".join(qids), "format": "json",
        "props": "labels|claims|sitelinks", "languages": "en|mul", "sitefilter": "enwiki",
    })
    return [rec for e in payload.get("entities", {}).values() if (rec := record_from_entity(e))]


def write_buckets(records: list[dict], merge: bool = False) -> int:
    """Writes the records into their bucket files. A full run replaces each file; a partial run (`merge`, e.g.
    --limit) only replaces the games it fetched and keeps every other game in the file (C240, L289: the 6 Dec
    limited run rewrote whole buckets and `matched/` fell from ~141,000 to 84,495 games)."""
    groups: dict[str, list[dict]] = {}
    for rec in records:
        groups.setdefault(bucket(rec["wikidata"]), []).append(rec)
    MATCHED.mkdir(exist_ok=True)
    for name, items in groups.items():
        path = MATCHED / f"{name}.json"
        if merge and path.exists():
            fresh = {rec["wikidata"] for rec in items}
            kept = [rec for rec in json.loads(path.read_text(encoding="utf-8")) if rec.get("wikidata") not in fresh]
            items = kept + items
        items.sort(key=lambda r: int(r["wikidata"][1:]))
        text = json.dumps(items, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
        (MATCHED / f"{name}.json").write_text(text, encoding="utf-8")
    return len(groups)


def stored_game_count() -> int:
    total = 0
    for path in MATCHED.glob("*.json"):
        try:
            total += len(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return total


def refuse_to_shrink(new: int, old: int, share: float = 0.9) -> None:
    """Audit F17 (2 Dec 2026): a query that comes back much shorter than last time (a partial answer from the
    query service) must not shrink the hub that DropSlate imports from. ALLOW_SHRINK=1 overrides it on purpose."""
    if old and new < old * share and os.environ.get("ALLOW_SHRINK") != "1":
        raise SystemExit(
            f"Refusing to write: the query returned {new:,} games, fewer than {share:.0%} of the {old:,} stored. "
            "Nothing was changed; run again later, or set ALLOW_SHRINK=1 if the drop is real."
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=0, help="only fetch the first N games (0 = all)")
    parser.add_argument("--pause", type=float, default=0.5, help="seconds between API calls")
    args = parser.parse_args()

    qids = list_game_ids()
    print(f"Games with a platform and a release date on Wikidata: {len(qids)}")
    if not args.limit:
        refuse_to_shrink(len(qids), stored_game_count())
    if args.limit:
        qids = qids[: args.limit]
    records: list[dict] = []
    for start in range(0, len(qids), BATCH):
        records.extend(fetch_entities(qids[start:start + BATCH]))
        if start and start % 5000 == 0:
            print(f"  fetched {start} / {len(qids)}", flush=True)
        time.sleep(args.pause)
    if not args.limit:
        refuse_to_shrink(len(records), stored_game_count())   # C240: the games actually fetched, not only listed
    files = write_buckets(records, merge=bool(args.limit))
    with_ids = sum(1 for r in records if r.get("ids"))
    print(f"Wrote {len(records)} games into {files} files; {with_ids} have at least one external ID.")
    summary = Path(__import__("os").environ.get("GITHUB_STEP_SUMMARY", "/dev/null"))
    with summary.open("a", encoding="utf-8") as out:
        out.write(f"- Games: {len(records)}\n- Files: {files}\n- With external IDs: {with_ids}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

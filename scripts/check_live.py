"""Daily live contract check for DropSlate's public files (audit I1, 2 Dec 2026).

Opens the files other repos and the app really read — the catalogue pointer and manifest, the cover list,
the poster index and the studio list — and checks they answer, have the expected shape and leave room
under the limits that can stop a publication. This repository is public, so its Actions minutes are free.

Problems (something is broken now) make the run fail; the workflow then opens or updates one GitHub issue,
so Vic gets an e-mail. Warnings (something will break if nobody acts) go to the run summary only.

    python scripts/check_live.py            # prints a Markdown report; exit 1 when there are problems
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

USER_AGENT = "focalnull-data/0.1 (https://github.com/focalnull/focalnull-data; live contract check)"
CATALOGUE = "https://dropslate.focalnull.com/catalogue/"
IMAGES = "https://images.focalnull.com/manifest/"
ORIGIN = "https://dropslate.focalnull.com"

# Limits copied from focalnull-web (scripts/export_catalogue_snapshot.py); update both together.
MAX_ROWS_READ = 2_000_000          # export stops above this (1,000,000 before PR #320)
MAX_FILES = 10_000                 # snapshot file limit
MAX_DETAIL_BUCKETS = 4_096
SNAPSHOT_MAX_AGE_HOURS = 36        # the daily sync can start up to ~18 h late
WARN_SHARE = 0.20                  # warn when less than 20 % of a limit is left
DETAILS_NAME = re.compile(r"details/[0-9a-f]{2,4}\.json\Z")


def fetch(url: str, attempts: int = 3) -> tuple[int, bytes, dict]:
    """GET with a cache-buster; passing network errors and 429/5xx are retried, a 404 is not."""
    sep = "&" if "?" in url else "?"
    for attempt in range(1, attempts + 1):
        request = urllib.request.Request(f"{url}{sep}live_check={int(time.time())}", headers={
            "User-Agent": USER_AGENT, "Accept": "application/json", "Origin": ORIGIN,
            "Cache-Control": "no-cache",
        })
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, response.read(30 * 1024 * 1024), dict(response.headers)
        except urllib.error.HTTPError as error:
            if error.code != 429 and error.code < 500 or attempt == attempts:
                return error.code, b"", dict(error.headers or {})
        except (OSError, urllib.error.URLError):
            if attempt == attempts:
                raise
        time.sleep(5 * attempt)
    raise RuntimeError("unreachable")


def fetch_json(url: str):
    status, body, headers = fetch(url)
    if status != 200:
        return status, None, headers
    try:
        return status, json.loads(body), headers
    except ValueError:
        return status, "invalid", headers


def margin(used: int, limit: int) -> float:
    return (limit - used) / limit


def check(now: dt.datetime | None = None, get=fetch_json) -> tuple[list[str], list[str], list[str]]:
    """Returns (problems, warnings, facts)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    problems: list[str] = []
    warnings: list[str] = []
    facts: list[str] = []

    status, pointer, _ = get(CATALOGUE + "current.json")
    version = pointer.get("version") if isinstance(pointer, dict) else None
    if status != 200 or not isinstance(version, str):
        problems.append(f"catalogue/current.json: HTTP {status} or no version — DropSlate has no catalogue")
    else:
        status, manifest, _ = get(f"{CATALOGUE}{version}/manifest.json")
        if status != 200 or not isinstance(manifest, dict):
            problems.append(f"catalogue/{version}/manifest.json: HTTP {status} — the pointer names a snapshot that is not served")
        else:
            counts = manifest.get("counts") or {}
            files = manifest.get("files") or {}
            games = counts.get("games")
            facts.append(f"Snapshot {version}: {games} games, {len(files)} files, schema {manifest.get('schema_version')}")
            if not isinstance(games, int) or games < 1:
                problems.append("Snapshot manifest has no games")
            details = [name for name in files if name.startswith("details/")]
            bad = [name for name in details if not DETAILS_NAME.fullmatch(name)]
            if bad:
                problems.append(f"Details file names outside the agreed pattern (focalnull-images reads them): {bad[:3]}")
            if details and pointer.get("details_buckets") not in (None, len(details)):
                problems.append(f"Pointer says {pointer.get('details_buckets')} details files, manifest lists {len(details)}")
            if len(details) * 2 > MAX_DETAIL_BUCKETS:
                warnings.append(f"Details files: {len(details)} of at most {MAX_DETAIL_BUCKETS}")
            facts.append(f"Details files: {len(details)}")
            generated = manifest.get("generated_at")
            try:
                age = now - dt.datetime.fromisoformat(str(generated).replace("Z", "+00:00"))
                facts.append(f"Snapshot age: {age.total_seconds() / 3600:.1f} h")
                if age > dt.timedelta(hours=SNAPSHOT_MAX_AGE_HOURS):
                    problems.append(f"Snapshot is {age.total_seconds() / 3600:.0f} h old — the daily sync did not publish")
            except ValueError:
                warnings.append("Snapshot generated_at could not be read")
            rows = manifest.get("rows_read")
            if isinstance(rows, int):
                share = margin(rows, MAX_ROWS_READ)
                facts.append(f"Export rows read: {rows:,} of {MAX_ROWS_READ:,} ({share:.0%} left)")
                if share < WARN_SHARE:
                    warnings.append(f"Export rows-read margin under {WARN_SHARE:.0%}: {rows:,} of {MAX_ROWS_READ:,}")
            share = margin(len(files), MAX_FILES)
            if share < WARN_SHARE:
                warnings.append(f"Snapshot files: {len(files):,} of {MAX_FILES:,}")

    status, covers, headers = get(IMAGES + "covers.json")
    if status != 200 or not isinstance(covers, dict):
        problems.append(f"manifest/covers.json: HTTP {status} — DropSlate shows no covers")
    else:
        entries = covers.get("covers", covers)
        outside = [qid for qid, entry in entries.items()
                   if not str((entry or {}).get("url", "")).startswith("https://images.focalnull.com/")]
        facts.append(f"Covers served: {len(entries)}")
        if outside:
            problems.append(f"covers.json points outside images.focalnull.com: {outside[:3]}")
        if headers.get("Access-Control-Allow-Origin") not in (None, ORIGIN):
            warnings.append(f"covers.json CORS header is {headers.get('Access-Control-Allow-Origin')!r}")

    status, posters, _ = get(IMAGES + "posters/index.json")
    if status != 200 or not isinstance(posters, dict) or posters.get("schema") != 1:
        problems.append(f"manifest/posters/index.json: HTTP {status} or wrong schema — DropSlate falls back to plain tiles (L124)")
    else:
        facts.append(f"Posters: {posters.get('count')} on {len(posters.get('sheets') or [])} sheets")
        if not posters.get("count"):
            problems.append("Poster index lists no posters")

    status, studios, _ = get(IMAGES + "studios.json")
    if status != 200 or not isinstance(studios, dict):
        problems.append(f"manifest/studios.json: HTTP {status}")
    else:
        facts.append(f"Studio logos served: {len(studios)}")
        if not studios:
            warnings.append("studios.json is empty although the catalogue carries studio logos (audit F1)")

    return problems, warnings, facts


def report(problems, warnings, facts) -> str:
    lines = ["### DropSlate live check", ""]
    lines += [f"- Problem: {item}" for item in problems]
    lines += [f"- Warning: {item}" for item in warnings]
    lines += [f"- {item}" for item in facts]
    if not problems and not warnings:
        lines.append("- Everything answered as expected.")
    return "\n".join(lines) + "\n"


def main() -> int:
    try:
        problems, warnings, facts = check()
    except (OSError, urllib.error.URLError) as error:
        problems, warnings, facts = [f"A site could not be reached after 3 tries ({type(error).__name__})"], [], []
    text = report(problems, warnings, facts)
    print(text)
    for item in warnings:
        print(f"::warning::{item}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write(text)
    if os.environ.get("LIVE_CHECK_REPORT"):
        with open(os.environ["LIVE_CHECK_REPORT"], "w", encoding="utf-8") as out:
            out.write(text)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

# AGENTS.md — focalnull-data

Public repository: open data only (Wikidata CC0, Wikipedia page views CC0, Commons metadata, ProtonDB ODbL summary, Wikipedia plot paragraphs CC BY-SA with credit). Never app code, secrets, logos or data without an open licence. Every change goes branch → PR → review → Vic merges. British English.

## Known pitfalls (audit of 2 Dec 2026)

- **Dropped schedules (L135).** GitHub can drop a scheduled run without creating it. `.github/workflows/watchdog.yml` (every 3 h) restarts any job in `WATCHED` (`scripts/workflow_watchdog.py`) whose newest success is too old, one per concurrency group per run. A new scheduled workflow is added to `WATCHED` in the same PR.
- **Polite to Wikimedia:** one request at a time, 0.5 s pause, a User-Agent with this repo's URL, back-off on 429/5xx, no `maxlag` on reads, never follow Wikipedia redirects for per-game data.
- **Never shrink by accident:** a refresh that would leave fewer than 90 % of the stored games or plots stops with a message instead of writing.
- **focalnull-web reads these files** (`matched/*.json`, `sources/wikidata-details/games/<000–999>.json`, `labels.json`, page views): the 1,000-bucket naming ("Q-number modulo 1,000") and field names are a contract. Change them only together with focalnull-web.
- **Pin actions to commit SHAs** (this repo has `contents: write`); done 2 Dec 2026 — keep it that way.
- **Shared queue:** most jobs share the `refresh` concurrency group, where GitHub keeps only one waiting run; schedule new jobs away from the Sunday ones.
- **Live check:** `scripts/check_live.py` (`.github/workflows/live-check.yml`, daily 09:23 UTC) opens DropSlate's public files and opens one issue "DropSlate live check failed" when something is broken. Its limits are copied from focalnull-web (`MAX_ROWS_READ`, `MAX_FILES`, `MAX_DETAIL_BUCKETS`): change them together.
- **Video pool (C70):** `scripts/fetch_youtube_feeds.py` reads public YouTube upload feeds every 3 hours into `sources/youtube-feeds/videos.json`. Titles are read, never stored. A video is `exact` only when its title is one game's name plus words that describe the video; a leftover number ("Hades 3 trailer" against "Hades") always means unsure. Channel names in `channels.json` are checked against each feed: a wrong name skips the channel with a warning, so fix the name, never remove the check. Studio channels take turns (300 a run); the summary prints how long a full round takes. Each run also checks up to 400 videos with oEmbed (new ones first, then weekly rechecks); five unanswered checks in a row stop the checks, never the run.

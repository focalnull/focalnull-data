"""Workflow watchdog (3 Dec 2026, L135): restart a scheduled job that GitHub dropped.

GitHub can delay scheduled runs at busy times and, under enough load, drop them: a dropped run never
starts, so nothing fails and nobody is told (the daily sync was dropped on 1 and 3 Dec 2026). This script
runs a few times a day from `.github/workflows/watchdog.yml`. For every job in WATCHED it reads the
job's newest successful run; when that is older than the job's limit and no run of the job is queued or
running, it starts the job with workflow_dispatch (allowed for the built-in token) and writes a
`Warning:` line. It never starts a job twice, and a failure to read GitHub is a warning, never a crash.

    python3 scripts/workflow_watchdog.py            # check and restart
    python3 scripts/workflow_watchdog.py --dry-run  # only report
"""
import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"

# (workflow file, hours after the newest success when the job counts as missed, label, concurrency group,
# workflow_dispatch inputs). Each repository keeps its own copy of this file with its own list.
# Jobs sharing the "refresh" concurrency group are restarted one per watchdog run: GitHub keeps only one
# waiting run per group, so starting two at once would cancel one (audit F4).
WATCHED = [
    ("live-check.yml", 26, "DropSlate live check (daily)", "live-check", None),
    ("plots.yml", 26, "Plot paragraphs (daily)", "refresh", None),
    ("youtube-feeds.yml", 9, "Video pool feeds (every 3 hours)", "youtube-feeds", {"dry_run": "false"}),
    ("dates.yml", 30, "Dates to update (daily hand-dates check)", "hand-dates", {"mode": "daily"}),
    ("refresh.yml", 8 * 24, "Refresh game IDs (weekly)", "refresh", None),
    ("details.yml", 8 * 24, "Refresh game details (weekly)", "refresh", None),
    ("pageviews.yml", 8 * 24, "Refresh Wikipedia page views (weekly)", "refresh", None),
    ("commons.yml", 8 * 24, "Refresh Commons metadata (weekly)", "refresh", None),
    ("differences.yml", 8 * 24, "Differences report (weekly)", "refresh", None),
    ("soundtracks.yml", 8 * 24, "Soundtrack albums (weekly)", "soundtracks", None),
]


def request(method, path, token, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path, data=data, method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "focalnull-workflow-watchdog",
            **({"Content-Type": "application/json"} if data else {}),
        },
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        text = response.read().decode()
        return json.loads(text) if text else {}


def parse_time(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def check(repo, token, watched, now, dry_run=False, send=request):
    """Return (lines, restarted) for the summary."""
    lines, restarted, started_groups = [], [], set()
    for entry in watched:
        workflow, max_hours, label = entry[:3]
        group = entry[3] if len(entry) > 3 else None
        inputs = entry[4] if len(entry) > 4 else None
        try:
            runs = send("GET", f"/repos/{repo}/actions/workflows/{workflow}/runs?per_page=30", token)["workflow_runs"]
        except (urllib.error.URLError, OSError, KeyError, ValueError, TypeError) as error:
            lines.append(f"Warning: watchdog could not read {label} ({workflow}): {error}")
            continue
        busy = [r for r in runs if r.get("status") in ("queued", "in_progress", "waiting", "requested", "pending")]
        successes = [parse_time(r["created_at"]) for r in runs if r.get("conclusion") == "success" and r.get("created_at")]
        newest = max(successes) if successes else None
        age = (now - newest).total_seconds() / 3600 if newest else None
        if newest and age <= max_hours:
            lines.append(f"{label}: last success {age:.0f} h ago (limit {max_hours} h).")
            continue
        if busy:
            lines.append(f"{label}: a run is already queued or running; not started again.")
            continue
        missed = f"{age:.0f} h ago" if newest else "never in the last 30 runs"
        if group and group in started_groups:
            lines.append(f"Warning: {label} last succeeded {missed}; waiting for the next watchdog run "
                         f"(another job of the {group} group was just started).")
            continue
        if dry_run:
            lines.append(f"Warning: {label} last succeeded {missed} (limit {max_hours} h); would restart it.")
            continue
        try:
            body = {"ref": "main", **({"inputs": inputs} if inputs else {})}
            send("POST", f"/repos/{repo}/actions/workflows/{workflow}/dispatches", token, body)
        except (urllib.error.URLError, OSError, ValueError) as error:
            lines.append(f"Warning: {label} last succeeded {missed} and the watchdog could not restart it: {error}")
            continue
        restarted.append(workflow)
        if group:
            started_groups.add(group)
        lines.append(f"Warning: {label} last succeeded {missed} (limit {max_hours} h); the watchdog restarted it.")
    return lines, restarted


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if not repo or not token:
        print("GITHUB_REPOSITORY and GITHUB_TOKEN are needed.", file=sys.stderr)
        return 2
    lines, _ = check(repo, token, WATCHED, dt.datetime.now(dt.timezone.utc), dry_run=args.dry_run)
    text = "## Workflow watchdog\n\n" + "\n".join(f"- {line}" for line in lines) + "\n"
    print(text)
    for line in lines:
        if line.startswith("Warning:"):
            print(f"::warning::{line[len('Warning: '):]}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

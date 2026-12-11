"""Download and cache the extra nflverse files used by the slate report.

Files are trimmed to what the report needs and kept in data/nflverse/.
A copy younger than 12 hours is reused. If a download fails, the older copy
is used. Run `python -m collectors.nflverse_extras` to refresh everything.
"""

import io
import sys
import time
from pathlib import Path

import pandas as pd
import requests


SEASON = 2026
CACHE_DIR = Path("data/nflverse")
MAX_AGE_SECONDS = 12 * 3600
BASE = "https://github.com/nflverse/nflverse-data/releases/download"


def season_only(frame):
    return frame[frame["season"] == SEASON]


def recent_depth(frame):
    """The full file is large. Keep the last 21 days of charts."""
    newest = pd.to_datetime(frame["dt"], utc=True)
    return frame[newest >= newest.max() - pd.Timedelta(days=21)]


# name: (path, columns to keep, trim function)
DATASETS = {
    "snaps": (
        f"snap_counts/snap_counts_{SEASON}.csv",
        ["season", "week", "team", "player", "offense_pct", "defense_pct"],
        None,
    ),
    "depth": (
        f"depth_charts/depth_charts_{SEASON}.csv",
        ["dt", "team", "player_name", "pos_abb", "pos_slot", "pos_rank"],
        recent_depth,
    ),
    "qb_week": (
        f"stats_player/stats_player_week_{SEASON}.csv",
        ["season", "week", "season_type", "player_id", "position",
         "attempts", "sacks_suffered", "passing_epa", "passing_cpoe"],
        None,
    ),
    "ngs_passing": (
        "nextgen_stats/ngs_passing.csv.gz",
        ["season", "season_type", "week", "player_gsis_id", "attempts",
         "avg_time_to_throw"],
        season_only,
    ),
    "ngs_rushing": (
        "nextgen_stats/ngs_rushing.csv.gz",
        ["season", "season_type", "week", "team_abbr", "rush_attempts",
         "rush_yards_over_expected_per_att"],
        season_only,
    ),
    "ngs_receiving": (
        "nextgen_stats/ngs_receiving.csv.gz",
        ["season", "season_type", "week", "team_abbr", "targets",
         "avg_separation"],
        season_only,
    ),
    "pfr_pass": (
        f"pfr_advstats/advstats_week_pass_{SEASON}.csv",
        ["season", "week", "game_type", "team", "times_pressured"],
        None,
    ),
    "pfr_def": (
        f"pfr_advstats/advstats_week_def_{SEASON}.csv",
        ["season", "week", "game_type", "team", "def_pressures"],
        None,
    ),
    "ftn": (
        f"ftn_charting/ftn_charting_{SEASON}.csv",
        ["week", "nflverse_game_id", "nflverse_play_id", "is_play_action",
         "is_motion", "n_blitzers"],
        None,
    ),
    "plays": (
        f"pbp/play_by_play_{SEASON}.csv",
        ["game_id", "play_id", "season_type", "posteam", "defteam", "pass",
         "rush", "qb_dropback"],
        None,
    ),
}

_loaded = {}


def download(name):
    path, columns, trim = DATASETS[name]
    response = requests.get(f"{BASE}/{path}", timeout=120)
    response.raise_for_status()
    frame = pd.read_csv(
        io.BytesIO(response.content),
        usecols=columns,
        compression="gzip" if path.endswith(".gz") else None,
        low_memory=False,
    )

    if trim:
        frame = trim(frame)

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    temporary = CACHE_DIR / f"{name}.tmp"
    frame.to_csv(temporary, index=False)
    temporary.replace(CACHE_DIR / f"{name}.csv")


def load(name):
    """Return the dataset, or None if it has never downloaded."""
    if name not in _loaded:
        cached = CACHE_DIR / f"{name}.csv"
        fresh = (
            cached.exists()
            and time.time() - cached.stat().st_mtime < MAX_AGE_SECONDS
        )

        if not fresh:
            try:
                download(name)
            except Exception as exc:
                print(
                    f"WARNING: could not download {name}: {exc}",
                    file=sys.stderr,
                )

        _loaded[name] = (
            pd.read_csv(cached, low_memory=False)
            if cached.exists()
            else None
        )

    return _loaded[name]


def main():
    failed = 0

    for name in DATASETS:
        try:
            download(name)
            print(f"OK      {name}")
        except Exception as exc:
            failed += 1
            print(f"FAILED  {name}: {exc}")

    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()

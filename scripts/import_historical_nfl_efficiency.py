"""Build historical NFL efficiency records for research only."""

import argparse
import sqlite3
from pathlib import Path

import pandas as pd

from collectors.nfl_efficiency import aggregate_team_efficiency, latest_completed_week


DB_PATH = Path("database/research/nfl_backtest.db")
DATA_DIR = Path("data/historical/nfl")

COLUMNS = [
    "season",
    "week",
    "season_type",
    "game_id",
    "posteam",
    "defteam",
    "epa",
    "success",
    "pass",
    "rush",
    "qb_dropback",
    "qb_kneel",
    "qb_spike",
]


def load_plays(season):
    path = DATA_DIR / f"play_by_play_{season}.csv"

    if not path.exists():
        raise FileNotFoundError(path)

    df = pd.read_csv(
        path,
        usecols=COLUMNS,
        low_memory=False,
    )

    return df[
        (df["season"] == season)
        & (df["season_type"] == "REG")
        & df["posteam"].notna()
        & df["defteam"].notna()
        & df["epa"].notna()
        & ((df["pass"] == 1) | (df["rush"] == 1))
        & (df["qb_kneel"] != 1)
        & (df["qb_spike"] != 1)
    ].copy()


def import_season(season):
    df = load_plays(season)

    weeks = sorted(
        int(week)
        for week in df["week"].dropna().unique()
    )

    if not weeks:
        raise RuntimeError("No regular-season weeks found")

    # Never include an incomplete regular-season week.
    source_max_week = max(weeks)
    completed_week = latest_completed_week(season)
    max_week = min(source_max_week, completed_week)

    if max_week < 1:
        raise RuntimeError("No completed regular-season weeks")

    df = df[df["week"] <= max_week].copy()

    print(f"Season: {season}")
    print(f"Games: {df['game_id'].nunique()}")
    print(f"Latest available week: {max_week}")
    print()

    total_written = 0

    with sqlite3.connect(DB_PATH) as conn:
        for through_week in range(1, max_week + 1):
            stats = aggregate_team_efficiency(
                df,
                before_week=through_week + 1,
                recent_games=4,
            )

            rows = [
                (
                    season,
                    through_week,
                    row["team"],
                    row["off_epa_per_play"],
                    row["def_epa_per_play"],
                    row["off_success_rate"],
                    row["def_success_rate"],
                    row["recent_off_epa_per_play"],
                    row["recent_def_epa_per_play"],
                    row["recent_off_success_rate"],
                    row["recent_def_success_rate"],
                )
                for row in stats
            ]

            conn.executemany("""
                INSERT INTO historical_team_efficiency (
                    season,
                    through_week,
                    team,
                    off_epa_per_play,
                    def_epa_per_play,
                    off_success_rate,
                    def_success_rate,
                    recent_off_epa_per_play,
                    recent_def_epa_per_play,
                    recent_off_success_rate,
                    recent_def_success_rate
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(season, through_week, team)
                DO UPDATE SET
                    off_epa_per_play = excluded.off_epa_per_play,
                    def_epa_per_play = excluded.def_epa_per_play,
                    off_success_rate = excluded.off_success_rate,
                    def_success_rate = excluded.def_success_rate,
                    recent_off_epa_per_play = excluded.recent_off_epa_per_play,
                    recent_def_epa_per_play = excluded.recent_def_epa_per_play,
                    recent_off_success_rate = excluded.recent_off_success_rate,
                    recent_def_success_rate = excluded.recent_def_success_rate
            """, rows)

            total_written += len(rows)

            print(
                f"Through Week {through_week:02d}: "
                f"{len(rows)} teams"
            )

    print()
    print(f"Total team-week records written: {total_written}")
    print("STATUS: HISTORICAL IMPORT COMPLETE")


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--season",
        type=int,
        required=True,
    )

    args = parser.parse_args()

    import_season(args.season)


if __name__ == "__main__":
    main()

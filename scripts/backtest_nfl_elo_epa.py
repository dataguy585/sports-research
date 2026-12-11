"""Research-only historical NFL Elo vs. Elo+EPA backtest."""

import math
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

from models.elo_v1_2 import (
    START_RATING,
    K_FACTOR,
    HOME_ADVANTAGE,
    OFFSEASON_REGRESSION,
    expected_probability,
)
from models.elo_v1_3 import adjustment_points
from reports.nfl_week import normalize_team


PRODUCTION_DB = Path("database/sports.db")
RESEARCH_DB = Path("database/research/nfl_backtest.db")

MAX_WEEK = {
    2024: 18,
    2025: 18,
    2026: 8,
}


def open_readonly(path):
    return sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro",
        uri=True,
    )


def load_games():
    games = defaultdict(list)

    with open_readonly(PRODUCTION_DB) as conn:
        conn.row_factory = sqlite3.Row

        rows = conn.execute("""
            SELECT
                event_id,
                home_team,
                away_team,
                home_score,
                away_score
            FROM game_results
            WHERE sport = 'americanfootball_nfl'
              AND source = 'nflverse'
              AND status = 'COMPLETED'
              AND home_score IS NOT NULL
              AND away_score IS NOT NULL
        """).fetchall()

    for row in rows:
        match = re.fullmatch(
            r"nflverse:(20\d{2})_(\d{2})_[A-Z]+_[A-Z]+",
            row["event_id"],
        )

        if not match:
            continue

        season = int(match.group(1))
        week = int(match.group(2))

        if season not in MAX_WEEK:
            continue

        if not 1 <= week <= MAX_WEEK[season]:
            continue

        games[(season, week)].append(dict(row))

    return games


def load_efficiency():
    efficiency = {}

    with open_readonly(RESEARCH_DB) as conn:
        conn.row_factory = sqlite3.Row

        rows = conn.execute("""
            SELECT *
            FROM historical_team_efficiency
        """).fetchall()

    for row in rows:
        efficiency[
            (
                row["season"],
                row["through_week"],
                row["team"],
            )
        ] = dict(row)

    return efficiency


def calculate_metrics(rows, key):
    if not rows:
        return None

    correct = 0
    brier = 0.0
    log_loss = 0.0

    for row in rows:
        probability = row[key]
        actual = row["actual"]

        if not 0.0 <= probability <= 1.0:
            raise ValueError("Invalid probability")

        correct += int(
            (probability > 0.5) == (actual == 1)
        )

        brier += (probability - actual) ** 2

        p = max(
            1e-12,
            min(1 - 1e-12, probability),
        )

        log_loss -= (
            actual * math.log(p)
            + (1 - actual) * math.log(1 - p)
        )

    count = len(rows)

    return {
        "games": count,
        "correct": correct,
        "accuracy": correct / count,
        "brier": brier / count,
        "log_loss": log_loss / count,
    }


def main():
    games = load_games()
    efficiency = load_efficiency()

    ratings = {}
    predictions = []

    print("=== MARKETEDGE HISTORICAL NFL BACKTEST ===")
    print()
    print("Models: Elo v1.2 vs. corrected Elo + EPA")
    print("Mode: Research only")
    print()

    for season in sorted(MAX_WEEK):

        if ratings:
            for team in ratings:
                ratings[team] = (
                    START_RATING
                    + (ratings[team] - START_RATING)
                    * (1 - OFFSEASON_REGRESSION)
                )

        print(f"=== {season} SEASON ===")

        for week in range(1, MAX_WEEK[season] + 1):
            weekly_games = sorted(
                games.get((season, week), []),
                key=lambda g: g["event_id"],
            )

            weekly_predictions = []

            # Generate every prediction BEFORE updating Elo.
            for game in weekly_games:

                home = game["home_team"]
                away = game["away_team"]

                home_rating = ratings.get(
                    home, START_RATING
                )
                away_rating = ratings.get(
                    away, START_RATING
                )

                baseline = expected_probability(
                    home_rating + HOME_ADVANTAGE,
                    away_rating,
                )

                home_abbr = normalize_team(home)
                away_abbr = normalize_team(away)

                adjusted = None

                # Week 1 has no same-season EPA history.
                if week > 1:
                    home_stats = efficiency.get(
                        (season, week - 1, home_abbr)
                    )
                    away_stats = efficiency.get(
                        (season, week - 1, away_abbr)
                    )

                    if home_stats and away_stats:
                        points = adjustment_points(
                            home_stats,
                            away_stats,
                        )

                        if points is not None:
                            adjusted = expected_probability(
                                home_rating
                                + HOME_ADVANTAGE
                                + points,
                                away_rating,
                            )

                if game["home_score"] > game["away_score"]:
                    actual = 1.0
                elif game["home_score"] < game["away_score"]:
                    actual = 0.0
                else:
                    actual = 0.5

                weekly_predictions.append({
                    "event_id": game["event_id"],
                    "season": season,
                    "week": week,
                    "home": home,
                    "away": away,
                    "actual": actual,
                    "elo": baseline,
                    "epa": adjusted,
                })

            predictions.extend(weekly_predictions)

            # Update Elo AFTER all weekly predictions exist.
            for prediction in weekly_predictions:
                home = prediction["home"]
                away = prediction["away"]

                home_rating = ratings.get(
                    home, START_RATING
                )
                away_rating = ratings.get(
                    away, START_RATING
                )

                expected = expected_probability(
                    home_rating + HOME_ADVANTAGE,
                    away_rating,
                )

                change = K_FACTOR * (
                    prediction["actual"] - expected
                )

                ratings[home] = home_rating + change
                ratings[away] = away_rating - change

        season_rows = [
            p for p in predictions
            if p["season"] == season
        ]

        print(
            f"Games simulated: {len(season_rows)}"
        )

    # Compare models only where EPA is available.
    # Exclude ties from binary win-probability scoring.
    comparable = [
        p for p in predictions
        if p["epa"] is not None
        and p["actual"] != 0.5
    ]

    print()
    print("=== MODEL PERFORMANCE ===")
    print()
    print(
        f"{'SEASON':<10}"
        f"{'MODEL':<15}"
        f"{'GAMES':<8}"
        f"{'ACCURACY':<12}"
        f"{'BRIER':<12}"
        f"{'LOG LOSS':<12}"
    )
    print("-" * 69)

    for season in [2024, 2025, 2026, None]:
        subset = [
            p for p in comparable
            if season is None or p["season"] == season
        ]

        label = str(season) if season else "ALL"

        for model_name, key in [
            ("Elo only", "elo"),
            ("Elo + EPA", "epa"),
        ]:
            result = calculate_metrics(subset, key)

            if result is None:
                continue

            print(
                f"{label:<10}"
                f"{model_name:<15}"
                f"{result['games']:<8}"
                f"{result['accuracy']:<12.2%}"
                f"{result['brier']:<12.4f}"
                f"{result['log_loss']:<12.4f}"
            )

    import csv

    output = Path(
        "reports/output/MarketEdge_NFL_Historical_Backtest.csv"
    )
    output.parent.mkdir(parents=True, exist_ok=True)

    columns = [
        "event_id",
        "season",
        "week",
        "home",
        "away",
        "actual",
        "elo",
        "epa",
    ]

    with output.open("w", newline="") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=columns,
        )
        writer.writeheader()
        writer.writerows(predictions)

    print()
    print(f"CSV exported: {output}")
    print(f"CSV rows: {len(predictions)}")

    print()
    print(f"Total predictions: {len(predictions)}")
    print(f"Comparable games: {len(comparable)}")
    print()
    print("STATUS: HISTORICAL BACKTEST COMPLETE")
    print(
        "NOTE: Reconstructed historical research; "
        "not a verified point-in-time market backtest."
    )


if __name__ == "__main__":
    main()

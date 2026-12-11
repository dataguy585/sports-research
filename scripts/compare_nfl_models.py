"""Compare experimental NFL models against completed NFL games.

Uses one latest eligible pregame EPA-adjusted observation per game.
Read-only: does not modify production predictions or grades.
"""

import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from models import elo_v1_3


DB_PATH = Path("database/sports.db")


def parse_time(value):
    dt = datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )
    if dt.tzinfo is None:
        raise ValueError(f"Timezone missing: {value}")
    return dt.astimezone(timezone.utc)


def evaluate(rows, key):
    if not rows:
        return None

    correct = 0
    brier_total = 0.0
    log_total = 0.0

    for row in rows:
        p = row[key]
        actual = row["actual_home_win"]

        correct += int(
            (p > 0.5) == (actual == 1)
        )

        brier_total += (p - actual) ** 2

        safe_p = max(
            1e-12,
            min(1.0 - 1e-12, p),
        )

        log_total += -(
            actual * math.log(safe_p)
            + (1 - actual) * math.log(1 - safe_p)
        )

    n = len(rows)

    return {
        "games": n,
        "correct": correct,
        "accuracy": correct / n,
        "brier": brier_total / n,
        "log_loss": log_total / n,
    }


def main():
    print("=== MARKETEDGE NFL MODEL COMPARISON ===")
    print()

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row

        graded = conn.execute("""
            SELECT DISTINCT
                ps.collection_run_id AS run_id,
                ps.event_id,
                cr.retrieved_at,
                pg.winner,
                pg.home_score,
                pg.away_score
            FROM prediction_grades pg
            JOIN prediction_snapshots ps
              ON ps.id = pg.prediction_snapshot_id
            JOIN collection_runs cr
              ON cr.id = ps.collection_run_id
            WHERE cr.sport = 'americanfootball_nfl'
        """).fetchall()

        benchmarks = conn.execute("""
            SELECT
                collection_run_id,
                event_id,
                outcome_name,
                consensus_probability
            FROM market_benchmarks
        """).fetchall()

    market_lookup = {
        (
            row["collection_run_id"],
            row["event_id"],
            row["outcome_name"],
        ): row["consensus_probability"]
        for row in benchmarks
    }

    runs = sorted({
        row["run_id"]
        for row in graded
    })

    graded_lookup = {
        (row["run_id"], row["event_id"]): row
        for row in graded
    }

    # Retain one latest eligible pregame EPA prediction per event.
    latest_by_event = {}

    for run_id in runs:
        predictions = elo_v1_3.predict_run(run_id)

        for prediction in predictions:
            if (
                prediction["outcome_name"]
                != prediction["home_team"]
            ):
                continue

            if prediction["efficiency_snapshot_id"] is None:
                continue

            event_id = prediction["event_id"]

            grade = graded_lookup.get(
                (run_id, event_id)
            )

            if grade is None:
                continue

            kickoff = parse_time(
                prediction["commence_time"]
            )

            collected = parse_time(
                grade["retrieved_at"]
            )

            if collected >= kickoff:
                continue

            # Tied games are excluded from binary win evaluation.
            if grade["home_score"] == grade["away_score"]:
                continue

            market_probability = market_lookup.get(
                (
                    run_id,
                    event_id,
                    prediction["home_team"],
                )
            )

            if market_probability is None:
                continue

            if not 0 <= market_probability <= 1:
                continue

            actual_home_win = int(
                grade["home_score"] > grade["away_score"]
            )

            observation = {
                "run_id": run_id,
                "event_id": event_id,
                "home_team": prediction["home_team"],
                "away_team": prediction["away_team"],
                "collected": collected,
                "actual_home_win": actual_home_win,
                "v12": prediction["baseline_probability"],
                "v13": prediction["model_probability"],
                "market": market_probability,
                "efficiency_snapshot_id": prediction[
                    "efficiency_snapshot_id"
                ],
            }

            previous = latest_by_event.get(event_id)

            if (
                previous is None
                or collected > previous["collected"]
            ):
                latest_by_event[event_id] = observation

    rows = list(latest_by_event.values())

    print(f"Graded runs inspected: {len(runs)}")
    print(f"Unique EPA-adjusted games evaluated: {len(rows)}")
    print()

    if not rows:
        print("No eligible games found.")
        return

    print(
        f"{'MODEL':<18}"
        f"{'CORRECT':<12}"
        f"{'ACCURACY':<12}"
        f"{'BRIER':<12}"
        f"{'LOG LOSS':<12}"
    )

    print("-" * 66)

    for label, key in [
        ("Elo v1.2", "v12"),
        ("Elo v1.3", "v13"),
        ("Sportsbook", "market"),
    ]:
        result = evaluate(rows, key)

        print(
            f"{label:<18}"
            f"{result['correct']}/{result['games']:<10}"
            f"{result['accuracy']:<12.2%}"
            f"{result['brier']:<12.4f}"
            f"{result['log_loss']:<12.4f}"
        )

    print()
    print("=== GAME-BY-GAME COMPARISON ===")

    for row in sorted(
        rows,
        key=lambda r: r["collected"]
    ):
        print()
        print(
            f"{row['away_team']} @ {row['home_team']}"
        )
        print(f"  Run: {row['run_id']}")
        print(
            f"  Actual home win: "
            f"{'YES' if row['actual_home_win'] else 'NO'}"
        )
        print(f"  Elo v1.2:  {row['v12']:.2%}")
        print(f"  Elo v1.3:  {row['v13']:.2%}")
        print(f"  Market:    {row['market']:.2%}")
        print(
            f"  EPA snapshot: "
            f"{row['efficiency_snapshot_id']}"
        )

    print()
    print("STATUS: COMPARISON COMPLETE")
    print(
        "NOTE: Exploratory reconstructed comparison; "
        "not a fully point-in-time backtest."
    )


if __name__ == "__main__":
    main()

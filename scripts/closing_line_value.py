"""Did the market move toward the model after the model's first prediction?

For each game and model, takes the earliest saved prediction, picks the side
the model liked more than the market did, and compares that side's market
probability with the last odds pulled before kickoff. Read-only.

    python -m scripts.closing_line_value
    python -m scripts.closing_line_value --min-gap 6 --games
"""

import argparse
import sqlite3
from datetime import datetime, timezone
from statistics import median

from database.db import DB_PATH


def when(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def closing_probability(conn, event_id, team, kickoff, after):
    """Market probability from the last pull before kickoff, after `after`."""
    rows = conn.execute(
        """
        SELECT cr.retrieved_at, mb.consensus_probability
        FROM market_benchmarks AS mb
        JOIN collection_runs AS cr ON cr.id = mb.collection_run_id
        WHERE mb.event_id = ? AND mb.outcome_name = ?
          AND cr.status = 'VALID'
        """,
        (event_id, team),
    ).fetchall()

    later = [
        (when(taken), probability)
        for taken, probability in rows
        if after < when(taken) < kickoff
    ]

    return max(later) if later else None


def collect(conn, now):
    predictions = conn.execute(
        """
        SELECT p.*, cr.retrieved_at AS pulled_at
        FROM prediction_snapshots AS p
        JOIN collection_runs AS cr ON cr.id = p.collection_run_id
        WHERE p.sport = 'americanfootball_nfl'
          AND p.home_model_probability IS NOT NULL
          AND p.home_market_probability IS NOT NULL
        """
    ).fetchall()

    first = {}

    for row in sorted(predictions, key=lambda r: when(r["pulled_at"])):
        if when(row["pulled_at"]) < when(row["commence_time"]):
            first.setdefault((row["model_version"], row["event_id"]), row)

    results = []

    for row in first.values():
        kickoff = when(row["commence_time"])

        if kickoff > now:
            continue

        home_gap = (
            row["home_model_probability"] - row["home_market_probability"]
        )
        side = "home" if home_gap >= 0 else "away"
        team = row[f"{side}_team"]
        early = row[f"{side}_market_probability"]
        close = closing_probability(
            conn, row["event_id"], team, kickoff, when(row["pulled_at"])
        )

        if close is None:
            continue

        results.append(
            {
                "model": row["model_version"],
                "game": f"{row['away_team']} @ {row['home_team']}",
                "kickoff": kickoff,
                "team": team,
                "gap": abs(home_gap) * 100,
                "move": (close[1] - early) * 100,
                "hours_early": (kickoff - when(row["pulled_at"]))
                .total_seconds() / 3600,
                "close_hours": (kickoff - close[0]).total_seconds() / 3600,
            }
        )

    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--min-gap", type=float, default=0.0,
                        help="only games where model and market differ by this")
    parser.add_argument("--games", action="store_true",
                        help="also list every game")
    args = parser.parse_args()

    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    results = [
        r for r in collect(conn, datetime.now(timezone.utc))
        if r["gap"] >= args.min_gap
    ]
    conn.close()

    if not results:
        print("No finished games with an early and a later pull yet.")
        return

    print("CLOSING LINE VALUE")
    print(f"Games where model and market differ by {args.min_gap:g}+ points")
    print()
    print(f"{'Model':<28}{'Games':>6}{'Toward':>8}{'Away':>6}"
          f"{'Same':>6}{'Avg move':>10}")

    for model in sorted({r["model"] for r in results}):
        rows = [r for r in results if r["model"] == model]
        toward = sum(r["move"] > 0.05 for r in rows)
        away = sum(r["move"] < -0.05 for r in rows)
        average = sum(r["move"] for r in rows) / len(rows)
        print(f"{model:<28}{len(rows):>6}{toward:>8}{away:>6}"
              f"{len(rows) - toward - away:>6}{average:>+9.2f}")

    print()
    print("Avg move is in percentage points; positive is toward the model.")
    print(f"Typical early pull: {median(r['hours_early'] for r in results):.0f}"
          " hours before kickoff.")
    print(f"Typical closing pull: "
          f"{median(r['close_hours'] for r in results):.1f} hours before.")
    print("Models with different game counts are not directly comparable.")
    print("Fewer than about 100 games per model is too few to judge.")

    if args.games:
        print()

        for r in sorted(results, key=lambda r: (r["kickoff"], r["model"])):
            print(f"{r['kickoff']:%m-%d}  {r['model']:<26} {r['team']:<22} "
                  f"gap {r['gap']:5.1f}  move {r['move']:+5.1f}  {r['game']}")


if __name__ == "__main__":
    main()

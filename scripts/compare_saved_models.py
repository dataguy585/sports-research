"""Score the experimental models against v1.2 on saved predictions.

Read-only. Uses each game's latest checkpoint that has both v1.2 and the
challenger, so each comparison covers exactly the same games.
Lower Brier score is better.
"""

import sqlite3

from database.db import DB_PATH
from models import elo_v1_2, elo_v1_3, elo_v1_4


QUERY = """
WITH paired AS (
    SELECT
        a.event_id,
        ga.home_model_brier AS base,
        gb.home_model_brier AS challenger,
        ga.home_market_brier AS market,
        ROW_NUMBER() OVER (
            PARTITION BY a.event_id
            ORDER BY a.created_at DESC
        ) AS newest
    FROM prediction_snapshots a
    JOIN prediction_snapshots b
      ON b.collection_run_id = a.collection_run_id
     AND b.event_id = a.event_id
     AND b.snapshot_type = a.snapshot_type
    JOIN prediction_grades ga ON ga.prediction_snapshot_id = a.id
    JOIN prediction_grades gb ON gb.prediction_snapshot_id = b.id
    WHERE a.model_version = ?
      AND b.model_version = ?
)
SELECT COUNT(*), AVG(base), AVG(challenger), AVG(market)
FROM paired
WHERE newest = 1
"""


def main():
    uri = DB_PATH.resolve().as_uri() + "?mode=ro"
    print("=== SAVED PREDICTIONS vs v1.2 ===")
    print("Brier score (lower is better)")

    with sqlite3.connect(uri, uri=True) as conn:
        for label, model in (("v1.3", elo_v1_3), ("v1.4", elo_v1_4)):
            games, base, challenger, market = conn.execute(
                QUERY,
                (elo_v1_2.MODEL_VERSION, model.MODEL_VERSION),
            ).fetchone()

            print(f"\n{label}: {games} graded games")

            if games:
                print(f"  v1.2:   {base:.4f}")
                print(f"  {label}:   {challenger:.4f}")
                print(f"  Market: {market:.4f}")


if __name__ == "__main__":
    main()

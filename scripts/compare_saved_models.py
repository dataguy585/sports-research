"""Score the v1.2 and v1.3 predictions that were saved before kickoff.

Read-only. Uses each game's latest checkpoint that has both versions.
Lower Brier score is better.
"""

import sqlite3

from database.db import DB_PATH
from models import elo_v1_2, elo_v1_3


QUERY = """
WITH paired AS (
    SELECT
        a.event_id,
        ga.home_model_brier AS v12,
        gb.home_model_brier AS v13,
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
SELECT COUNT(*), AVG(v12), AVG(v13), AVG(market)
FROM paired
WHERE newest = 1
"""


def main():
    uri = DB_PATH.resolve().as_uri() + "?mode=ro"

    with sqlite3.connect(uri, uri=True) as conn:
        games, v12, v13, market = conn.execute(
            QUERY,
            (elo_v1_2.MODEL_VERSION, elo_v1_3.MODEL_VERSION),
        ).fetchone()

    print("=== SAVED PREDICTIONS: v1.2 vs v1.3 ===")
    print(f"Graded games: {games}")

    if not games:
        print("Nothing to compare yet.")
        return

    print("Brier score (lower is better)")
    print(f"  v1.2:   {v12:.4f}")
    print(f"  v1.3:   {v13:.4f}")
    print(f"  Market: {market:.4f}")


if __name__ == "__main__":
    main()

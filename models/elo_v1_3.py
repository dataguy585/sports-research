"""Experimental NFL Elo + efficiency model.

Read-only prediction generation. Does not alter production tables.
"""

from datetime import datetime, timezone
import sqlite3

from models import elo_v1_2 as baseline
from reports.nfl_week import get_nfl_week, normalize_team


MODEL_VERSION = "NFL-ELO-v1.3-EXPERIMENTAL"

# Initial research parameters, NOT calibrated.
SEASON_EPA_WEIGHT = 100.0
RECENT_EPA_WEIGHT = 50.0


def eligible_efficiency(conn, season, week, snapshot_time):
    """Find efficiency known at prediction time."""
    if week is None or week <= 1:
        return None

    snapshot = conn.execute(
        """
        SELECT id, retrieved_at, through_week
        FROM efficiency_snapshots
        WHERE season = ?
          AND through_week = ?
          AND status = 'VALID'
          AND retrieved_at <= ?
        ORDER BY retrieved_at DESC, id DESC
        LIMIT 1
        """,
        (season, week - 1, snapshot_time),
    ).fetchone()

    return snapshot


def team_metrics(conn, snapshot_id, team):
    return conn.execute(
        """
        SELECT
            off_epa_per_play,
            def_epa_per_play,
            recent_off_epa_per_play,
            recent_def_epa_per_play
        FROM team_efficiency
        WHERE efficiency_snapshot_id = ?
          AND team = ?
        """,
        (snapshot_id, normalize_team(team)),
    ).fetchone()


def adjustment_points(home, away):
    """Calculate experimental home-team Elo adjustment."""
    fields = (
        "off_epa_per_play",
        "def_epa_per_play",
        "recent_off_epa_per_play",
        "recent_def_epa_per_play",
    )

    if home is None or away is None:
        return None

    if any(
        home[field] is None or away[field] is None
        for field in fields
    ):
        return None

    # Positive offensive EPA is good.
    # Negative defensive EPA allowed is good.
    season_home = (
        home["off_epa_per_play"]
        + away["def_epa_per_play"]
    )
    season_away = (
        away["off_epa_per_play"]
        + home["def_epa_per_play"]
    )

    recent_home = (
        home["recent_off_epa_per_play"]
        + away["recent_def_epa_per_play"]
    )
    recent_away = (
        away["recent_off_epa_per_play"]
        + home["recent_def_epa_per_play"]
    )

    return (
        SEASON_EPA_WEIGHT * (season_home - season_away)
        + RECENT_EPA_WEIGHT * (recent_home - recent_away)
    )


def predict_run(run_id):
    """Generate experimental predictions without database writes."""
    run = baseline.load_run(run_id)

    if run is None:
        raise ValueError(f"Run {run_id} not found")

    snapshot_time = run["retrieved_at"]
    snapshot_dt = datetime.fromisoformat(
        snapshot_time.replace("Z", "+00:00")
    )

    if snapshot_dt.tzinfo is None:
        raise ValueError("Collection timestamp has no timezone")

    # Start with v1.2 predictions.
    predictions = baseline.predict_run(run_id)

    adjustments = {}

    with sqlite3.connect(baseline.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row

        for prediction in predictions:
            event_id = prediction["event_id"]

            if event_id in adjustments:
                continue

            home_team = prediction["home_team"]
            away_team = prediction["away_team"]

            kickoff = datetime.fromisoformat(
                prediction["commence_time"].replace(
                    "Z", "+00:00"
                )
            )

            # NFL seasons extend into the following January/February.
            season = (
                kickoff.year
                if kickoff.month >= 3
                else kickoff.year - 1
            )

            week = get_nfl_week(
                away_team=away_team,
                home_team=home_team,
                season=season,
            )

            snapshot = eligible_efficiency(
                conn, season, week, snapshot_time
            )

            points = 0.0
            snapshot_id = None

            if snapshot is not None:
                home = team_metrics(
                    conn, snapshot["id"], home_team
                )
                away = team_metrics(
                    conn, snapshot["id"], away_team
                )

                calculated = adjustment_points(home, away)

                if calculated is not None:
                    points = calculated
                    snapshot_id = snapshot["id"]

            adjustments[event_id] = (points, snapshot_id)

    output = []

    for prediction in predictions:
        result = dict(prediction)
        points, snapshot_id = adjustments[
            prediction["event_id"]
        ]

        home_probability = baseline.expected_probability(
            prediction["home_rating"]
            + baseline.HOME_ADVANTAGE
            + points,
            prediction["away_rating"],
        )

        is_home = (
            prediction["outcome_name"]
            == prediction["home_team"]
        )

        result["baseline_probability"] = (
            prediction["model_probability"]
        )
        result["model_probability"] = (
            home_probability if is_home
            else 1.0 - home_probability
        )
        result["model_version"] = MODEL_VERSION
        result["efficiency_snapshot_id"] = snapshot_id
        result["efficiency_adjustment_elo_points"] = points

        output.append(result)

    return output

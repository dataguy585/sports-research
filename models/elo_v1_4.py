"""Experimental NFL Elo with margin of victory and a quarterback adjustment.

Read-only prediction generation. Does not alter production tables.

Compared with v1.2:
  * bigger wins move ratings more (margin of victory)
  * K is 20 (not 30) and ratings regress 33% (not 50%) between seasons
  * no home advantage at neutral sites
  * 80 Elo points against a team whose listed starting quarterback is not
    the one who started most of its previous 8 games

Settings were chosen on 2018-2022 and checked on 2023-2026.
"""

from collections import Counter, deque
from datetime import datetime, timedelta, timezone
import math
import sqlite3
from zoneinfo import ZoneInfo

import pandas as pd

from models import elo_v1_2 as baseline
from reports.nfl_week import load_schedule, normalize_team


MODEL_VERSION = "NFL-ELO-v1.4-EXPERIMENTAL"

START_RATING = 1500.0
FIRST_SEASON = 2012
K_FACTOR = 20.0
HOME_ADVANTAGE = 25.0
OFFSEASON_REGRESSION = 0.33
QB_CHANGE_POINTS = 80.0
QB_WINDOW = 8
QB_MIN_HISTORY = 4

GAME_TYPES = ("REG", "WC", "DIV", "CON", "SB")
# Relocated franchises keep one rating.
FRANCHISE = {"OAK": "LV", "SD": "LAC", "STL": "LA"}
EASTERN = ZoneInfo("America/New_York")


def team_code(team):
    code = normalize_team(team)
    return FRANCHISE.get(code, code)


def schedule():
    """nflverse schedule with Eastern kickoff times, oldest first."""
    games = load_schedule()
    games = games[
        (games["season"] >= FIRST_SEASON)
        & games["game_type"].isin(GAME_TYPES)
    ].copy()

    for column in ("home_team", "away_team"):
        games[column] = games[column].replace(FRANCHISE)

    games["kickoff"] = pd.to_datetime(
        games["gameday"].astype(str)
        + " "
        + games["gametime"].fillna("13:00").astype(str)
    ).dt.tz_localize(EASTERN)

    return games.sort_values(["gameday", "gametime", "game_id"])


class State:
    """Team ratings and recent starting quarterbacks."""

    def __init__(self):
        self.ratings = {}
        self.starters = {}
        self.season = None

    def start_season(self, season):
        if self.season is not None and season != self.season:
            for team, rating in self.ratings.items():
                self.ratings[team] = START_RATING + (
                    rating - START_RATING
                ) * (1.0 - OFFSEASON_REGRESSION)
        self.season = season

    def qb_changed(self, team, qb_id):
        past = self.starters.get(team, ())

        if pd.isna(qb_id) or len(past) < QB_MIN_HISTORY:
            return False

        # Anyone tied for the most starts counts as a usual starter.
        starts = Counter(past)
        return starts[qb_id] < max(starts.values())

    def elo_difference(self, game):
        """Home minus away, before any quarterback adjustment."""
        home_field = (
            0.0 if game.location == "Neutral" else HOME_ADVANTAGE
        )
        return (
            self.ratings.get(game.home_team, START_RATING)
            + home_field
            - self.ratings.get(game.away_team, START_RATING)
        )

    def win_probability(self, game):
        difference = self.elo_difference(game)

        if self.qb_changed(game.home_team, game.home_qb_id):
            difference -= QB_CHANGE_POINTS

        if self.qb_changed(game.away_team, game.away_qb_id):
            difference += QB_CHANGE_POINTS

        return baseline.expected_probability(difference, 0.0)

    def update(self, game):
        difference = self.elo_difference(game)
        expected = baseline.expected_probability(difference, 0.0)
        margin = game.home_score - game.away_score
        result = 1.0 if margin > 0 else 0.0 if margin < 0 else 0.5
        multiplier = 1.0

        if margin:
            winner_difference = difference if margin > 0 else -difference
            multiplier = (
                math.log(abs(margin) + 1)
                * 2.2
                / (winner_difference * 0.001 + 2.2)
            )

        change = K_FACTOR * multiplier * (result - expected)

        for team, qb_id, delta in (
            (game.home_team, game.home_qb_id, change),
            (game.away_team, game.away_qb_id, -change),
        ):
            self.ratings[team] = (
                self.ratings.get(team, START_RATING) + delta
            )

            if pd.notna(qb_id):
                self.starters.setdefault(
                    team, deque(maxlen=QB_WINDOW)
                ).append(qb_id)


def build_state(games, cutoff):
    """Learn only from games that kicked off before the cutoff."""
    state = State()
    finished = games[
        games["home_score"].notna()
        & games["away_score"].notna()
        & (games["kickoff"] <= cutoff)
    ]

    for game in finished.itertuples():
        state.start_season(game.season)
        state.update(game)

    return state


def predict_run(run_id):
    """Generate experimental predictions without database writes."""
    run = baseline.load_run(run_id)

    if run is None:
        raise ValueError(f"Run {run_id} not found")

    snapshot = datetime.fromisoformat(
        run["retrieved_at"].replace("Z", "+00:00")
    )

    if snapshot.tzinfo is None:
        raise ValueError("Collection timestamp has no timezone")

    games = schedule()
    state = build_state(
        games,
        snapshot.astimezone(timezone.utc)
        - timedelta(hours=baseline.COMPLETION_BUFFER_HOURS),
    )

    with sqlite3.connect(baseline.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        events = conn.execute(
            """
            SELECT DISTINCT event_id, commence_time, home_team, away_team
            FROM odds_snapshots
            WHERE collection_run_id = ?
            ORDER BY commence_time, event_id
            """,
            (run_id,),
        ).fetchall()

    output = []

    for event in events:
        kickoff = datetime.fromisoformat(
            event["commence_time"].replace("Z", "+00:00")
        )
        matches = games[
            (games["home_team"] == team_code(event["home_team"]))
            & (games["away_team"] == team_code(event["away_team"]))
            & ((games["kickoff"] - kickoff).abs() <= timedelta(days=4))
        ]

        if len(matches) != 1:
            continue

        game = next(matches.itertuples())
        state.start_season(game.season)
        home_probability = state.win_probability(game)

        changes = [
            f"QB change: {team} ({name})"
            for team, qb_id, name in (
                (game.home_team, game.home_qb_id, game.home_qb_name),
                (game.away_team, game.away_qb_id, game.away_qb_name),
            )
            if state.qb_changed(team, qb_id)
        ]

        for team, probability in (
            (event["home_team"], home_probability),
            (event["away_team"], 1.0 - home_probability),
        ):
            output.append(
                {
                    "event_id": event["event_id"],
                    "home_team": event["home_team"],
                    "away_team": event["away_team"],
                    "outcome_name": team,
                    "model_probability": probability,
                    "model_version": MODEL_VERSION,
                    "notes": "; ".join(changes) or None,
                }
            )

    return output

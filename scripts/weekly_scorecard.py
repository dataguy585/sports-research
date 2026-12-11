"""One page showing how each model and the market have done. Read-only.

Uses each game's last graded checkpoint before kickoff.

    python -m scripts.weekly_scorecard              # latest graded week
    python -m scripts.weekly_scorecard --week 13
    python -m scripts.weekly_scorecard --pdf        # also save a PDF
"""

import argparse
import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from database.db import DB_PATH
from models import elo_v1_2
from scripts.closing_line_value import collect as closing_moves


MAIN = elo_v1_2.MODEL_VERSION
OUTPUT_DIR = Path("reports/output")
# Below this many shared games, no verdict is offered.
MIN_GAMES = 50

QUERY = """
    SELECT
        p.model_version, p.event_id, p.season, p.week, p.created_at,
        p.home_team, p.away_team,
        p.home_model_probability, p.home_market_probability,
        g.winner, g.home_score, g.away_score,
        g.model_pick, g.market_pick, g.model_correct, g.market_correct,
        g.home_model_brier, g.home_market_brier
    FROM prediction_snapshots AS p
    JOIN prediction_grades AS g ON g.prediction_snapshot_id = p.id
    WHERE p.sport = 'americanfootball_nfl'
"""


def short(model):
    return model.replace("NFL-ELO-", "").replace("-EXPERIMENTAL", "")


def when(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def latest_per_game(rows):
    """{model: {event_id: last graded prediction}}"""
    models = {}

    for row in sorted(rows, key=lambda r: when(r["created_at"])):
        models.setdefault(row["model_version"], {})[row["event_id"]] = row

    return models


def record(rows, column):
    wins = sum(row[column] for row in rows)
    return f"{wins}-{len(rows) - wins}"


def average(rows, column):
    return sum(row[column] for row in rows) / len(rows)


def standings(models):
    """Each model beside the market on exactly the same games."""
    lines = [
        f"  {'Model':<8}{'Games':>6}{'Model W-L':>12}{'Market W-L':>12}"
        f"{'Model score':>13}{'Market score':>14}"
    ]

    for model in sorted(models):
        rows = list(models[model].values())

        if not rows:
            continue

        lines.append(
            f"  {short(model):<8}{len(rows):>6}"
            f"{record(rows, 'model_correct'):>12}"
            f"{record(rows, 'market_correct'):>12}"
            f"{average(rows, 'home_model_brier'):>13.4f}"
            f"{average(rows, 'home_market_brier'):>14.4f}"
        )

    return lines


def verdict(differences):
    """differences: v1.2 score minus challenger score, game by game."""
    count = len(differences)

    if count < MIN_GAMES:
        return f"too early ({count} of {MIN_GAMES} games needed)"

    mean = sum(differences) / count
    variance = sum((d - mean) ** 2 for d in differences) / (count - 1)
    margin = 1.96 * math.sqrt(variance / count)

    if mean - margin > 0:
        return "clearly better than v1.2"
    if mean + margin < 0:
        return "clearly worse than v1.2"

    leaning = "better" if mean > 0 else "worse"
    return f"too close to call (slightly {leaning} so far)"


def challengers(models):
    lines = []
    base = models.get(MAIN, {})

    for model in sorted(models):
        if model <= MAIN:
            continue

        shared = sorted(set(base) & set(models[model]))

        if not shared:
            lines.append(f"  {short(model)}: no shared graded games yet")
            continue

        ours = [models[model][event] for event in shared]
        theirs = [base[event] for event in shared]
        differences = [
            a["home_model_brier"] - b["home_model_brier"]
            for a, b in zip(theirs, ours)
        ]
        lines.append(
            f"  {short(model)}: {len(shared)} shared games, score "
            f"{average(ours, 'home_model_brier'):.4f} vs "
            f"{average(theirs, 'home_model_brier'):.4f}"
        )
        lines.append(f"        {verdict(differences)}")

    return lines or ["  No newer models have graded games yet."]


def by_week(models):
    weeks = sorted({
        row["week"]
        for games in models.values()
        for row in games.values()
        if row["week"] is not None
    })
    names = sorted(models)
    lines = [
        "  Week  Games  " + "".join(f"{short(m):>9}" for m in names)
        + f"{'market':>9}"
    ]

    for week in weeks:
        cells, market = "", {}

        for model in names:
            rows = [r for r in models[model].values() if r["week"] == week]
            cells += (
                f"{average(rows, 'home_model_brier'):>9.4f}"
                if rows else f"{'-':>9}"
            )

            for row in rows:
                market[row["event_id"]] = row["home_market_brier"]

        lines.append(
            f"  {week:>4}  {len(market):>5}  {cells}"
            f"{sum(market.values()) / len(market):>9.4f}"
        )

    return lines


def week_detail(models, week):
    """Every game of one week, using the newest model graded for each."""
    chosen = {}

    for model in sorted(models):
        if model == MAIN or model < MAIN:
            for event, row in models[model].items():
                if row["week"] == week:
                    chosen[event] = row

    if not chosen:
        return ["  No graded games from v1.2 or earlier that week."]

    lines = []

    for row in sorted(chosen.values(), key=lambda r: r["created_at"]):
        home = row["home_model_probability"]
        pick_chance = home if row["model_pick"] == row["home_team"] else 1 - home
        mark = "won " if row["model_correct"] else "LOST"
        split = (
            "" if row["model_pick"] == row["market_pick"]
            else "  * vs market"
        )
        lines.append(
            f"  {mark}  {row['model_pick']:<24}{pick_chance * 100:3.0f}%  "
            f"{row['away_team'].split()[-1]} {row['away_score']} @ "
            f"{row['home_team'].split()[-1]} {row['home_score']}{split}"
        )

    return lines


def disagreements(models):
    lines = []

    for model in sorted(models):
        rows = [
            r for r in models[model].values()
            if r["model_pick"] != r["market_pick"]
        ]

        if rows:
            lines.append(
                f"  {short(model):<8}picked against the market favorite "
                f"{len(rows)} times, went {record(rows, 'model_correct')}"
            )

    return lines or ["  No model has picked against the market yet."]


def line_value(conn):
    results = closing_moves(conn, datetime.now(timezone.utc))
    lines = []

    for model in sorted({r["model"] for r in results}):
        rows = [r for r in results if r["model"] == model]
        toward = sum(r["move"] > 0.05 for r in rows)
        away = sum(r["move"] < -0.05 for r in rows)
        move = sum(r["move"] for r in rows) / len(rows)
        lines.append(
            f"  {short(model):<8}{len(rows):>4} games: toward {toward}, "
            f"away {away}, average {move:+.2f} points"
        )

    return lines or ["  Nothing to measure yet."]


def build(conn, week=None):
    rows = conn.execute(QUERY).fetchall()

    if not rows:
        return ["No graded NFL predictions yet."]

    season = max(row["season"] or 0 for row in rows)
    rows = [row for row in rows if (row["season"] or 0) == season]
    models = latest_per_game(rows)

    if week is None:
        week = max(row["week"] or 0 for row in rows)

    today = datetime.now(ZoneInfo("America/New_York"))

    return [
        f"MARKETEDGE WEEKLY SCORECARD - {season} season",
        f"Generated {today:%a %b %d, %Y %I:%M %p} ET",
        "",
        "SEASON SO FAR  (score = Brier, lower is better)",
        *standings(models),
        "",
        "IS A NEWER MODEL BETTER THAN v1.2?",
        *challengers(models),
        "",
        "SCORE BY WEEK",
        *by_week(models),
        "",
        "PICKING AGAINST THE MARKET",
        *disagreements(models),
        "",
        "CLOSING LINE VALUE  (did the line move toward the model?)",
        *line_value(conn),
        "",
        f"WEEK {week} GAMES  (v1.2, or v1.1 before the switch)",
        *week_detail(models, week),
        "",
        "Rows with different game counts are not directly comparable.",
        "This describes past results. It is not betting advice.",
    ]


def save_pdf(lines, path):
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import (
        Preformatted, SimpleDocTemplate, Spacer,
    )

    plain = ParagraphStyle("plain", fontName="Courier", fontSize=8.5,
                           leading=10.5)
    bold = ParagraphStyle("bold", parent=plain, fontName="Courier-Bold")
    story = [
        Preformatted(line, bold if line[:2].isupper() else plain)
        if line else Spacer(1, plain.leading)
        for line in lines
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    SimpleDocTemplate(
        str(path), pagesize=letter, leftMargin=0.5 * inch,
        rightMargin=0.5 * inch, topMargin=0.5 * inch,
        bottomMargin=0.5 * inch, title="MarketEdge Weekly Scorecard",
    ).build(story)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--week", type=int, help="week listed game by game")
    parser.add_argument("--pdf", action="store_true", help="also save a PDF")
    args = parser.parse_args()

    conn = sqlite3.connect(DB_PATH.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    lines = build(conn, args.week)
    conn.close()
    print("\n".join(lines))

    if args.pdf:
        path = OUTPUT_DIR / "MarketEdge_Scorecard.pdf"
        save_pdf(lines, path)
        print(f"\nPDF : {path}")


if __name__ == "__main__":
    main()

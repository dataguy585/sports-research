"""Pull NFL player props by hand. This is never scheduled.

Each market costs 1 API credit per game, from the same quota as the main odds
pulls. Without --yes it only shows what a pull would cost.

    python -m collectors.nfl_props --team Steelers          # cost preview
    python -m collectors.nfl_props --team Steelers --yes    # spend and save
"""

import argparse
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import requests
from dotenv import load_dotenv

from database.db import DB_PATH


SPORT = "americanfootball_nfl"
BASE_URL = f"https://api.the-odds-api.com/v4/sports/{SPORT}"
DEFAULT_MARKETS = "player_pass_yds,player_pass_tds,player_rush_yds"

CREATE_SQL = """
    CREATE TABLE IF NOT EXISTS nfl_player_props (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        retrieved_at TEXT NOT NULL,
        event_id TEXT NOT NULL,
        commence_time TEXT NOT NULL,
        home_team TEXT NOT NULL,
        away_team TEXT NOT NULL,
        sportsbook_key TEXT NOT NULL,
        market_key TEXT NOT NULL,
        player TEXT NOT NULL,
        outcome_name TEXT NOT NULL,
        price REAL,
        point REAL
    )
"""


def get(url, params):
    """Request without ever letting the API key reach an error message."""
    key = params["apiKey"]

    try:
        response = requests.get(url, params=params, timeout=20)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise SystemExit(str(exc).replace(key, "[REDACTED]"))

    return response


def last_known_credits(conn):
    row = conn.execute(
        """
        SELECT requests_remaining FROM collection_runs
        WHERE requests_remaining IS NOT NULL
        ORDER BY retrieved_at DESC LIMIT 1
        """
    ).fetchone()

    return None if row is None else int(row[0])


def prop_rows(retrieved_at, event, payload):
    for book in payload.get("bookmakers", []):
        for market in book.get("markets", []):
            for outcome in market.get("outcomes", []):
                yield (
                    retrieved_at,
                    event["id"],
                    event["commence_time"],
                    event["home_team"],
                    event["away_team"],
                    book["key"],
                    market["key"],
                    outcome.get("description") or outcome["name"],
                    outcome["name"],
                    outcome.get("price"),
                    outcome.get("point"),
                )


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--team", help="only games involving this team")
    parser.add_argument("--days", type=int, default=7,
                        help="games kicking off within this many days")
    parser.add_argument("--markets", default=DEFAULT_MARKETS)
    parser.add_argument("--keep", type=int, default=200,
                        help="never take the credit balance below this")
    parser.add_argument("--yes", action="store_true",
                        help="actually pull and spend credits")
    args = parser.parse_args()

    load_dotenv()
    key = os.getenv("ODDS_API_KEY")

    if not key:
        raise SystemExit("ODDS_API_KEY is missing from .env")

    now = datetime.now(timezone.utc)
    events = get(f"{BASE_URL}/events", {"apiKey": key}).json()
    chosen = []

    for event in events:
        kickoff = datetime.fromisoformat(
            event["commence_time"].replace("Z", "+00:00")
        )
        names = f"{event['away_team']} {event['home_team']}".lower()

        if not now < kickoff <= now + timedelta(days=args.days):
            continue

        if args.team and args.team.lower() not in names:
            continue

        chosen.append(event)

    if not chosen:
        raise SystemExit("No matching upcoming games.")

    cost = len(chosen) * len(args.markets.split(","))
    conn = sqlite3.connect(DB_PATH)
    remaining = last_known_credits(conn)

    for event in chosen:
        print(f"  {event['away_team']} @ {event['home_team']}")

    print(f"Markets: {args.markets}")
    print(f"Cost: up to {cost} credits. Last known balance: {remaining}.")

    if not args.yes:
        print("Preview only. Add --yes to pull.")
        return

    if remaining is not None and remaining - cost < args.keep:
        raise SystemExit(
            f"Stopped: this would leave fewer than {args.keep} credits. "
            "Use --team, fewer --markets, or a lower --keep."
        )

    conn.execute(CREATE_SQL)
    saved = 0

    for event in chosen:
        response = get(
            f"{BASE_URL}/events/{event['id']}/odds",
            {
                "apiKey": key,
                "regions": "us",
                "markets": args.markets,
                "oddsFormat": "american",
            },
        )
        rows = list(prop_rows(
            datetime.now(timezone.utc).isoformat(), event, response.json()
        ))
        conn.executemany(
            "INSERT INTO nfl_player_props (retrieved_at, event_id, "
            "commence_time, home_team, away_team, sportsbook_key, "
            "market_key, player, outcome_name, price, point) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
        saved += len(rows)

        left = response.headers.get("x-requests-remaining")
        print(f"{event['away_team']} @ {event['home_team']}: "
              f"{len(rows)} prices, {left} credits left")

        for line in summary(rows):
            print(line)

        if left is not None and float(left) < args.keep:
            print(f"Stopped: balance is below {args.keep}.")
            break

    conn.close()
    print(f"Saved {saved} prices to nfl_player_props.")


def summary(rows):
    """One line per player and market: the line most books are offering."""
    lines = {}

    for row in rows:
        market, player, outcome, point = row[6], row[7], row[8], row[10]

        if outcome == "Over" and point is not None:
            lines.setdefault((market, player), []).append(point)

    for (market, player), points in sorted(lines.items()):
        common = max(set(points), key=points.count)
        spread = (
            "" if min(points) == max(points)
            else f"  (books range {min(points):g} to {max(points):g})"
        )
        yield (f"    {market.replace('player_', ''):<10} {player:<24} "
               f"{common:g}{spread}")


if __name__ == "__main__":
    main()

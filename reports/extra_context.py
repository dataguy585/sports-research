"""Extra slate sections: injured players, matchup stats and game info.

Stats use only weeks before the game's week. Nothing here feeds a model.
"""

import re
import textwrap
from collections import Counter
from functools import lru_cache

import pandas as pd

from collectors import nflverse_extras as extras
from reports.nfl_week import load_schedule, normalize_team


SEASON = extras.SEASON
# Other sources spell a few teams differently.
TEAM_FIX = {"LAR": "LA", "OAK": "LV", "SD": "LAC", "STL": "LA", "WSH": "WAS"}
SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}
STATUS_ORDER = {"Out": 0, "Doubtful": 1, "Questionable": 2}


def name_key(name):
    words = re.sub(r"[^a-z ]", "", str(name).lower().replace("-", " ")).split()
    return "".join(word for word in words if word not in SUFFIXES)


def team_rows(frame, team, column="team"):
    return frame[frame[column].replace(TEAM_FIX) == team]


def before_week(frame, week):
    for column in ("game_type", "season_type"):
        if column in frame:
            frame = frame[frame[column] == "REG"]

    return frame[(frame["week"] > 0) & (frame["week"] < week)]


# ---------------------------------------------------------------- injuries

def snap_share(team, player, week):
    """Average share of snaps in the team's previous four games."""
    snaps = extras.load("snaps")

    if snaps is None:
        return None

    rows = team_rows(before_week(snaps, week), team)
    last_weeks = sorted(rows["week"].unique())[-4:]
    rows = rows[
        rows["week"].isin(last_weeks)
        & (rows["player"].map(name_key) == name_key(player))
    ]

    if rows.empty:
        return None

    return float(rows[["offense_pct", "defense_pct"]].max(axis=1).mean())


def replacement(team, player, position, as_of):
    """Highest listed other player at the same depth chart spot.

    Charts often move an injured starter down, so this does not assume the
    injured player is still listed first.
    """
    depth = extras.load("depth")

    if depth is None:
        return None

    rows = team_rows(depth, team)
    when = pd.to_datetime(rows["dt"], utc=True)
    rows = rows[when <= pd.Timestamp(as_of)]

    if rows.empty:
        return None

    rows = rows[rows["dt"] == rows["dt"].max()]
    is_player = rows["player_name"].map(name_key) == name_key(player)

    if is_player.any():
        spot = rows[is_player].iloc[0]
        others = rows[
            ~is_player
            & (rows["pos_abb"] == spot["pos_abb"])
            & (rows["pos_slot"] == spot["pos_slot"])
        ]
    elif position == "QB":
        # An injured quarterback may be left off the chart entirely.
        others = rows[rows["pos_abb"] == "QB"]
    else:
        return None

    others = others.sort_values("pos_rank")

    return None if others.empty else others.iloc[0]["player_name"]


def short_practice(value):
    text = str(value or "").lower()

    if "did not" in text:
        return "DNP"
    if "limited" in text:
        return "limited"
    if "full" in text:
        return "full"

    return ""


def key_quarterbacks(team, week):
    """This game's listed starter plus whoever started most of the last 8."""
    games = schedule()
    games = games[
        (games["season"] == SEASON)
        & (games["week"] <= week)
        & ((games["home_team"] == team) | (games["away_team"] == team))
    ].sort_values("week")

    listed, past = set(), []

    for game in games.itertuples():
        name = (
            game.home_qb_name
            if game.home_team == team
            else game.away_qb_name
        )

        if pd.isna(name):
            continue

        if game.week == week:
            listed.add(name_key(name))
        elif pd.notna(game.home_score):
            past.append(name_key(name))

    starts = Counter(past[-8:])
    most = max(starts.values(), default=0)

    return listed | {name for name, count in starts.items() if count == most}


def injury_lines(team_name, rows, week, as_of):
    """Detail the players who matter, then name everyone else."""
    team = normalize_team(team_name)
    shown = []
    others = []
    key_qbs = key_quarterbacks(team, week)

    for row in rows:
        status = row.get("report_status") or ""
        practice = short_practice(row.get("practice_status"))
        share = snap_share(team, row["full_name"], week)
        quarterback = row.get("position") == "QB"

        # A backup quarterback's injury should not read like a starter's.
        if quarterback and name_key(row["full_name"]) not in key_qbs:
            quarterback = False
            share = None

        starter = share is not None and share >= 0.5

        if not (
            quarterback
            or status in STATUS_ORDER
            or (starter and practice != "full")
        ):
            position = row.get("position") or "?"
            note = f" ({practice})" if practice else ""
            others.append(f"{position} {row['full_name']}{note}")
            continue

        shown.append((quarterback, status, practice, share, row))

    shown.sort(
        key=lambda item: (
            not item[0],
            STATUS_ORDER.get(item[1], 3),
            -(item[3] or 0),
        )
    )

    lines = [f"  {team_name}: {len(rows)} listed"]

    for quarterback, status, practice, share, row in shown:
        injury = row.get("report_primary_injury")
        injury = f" ({injury})" if injury else ""
        state = status or (f"practice {practice}" if practice else "listed")
        usage = "" if share is None else f", {share * 100:.0f}% of snaps"
        hurt = status in STATUS_ORDER or practice in ("DNP", "limited")
        position = row.get("position") or "?"

        if quarterback and hurt:
            position = "QB INJURY:"

        lines.append(
            f"    {position} {row['full_name']} - {state}"
            f"{injury}{usage}".rstrip()
        )

        important = quarterback or (share or 0) >= 0.5
        missing = status in ("Out", "Doubtful") or (quarterback and hurt)

        if important and missing:
            backup = replacement(
                team, row["full_name"], row.get("position"), as_of
            )

            if backup:
                lines.append(f"       depth chart replacement: {backup}")

    if others:
        # Keep each name on one line when wrapping.
        joined = ", ".join(name.replace(" ", "\xa0") for name in others)
        wrapped = textwrap.wrap(
            f"Also listed: {joined}",
            width=92,
            initial_indent="    ",
            subsequent_indent="      ",
            break_long_words=False,
            break_on_hyphens=False,
        )
        lines.extend(line.replace("\xa0", " ") for line in wrapped)

    return lines


# ------------------------------------------------------------ team stats

def weighted(frame, value, weight, by):
    frame = frame.dropna(subset=[value, weight])
    totals = (frame[value] * frame[weight]).groupby(frame[by]).sum()
    return totals / frame[weight].groupby(frame[by]).sum()


def per_game(frame, value):
    games = frame.groupby(["team", "week"])[value].sum()
    return games.groupby("team").mean()


@lru_cache(maxsize=None)
def league_table(week):
    """{label: (values by team, higher is ranked first, format)}"""
    table = {}

    def add(label, series, high_first, form):
        series.index = series.index.map(lambda t: TEAM_FIX.get(t, t))
        table[label] = (series, high_first, form)

    pfr_pass, pfr_def = extras.load("pfr_pass"), extras.load("pfr_def")

    if pfr_pass is not None:
        add("QB pressured/game", per_game(
            before_week(pfr_pass, week), "times_pressured"), False, "{:.1f}")

    if pfr_def is not None:
        add("Pressures made/game", per_game(
            before_week(pfr_def, week), "def_pressures"), True, "{:.1f}")

    rushing = extras.load("ngs_rushing")

    if rushing is not None:
        add("Rush yds over exp.", weighted(
            before_week(rushing, week), "rush_yards_over_expected_per_att",
            "rush_attempts", "team_abbr"), True, "{:+.2f}")

    receiving = extras.load("ngs_receiving")

    if receiving is not None:
        add("Receiver separation", weighted(
            before_week(receiving, week), "avg_separation", "targets",
            "team_abbr"), True, "{:.2f} yd")

    ftn, plays = extras.load("ftn"), extras.load("plays")

    if ftn is not None and plays is not None:
        joined = before_week(ftn, week).merge(
            plays[plays["season_type"] == "REG"],
            left_on=["nflverse_game_id", "nflverse_play_id"],
            right_on=["game_id", "play_id"],
        )
        snaps = joined[(joined["pass"] == 1) | (joined["rush"] == 1)]
        drops = joined[joined["qb_dropback"] == 1]

        def rate(frame, flags, by):
            return flags.astype(float).groupby(frame[by]).mean() * 100

        add("Play action %", rate(
            drops, drops["is_play_action"], "posteam"), True, "{:.0f}%")
        add("Pre-snap motion %", rate(
            snaps, snaps["is_motion"], "posteam"), True, "{:.0f}%")
        add("Blitz % (defense)", rate(
            drops, drops["n_blitzers"] > 0, "defteam"), True, "{:.0f}%")

    return table


def team_cell(series, high_first, form, team):
    if team not in series.index or pd.isna(series[team]):
        return "n/a"

    rank = series.rank(ascending=not high_first, method="min")[team]
    return f"{form.format(series[team])} (#{int(rank)})"


def quarterback_cells(qb_id, week):
    """EPA per dropback, completion over expected, time to throw."""
    cells = {"QB EPA/dropback": "n/a", "QB comp. over exp.": "n/a",
             "QB time to throw": "n/a"}
    stats = extras.load("qb_week")

    if stats is not None and pd.notna(qb_id):
        rows = before_week(stats, week)
        rows = rows[rows["player_id"] == qb_id]
        dropbacks = (rows["attempts"] + rows["sacks_suffered"]).sum()

        if dropbacks:
            cells["QB EPA/dropback"] = (
                f"{rows['passing_epa'].sum() / dropbacks:+.3f} "
                f"({int(dropbacks)} db)"
            )

        rated = rows.dropna(subset=["passing_cpoe"])

        if rated["attempts"].sum():
            value = (rated["passing_cpoe"] * rated["attempts"]).sum()
            cells["QB comp. over exp."] = (
                f"{value / rated['attempts'].sum():+.1f}%"
            )

    tracking = extras.load("ngs_passing")

    if tracking is not None and pd.notna(qb_id):
        rows = before_week(tracking, week)
        rows = rows[rows["player_gsis_id"] == qb_id]

        if rows["attempts"].sum():
            value = (rows["avg_time_to_throw"] * rows["attempts"]).sum()
            cells["QB time to throw"] = (
                f"{value / rows['attempts'].sum():.2f} s"
            )

    return cells


@lru_cache(maxsize=1)
def schedule():
    return load_schedule()


def scheduled_game(away, home, week):
    games = schedule()
    games = games[
        (games["season"] == SEASON)
        & (games["week"] == week)
        & (games["away_team"] == away)
        & (games["home_team"] == home)
    ]

    return None if games.empty else games.iloc[0]


def text_or(value, fallback="not listed"):
    return fallback if pd.isna(value) else str(value)


def matchup_lines(away_name, home_name, week):
    """GAME INFO and a side by side stat table."""
    away, home = normalize_team(away_name), normalize_team(home_name)
    game = scheduled_game(away, home, week)

    if game is None:
        return ["GAME INFO", "  Game not found in the schedule."]

    lines = [
        "GAME INFO",
        f"  Rest days:  {away} {text_or(game['away_rest'])}, "
        f"{home} {text_or(game['home_rest'])}",
        f"  Coaches:    {text_or(game['away_coach'])} / "
        f"{text_or(game['home_coach'])}",
        f"  Referee:    {text_or(game['referee'], 'not announced')}",
        f"  Roof/field: {text_or(game['roof'])} / "
        f"{text_or(game['surface'])}",
        "",
        f"PLAYERS AND MATCHUP STATS (before Week {week}, #1 = best or most)",
        f"  {'':<22}{away:<22}{home}",
        f"  {'Listed QB':<22}"
        f"{text_or(game['away_qb_name'])[:21]:<22}"
        f"{text_or(game['home_qb_name'])}",
    ]

    away_qb = quarterback_cells(game["away_qb_id"], week)
    home_qb = quarterback_cells(game["home_qb_id"], week)

    for label in away_qb:
        lines.append(f"  {label:<22}{away_qb[label]:<22}{home_qb[label]}")

    for label, (series, high_first, form) in league_table(week).items():
        lines.append(
            f"  {label:<22}"
            f"{team_cell(series, high_first, form, away):<22}"
            f"{team_cell(series, high_first, form, home)}"
        )

    return lines

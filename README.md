# MarketEdge Lab

Collects sportsbook odds, compares them with an Elo model, saves the predictions
before kickoff and grades them after the games. NFL is the main pipeline.
Model-versus-market gaps are research flags, not betting recommendations.

## How it flows

1. Collect odds, then build a no-vig market consensus.
2. Save ("freeze") predictions: market, model (`NFL-ELO-v1.2`), injuries,
   weather and team efficiency.
3. After games, pull final scores and grade the predictions.

## What runs on its own (Eastern time)

| Job | When | Log |
|---|---|---|
| NFL checkpoint: odds + saved predictions | Tue 4:00 pm; Thu 7:45 pm; Sat 6:00 pm; Sun 8:00 am, 12:30, 3:30, 7:45 pm; Mon 7:45 pm | `logs/nfl_checkpoints.log` |
| Results and grading | Daily 6:00 am | `logs/nfl_results.log` |
| Injuries | Wed-Sat 12:15, 5:15, 10:15 pm; Sun 8:15, 11:15 am | `logs/nfl_injuries_refresh.log` |
| Team efficiency | Tue, Wed 8:00 pm | `journalctl -u marketedge-nfl-efficiency` |
| Weather (cron) | Checks hourly, fetches more often near kickoff | `logs/nfl_weather_refresh.log` |
| MLB odds (cron) | **Paused** since Dec 10, 2026 (normally every 4 hours) | `logs/odds_pipeline.log` |

The first four are systemd timers (files in `systemd/`). The last two are in
`crontab -e` on the server and are not otherwise stored in this repo:

```
#0 */4 * * * cd /home/cory/sports-research && /home/cory/sports-research/.venv/bin/python -m scripts.collect_odds --sport mlb >> /home/cory/sports-research/logs/odds_pipeline.log 2>&1
0 * * * * cd /home/cory/sports-research && flock -n /tmp/marketedge-weather.lock .venv/bin/python -m scripts.refresh_nfl_weather >> logs/nfl_weather_refresh.log 2>&1
```

To turn MLB back on in spring, run `crontab -e` and delete the `#` at the start
of the `mlb` line.

## Commands

Run from the project folder. First: `cd ~/sports-research && source .venv/bin/activate`

Find the latest NFL run number (used as `RUN` below):

```
sqlite3 -readonly database/sports.db "SELECT id FROM collection_runs WHERE sport='americanfootball_nfl' AND status='VALID' AND event_count>0 ORDER BY id DESC LIMIT 1;"
```

| To do this | Command |
|---|---|
| Slate report | `python -m reports.nfl_slate --run RUN` |
| Slate report as PDF (saved in `reports/output/`) | `python -m scripts.export_nfl_slate_pdf --run RUN` |
| Check data is fresh | `python -m scripts.health --sport nfl` |
| Sportsbook coverage | `python -m scripts.coverage --sport nfl` |
| Line movement | `python -m evaluation.line_movement --sport nfl` |
| Fetch weather now | `python -m collectors.nfl_weather` |
| Preview grading (writes nothing) | `python -m scripts.grade_nfl_predictions_v2` |
| Elo vs market backtest | `python -m evaluation.elo_vs_market` |
| Weekly scorecard: all models vs market (`--pdf` saves a copy) | `python -m scripts.weekly_scorecard` |
| Did the market move toward the model? | `python -m scripts.closing_line_value` |
| Preview the cost of a player props pull | `python -m collectors.nfl_props --team Steelers` |
| Pull player props (spends API credits) | add `--yes` to the line above |
| Re-download the extra nflverse stats | `python -m collectors.nflverse_extras` |

The slate ranks games with v1.2 and shows v1.4 beside it. A **QB CHANGE** line
means the listed starter is not who started most of the team's last 8 games
(injury backup or new starter). For games more than a week out, treat it as early.

The slate also names injured players (with share of recent snaps and the depth
chart replacement), game info, and a side-by-side stat table from nflverse. These
are for reading only and do not change any model. Downloads are cached in
`data/nflverse/` for 12 hours, so the first report of the day is slower. Props are
saved in the `nfl_player_props` table and are never pulled on a schedule.

Note: the backtests in `evaluation/` do not apply the 50% offseason regression
that the live model uses.

## Setup on a new machine

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
echo "ODDS_API_KEY=your-key" > .env
.venv/bin/python -m database.init_db
.venv/bin/python -m scripts.backfill_nfl_results --seasons 2025 2026
```

Then install the timers and add the two cron lines. Never commit `.env`.

## Back up the data

The database (`database/sports.db`) and raw downloads (`data/`) are **not** on
GitHub. To copy the database safely while jobs are running:

```
sqlite3 database/sports.db ".backup '$HOME/sports-backup.db'"
```

Copy that file to another machine.

## Before the 2027 season

`2026` is written into the code. Search for it with `git grep -n 2026`: the
collectors, `reports/nfl_slate.py`, `scripts/checkpoint_nfl.py` and two service
files under `systemd/`.

## Experimental model: margin of victory and quarterback (v1.4)

Saved beside v1.2 at each checkpoint. `models/elo_v1_4.py` gives bigger wins more
weight, uses K=20 with 33% offseason regression, drops home advantage at neutral
sites and takes 80 points from a team starting a different quarterback than usual.
The starter comes from the nflverse schedule, so a very late change can be missed.
A "QB change" note is saved with the prediction when the adjustment applies.

On 2023 to 2026 games (settings chosen on 2018 to 2022), Brier score, lower is
better: v1.2 0.2233, v1.3 0.2215, v1.4 0.2197, market 0.2105.

## Experimental model: Elo plus efficiency (v1.3)

Each checkpoint saves a v1.3 prediction beside the v1.2 one, so it can be judged
on predictions made before kickoff. Reports still show v1.2. Games without
efficiency data get v1.2 only. When counting grades, group by `model_version`.

`models/elo_v1_3.py` starts from v1.2 and adjusts for offense and defense
efficiency (EPA per play). Its weights are first guesses and have not been tuned.

| To do this | Command |
|---|---|
| Score saved v1.3 and v1.4 predictions against v1.2 | `python -m scripts.compare_saved_models` |
| Rebuild v1.3 for past graded games and compare | `python -m scripts.compare_nfl_models` |
| Backtest Elo vs Elo plus EPA, 2024 to 2026 week 8 (writes a CSV to `reports/output/`) | `python -m scripts.backtest_nfl_elo_epa` |
| Load one season of past efficiency for the backtest | `python -m scripts.import_historical_nfl_efficiency --season 2025` |

The backtest and import use files that are **not** on GitHub:

- `database/research/nfl_backtest.db`. No script here creates its
  `historical_team_efficiency` table, so back this file up.
- `data/historical/nfl/play_by_play_YEAR.csv`, needed by the import.

The backtest also needs 2024 to 2026 results in the main database.

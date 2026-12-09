"""Tests for multi-time-control (PERF=blitz|rapid|classical), zero-game hiding, and Discord name column."""

import asyncio
import json
import sqlite3
from datetime import datetime, timezone

import pytest

import analysis_queue as q
import analysis_reports
import announce
import game_records
import refresh
import render
import settings
import sources
import store


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    db = tmp_path / "test_multiperf.db"
    monkeypatch.setattr(store, "DB_PATH", db)
    return db


def test_supported_perfs_matrix():
    assert sources.supports("lichess", "blitz") is True
    assert sources.supports("lichess", "rapid") is True
    assert sources.supports("lichess", "classical") is True
    assert sources.supports("chess.com", "blitz") is True
    assert sources.supports("chess.com", "rapid") is True
    assert sources.supports("chess.com", "classical") is False


def test_parse_chesscom_and_lichess_for_rapid_and_classical():
    cc_data = {
        "games": [
            {
                "rules": "chess", "time_class": "rapid", "rated": True, "end_time": 1764547200,
                "time_control": "600", "url": "https://www.chess.com/game/live/999",
                "white": {"username": "Bob", "rating": 1800, "result": "win"},
                "black": {"username": "Opp", "rating": 1790, "result": "resigned"},
                "pgn": '[ECO "B12"]\n\n1. e4 c6 1-0',
            },
            {
                "rules": "chess", "time_class": "blitz", "rated": True, "end_time": 1764547300,
                "time_control": "180", "url": "https://www.chess.com/game/live/1000",
                "white": {"username": "Bob", "rating": 1700, "result": "win"},
                "black": {"username": "Opp", "rating": 1690, "result": "resigned"},
                "pgn": '[ECO "B12"]\n\n1. e4 c6 1-0',
            },
        ]
    }
    rapid_games = sources.parse_chesscom_month(cc_data, "Bob", perf="rapid")
    assert len(rapid_games) == 1
    assert rapid_games[0].perf == "rapid"
    assert rapid_games[0].rating_after == 1800

    li_line = json.dumps({
        "id": "abcd1234", "rated": True, "variant": "standard", "perf": "classical",
        "status": "resign", "winner": "white", "lastMoveAt": 1764547200000,
        "clock": {"initial": 1800, "increment": 30},
        "players": {
            "white": {"user": {"id": "bob", "name": "Bob"}, "rating": 1850, "ratingDiff": 12},
            "black": {"user": {"id": "opp", "name": "Opp"}, "rating": 1840, "ratingDiff": -12},
        },
        "moves": "e4 c6 d4 d5",
    })
    classical_games = sources.parse_lichess_month(li_line, "Bob", perf="classical")
    assert len(classical_games) == 1
    assert classical_games[0].perf == "classical"
    assert classical_games[0].rating_after == 1862
    rec = game_records.record("lichess", "Bob", classical_games[0])
    assert rec["perf"] == "classical"


def test_shared_players_and_per_perf_monthly_results_isolation(isolated_db):
    # Player registered once under blitz
    assert store.add_player("lichess", "Bob", 12345, "2026-12", 1700, perf="blitz", discord_name="BobG") == store.ADDED
    # Same player gets separate rapid and classical rows without re-registering
    assert store.ensure_open_month("lichess", "Bob", "2026-12", 1800, perf="rapid") is True
    assert store.ensure_open_month("lichess", "Bob", "2026-12", 1900, perf="classical") is True

    store.apply_refresh("lichess", "Bob", "2026-12", expected_watermark=None, games=5, wins=3, draws=1, losses=1,
                        end_rating=1820, last_game_at="2026-12-05T10:00:00+00:00", now="2026-12-05T10:05:00+00:00", perf="rapid")

    blitz_rows = store.results("2026-12", perf="blitz")
    rapid_rows = store.results("2026-12", perf="rapid")
    classical_rows = store.results("2026-12", perf="classical")

    assert blitz_rows[0].games == 0 and blitz_rows[0].start_rating == 1700 and blitz_rows[0].discord_name == "BobG"
    assert rapid_rows[0].games == 5 and rapid_rows[0].end_rating == 1820
    assert classical_rows[0].games == 0 and classical_rows[0].start_rating == 1900


def test_render_hides_zero_games_omits_challenge_and_shows_discord_name(monkeypatch):
    monkeypatch.setattr(settings, "PERF", "rapid")
    monkeypatch.setattr(settings, "HIDE_ZERO_GAMES", True)
    monkeypatch.setattr(settings, "SHOW_DISCORD_NAME", True)

    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    rows = [
        store.ResultRow("lichess", "ActivePlayer", True, 1800, 1825, 4, 3, 0, 1, False, now.isoformat(), None, "BobG"),
        store.ResultRow("lichess", "ZeroPlayer", True, 1750, 1750, 0, 0, 0, 0, False, now.isoformat(), None, "SilentUser"),
    ]
    out = "\n".join(render.render_results(rows, "2026-12", now, target=0))
    assert "December 2026 Rapid so far" in out
    assert "ActivePlayer" in out
    assert "BobG" in out
    assert "Discord" in out
    assert "ZeroPlayer" not in out
    assert "Challenge" not in out


def test_gob_target_zero_disables_signup_calls(monkeypatch):
    monkeypatch.setattr(settings, "GOB_TARGET", 0)
    assert announce.signup_call_due(datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)) is None


def test_migration_from_legacy_db_without_perf_column(tmp_path, monkeypatch):
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE players (
            site TEXT NOT NULL, username TEXT NOT NULL COLLATE NOCASE, added_by INTEGER NOT NULL,
            added_at TEXT NOT NULL DEFAULT (datetime('now')), active INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (site, username)
        );
        CREATE TABLE monthly_results (
            site TEXT NOT NULL, username TEXT NOT NULL COLLATE NOCASE, month TEXT NOT NULL,
            start_rating INTEGER NOT NULL, end_rating INTEGER NOT NULL,
            games INTEGER NOT NULL DEFAULT 0, wins INTEGER NOT NULL DEFAULT 0,
            draws INTEGER NOT NULL DEFAULT 0, losses INTEGER NOT NULL DEFAULT 0,
            in_100gob INTEGER NOT NULL DEFAULT 0, last_game_at TEXT, closed_at TEXT,
            refreshed_at TEXT, refresh_error TEXT,
            PRIMARY KEY (site, username, month)
        );
        CREATE TABLE gob_signups (
            site TEXT NOT NULL, username TEXT NOT NULL COLLATE NOCASE, month TEXT NOT NULL,
            PRIMARY KEY (site, username, month)
        );
        INSERT INTO players (site, username, added_by) VALUES ('lichess', 'Bob', 42);
        INSERT INTO monthly_results (site, username, month, start_rating, end_rating, games)
        VALUES ('lichess', 'Bob', '2026-11', 1700, 1720, 10);
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(store, "DB_PATH", db)
    rows = store.results("2026-11", perf="blitz")
    assert len(rows) == 1 and rows[0].games == 10 and rows[0].end_rating == 1720
    # Can now store rapid for the exact same player/month
    assert store.ensure_open_month("lichess", "Bob", "2026-11", 1800, perf="rapid") is True
    assert store.month_row("lichess", "Bob", "2026-11", perf="rapid")["start_rating"] == 1800


def test_refresh_skips_chesscom_on_classical(isolated_db, monkeypatch):
    store.add_player("chess.com", "BobCC", 123, "2026-12", 1600, perf="blitz")
    player = store.get_player("chess.com", "BobCC")
    outcome = asyncio.run(refresh.refresh_player(None, player, "2026-12", perf="classical"))
    assert outcome == refresh.SKIPPED


def test_worker_per_perf_node_budgets():
    import worker
    cfg = worker.load_config({
        "GATEWAY_TARGET": "bob@minix", "GATEWAY_KEY": "k", "STOCKFISH_PATH": "sf",
        "NODES_PER_POSITION": "200000", "RECHECK_NODES": "3000000",
        "RAPID_NODES_PER_POSITION": "500000",
        "CLASSICAL_NODES_PER_POSITION": "2000000", "CLASSICAL_RECHECK_NODES": "5000000",
    })
    assert worker.budget_for(cfg, "blitz") == (200_000, 3_000_000)
    assert worker.budget_for(cfg, "rapid") == (500_000, 3_000_000)
    assert worker.budget_for(cfg, "classical") == (2_000_000, 5_000_000)


def test_clock_review_per_perf_thresholds_and_40_move_budget():
    import analysis
    import clock_review

    # Classical 30+30 (base=1800, inc=30 -> 40-move budget=3000s, 10%=300s = 5m):
    # A 4-minute think (240s) is >10% of base (180s) but <10% of 40-move budget (300s), so NO warning.
    # Moves 1-10 spend 24s each (240s = 13.3% -> quick <= 20%); move 11 spends 240s; moves 12-20 spend 8s each (<10s fast).
    clocks = []
    w, b = 1800.0, 1800.0
    for move in range(1, 21):
        spent = 240.0 if move == 11 else (24.0 if move <= 10 else 8.0)
        w = w - spent + 30.0
        clocks.append(w)
        b = b - 30.0 + 30.0
        clocks.append(b)

    cls_checks = clock_review.checks(clocks, "white", 1800, 30, perf="classical")
    assert cls_checks[0].icon == "✓"  # 13.3% <= 20%
    assert cls_checks[1].icon == "•"  # 240s < 300s (10% of 40-move budget) -> no warning
    assert any("under 10s" in c.text and c.icon == "⚠" for c in cls_checks)

    # Same game judged with blitz thresholds would warn on 240s > 180s and use 5s fast threshold
    blz_checks = clock_review.checks(clocks, "white", 1800, 30, perf="blitz")
    assert blz_checks[1].icon == "⚠"
    assert any("under 5s" in c.text and c.icon == "✓" for c in blz_checks)

    # Interesting fast slips: an 8s blunder on move 15 (ply 29) is caught under classical (<10s), not blitz (<5s)
    moments = [analysis.Moment(29, "blunder", 22.0)]
    cls_notes = clock_review.interesting_notes(clocks, "white", 1800, 30, moments, perf="classical")
    assert any("under 10 seconds" in n for n in cls_notes)
    blz_notes = clock_review.interesting_notes(clocks, "white", 1800, 30, moments, perf="blitz")
    assert not any("under 5 seconds" in n for n in blz_notes)

    # Time-trouble exclusion: moves with clock < 10% of base (180s) are excluded from classical fast-move checks
    tt_clocks = [100.0 if i % 2 == 0 else 1000.0 for i in range(40)]
    tt_checks = clock_review.checks(tt_clocks, "white", 1800, 30, perf="classical")
    assert not any("post-opening moves took under" in c.text for c in tt_checks)


def test_blundermap_ytd_all_and_perf_filenames(isolated_db, monkeypatch):
    import blundermap
    import blundermap_build

    monkeypatch.setattr(settings, "PERF", "classical")
    assert blundermap_build.file_name("lichess", "Bob", "2026") == "blundermap_lichess_classical_Bob_2026.html"
    assert blundermap_build.file_name("lichess", "Bob", "all") == "blundermap_lichess_classical_Bob_all.html"
    assert blundermap_build.file_name("lichess", "Bob", "2026-12", perf="blitz") == "blundermap_lichess_Bob_2026-12.html"
    assert blundermap_build.period_title("all") == "All time"
    assert blundermap._period_label("all", "classical") == "All time · Classical"
    assert blundermap._month_filter("all") == ("", ())
    assert blundermap._month_filter("2026") == (" AND month LIKE ?", ("2026-%",))
    assert blundermap._month_filter("2026-12") == (" AND month = ?", ("2026-12",))

    # Populate 2 months of classical games and verify games_held across YYYY and all
    store.add_player("lichess", "Bob", 1, "2026-12", 1800, perf="classical")
    with store.transaction() as conn:
        for gid, mo, pf in [("g1", "2026-11", "classical"), ("g2", "2026-12", "classical"), ("g3", "2025-12", "classical"), ("g4", "2026-12", "blitz")]:
            conn.execute(
                "INSERT INTO game_analysis (site, game_id, perf, month, ended_at, result, white_username, black_username, status, queued_at) "
                "VALUES ('lichess', ?, ?, ?, 1700000000, 'white', 'Bob', 'Opp', 'done', '2026-12-01')",
                (gid, pf, mo),
            )
    assert blundermap_build.games_held("lichess", "Bob", "2026-12", db_path=isolated_db, perf="classical") == (1, 1)
    assert blundermap_build.games_held("lichess", "Bob", "2026", db_path=isolated_db, perf="classical") == (2, 2)
    assert blundermap_build.games_held("lichess", "Bob", "all", db_path=isolated_db, perf="classical") == (3, 3)


def test_topgainers_uses_settings_min_gainer_games(monkeypatch):
    monkeypatch.setattr(settings, "PERF", "classical")
    monkeypatch.setattr(settings, "MIN_GAINER_GAMES", 4)
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    rows = [
        store.ResultRow("lichess", "ClassicalStar", True, 1800, 1845, 5, 4, 0, 1, False, now.isoformat(), None),
        store.ResultRow("lichess", "TooFew", True, 1800, 1890, 4, 4, 0, 0, False, now.isoformat(), None),
    ]
    out = render.render_top_gainers(rows, "2026-12")
    assert "December 2026 Classical top rating gainers" in out
    assert "(>4 games)" in out
    assert "ClassicalStar" in out
    assert "TooFew" not in out


def test_registrations_table_and_playing_times(isolated_db):
    import analysis

    store.add_player("lichess", "Alice", 1, "2026-12", 1800, perf="blitz", discord_name="AliceD")
    store.ensure_open_month("lichess", "Alice", "2026-12", 1900, perf="classical")
    store.apply_refresh("lichess", "Alice", "2026-12", expected_watermark=None, games=10, wins=6, draws=1, losses=3,
                        end_rating=1820, last_game_at="2026-12-05T10:00:00+00:00", now="2026-12-05T10:05:00+00:00", perf="blitz")
    store.apply_refresh("lichess", "Alice", "2026-12", expected_watermark=None, games=2, wins=1, draws=1, losses=0,
                        end_rating=1910, last_game_at="2026-12-06T10:00:00+00:00", now="2026-12-06T10:05:00+00:00", perf="classical")
    store.add_player("chess.com", "Bob", 2, "2026-12", 1600, perf="blitz", discord_name="BobD")
    store.apply_refresh("chess.com", "Bob", "2026-12", expected_watermark=None, games=5, wins=2, draws=0, losses=3,
                        end_rating=1590, last_game_at="2026-12-05T10:00:00+00:00", now="2026-12-05T10:05:00+00:00", perf="blitz")

    # Insert one classical game for Alice (30+30, 1 move each, white spent 600s, black spent 300s -> 900s = 15m 00s)
    # and one blitz game for Bob (180+0, 1 move each, white spent 60s, black spent 40s -> 100s = 1m 40s)
    c_alice = analysis.pack_clocks([1230.0, 1530.0])
    c_bob = analysis.pack_clocks([120.0, 140.0])
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO game_analysis (site, game_id, perf, month, ended_at, time_control, clocks, result, white_username, black_username, status, queued_at) "
            "VALUES ('lichess', 'c1', 'classical', '2026-12', 1700000000, '1800+30', ?, 'white', 'Alice', 'Opp', 'done', '2026-12-06')",
            (c_alice,),
        )
        conn.execute(
            "INSERT INTO game_analysis (site, game_id, perf, month, ended_at, time_control, clocks, result, white_username, black_username, status, queued_at) "
            "VALUES ('chess.com', 'b1', 'blitz', '2026-12', 1700000001, '180+0', ?, 'white', 'Bob', 'Opp2', 'done', '2026-12-05')",
            (c_bob,),
        )

    # Alice also has a Chess.com account under the same Discord ID (1) -> merged into one CC+LI row
    store.add_player("chess.com", "AliceCC", 1, "2026-12", 1700, perf="blitz", discord_name="AliceD")
    store.apply_refresh("chess.com", "AliceCC", "2026-12", expected_watermark=None, games=4, wins=2, draws=0, losses=2,
                        end_rating=1710, last_game_at="2026-12-05T10:00:00+00:00", now="2026-12-05T10:05:00+00:00", perf="blitz")

    rows = store.registrations("2026-12")
    times, grand, counted = analysis_reports.playing_times("2026-12")
    assert counted == 2
    assert round(grand) == 1000
    out = "\n".join(render.render_registrations(rows, times, grand, "2026-12"))
    assert "AliceD" in out and "CC+LI" in out and "14" in out and "15m 00s" in out
    assert "BobD" in out and "1m 40s" in out
    assert "TOTAL" in out and "16m 40s" in out
    assert out.index("AliceD") < out.index("BobD")

    # Rapid/Classical-only account with no Blitz row must not show as "not counted yet" in Blitz
    store.add_player("lichess", "ClassicalOnly", 99, "2026-12", 1850, perf="classical", discord_name="CO")
    blitz_names = [r.username for r in store.results("2026-12", perf="blitz")]
    assert "ClassicalOnly" not in blitz_names


def test_admin_help_message_fits_discord_and_lists_commands():
    import bot as botmod

    msg = botmod.admin_help_message()
    assert len(msg) < 2000
    for cmd in ("!analysisq", "!queuemonth", "!backfillfor", "!setowner", "!gamestate", "!bestgame", "!obitfor", "!blundermapfor", "!closemonth", "!usage", "!say"):
        assert cmd in msg
    assert "adminhelp" in botmod.ADMIN_DM_COMMANDS

"""Tests for quality_compare.py (Issue #9: comparing our analysis against Lichess's own)."""

import sqlite3

import pytest

import analysis
import quality_compare as qc
import store


def _row(
    game_id,
    moments,
    *,
    perf="blitz",
    month="2026-12",
    white_accuracy=85.0,
    black_accuracy=80.0,
    white_username="alice",
    black_username="bob",
):
    wi = wm = wb = bi = bm = bb = 0
    moment_objs = []
    code_to_verdict = {"i": "inaccuracy", "m": "mistake", "b": "blunder"}
    for ply, code in moments.items():
        white = ply % 2 == 1
        if code == "i":
            wi += 1 if white else 0
            bi += 0 if white else 1
        elif code == "m":
            wm += 1 if white else 0
            bm += 0 if white else 1
        elif code == "b":
            wb += 1 if white else 0
            bb += 0 if white else 1
        moment_objs.append(analysis.Moment(ply, code_to_verdict[code], 15.0))
    return {
        "game_id": game_id,
        "perf": perf,
        "month": month,
        "white_username": white_username,
        "black_username": black_username,
        "white_accuracy": white_accuracy,
        "black_accuracy": black_accuracy,
        "white_inaccuracies": wi,
        "black_inaccuracies": bi,
        "white_mistakes": wm,
        "black_mistakes": bm,
        "white_blunders": wb,
        "black_blunders": bb,
        "moments": analysis.moments_to_json(moment_objs),
    }


def test_parse_lichess_game_json_with_judgments_and_accuracy():
    payload = {
        "id": "abcd1234",
        "players": {
            "white": {"analysis": {"inaccuracy": 1, "mistake": 0, "blunder": 1, "acpl": 25, "accuracy": 86}},
            "black": {"analysis": {"inaccuracy": 0, "mistake": 1, "blunder": 0, "acpl": 30, "accuracy": 82}},
        },
        "analysis": [
            {"eval": 20},
            {"eval": 35},
            {"eval": -10, "judgment": {"name": "Inaccuracy", "comment": "Inaccuracy."}},
            {"eval": 180, "judgment": {"name": "Mistake", "comment": "Mistake."}},
            {"eval": -400, "judgment": {"name": "Blunder", "comment": "Blunder."}},
        ],
    }
    parsed = qc.parse_lichess_game_json(payload)
    assert parsed is not None
    assert parsed.game_id == "abcd1234"
    assert parsed.moments == {3: "i", 4: "m", 5: "b"}
    assert (parsed.white_inaccuracies, parsed.white_mistakes, parsed.white_blunders) == (1, 0, 1)
    assert (parsed.black_inaccuracies, parsed.black_mistakes, parsed.black_blunders) == (0, 1, 0)
    assert parsed.white_accuracy == 86.0
    assert parsed.black_accuracy == 82.0


def test_parse_lichess_game_json_returns_none_when_unanalysed():
    assert qc.parse_lichess_game_json({"id": "noana123", "players": {}}) is None
    assert qc.parse_lichess_game_json({"id": "noana123", "analysis": []}) is None


def test_parse_lichess_literate_pgn_extracts_nags_and_comments():
    pgn = """[Event "Rated Blitz game"]
[Site "https://lichess.org/pgntest1"]
[White "alice"]
[Black "bob"]
[Result "1-0"]

1. e4 { [%eval 0.20] } 1... e5 { [%eval 0.25] }
2. Nf3 { [%eval 0.20] } 2... f6?! { [%eval 1.10] Inaccuracy. Nc6 was best. }
3. Nxe5 { [%eval 1.05] } 3... fxe5? { [%eval 4.20] Mistake. Qe7 was best. }
4. Qh5+ { [%eval 4.10] } 4... g6?? { [%eval #3] Blunder. Ke7 was best. } 1-0
"""
    parsed = qc.parse_lichess_literate_pgn(pgn)
    assert parsed is not None
    assert parsed.game_id == "pgntest1"
    assert parsed.moments == {4: "i", 6: "m", 8: "b"}
    assert (parsed.black_inaccuracies, parsed.black_mistakes, parsed.black_blunders) == (1, 1, 1)
    assert (parsed.white_inaccuracies, parsed.white_mistakes, parsed.white_blunders) == (0, 0, 0)


def test_parse_lichess_literate_pgn_returns_none_when_unanalysed():
    pgn = """[Event "Rated Blitz game"]
[Site "https://lichess.org/plain123"]
[Result "*"]

1. e4 e5 2. Nf3 Nc6 *
"""
    assert qc.parse_lichess_literate_pgn(pgn) is None


def test_compare_game_classifies_exact_adjacent_two_tier_and_one_sided():
    ours = _row(
        "g1",
        {
            3: "i",   # exact match
            5: "b",   # adjacent (b vs m)
            7: "i",   # two-tier (i vs b)
            9: "m",   # only ours
        },
        white_accuracy=84.0,
        black_accuracy=78.0,
    )
    lichess = qc.LichessGameAnalysis(
        game_id="g1",
        moments={
            3: "i",
            5: "m",
            7: "b",
            10: "i",  # only lichess
        },
        white_inaccuracies=1,
        white_mistakes=1,
        white_blunders=1,
        black_inaccuracies=1,
        black_mistakes=0,
        black_blunders=0,
        white_accuracy=85.0,
        black_accuracy=81.0,
    )
    comp = qc.compare_game(ours, lichess)
    assert comp.exact == 1
    assert comp.adjacent == 1
    assert comp.two_tier == 1
    assert comp.only_ours == 1
    assert comp.only_lichess == 1
    assert comp.acc_diffs == (1.0, 3.0)
    assert comp.move_diffs == (
        (5, "b", "m"),
        (7, "i", "b"),
        (9, "m", None),
        (10, None, "i"),
    )


def test_aggregate_comparisons_and_format_report():
    r1 = _row("g1", {3: "b", 6: "m"}, white_accuracy=80.0, black_accuracy=70.0)
    r2 = _row("g2", {4: "i"}, white_accuracy=90.0, black_accuracy=88.0)
    r3 = _row("g3", {2: "b"})

    li1 = qc.LichessGameAnalysis("g1", {3: "m", 6: "m"}, 0, 1, 0, 0, 1, 0, 81.0, 73.0)
    report = qc.aggregate_comparisons([r1, r2, r3], {"g1": li1, "g2": None})

    assert report.checked == 3
    assert report.compared == 1
    assert report.unanalysed_on_lichess == 1
    assert report.missing_on_lichess == 1
    assert report.exact == 1
    assert report.adjacent == 1
    assert report.two_tier == 0
    assert report.both_flagged == 2
    assert report.exact_of_both_pct == pytest.approx(50.0)
    assert report.within_one_tier_pct == pytest.approx(100.0)
    assert report.acc_mae == pytest.approx(2.0)
    assert report.matrix[("b", "m")] == 1
    assert report.matrix[("m", "m")] == 1

    text = qc.format_report(report, label="blitz · 2026-12", top_games=3, max_chars=1900)
    assert "1** compared of 3 checked" in text
    assert "b->m: 1" in text
    assert "https://lichess.org/g1" in text
    assert "2w:b->m" in text
    assert len(text) <= 1900


def test_load_analysed_lichess_games_filters_site_status_month_perf(tmp_path):
    db_file = tmp_path / "test.db"
    con = sqlite3.connect(db_file)
    con.executescript(store.SCHEMA)
    insert = (
        "INSERT INTO game_analysis "
        "(site, game_id, perf, month, ended_at, result, white_username, black_username, status, queued_at, moments) "
        "VALUES (?, ?, ?, '2026-12', 1796000000, 'white', 'alice', 'bob', ?, 1796000000, '[]')"
    )
    con.execute(insert, ("lichess", "li_done_blitz", "blitz", "done"))
    con.execute(insert, ("lichess", "li_pending", "blitz", "pending"))
    con.execute(insert, ("chess.com", "cc_done", "blitz", "done"))
    con.execute(insert, ("lichess", "li_done_rapid", "rapid", "done"))
    con.commit()
    con.close()

    rows = qc.load_analysed_lichess_games(month="2026-12", perf="blitz", limit=10, db_path=str(db_file))
    assert [r["game_id"] for r in rows] == ["li_done_blitz"]

    all_perfs = qc.load_analysed_lichess_games(month="2026-12", perf=None, limit=10, db_path=str(db_file))
    assert {r["game_id"] for r in all_perfs} == {"li_done_blitz", "li_done_rapid"}


def test_weighted_chi_squared_handles_zero_and_scales_by_expected():
    assert qc.chi_squared(0, 0) == 0.0
    assert qc.chi_squared(3, 3) == 0.0
    assert qc.chi_squared(1, 0) == 1.0  # denominator clamped to 1
    assert qc.chi_squared(0, 1) == 1.0
    assert qc.chi_squared(7, 8) == pytest.approx(1 / 8)  # 1 of 8 is 1/8th as severe as 1 of 1

    r_severe = _row("g_sev", {3: "b"})  # 1 blunder vs 0 expected -> B=1000
    li_severe = qc.LichessGameAnalysis("g_sev", {}, 0, 0, 0, 0, 0, 0)
    comp_sev = qc.compare_game(r_severe, li_severe)
    assert comp_sev.weighted_chi2 == pytest.approx(1000.0)

    r_mild = _row("g_mild", {i: "b" for i in range(1, 8)})  # 7 blunders vs 8 expected -> B=125
    li_mild = qc.LichessGameAnalysis("g_mild", {i: "b" for i in range(1, 9)}, 0, 0, 4, 0, 0, 4)
    comp_mild = qc.compare_game(r_mild, li_mild)
    assert comp_mild.weighted_chi2 == pytest.approx(125.0)

    report = qc.aggregate_comparisons([r_mild, r_severe], {"g_mild": li_mild, "g_sev": li_severe})
    assert report.games_over_1000 == 0  # 1000.0 is not strictly > 1000
    assert [g.game_id for g in report.top_disagreements(2)] == ["g_sev", "g_mild"]
    text = qc.format_report(report)
    assert "Weighted χ²" in text
    assert ">1000: 0/2 (0.0%)" in text
    assert "χ²=1000" in text


def test_parse_lichess_phases_and_phase_mae():
    payload = {
        "id": "ph123456",
        "players": {
            "white": {
                "analysis": {
                    "inaccuracy": 0, "mistake": 0, "blunder": 0, "accuracy": 90,
                    "phases": {"opening": 96, "middlegame": 86, "endgame": 74},
                }
            },
            "black": {
                "analysis": {
                    "inaccuracy": 0, "mistake": 0, "blunder": 0, "accuracy": 88,
                    "phases": {"opening": 94, "middlegame": 80},
                }
            },
        },
        "analysis": [{"eval": 15}],
    }
    parsed = qc.parse_lichess_game_json(payload)
    assert parsed is not None
    assert parsed.white_acc_opening == 96.0
    assert parsed.white_acc_middle == 86.0
    assert parsed.white_acc_end == 74.0
    assert parsed.black_acc_opening == 94.0
    assert parsed.black_acc_middle == 80.0
    assert parsed.black_acc_end is None

    row = _row("ph123456", {}, white_accuracy=91.0, black_accuracy=87.0)
    row.update({
        "white_acc_opening": 97.0, "black_acc_opening": 95.0,
        "white_acc_middle": 84.0, "black_acc_middle": 82.0,
        "white_acc_end": 75.0, "black_acc_end": None,
    })
    report = qc.aggregate_comparisons([row], {"ph123456": parsed})
    assert report.phase_mae["opening"] == pytest.approx(1.0)
    assert report.phase_mae["middle"] == pytest.approx(2.0)
    assert report.phase_mae["end"] == pytest.approx(1.0)
    assert "open 1.00, mid 2.00, end 1.00" in qc.format_report(report)


def test_fetch_lichess_analyses_passes_client_timeout_and_division(monkeypatch):
    import asyncio
    import aiohttp
    import sources

    captured = {}

    class _FakeResp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def text(self):
            return '{"id":"abc12345","analysis":[{"eval":15}]}\n'

    class _FakeSession:
        def post(self, url, *, params, data, headers, timeout):
            captured["params"] = params
            captured["timeout"] = timeout
            return _FakeResp()

    res = asyncio.run(qc.fetch_lichess_analyses(_FakeSession(), ["abc12345"]))
    assert "abc12345" in res and res["abc12345"] is not None
    assert captured["params"]["division"] == "true"
    assert isinstance(captured["timeout"], aiohttp.ClientTimeout)
    assert captured["timeout"] is sources.REQUEST_TIMEOUT

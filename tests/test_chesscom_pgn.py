"""Chess.com's PGN archive, read when a month's JSON archive fails (#38): the same games, results and ratings."""

import asyncio
import json

import pytest

import sources

MONTH = "2026-10"


def pgn_game(n, white, black, white_elo, black_elo, result="1-0", termination=None, tc="300", event="Live Chess",
             end="2026.10.0{n} 12:00:0{n}", extra=""):
    termination = termination or {"1-0": f"{white} won by resignation", "0-1": f"{black} won by checkmate",
                                   "1/2-1/2": "Game drawn by repetition"}[result]
    return (f'[Event "{event}"]\n[Site "Chess.com"]\n[White "{white}"]\n[Black "{black}"]\n[Result "{result}"]\n'
            f'[WhiteElo "{white_elo}"]\n[BlackElo "{black_elo}"]\n[TimeControl "{tc}"]\n[Termination "{termination}"]\n'
            f'[EndDate "{end.format(n=n).split()[0]}"]\n[EndTime "{end.format(n=n).split()[1]}"]\n'
            f'[ECO "C20"]\n[ECOUrl "https://www.chess.com/openings/Kings-Pawn-Opening-1...e5"]\n'
            f'[Link "https://www.chess.com/game/live/{n}"]\n{extra}\n1. e4 {{[%clk 0:04:59]}} 1... e5 2. Qh5 {result}\n')


@pytest.fixture
def chesscom(monkeypatch):
    """Fake Chess.com: the member's JSON month fails as on the live site, the profile and PGN work, and opponents'
    archives are state["opponents"][name] (a list of {"url", "rated"}), or missing."""
    state = {"pgn": "", "opponents": {}, "urls": []}
    sources._chesscom_rated.clear()

    async def fake_get(session, site, url, username, *, timeout, params=None, ndjson=False):
        state["urls"].append(url)
        if url.endswith("/pgn"):
            return state["pgn"]
        if url.endswith("/player/alice_example"):
            return json.dumps({"url": "https://www.chess.com/member/alice_example"})
        name = url.split("/player/")[1].split("/")[0]
        if name == "alice_example" or name not in state["opponents"]:
            raise sources.NoSuchUser(f"no chess.com account '{username}'")
        return json.dumps({"games": state["opponents"][name]})

    monkeypatch.setattr(sources, "_get", fake_get)
    return state


def month(state=None):
    return asyncio.run(sources.month_games(None, "chess.com", "alice_example", MONTH))


def opponent_asks(state):
    return [u for u in state["urls"] if "/player/" in u and "alice_example" not in u]


def test_games_read_from_the_pgn_have_the_results_and_ratings_the_json_would_give(chesscom):
    chesscom["pgn"] = "\n\n".join([
        pgn_game(1, "alice_example", "rival_example", 1500, 1490),
        pgn_game(2, "rival_example", "alice_example", 1480, 1508, result="0-1"),
        pgn_game(3, "alice_example", "carol_example", 1500, 1530, result="0-1", termination="carol_example won on time"),
    ])
    chesscom["opponents"] = {"rival_example": [{"url": "https://www.chess.com/game/live/1", "rated": True}]}
    games = month()
    assert [(g.result, g.ending, g.colour, g.rating_after, g.opponent) for g in games] == [
        ("W", "resigned", "white", 1500, "rival_example"), ("W", "checkmated", "black", 1508, "rival_example"),
        ("L", "timeout", "white", 1500, "carol_example")]
    assert games[0].moves == 2 and games[0].eco == "C20" and games[0].opening == "Kings-Pawn-Opening"
    assert games[1].rating_before == 1500


def test_a_game_where_the_rating_moved_is_rated_without_asking_anyone(chesscom):
    chesscom["pgn"] = "\n\n".join([pgn_game(1, "alice_example", "rival_example", 1500, 1490),
                                   pgn_game(2, "alice_example", "carol_example", 1508, 1490)])
    chesscom["opponents"] = {"rival_example": [{"url": "https://www.chess.com/game/live/1", "rated": True}]}
    assert len(month()) == 2
    assert [u.split("/player/")[1] for u in opponent_asks(chesscom)] == ["rival_example/games/2026/10"]  # the first only


def test_an_unrated_game_is_left_out_on_the_opponents_word(chesscom):
    # A win against a much lower rating leaves the rating where it was, rated or not: the opponent's archive says.
    chesscom["pgn"] = "\n\n".join([pgn_game(1, "alice_example", "rival_example", 1831, 882),
                                   pgn_game(2, "rival_example", "alice_example", 882, 1831, result="0-1")])
    chesscom["opponents"] = {"rival_example": [{"url": "https://www.chess.com/game/live/1", "rated": False},
                                               {"url": "https://www.chess.com/game/live/2", "rated": False}]}
    assert month() == []
    assert len(opponent_asks(chesscom)) == 1  # one archive answers for both games


def test_when_the_opponent_cant_say_the_month_fails_rather_than_guessing(chesscom):
    chesscom["pgn"] = pgn_game(1, "alice_example", "rival_example", 1500, 1490)
    with pytest.raises(sources.SourceError, match="fault on their side"):
        month()


def test_an_answer_once_found_is_not_asked_again(chesscom):
    chesscom["pgn"] = pgn_game(1, "alice_example", "rival_example", 1500, 1490)
    chesscom["opponents"] = {"rival_example": [{"url": "https://www.chess.com/game/live/1", "rated": True}]}
    month()
    month()
    assert len(opponent_asks(chesscom)) == 1


@pytest.mark.parametrize("tc, event, extra", [
    ("60", "Live Chess", ""),                                    # bullet
    ("600", "Live Chess", ""),                                   # rapid: 10 minutes is no longer blitz
    ("1/86400", "Let's Play!", ""),                              # daily
    ("300", "Live Chess - Chess960", '[Variant "Chess960"]'),     # a variant
    ("300", "Live Chess - Odds Chess", '[SetUp "1"]\n[FEN "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/2BQKBNR w Kkq - 0 1"]'),
])
def test_games_that_are_not_standard_blitz_are_never_counted_or_asked_about(chesscom, tc, event, extra):
    chesscom["pgn"] = pgn_game(1, "alice_example", "rival_example", 1500, 1490, tc=tc, event=event, extra=extra)
    assert month() == [] and opponent_asks(chesscom) == []


@pytest.mark.parametrize("tc, expected", [("60", "bullet"), ("120+1", "bullet"), ("180", "blitz"), ("180+2", "blitz"),
                                          ("300+5", "blitz"), ("480+3", "rapid"), ("600", "rapid"), ("1/259200", "daily"),
                                          ("-", "daily")])
def test_the_time_class_is_chesscoms_base_plus_40_increments(tc, expected):
    assert sources._chesscom_time_class(tc) == expected


@pytest.mark.parametrize("termination, result, codes", [
    ("Game drawn by agreement", "1/2-1/2", ("agreed", "agreed")),
    ("Game drawn by stalemate", "1/2-1/2", ("stalemate", "stalemate")),
    ("Game drawn by insufficient material", "1/2-1/2", ("insufficient", "insufficient")),
    ("Game drawn by timeout vs insufficient material", "1/2-1/2", ("timevsinsufficient", "timevsinsufficient")),
    ("Game drawn by 50-move rule", "1/2-1/2", ("50move", "50move")),
    ("alice_example won - game abandoned", "1-0", ("win", "abandoned")),
    ("rival_example won on time", "0-1", ("timeout", "win")),
])
def test_every_ending_maps_to_the_jsons_codes(termination, result, codes):
    assert sources._chesscom_pgn_results({"Result": result, "Termination": termination}) == codes


def test_an_ending_it_doesnt_know_stops_the_month_instead_of_miscounting():
    with pytest.raises(sources.UnknownResult):
        sources._chesscom_pgn_results({"Result": "1-0", "Termination": "alice_example won by something new"})

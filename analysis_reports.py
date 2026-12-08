"""Reading the analysis table for the commands that show it. Nothing here writes, and nothing calls a chess site.

A player's own side of a game is whichever side carries their username (matched ignoring case).
"""

from dataclasses import dataclass

import analysis_queue as q
import settings
import store


def _perf(perf):
    return settings.PERF if perf is None else perf


def _side(row, username):
    return "white" if row["white_username"].lower() == username.lower() else "black"


def player_games(site, username, limit=1, offset=0, *, perf=None):
    """The player's most recent analysed games, newest first: each a dict of the table's row plus `side`, the colour
    the player had."""
    p = _perf(perf)
    with store.transaction() as conn:
        rows = conn.execute(
            "SELECT * FROM game_analysis WHERE site = ? AND perf = ? AND status = ? AND (white_username = ? OR black_username = ?) "
            "ORDER BY ended_at DESC, game_id LIMIT ? OFFSET ?", (site, p, q.DONE, username, username, max(0, limit), max(0, offset))).fetchall()
    return [{**dict(r), "side": _side(r, username)} for r in rows]


def waiting_count(site, username, *, perf=None):
    """How many of the player's games are waiting to be analysed (queued, or with the worker right now)."""
    p = _perf(perf)
    with store.transaction() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM game_analysis WHERE site = ? AND perf = ? AND status IN (?, ?) AND (white_username = ? OR black_username = ?)",
            (site, p, q.PENDING, q.CLAIMED, username, username)).fetchone()[0]


@dataclass(frozen=True)
class MonthSummary:
    total: int  # games of the player's in the queue table this month, whatever became of them
    analysed: int
    waiting: int
    over_limit: int  # not analysed because of the monthly limit
    skipped: int  # not analysed for another reason (a variant, too short, not available)
    failed: int
    accuracy: float | None  # averages over the analysed games, for the player's own side
    opening: float | None
    middlegame: float | None
    endgame: float | None
    acpl: float | None
    inaccuracies: float | None  # per analysed game
    mistakes: float | None
    blunders: float | None


def _mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def month_summary(site, username, month, *, perf=None):
    """The analysis of one player's month: what became of their games and the averages of their own side."""
    p = _perf(perf)
    with store.transaction() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM game_analysis WHERE site = ? AND perf = ? AND month = ? AND (white_username = ? OR black_username = ?)",
            (site, p, month, username, username))]
    done = [r for r in rows if r["status"] == q.DONE]

    def own(r, name):
        return r[f"{_side(r, username)}_{name}"]

    def average(name):
        return _mean([own(r, name) for r in done])

    status = [r["status"] for r in rows]
    skipped = [r for r in rows if r["status"] == q.SKIPPED]
    over = sum(r["skip_reason"] == q.OVER_MONTHLY_LIMIT for r in skipped)
    return MonthSummary(
        total=len(rows), analysed=len(done), waiting=status.count(q.PENDING) + status.count(q.CLAIMED), over_limit=over,
        skipped=len(skipped) - over, failed=status.count(q.FAILED),
        accuracy=average("accuracy"), opening=average("acc_opening"), middlegame=average("acc_middle"), endgame=average("acc_end"),
        acpl=average("acpl"), inaccuracies=average("inaccuracies"), mistakes=average("mistakes"), blunders=average("blunders"))


def monthly_accuracy(site, username, *, perf=None):
    """{month: (games analysed, average accuracy of the player's own side)} for every month with an analysed game."""
    p = _perf(perf)
    with store.transaction() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT month, white_username, white_accuracy, black_accuracy FROM game_analysis WHERE site = ? AND perf = ? AND status = ? "
            "AND (white_username = ? OR black_username = ?)", (site, p, q.DONE, username, username))]
    by_month = {}
    for r in rows:
        own = r["white_accuracy"] if r["white_username"].lower() == username.lower() else r["black_accuracy"]
        if own is not None:
            by_month.setdefault(r["month"], []).append(own)
    return {month: (len(values), sum(values) / len(values)) for month, values in by_month.items()}


def best_games(month, *, start_threshold=90, min_threshold=50, min_plies=40, limit=5, perf=None):
    """Highest-accuracy wins by active registered players in `month` (timeouts excluded, at least `min_plies` plies).

    Starts requiring both player and opponent accuracy >= `start_threshold` (90%), and drops the threshold by 1%
    until at least one game qualifies (down to `min_threshold`). Returns `(threshold, games)` where `threshold` is
    None if no game qualifies.
    """
    p = _perf(perf)
    with store.transaction() as conn:
        rows = conn.execute(
            "SELECT g.site, g.game_id, g.plies, g.ending, g.result, "
            "       g.white_username, g.black_username, g.white_accuracy, g.black_accuracy, "
            "       p.username AS player "
            "FROM game_analysis g "
            "JOIN players p ON p.site = g.site AND p.active = 1 "
            "  AND ((lower(g.white_username) = lower(p.username) AND g.result = 'white') "
            "    OR (lower(g.black_username) = lower(p.username) AND g.result = 'black')) "
            "WHERE g.status = ? AND g.perf = ? AND g.month = ? "
            "  AND g.plies >= ? "
            "  AND COALESCE(lower(g.ending), '') != 'timeout' "
            "  AND g.white_accuracy IS NOT NULL AND g.black_accuracy IS NOT NULL",
            (q.DONE, p, month, min_plies),
        ).fetchall()

    candidates = []
    for r in rows:
        is_white = r["white_username"].lower() == r["player"].lower()
        player_acc = r["white_accuracy"] if is_white else r["black_accuracy"]
        opp_acc = r["black_accuracy"] if is_white else r["white_accuracy"]
        opponent = r["black_username"] if is_white else r["white_username"]
        candidates.append({
            "site": r["site"],
            "game_id": r["game_id"],
            "player": r["player"],
            "opponent": opponent,
            "plies": r["plies"],
            "ending": r["ending"] or "",
            "player_acc": player_acc,
            "opp_acc": opp_acc,
        })

    for threshold in range(start_threshold, min_threshold - 1, -1):
        matches = [g for g in candidates if g["player_acc"] >= threshold and g["opp_acc"] >= threshold]
        if matches:
            matches.sort(key=lambda g: (-(g["player_acc"] + g["opp_acc"]), -min(g["player_acc"], g["opp_acc"]), -g["plies"], g["game_id"]))
            return threshold, matches[:limit]
    return None, []


def playing_times(period):
    """Exact playing time (in seconds, both clocks combined) for active accounts in `period` (`YYYY-MM`, `YYYY`, or `'all'`).

    Returns `(by_account, grand_total_seconds, counted_games)` where `by_account[(site, username.lower())] = seconds`.
    Games between two registered members are credited to each player's own row, and counted once in `grand_total_seconds`."""
    import analysis
    import clock_review

    if period == "all":
        m_sql, m_args = "", ()
    elif len(period) == 4 and period.isdigit():
        m_sql, m_args = " AND month LIKE ?", (f"{period}-%",)
    else:
        m_sql, m_args = " AND month = ?", (period,)

    with store.transaction() as conn:
        active = {
            (r["site"], r["username"].lower())
            for r in conn.execute("SELECT site, username FROM players WHERE active = 1").fetchall()
        }
        rows = conn.execute(
            f"""
            SELECT site, game_id, time_control, clocks, white_username, black_username
            FROM game_analysis
            WHERE status = ? AND clocks IS NOT NULL{m_sql}
            """,
            (q.DONE, *m_args),
        ).fetchall()

    by_account = {}
    grand_total = 0.0
    counted = 0
    for r in rows:
        w_key = (r["site"], r["white_username"].lower())
        b_key = (r["site"], r["black_username"].lower())
        in_w, in_b = w_key in active, b_key in active
        if not in_w and not in_b:
            continue
        parsed = clock_review.parse_time_control(r["time_control"])
        if not parsed:
            continue
        try:
            clocks = analysis.unpack_clocks(r["clocks"])
        except ValueError:
            continue
        base, inc = parsed
        dur = (
            sum(m.spent for m in clock_review.moves_of(clocks, "white", base, inc))
            + sum(m.spent for m in clock_review.moves_of(clocks, "black", base, inc))
        )
        if in_w:
            by_account[w_key] = by_account.get(w_key, 0.0) + dur
        if in_b:
            by_account[b_key] = by_account.get(b_key, 0.0) + dur
        grand_total += dur
        counted += 1
    return by_account, grand_total, counted

"""Compare our Stockfish worker analysis against Lichess's own server analysis (Issue #9).

Only Lichess games can be compared (Chess.com has no public move-by-move equivalent). Games that Lichess has not
server-analysed are counted separately and skipped from the alignment metrics.

Supports:
- Batch-fetching Lichess analysis via `POST /api/games/export/_ids?evals=true&accuracy=true` (up to 300 IDs/request).
- Parsing both Lichess JSON `analysis` arrays and `?literate=true` annotated PGNs.
- Comparing overall inaccuracy/mistake/blunder counts, per-move agreement on flagged moments, confusion matrix,
  accuracy mean absolute difference, and top disagreement games.
- Running either from Discord (`!quality`) or directly as a CLI script against a local SQLite database.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import io
import json
import re
import sqlite3
import statistics
import sys
from collections import Counter
from typing import Iterable, Mapping, Optional

import aiohttp
import chess.pgn

import analysis
import sources
import store

CODES = ("i", "m", "b")
_SEVERITY = {"i": 1, "m": 2, "b": 3}
_JUDGMENT_TO_CODE = {
    "inaccuracy": "i",
    "mistake": "m",
    "blunder": "b",
}
_NAG_TO_CODE = {
    chess.pgn.NAG_DUBIOUS_MOVE: "i",  # ?! ($6)
    chess.pgn.NAG_MISTAKE: "m",       # ?  ($2)
    chess.pgn.NAG_BLUNDER: "b",       # ?? ($4)
}
_LITERATE_RE = re.compile(r"\b(Inaccuracy|Mistake|Blunder)\.", re.IGNORECASE)

LICHESS_BATCH_URL = "https://lichess.org/api/games/export/_ids"
LICHESS_BATCH_MAX = 300

# Per-game weighted chi-squared weights (0 = identical counts; missing 1 of 1 blunder = 1000, 1 of 8 = 125).
WEIGHT_BLUNDER = 1000.0
WEIGHT_MISTAKE = 100.0
WEIGHT_INACCURACY = 10.0


def chi_squared(observed: int, expected: int) -> float:
    """Chi-squared term `(O - E)^2 / max(E, 1)`, returning `0.0` when `O == E` (avoids divide-by-zero)."""
    if observed == expected:
        return 0.0
    return ((observed - expected) ** 2) / max(expected, 1)


@dataclasses.dataclass(frozen=True)
class LichessGameAnalysis:
    """Lichess's own move-by-move judgement summary for one game."""

    game_id: str
    moments: dict[int, str]  # 1-based ply -> "i" | "m" | "b"
    white_inaccuracies: int
    white_mistakes: int
    white_blunders: int
    black_inaccuracies: int
    black_mistakes: int
    black_blunders: int
    white_accuracy: Optional[float] = None
    black_accuracy: Optional[float] = None
    white_acc_opening: Optional[float] = None
    white_acc_middle: Optional[float] = None
    white_acc_end: Optional[float] = None
    black_acc_opening: Optional[float] = None
    black_acc_middle: Optional[float] = None
    black_acc_end: Optional[float] = None

    @property
    def total_i(self) -> int:
        return self.white_inaccuracies + self.black_inaccuracies

    @property
    def total_m(self) -> int:
        return self.white_mistakes + self.black_mistakes

    @property
    def total_b(self) -> int:
        return self.white_blunders + self.black_blunders


@dataclasses.dataclass(frozen=True)
class GameComparison:
    """Comparison of one analysed Lichess game: our worker vs Lichess's own analysis."""

    game_id: str
    perf: str
    month: str
    white_username: str
    black_username: str
    ours_i: int
    ours_m: int
    ours_b: int
    lichess_i: int
    lichess_m: int
    lichess_b: int
    exact: int
    adjacent: int
    two_tier: int
    only_ours: int
    only_lichess: int
    acc_diffs: tuple[float, ...]
    move_diffs: tuple[tuple[int, Optional[str], Optional[str]], ...]  # (ply, ours_code, lichess_code)
    phase_diffs: Mapping[str, tuple[float, ...]] = dataclasses.field(default_factory=dict)

    @property
    def blunder_chi2(self) -> float:
        return chi_squared(self.ours_b, self.lichess_b)

    @property
    def mistake_chi2(self) -> float:
        return chi_squared(self.ours_m, self.lichess_m)

    @property
    def inaccuracy_chi2(self) -> float:
        return chi_squared(self.ours_i, self.lichess_i)

    @property
    def weighted_chi2(self) -> float:
        return (
            WEIGHT_BLUNDER * self.blunder_chi2
            + WEIGHT_MISTAKE * self.mistake_chi2
            + WEIGHT_INACCURACY * self.inaccuracy_chi2
        )


@dataclasses.dataclass(frozen=True)
class QualityReport:
    """Aggregate alignment report across a batch of Lichess games."""

    checked: int
    compared: int
    unanalysed_on_lichess: int
    missing_on_lichess: int
    ours_counts: dict[str, int]
    lichess_counts: dict[str, int]
    exact: int
    adjacent: int
    two_tier: int
    only_ours: int
    only_lichess: int
    matrix: dict[tuple[Optional[str], Optional[str]], int]
    acc_mae: Optional[float]
    acc_pairs: int
    games: tuple[GameComparison, ...]
    phase_mae: Mapping[str, Optional[float]] = dataclasses.field(default_factory=dict)

    @property
    def both_flagged(self) -> int:
        return self.exact + self.adjacent + self.two_tier

    @property
    def total_flagged_union(self) -> int:
        return self.both_flagged + self.only_ours + self.only_lichess

    @property
    def exact_of_both_pct(self) -> Optional[float]:
        return (100.0 * self.exact / self.both_flagged) if self.both_flagged else None

    @property
    def within_one_tier_pct(self) -> Optional[float]:
        return (100.0 * (self.exact + self.adjacent) / self.both_flagged) if self.both_flagged else None

    @property
    def exact_of_union_pct(self) -> Optional[float]:
        return (100.0 * self.exact / self.total_flagged_union) if self.total_flagged_union else None

    @property
    def mean_weighted_chi2(self) -> Optional[float]:
        if not self.games:
            return None
        return statistics.mean(g.weighted_chi2 for g in self.games)

    @property
    def median_weighted_chi2(self) -> Optional[float]:
        if not self.games:
            return None
        return statistics.median(g.weighted_chi2 for g in self.games)

    @property
    def mean_weighted_chi2_parts(self) -> Optional[tuple[float, float, float]]:
        if not self.games:
            return None
        return (
            statistics.mean(WEIGHT_BLUNDER * g.blunder_chi2 for g in self.games),
            statistics.mean(WEIGHT_MISTAKE * g.mistake_chi2 for g in self.games),
            statistics.mean(WEIGHT_INACCURACY * g.inaccuracy_chi2 for g in self.games),
        )

    @property
    def exact_blunder_games(self) -> int:
        return sum(1 for g in self.games if g.ours_b == g.lichess_b)

    @property
    def games_over_1000(self) -> int:
        return sum(1 for g in self.games if g.weighted_chi2 > 1000.0)

    def top_disagreements(self, n: int = 5) -> list[GameComparison]:
        disagreeing = [g for g in self.games if g.move_diffs or g.weighted_chi2 > 0]
        disagreeing.sort(
            key=lambda g: (g.weighted_chi2, g.two_tier, len(g.move_diffs), g.adjacent),
            reverse=True,
        )
        return disagreeing[:n]


def _counts_from_moments(moments: Mapping[int, str]) -> tuple[int, int, int, int, int, int]:
    wi = wm = wb = bi = bm = bb = 0
    for ply, code in moments.items():
        white = ply % 2 == 1
        if code == "i":
            if white:
                wi += 1
            else:
                bi += 1
        elif code == "m":
            if white:
                wm += 1
            else:
                bm += 1
        elif code == "b":
            if white:
                wb += 1
            else:
                bb += 1
    return wi, wm, wb, bi, bm, bb


def parse_lichess_game_json(game: Mapping) -> Optional[LichessGameAnalysis]:
    """Extract Lichess's server analysis from one Lichess JSON/NDJSON game object.

    Returns None if Lichess has not server-analysed the game (`analysis` missing or empty).
    """
    entries = game.get("analysis")
    if not entries:
        return None
    game_id = str(game.get("id") or "").strip()
    moments: dict[int, str] = {}
    for ply, entry in enumerate(entries, start=1):
        if not isinstance(entry, Mapping):
            continue
        judgment = entry.get("judgment")
        if isinstance(judgment, Mapping):
            name = str(judgment.get("name") or "").strip().lower()
            code = _JUDGMENT_TO_CODE.get(name)
            if code:
                moments[ply] = code

    wi, wm, wb, bi, bm, bb = _counts_from_moments(moments)
    players = game.get("players") or {}
    w_ana = (players.get("white") or {}).get("analysis") or {}
    b_ana = (players.get("black") or {}).get("analysis") or {}

    if "inaccuracy" in w_ana and "mistake" in w_ana and "blunder" in w_ana:
        wi = int(w_ana["inaccuracy"])
        wm = int(w_ana["mistake"])
        wb = int(w_ana["blunder"])
    if "inaccuracy" in b_ana and "mistake" in b_ana and "blunder" in b_ana:
        bi = int(b_ana["inaccuracy"])
        bm = int(b_ana["mistake"])
        bb = int(b_ana["blunder"])

    w_acc = float(w_ana["accuracy"]) if w_ana.get("accuracy") is not None else None
    b_acc = float(b_ana["accuracy"]) if b_ana.get("accuracy") is not None else None
    w_ph = w_ana.get("phases") or {}
    b_ph = b_ana.get("phases") or {}
    _ph = lambda d, k: float(d[k]) if d.get(k) is not None else None

    return LichessGameAnalysis(
        game_id=game_id,
        moments=moments,
        white_inaccuracies=wi,
        white_mistakes=wm,
        white_blunders=wb,
        black_inaccuracies=bi,
        black_mistakes=bm,
        black_blunders=bb,
        white_accuracy=w_acc,
        black_accuracy=b_acc,
        white_acc_opening=_ph(w_ph, "opening"),
        white_acc_middle=_ph(w_ph, "middlegame"),
        white_acc_end=_ph(w_ph, "endgame"),
        black_acc_opening=_ph(b_ph, "opening"),
        black_acc_middle=_ph(b_ph, "middlegame"),
        black_acc_end=_ph(b_ph, "endgame"),
    )


def parse_lichess_literate_pgn(pgn_text: str, game_id: str = "") -> Optional[LichessGameAnalysis]:
    """Parse a Lichess `?literate=true` annotated PGN into a LichessGameAnalysis.

    Returns None if the PGN contains neither `[%eval ...]` annotations nor judgement NAGs/comments
    (i.e. Lichess has not analysed the game).
    """
    game = chess.pgn.read_game(io.StringIO(pgn_text))
    if game is None:
        return None
    if not game_id:
        site = game.headers.get("Site", "")
        if "lichess.org/" in site:
            game_id = site.rstrip("/").rsplit("/", 1)[-1]

    moments: dict[int, str] = {}
    has_eval = False
    ply = 0
    node = game
    while node.variations:
        node = node.variation(0)
        ply += 1
        comment = node.comment or ""
        if "[%eval " in comment:
            has_eval = True
        code = None
        for nag in node.nags:
            if nag in _NAG_TO_CODE:
                code = _NAG_TO_CODE[nag]
                break
        if code is None:
            match = _LITERATE_RE.search(comment)
            if match:
                code = _JUDGMENT_TO_CODE[match.group(1).lower()]
        if code:
            moments[ply] = code

    if not has_eval and not moments:
        return None

    wi, wm, wb, bi, bm, bb = _counts_from_moments(moments)
    return LichessGameAnalysis(
        game_id=game_id,
        moments=moments,
        white_inaccuracies=wi,
        white_mistakes=wm,
        white_blunders=wb,
        black_inaccuracies=bi,
        black_mistakes=bm,
        black_blunders=bb,
    )


def _ours_moments_map(row: Mapping) -> dict[int, str]:
    raw = row.get("moments")
    if not raw:
        return {}
    out: dict[int, str] = {}
    for m in analysis.moments_from_json(raw):
        code = _JUDGMENT_TO_CODE.get(m.verdict)
        if code:
            out[m.ply] = code
    return out


def compare_game(row: Mapping, lichess: LichessGameAnalysis) -> GameComparison:
    """Compare one `game_analysis` row (our worker) against Lichess's own analysis."""
    ours_map = _ours_moments_map(row)
    li_map = lichess.moments

    exact = adjacent = two_tier = only_ours = only_lichess = 0
    move_diffs: list[tuple[int, Optional[str], Optional[str]]] = []

    for ply in sorted(set(ours_map) | set(li_map)):
        o = ours_map.get(ply)
        l = li_map.get(ply)
        if o == l:
            exact += 1
        elif o is None:
            only_lichess += 1
            move_diffs.append((ply, None, l))
        elif l is None:
            only_ours += 1
            move_diffs.append((ply, o, None))
        else:
            gap = abs(_SEVERITY[o] - _SEVERITY[l])
            if gap == 1:
                adjacent += 1
            else:
                two_tier += 1
            move_diffs.append((ply, o, l))

    acc_diffs: list[float] = []
    if row.get("white_accuracy") is not None and lichess.white_accuracy is not None:
        acc_diffs.append(abs(float(row["white_accuracy"]) - lichess.white_accuracy))
    if row.get("black_accuracy") is not None and lichess.black_accuracy is not None:
        acc_diffs.append(abs(float(row["black_accuracy"]) - lichess.black_accuracy))

    phase_diffs: dict[str, tuple[float, ...]] = {}
    for phase in ("opening", "middle", "end"):
        pdiffs: list[float] = []
        for side in ("white", "black"):
            ov = row.get(f"{side}_acc_{phase}")
            lv = getattr(lichess, f"{side}_acc_{phase}", None)
            if ov is not None and lv is not None:
                pdiffs.append(abs(float(ov) - lv))
        phase_diffs[phase] = tuple(pdiffs)

    ours_i = int(row.get("white_inaccuracies") or 0) + int(row.get("black_inaccuracies") or 0)
    ours_m = int(row.get("white_mistakes") or 0) + int(row.get("black_mistakes") or 0)
    ours_b = int(row.get("white_blunders") or 0) + int(row.get("black_blunders") or 0)

    return GameComparison(
        game_id=str(row["game_id"]),
        perf=str(row.get("perf") or "blitz"),
        month=str(row.get("month") or ""),
        white_username=str(row.get("white_username") or ""),
        black_username=str(row.get("black_username") or ""),
        ours_i=ours_i,
        ours_m=ours_m,
        ours_b=ours_b,
        lichess_i=lichess.total_i,
        lichess_m=lichess.total_m,
        lichess_b=lichess.total_b,
        exact=exact,
        adjacent=adjacent,
        two_tier=two_tier,
        only_ours=only_ours,
        only_lichess=only_lichess,
        acc_diffs=tuple(acc_diffs),
        move_diffs=tuple(move_diffs),
        phase_diffs=phase_diffs,
    )


def aggregate_comparisons(
    rows: Iterable[Mapping],
    lichess_by_id: Mapping[str, Optional[LichessGameAnalysis]],
) -> QualityReport:
    """Build an aggregate QualityReport from our `game_analysis` rows and fetched Lichess analyses.

    `lichess_by_id` maps `game_id -> LichessGameAnalysis` if Lichess had analysis, `game_id -> None` if
    Lichess returned the game without server analysis, or omits `game_id` if Lichess did not return it.
    """
    rows = list(rows)
    ours_counts = {"i": 0, "m": 0, "b": 0}
    lichess_counts = {"i": 0, "m": 0, "b": 0}
    matrix: Counter[tuple[Optional[str], Optional[str]]] = Counter()
    exact = adjacent = two_tier = only_ours = only_lichess = 0
    unanalysed = missing = 0
    acc_diffs: list[float] = []
    phase_all: dict[str, list[float]] = {"opening": [], "middle": [], "end": []}
    compared_games: list[GameComparison] = []

    for row in rows:
        gid = str(row["game_id"])
        if gid not in lichess_by_id:
            missing += 1
            continue
        li = lichess_by_id[gid]
        if li is None:
            unanalysed += 1
            continue

        comp = compare_game(row, li)
        compared_games.append(comp)
        ours_counts["i"] += comp.ours_i
        ours_counts["m"] += comp.ours_m
        ours_counts["b"] += comp.ours_b
        lichess_counts["i"] += comp.lichess_i
        lichess_counts["m"] += comp.lichess_m
        lichess_counts["b"] += comp.lichess_b
        exact += comp.exact
        adjacent += comp.adjacent
        two_tier += comp.two_tier
        only_ours += comp.only_ours
        only_lichess += comp.only_lichess
        acc_diffs.extend(comp.acc_diffs)
        for ph in ("opening", "middle", "end"):
            phase_all[ph].extend(comp.phase_diffs.get(ph, ()))

        ours_map = _ours_moments_map(row)
        for ply in set(ours_map) | set(li.moments):
            matrix[(ours_map.get(ply), li.moments.get(ply))] += 1

    acc_mae = (sum(acc_diffs) / len(acc_diffs)) if acc_diffs else None
    phase_mae = {
        ph: (sum(vals) / len(vals)) if vals else None
        for ph, vals in phase_all.items()
    }
    return QualityReport(
        checked=len(rows),
        compared=len(compared_games),
        unanalysed_on_lichess=unanalysed,
        missing_on_lichess=missing,
        ours_counts=ours_counts,
        lichess_counts=lichess_counts,
        exact=exact,
        adjacent=adjacent,
        two_tier=two_tier,
        only_ours=only_ours,
        only_lichess=only_lichess,
        matrix=dict(matrix),
        acc_mae=acc_mae,
        acc_pairs=len(acc_diffs),
        games=tuple(compared_games),
        phase_mae=phase_mae,
    )


def load_analysed_lichess_games(
    *,
    month: Optional[str] = None,
    perf: Optional[str] = None,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> list[dict]:
    """Load our `done` Lichess `game_analysis` rows (newest first). Never holds a write lock."""
    clauses = ["site = 'lichess'", "status = 'done'"]
    params: list = []
    if month:
        clauses.append("month = ?")
        params.append(month)
    if perf:
        clauses.append("perf = ?")
        params.append(perf)
    sql = (
        "SELECT game_id, perf, month, white_username, black_username, "
        "white_accuracy, black_accuracy, "
        "white_acc_opening, black_acc_opening, "
        "white_acc_middle, black_acc_middle, "
        "white_acc_end, black_acc_end, "
        "white_inaccuracies, black_inaccuracies, "
        "white_mistakes, black_mistakes, "
        "white_blunders, black_blunders, moments "
        f"FROM game_analysis WHERE {' AND '.join(clauses)} "
        "ORDER BY ended_at DESC LIMIT ?"
    )
    params.append(max(1, int(limit)))

    if db_path:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(sql, params).fetchall()]
        finally:
            con.close()

    with store.transaction() as con:
        return [dict(r) for r in con.execute(sql, params).fetchall()]


async def fetch_lichess_analyses(
    session: aiohttp.ClientSession,
    game_ids: Iterable[str],
) -> dict[str, Optional[LichessGameAnalysis]]:
    """Batch-fetch Lichess server analyses for `game_ids` via `POST /api/games/export/_ids`.

    Returns `{game_id: LichessGameAnalysis | None}` for every game returned by Lichess (`None` when
    Lichess has no server analysis for that game). Respects Lichess's export rate-limit slot.
    """
    ids = [str(g).strip() for g in game_ids if str(g).strip()]
    results: dict[str, Optional[LichessGameAnalysis]] = {}
    headers = {
        "User-Agent": sources.USER_AGENT,
        "Accept": "application/x-ndjson",
        "Content-Type": "text/plain",
    }
    if sources.LICHESS_TOKEN:
        headers["Authorization"] = f"Bearer {sources.LICHESS_TOKEN}"
    params = {
        "evals": "true",
        "accuracy": "true",
        "division": "true",
        "clocks": "false",
        "pgnInJson": "false",
        "opening": "false",
    }

    for i in range(0, len(ids), LICHESS_BATCH_MAX):
        chunk = ids[i : i + LICHESS_BATCH_MAX]
        body = ",".join(chunk)
        async with sources._lichess_export_slot():
            async with session.post(
                LICHESS_BATCH_URL,
                params=params,
                data=body,
                headers=headers,
                timeout=sources.REQUEST_TIMEOUT,
            ) as resp:
                text = await resp.text()
                if resp.status == 429:
                    raise sources.SourceError("Lichess rate-limited the batch export (HTTP 429); try again shortly.")
                if resp.status >= 400:
                    raise sources.SourceError(f"Lichess batch export returned HTTP {resp.status}.")

        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            gid = str(obj.get("id") or "").strip()
            if gid:
                results[gid] = parse_lichess_game_json(obj)

    return results


async def run_quality_check(
    session: aiohttp.ClientSession,
    *,
    month: Optional[str] = None,
    perf: Optional[str] = None,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> QualityReport:
    """Load our analysed Lichess games, fetch Lichess's own analysis, and return the QualityReport."""
    rows = await asyncio.to_thread(
        load_analysed_lichess_games, month=month, perf=perf, limit=limit, db_path=db_path
    )
    if not rows:
        return aggregate_comparisons([], {})
    lichess_by_id = await fetch_lichess_analyses(session, (r["game_id"] for r in rows))
    return aggregate_comparisons(rows, lichess_by_id)


def _fmt_ply(ply: int) -> str:
    move_no = (ply + 1) // 2
    side = "w" if ply % 2 == 1 else "b"
    return f"{move_no}{side}"


def _fmt_diff(diff: tuple[int, Optional[str], Optional[str]]) -> str:
    ply, o, l = diff
    return f"{_fmt_ply(ply)}:{o or '-'}->{l or '-'}"


def format_report(
    report: QualityReport,
    *,
    label: str = "",
    top_games: int = 3,
    max_chars: Optional[int] = 1900,
) -> str:
    """Format a QualityReport for Discord DM (with `max_chars`) or CLI (`max_chars=None`)."""
    heading = f"**Analysis quality vs Lichess{f' ({label})' if label else ''}**"
    if report.checked == 0:
        return f"{heading}\nNo analysed Lichess games found for that selection."
    if report.compared == 0:
        return (
            f"{heading}\n"
            f"Checked {report.checked} Lichess games, but none had Lichess server analysis "
            f"({report.unanalysed_on_lichess} unanalysed on Lichess, {report.missing_on_lichess} not returned)."
        )

    oc, lc = report.ours_counts, report.lichess_counts
    lines = [
        heading,
        (
            f"Games: **{report.compared}** compared of {report.checked} checked "
            f"({report.unanalysed_on_lichess} unanalysed on Lichess"
            + (f", {report.missing_on_lichess} missing" if report.missing_on_lichess else "")
            + ")"
        ),
        (
            f"Overall counts (i/m/b): ours **{oc['i']}/{oc['m']}/{oc['b']}** vs "
            f"Lichess **{lc['i']}/{lc['m']}/{lc['b']}** "
            f"(diff {oc['i'] - lc['i']:+d}/{oc['m'] - lc['m']:+d}/{oc['b'] - lc['b']:+d})"
        ),
    ]
    if report.acc_mae is not None:
        ph_parts = []
        for key, label_ph in (("opening", "open"), ("middle", "mid"), ("end", "end")):
            val = report.phase_mae.get(key)
            if val is not None:
                ph_parts.append(f"{label_ph} {val:.2f}")
        ph_suffix = f" ({', '.join(ph_parts)})" if ph_parts else ""
        lines.append(f"Accuracy MAE: **{report.acc_mae:.2f} pp** across {report.acc_pairs} player-sides{ph_suffix}")

    if report.mean_weighted_chi2 is not None and report.mean_weighted_chi2_parts is not None:
        mb, mm, mi = report.mean_weighted_chi2_parts
        b_pct = 100.0 * report.exact_blunder_games / report.compared
        over_pct = 100.0 * report.games_over_1000 / report.compared
        lines.append(
            f"Weighted χ² (B×1000/M×100/I×10): mean **{report.mean_weighted_chi2:.1f}** "
            f"(median {report.median_weighted_chi2:.1f}; B={mb:.1f}, M={mm:.1f}, I={mi:.1f}) · "
            f"exact blunders {report.exact_blunder_games}/{report.compared} ({b_pct:.0f}%) · "
            f">1000: {report.games_over_1000}/{report.compared} ({over_pct:.1f}%)"
        )

    if report.total_flagged_union == 0:
        lines.append("Flagged moves: 0 flagged by either side (100% agreement).")
    else:
        if report.both_flagged:
            lines.append(
                f"Moves flagged by both ({report.both_flagged}): "
                f"**{report.exact_of_both_pct:.1f}%** exact ({report.exact}), "
                f"**{report.within_one_tier_pct:.1f}%** within 1 tier "
                f"({report.adjacent} adjacent, {report.two_tier} 2-tier)"
            )
        lines.append(
            f"All flagged moves ({report.total_flagged_union}): "
            f"{report.exact} exact ({report.exact_of_union_pct:.1f}%), "
            f"{report.adjacent} adjacent, {report.two_tier} 2-tier, "
            f"{report.only_ours} ours-only, {report.only_lichess} Lichess-only"
        )
        # Compact breakdown of the key severity shifts (e.g. b->m, m->b, m->i, i->m)
        shifts = []
        for o in CODES:
            for l in CODES:
                if o != l and report.matrix.get((o, l), 0):
                    shifts.append(f"{o}->{l}: {report.matrix[(o, l)]}")
        if shifts:
            lines.append("Severity shifts (ours->Lichess): " + ", ".join(shifts))

    top = report.top_disagreements(top_games)
    if top:
        lines.append("Biggest disagreements:")
        for g in top:
            sample = ", ".join(_fmt_diff(d) for d in g.move_diffs[:5])
            more = f" +{len(g.move_diffs) - 5} more" if len(g.move_diffs) > 5 else ""
            lines.append(
                f"- <https://lichess.org/{g.game_id}> "
                f"(χ²={g.weighted_chi2:.0f}; ours {g.ours_i}/{g.ours_m}/{g.ours_b} vs li {g.lichess_i}/{g.lichess_m}/{g.lichess_b}"
                f"{'; ' + sample + more if sample else ''})"
            )

    text = "\n".join(lines)
    if max_chars is not None and len(text) > max_chars:
        text = text[: max_chars - 3].rstrip() + "..."
    return text


async def _cli_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Compare our Stockfish worker analysis against Lichess's own.")
    parser.add_argument("--db", default=None, help="Path to playmoreblitz.db (default: store.DB_PATH)")
    parser.add_argument("--month", default=None, help="Filter by UTC month YYYY-MM")
    parser.add_argument("--perf", default=None, choices=("blitz", "rapid", "classical"), help="Filter by perf")
    parser.add_argument("--limit", type=int, default=100, help="Max recent analysed Lichess games to check (default 100)")
    parser.add_argument("--top", type=int, default=10, help="Number of biggest disagreement games to list (default 10)")
    args = parser.parse_args(argv)

    parts = [p for p in (args.perf, args.month) if p]
    label = " · ".join(parts) if parts else f"latest {args.limit}"
    async with aiohttp.ClientSession() as session:
        report = await run_quality_check(
            session, month=args.month, perf=args.perf, limit=args.limit, db_path=args.db
        )
    print(format_report(report, label=label, top_games=args.top, max_chars=None))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_cli_main(sys.argv[1:])))

"""How game analysis is shown in Discord: the panel for one game, the analysis part of !mystats, and the admin's
picture of the queue. Pure functions: they take the rows analysis_reports and analysis_queue produce and return text.
"""

from datetime import datetime, timedelta, timezone

import analysis
import game_records
import render
from openings import opening_family

# The engine's own figures are estimates, not the site's; say so wherever they are shown.
ANALYSIS_TITLE = "**Analysis** (the bot's own, by Stockfish)"


def time_control_label(time_control):
    """"300+5" as "5+5" and "90+1" as "1.5+1"; anything unexpected as it came."""
    try:
        initial, increment = time_control.split("+")
        return f"{int(initial) / 60:g}+{int(increment)}"
    except (AttributeError, ValueError):
        return time_control or ""


def _acc(value):
    return "-" if value is None else f"{int(value + 0.5)}%"


def _count(value):
    return "-" if value is None else str(value)


def _change(value):
    return "-" if value is None else render._signed(value)


def _outcome(row, colour):
    if row["result"] == "draw":
        return "drew"
    return "won" if row["result"] == colour else "lost"


def _table(header, rows):
    """A two-column panel: a label, then one column for each side."""
    label_width = max(len(label) for label, _, _ in rows)
    widths = [max(len(header[i]), *(len(row[i + 1]) for row in rows)) for i in range(2)]
    lines = [f"{'':<{label_width}}  {header[0]:<{widths[0]}}  {header[1]:<{widths[1]}}"]
    lines += [f"{label:<{label_width}}  {a:<{widths[0]}}  {b:<{widths[1]}}" for label, a, b in rows]
    return "\n".join(line.rstrip() for line in lines)


def render_lastgame(username, site, row, waiting=0):
    """The panel for one analysed game (a row of analysis_reports.player_games) from `username`'s side."""
    mine = row["side"]
    theirs = "black" if mine == "white" else "white"

    def both(key, fmt):
        return fmt(row[f"{mine}_{key}"]), fmt(row[f"{theirs}_{key}"])

    rows = [
        ("Result", _outcome(row, mine), _outcome(row, theirs)),
        ("Rating change", _change(row[f"{mine}_rating_change"]), _change(row[f"{theirs}_rating_change"])),
        ("Inaccuracies", *both("inaccuracies", _count)),
        ("Mistakes", *both("mistakes", _count)),
        ("Blunders", *both("blunders", _count)),
        ("Avg centipawn loss", *both("acpl", _count)),
        ("Accuracy", *both("accuracy", _acc)),
        ("  Opening", *both("acc_opening", _acc)),
        ("  Middlegame", *both("acc_middle", _acc)),
        ("  Endgame", *both("acc_end", _acc)),
    ]
    header = (f"{render._name(row[f'{mine}_username'])} ({mine[0].upper()})", f"{render._name(row[f'{theirs}_username'])} ({theirs[0].upper()})")

    when = datetime.fromtimestamp(row["ended_at"], timezone.utc)
    title = [f"`{username}`", render.SITE_NAMES.get(site, site), f"{when.day} {when:%b %Y}", time_control_label(row["time_control"])]
    if row["opening_site"]:
        family = opening_family(row["opening_site"])
        title.append(f"{family} ({row['eco_site']})" if row["eco_site"] else family)
    lines = [" · ".join(t for t in title if t), f"<{game_records.game_url(site, row['game_id'])}>", f"```\n{_table(header, rows)}\n```"]

    lines.append(f"Analysed by {row['engine']} at {row['nodes']:,} nodes a position: the bot's own estimate, not the site's.")
    figures = row[f"site_{mine}_accuracy"], row[f"site_{theirs}_accuracy"]
    if any(f is not None for f in figures):
        note = " (a different method, so the two won't match)" if site == "chess.com" else ""
        lines.append(f"{render.SITE_NAMES.get(site, site)}'s own accuracy: {_acc(figures[0])} / {_acc(figures[1])}{note}")
    if waiting:
        lines.append(f"{waiting} more of {username}'s games {'is' if waiting == 1 else 'are'} waiting to be analysed.")
    return "\n".join(lines)


def analysis_block(s):
    """The lines of the analysis part of !mystats, from an analysis_reports.MonthSummary."""
    other = []
    for count, words in ((s.waiting, "waiting"), (s.skipped, "skipped"), (s.over_limit, "over the monthly limit"), (s.failed, "failed")):
        if count:
            other.append(f"{count} {words}")
    lines = [f"Analysed {s.analysed} of {s.total} games" + (f" ({', '.join(other)})" if other else "")]
    if s.analysed:
        lines.append(f"Accuracy {_acc(s.accuracy)}   Opening {_acc(s.opening)}   Middlegame {_acc(s.middlegame)}   "
                     f"Endgame {_acc(s.endgame)}   Avg centipawn loss {'-' if s.acpl is None else round(s.acpl)}")
        lines.append(f"Per game: {s.inaccuracies:.1f} inaccuracies   {s.mistakes:.1f} mistakes   {s.blunders:.1f} blunders")
    return "\n".join(lines)


def mystats_part(summary):
    """The analysis part of !mystats as a message part, or None if the player has no games in the queue."""
    if summary is None or not summary.total:
        return None
    return f"{ANALYSIS_TITLE}\n```\n{analysis_block(summary)}\n```"


def duration(seconds):
    """A length of time in words, for "last asked for work ... ago" and "waiting ...": "under a minute", "14 min", "2 h 10 min"."""
    if seconds < 60:
        return "under a minute"
    return render.age(timedelta(seconds=seconds)).removesuffix(" ago")


STALE_WORKER_SECONDS = 15 * 60


def render_queue_status(status, enabled):
    """The admin's picture of the queue, from analysis_queue.status()."""
    counts = status["counts"]
    waiting, low = counts["pending"], status["low_priority_pending"]
    lines = [
        f"Waiting         {waiting:>6,}" + (f"   ({low:,} low priority)" if low else ""),
        f"Being analysed  {counts['claimed']:>6,}",
        f"Done            {counts['done']:>6,}",
        f"Skipped         {counts['skipped']:>6,}" + (f"   ({status['over_limit']:,} over the monthly limit)" if status["over_limit"] else ""),
        f"Failed          {counts['failed']:>6,}",
    ]
    if status.get("older_method"):
        lines.append(f"Waiting to be redone with the newer method: {status['older_method']:,}")
    if status["oldest_pending_seconds"] is not None:
        lines.append(f"Oldest waiting game: {duration(status['oldest_pending_seconds'])}")
    for name, seconds in status["workers"]:
        lines.append(f"Worker {name}: last asked for work {duration(seconds)} ago")
    text = "**Analysis queue**\n```\n" + "\n".join(lines) + "\n```"
    if not enabled:
        text += "\nAnalysis is switched off (`ANALYSIS_ENABLED`), so no new games are being queued."
    if waiting or counts["claimed"]:
        if not status["workers"]:
            text += "\n⚠ Games are waiting but no worker has ever asked for work."
        elif status["workers"][0][1] > STALE_WORKER_SECONDS:
            text += f"\n⚠ The worker last asked for work {duration(status['workers'][0][1])} ago."
    return text


STALE_COUNTING_SECONDS = 3 * 3600  # games waiting and no counts delivered for this long: say so


def render_counting_status(status):
    """The blunder map's counting queue for !analysisq, from blundermap_build.counting_status(); "" when there is none.
    The counting machines work outside the bot, so this is the bot's only view of them."""
    if status is None:
        return ""
    c = status["counts"]
    being = ", ".join(f"{machine} {n}" for machine, n in status["taken_by"])
    lines = [
        f"Waiting         {c['waiting']:>6,}",
        f"Being counted   {c['taken']:>6,}" + (f"   ({being})" if being else ""),
        f"Counted         {c['counted']:>6,}",
        f"Failed          {c['failed']:>6,}",
    ]
    if status["oldest_waiting_seconds"] is not None:
        lines.append(f"Oldest waiting game: analysed {duration(status['oldest_waiting_seconds'])} ago")
    for machine, seconds, n in status["last"]:
        lines.append(f"Counter {machine}: last sent counts {duration(seconds)} ago ({n} games)")
    text = "**Blunder map counting**\n```\n" + "\n".join(lines) + "\n```"
    newest = min((s for _, s, _ in status["last"]), default=None)
    if c["waiting"] or c["taken"]:
        if newest is None:
            text += "\n⚠ Games are waiting but no counting machine has sent any counts yet."
        elif newest > STALE_COUNTING_SECONDS:
            text += f"\n⚠ No counts have come in for {duration(newest)}."
    return text


def _when(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def render_gamestate(row):
    """Everything stored for one game (a game_analysis row as a dict, from obit.game_row), for an admin checking on
    it directly with !gamestate - the raw record, not a player-facing view like render_lastgame/render_obit."""
    ended = datetime.fromtimestamp(row["ended_at"], timezone.utc)
    lines = [
        f"`{row['site']}` `{row['game_id']}` - <{game_records.game_url(row['site'], row['game_id'])}>",
        f"{ended.day} {ended:%b %Y %H:%M} UTC, {time_control_label(row['time_control'])}, month {row['month']}",
        f"White {row['white_username']} ({_count(row['white_rating'])}, {_change(row['white_rating_change'])}) vs "
        f"Black {row['black_username']} ({_count(row['black_rating'])}, {_change(row['black_rating_change'])})",
        f"Result: {row['result']}" + (f" by {row['ending']}" if row["ending"] else ""),
        "",
        f"Status: {row['status']}" + (f" ({row['skip_reason']})" if row["skip_reason"] else "") +
        f" · priority {row['priority']} · attempts {row['attempts']}",
        f"Queued {_when(row['queued_at'])}" + (f" · claimed by `{row['claimed_by']}` at {_when(row['claimed_at'])}" if row["claimed_by"] else ""),
    ]
    if row["last_error"]:
        lines.append(f"Last error: {row['last_error']}")
    if row["analysed_at"] is None:
        lines.append("Not analysed yet.")
        return "\n".join(lines)
    lines.append(f"Analysed {_when(row['analysed_at'])} by {row['engine']} at {row['nodes']:,} nodes a position, method v{row['method_version']}, "
                 f"{row['plies']} plies (middlegame from ply {row['middle_ply']}, endgame from "
                 f"{row['end_ply'] if row['end_ply'] is not None else 'never'}), eval after 10 moves {row['eval_ply20']}")
    header = (f"{render._name(row['white_username'])} (W)", f"{render._name(row['black_username'])} (B)")
    table_rows = [
        ("Accuracy", _acc(row["white_accuracy"]), _acc(row["black_accuracy"])),
        ("  Opening", _acc(row["white_acc_opening"]), _acc(row["black_acc_opening"])),
        ("  Middlegame", _acc(row["white_acc_middle"]), _acc(row["black_acc_middle"])),
        ("  Endgame", _acc(row["white_acc_end"]), _acc(row["black_acc_end"])),
        ("Inaccuracies", _count(row["white_inaccuracies"]), _count(row["black_inaccuracies"])),
        ("Mistakes", _count(row["white_mistakes"]), _count(row["black_mistakes"])),
        ("Blunders", _count(row["white_blunders"]), _count(row["black_blunders"])),
        ("ACPL", _count(row["white_acpl"]), _count(row["black_acpl"])),
    ]
    lines.append(f"```\n{_table(header, table_rows)}\n```")
    lines.append(f"Evals: {'yes' if row['evals'] else 'no'} ({len(row['evals'] or b'')} bytes) · "
                 f"Clocks: {'yes' if row['clocks'] else 'no'} ({len(row['clocks'] or b'')} bytes)")
    moments = analysis.moments_from_json(row["moments"]) if row["moments"] else ()
    if not moments:
        lines.append("Moments: none flagged.")
    else:
        lines.append(f"Moments ({len(moments)}), game order - each is the move that lost the points, not the position shown at the link:")
        for m in sorted(moments, key=lambda m: m.ply):  # game order, not worst-first, for checking against a claimed move number
            side = "White" if m.ply % 2 else "Black"
            text = f"  {render.move_label(m.ply)} {side} {m.verdict}, -{m.lost:.1f}%"
            if row["site"] == "lichess":  # Chess.com's link doesn't reliably open at a move
                text += f"  <{game_records.game_url(row['site'], row['game_id'], m.ply - 1)}>"
            lines.append(text)
    return "\n".join(lines)


def render_best_games(month, threshold, games, *, start_threshold=90, min_plies=40):
    """Admin DM summary of the highest-accuracy non-timeout wins in `month`."""
    min_moves = min_plies // 2
    title = f"**{render.month_title(month)} best games** (wins, ≥{min_moves} moves, timeouts excluded)"
    if threshold is None or not games:
        return f"{title}\nNo qualifying analysed wins found (≥{min_moves} moves, timeouts excluded)."

    if threshold < start_threshold:
        note = f"No games at {start_threshold}%+/{start_threshold}%+ — expanded down to **{threshold}%+ / {threshold}%+**."
    else:
        note = f"Both sides ≥ **{threshold}%**."

    lines = [title, note]
    for i, g in enumerate(games, 1):
        moves = (g["plies"] + 1) // 2
        ending = f", {g['ending']}" if g["ending"] else ""
        url = game_records.game_url(g["site"], g["game_id"])
        lines.append(
            f"{i}. **{render._name(g['player'])}** vs {render._name(g['opponent'])} "
            f"({moves} moves{ending}) — **{g['player_acc']:.1f}%** vs **{g['opp_acc']:.1f}%** — <{url}>"
        )
    return "\n".join(lines)

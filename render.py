"""Turn stored results into Discord messages. Pure functions: no network, no Discord.

Tables are fixed-width text inside code blocks, which is the only way to line
columns up in Discord, split so no message goes over the length limit.
"""

from datetime import datetime, timedelta, timezone

import settings

MAX_MESSAGE = 1900  # Discord's limit is 2000; leave room for the code fences.
MAX_NAME = 20  # longer names are cut with an ellipsis so one long name can't widen every row
MAX_DISCORD = 14  # compact Discord display name column when SHOW_DISCORD_NAME is on
SITE_CODES = {"chess.com": "CC", "lichess": "LI"}


def age(delta):
    """A short, human "how long ago"."""
    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes} min ago" if minutes else f"{hours} h ago"
    days = hours // 24
    return f"{days} day{'s' if days != 1 else ''} ago"


def month_title(month):
    return datetime.strptime(month, "%Y-%m").strftime("%B %Y")


def _name(username):
    return username if len(username) <= MAX_NAME else username[: MAX_NAME - 1] + "…"


def _discord(name):
    if not name:
        return "-"
    return name if len(name) <= MAX_DISCORD else name[: MAX_DISCORD - 1] + "…"


def _flag(row):
    """"!" if the latest refresh failed, "?" if nothing has been counted yet."""
    if row.refresh_error:
        return "!"
    if not row.has_row or row.refreshed_at is None:
        return "?"
    return " "


def _counted(row):
    return row.has_row and row.refreshed_at is not None


def _gain(row):
    if not _counted(row):
        return "-"
    gain = row.end_rating - row.start_rating
    return f"+{gain}" if gain > 0 else str(gain)


def _challenge(row, target):
    if not row.in_100gob:
        return ""
    return "100GOB ✅" if row.games >= target else f"100GOB {row.games}/{target}"


def _sort_key(row):
    return (-row.games, row.username.lower())


def _last_refreshed(rows):
    """The oldest successful refresh across the table: how stale the numbers might be."""
    stamps = [datetime.fromisoformat(r.refreshed_at) for r in rows if r.refreshed_at]
    return min(stamps) if stamps else None


def _next_month_title(month):
    start = datetime.strptime(month, "%Y-%m")
    following = datetime(start.year + (start.month == 12), start.month % 12 + 1, 1)
    return following.strftime("%B %Y")


def render_results(rows, month, now, target, signups=(), final=False):
    """The `!results` table for a month as a list of messages, ready to send in order.

    Everyone registered is shown, most games first. A ! before a name means its
    latest refresh failed (the reason is listed underneath); a ? means nothing has
    been counted for it yet. `signups` are the players already signed up for the
    month after this one, listed under the table. With `final` it is the closed
    month's table: titled "final", with "Final results" in place of how fresh it is.
    """
    if settings.HIDE_ZERO_GAMES:
        rows = [r for r in rows if r.games > 0]
    rows = sorted(rows, key=_sort_key)
    perf_label = f" {settings.PERF.capitalize()}" if settings.PERF != "blitz" else ""
    title = f"**{month_title(month)}{perf_label} {'final' if final else 'so far'}**"
    if not rows:
        if settings.HIDE_ZERO_GAMES:
            return [f"{title}\nNo {settings.PERF} games played yet."]
        return [f"{title}\nNobody is registered yet. Use `!add <username> <site>`."]

    show_discord = settings.SHOW_DISCORD_NAME
    show_challenge = target > 0
    name_w = max(len("Player"), *(len(_name(r.username)) for r in rows))
    discords = [_discord(r.discord_name) for r in rows] if show_discord else []
    discord_w = max(len("Discord"), *map(len, discords)) if show_discord else 0
    games = [str(r.games) if _counted(r) else "-" for r in rows]
    record = [f"{r.wins}-{r.draws}-{r.losses}" if _counted(r) else "-" for r in rows]
    ratings = [str(r.end_rating) if _counted(r) else "-" for r in rows]
    gains = [_gain(r) for r in rows]
    games_w = max(len("Gm"), *map(len, games))
    record_w = max(len("W-D-L"), *map(len, record))
    rating_w = max(len("Rating"), *map(len, ratings))
    gain_w = max(len("Gain"), *map(len, gains))
    rank_w = len(str(len(rows)))

    disc_hdr = f"  {'Discord':<{discord_w}}" if show_discord else ""
    chal_hdr = "  Challenge" if show_challenge else ""
    header = (
        f"  {'#':>{rank_w}}  {'Player':<{name_w}}{disc_hdr}  Site  {'Gm':>{games_w}}  {'W-D-L':>{record_w}}  {'Rating':>{rating_w}}  {'Gain':>{gain_w}}{chal_hdr}"
    )
    rule = "-" * len(header)
    lines = []
    for i, row in enumerate(rows):
        disc_col = f"  {discords[i]:<{discord_w}}" if show_discord else ""
        chal_col = f"  {_challenge(row, target)}" if show_challenge else ""
        lines.append(
            f"{_flag(row)} {i + 1:>{rank_w}}  {_name(row.username):<{name_w}}{disc_col}  {SITE_CODES.get(row.site, row.site):<4}"
            f"  {games[i]:>{games_w}}  {record[i]:>{record_w}}  {ratings[i]:>{rating_w}}  {gains[i]:>{gain_w}}{chal_col}".rstrip()
        )

    footer = _footer(rows, now, final)
    if signups and show_challenge:
        footer += _signup_lines(_next_month_title(month), signups)
    return _split(title, header, rule, lines, footer)


def render_top_gainers(rows, month, min_games=None, limit=3, final=False):
    """The top `limit` rating gainers for a month (or 4-digit year YTD) among players with strictly more than `min_games` games."""
    if min_games is None:
        min_games = settings.MIN_GAINER_GAMES
    perf_tag = f" {settings.PERF.capitalize()}" if settings.PERF != "blitz" else ""
    if len(month) == 4 and month.isdigit():
        label = f"{month}{perf_tag} year-to-date"
    else:
        suffix = " (final)" if final else ""
        label = f"{month_title(month)}{perf_tag}{suffix}"
    title = f"**{label} top rating gainers** (>{min_games} games)"
    eligible = [
        r for r in rows
        if _counted(r) and r.games > min_games and r.start_rating is not None and r.end_rating is not None
    ]
    if not eligible:
        return f"{title}\nNobody has played more than {min_games} games yet."

    eligible.sort(key=lambda r: (-(r.end_rating - r.start_rating), -r.games, r.username.lower()))
    top = eligible[:limit]

    name_w = max(len("Player"), *(len(_name(r.username)) for r in top))
    games = [str(r.games) for r in top]
    ratings = [f"{r.start_rating} -> {r.end_rating}" for r in top]
    gains = [_gain(r) for r in top]
    games_w = max(len("Gm"), *map(len, games))
    rating_w = max(len("Rating"), *map(len, ratings))
    gain_w = max(len("Gain"), *map(len, gains))

    header = f"#  {'Player':<{name_w}}  Site  {'Gm':>{games_w}}  {'Rating':<{rating_w}}  {'Gain':>{gain_w}}"
    rule = "-" * len(header)
    lines = [
        f"{i + 1}  {_name(r.username):<{name_w}}  {SITE_CODES.get(r.site, r.site):<4}"
        f"  {games[i]:>{games_w}}  {ratings[i]:<{rating_w}}  {gains[i]:>{gain_w}}"
        for i, r in enumerate(top)
    ]
    body = "\n".join([header, rule, *lines])
    return f"{title}\n```\n{body}\n```\nCC = Chess.com, LI = Lichess"


def format_duration(seconds):
    """Format seconds as `Xh Ym Zs` (or `-` when 0)."""
    total = int(round(seconds or 0))
    if total <= 0:
        return "-"
    h, rem = divmod(total, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m {sec:02d}s"
    if m:
        return f"{m}m {sec:02d}s"
    return f"{sec}s"


def render_registrations(rows, play_times, grand_total_secs, period):
    """Unified roster across Blitz (B), Rapid (R), and Classical (C), grouped 1 row per Discord member
    and sorted by total playing time descending."""
    if period == "all":
        label = "All time"
    elif len(period) == 4 and period.isdigit():
        label = f"{period} YTD"
    else:
        label = month_title(period)
    if not rows:
        return [f"**Registered members — {label}** (0 members)\nNo registered accounts yet."]

    by_member = {}
    for r in rows:
        key = r.get("added_by")
        if key is None:
            key = (r["site"], r["username"].lower())
        secs = play_times.get((r["site"], r["username"].lower()), 0.0)
        entry = by_member.get(key)
        if entry is None:
            entry = {
                "member": r.get("discord_name") or r["username"],
                "sites": {r["site"]},
                "blitz": r["blitz"],
                "rapid": r["rapid"],
                "classical": r["classical"],
                "secs": secs,
            }
            by_member[key] = entry
        else:
            if not entry["member"] and r.get("discord_name"):
                entry["member"] = r["discord_name"]
            entry["sites"].add(r["site"])
            entry["blitz"] += r["blitz"]
            entry["rapid"] += r["rapid"]
            entry["classical"] += r["classical"]
            entry["secs"] += secs

    enriched = []
    for entry in by_member.values():
        tot_g = entry["blitz"] + entry["rapid"] + entry["classical"]
        sites_label = "CC+LI" if len(entry["sites"]) > 1 else SITE_CODES.get(next(iter(entry["sites"])), "?")
        enriched.append({**entry, "tot_g": tot_g, "sites_label": sites_label})
    enriched.sort(key=lambda x: (-x["secs"], -x["tot_g"], x["member"].lower()))

    title = f"**Registered members — {label}** ({len(enriched)} members, {len(rows)} accounts)"
    rank_w = max(1, len(str(len(enriched))))
    mem_vals = [_name(x["member"])[:16] for x in enriched]
    site_vals = [x["sites_label"] for x in enriched]
    b_vals = [str(x["blitz"]) for x in enriched]
    r_vals = [str(x["rapid"]) for x in enriched]
    c_vals = [str(x["classical"]) for x in enriched]
    t_vals = [format_duration(x["secs"]) for x in enriched]

    tot_b = str(sum(x["blitz"] for x in enriched))
    tot_r = str(sum(x["rapid"] for x in enriched))
    tot_c = str(sum(x["classical"] for x in enriched))
    tot_t = format_duration(grand_total_secs)

    mem_w = max(len("Member"), len("TOTAL"), *map(len, mem_vals))
    site_w = max(len("Sites"), *map(len, site_vals))
    b_w = max(1, len(tot_b), *map(len, b_vals))
    r_w = max(1, len(tot_r), *map(len, r_vals))
    c_w = max(1, len(tot_c), *map(len, c_vals))
    t_w = max(len("Time"), len(tot_t), *map(len, t_vals))

    header = (
        f"{'#':>{rank_w}}  {'Member':<{mem_w}}  {'Sites':<{site_w}}"
        f"  {'B':>{b_w}}  {'R':>{r_w}}  {'C':>{c_w}}  {'Time':>{t_w}}"
    )
    rule = "-" * len(header)
    lines = [
        f"{i + 1:>{rank_w}}  {mem_vals[i]:<{mem_w}}  {site_vals[i]:<{site_w}}"
        f"  {b_vals[i]:>{b_w}}  {r_vals[i]:>{r_w}}  {c_vals[i]:>{c_w}}  {t_vals[i]:>{t_w}}"
        for i, x in enumerate(enriched)
    ]
    total_line = (
        f"{'':>{rank_w}}  {'TOTAL':<{mem_w}}  {'':<{site_w}}"
        f"  {tot_b:>{b_w}}  {tot_r:>{r_w}}  {tot_c:>{c_w}}  {tot_t:>{t_w}}"
    )
    lines.extend([rule, total_line])
    footer = "B = Blitz, R = Rapid, C = Classical · CC = Chess.com, LI = Lichess · Time from analysed game clocks"
    return _split(title, header, rule, lines, footer)


def _signup_lines(month_title_, names, width=100):
    """"100GOB sign-ups for <month>: a, b, c" wrapped onto several short lines, so the
    footer can be split between messages on a line break without cutting a name."""
    lines, current = [], f"100GOB sign-ups for {month_title_}:"
    for name in names:
        piece = f" `{name}`,"
        if len(current) + len(piece) > width:
            lines.append(current)
            current = "  "
        current += piece
    lines.append(current.rstrip(","))
    return "\n" + "\n".join(lines)


def _footer(rows, now, final=False):
    oldest = _last_refreshed(rows)
    if final:
        parts = ["Final results"]
    else:
        parts = ["Updated " + age(now - oldest) if oldest else "Not updated yet"]
    parts.append("CC = Chess.com, LI = Lichess")
    text = " · ".join(parts)

    # One line per player, marked like their row in the table, so a long list can
    # be split on line breaks without ever cutting a name in half.
    for r in rows:
        if r.refresh_error:
            text += f"\n! `{r.username}`: {r.refresh_error[:80]}"
    for r in rows:
        if not r.refresh_error and not _counted(r):
            text += f"\n? `{r.username}`: not counted yet"
    return text


# --- player summaries: !mystats and !mystatsfull ----------------------------

SITE_NAMES = {"chess.com": "Chess.com", "lichess": "Lichess"}

BAND = settings.SIMILAR_RATING_BAND
OPPONENT_LABELS = {"Higher": f"Higher (>{BAND} above)", "Similar": f"Similar (within {BAND})", "Lower": f"Lower (>{BAND} below)"}
TIME_OF_DAY_LABELS = {"Night": "Night (21-06)", "Morning": "Morning (06-12)", "Afternoon": "Afternoon (12-17)", "Evening": "Evening (17-21)"}


def _pct(score):
    return "-" if score is None else f"{int(score * 100 + 0.5)}%"


def _signed(n):
    return f"+{n}" if n > 0 else str(n)


def _days(n):
    return f"{n} day" if n == 1 else f"{n} days"


def results_block(r):
    """The three-line results block of a player's month."""
    return "\n".join(
        [
            f"Games {r.games}    W {r.wins}   D {r.draws}   L {r.losses}    Score {_pct(r.score)}",
            f"Rating  start {r.start_rating}   end {r.end_rating}   net {_signed(r.end_rating - r.start_rating)}"
            f"   high {r.high}   low {r.low}",
            f"Days played {r.days_played}   Longest play streak {_days(r.longest_play_streak)}"
            f"   Best win streak {r.best_win_streak}   Most games in a day {r.most_games_in_day}",
        ]
    )


def tally_table(rows, header, labels=None):
    """Rows of stats.Tally as fixed-width text: label, games, W, D, L and score."""
    labels = labels or {}
    names = [labels.get(t.label, t.label) for t in rows]
    width = max(len(header), *map(len, names))
    # Each number column is as wide as its own biggest value, so small months stay narrow.
    cols = [max(len(head), *(len(str(getattr(t, field))) for t in rows))
            for head, field in (("G", "games"), ("W", "wins"), ("D", "draws"), ("L", "losses"))]
    lines = [f"{header:<{width}}  " + "  ".join(f"{head:>{w}}" for head, w in zip("GWDL", cols)) + "  Score"]
    for name, t in zip(names, rows):
        numbers = "  ".join(f"{v:>{w}}" for v, w in zip((t.games, t.wins, t.draws, t.losses), cols))
        lines.append(f"{name:<{width}}  {numbers}  {_pct(t.score):>5}")
    return lines


def _table_parts(title, lines):
    """A titled table as one or more messages' worth of parts, the header repeated on each."""
    header, rows = lines[0], lines[1:]
    parts, chunk, size = [], [], 0
    limit = MAX_MESSAGE - len(title) - len(header) - 20
    for row in rows:
        if chunk and size + len(row) + 1 > limit:
            parts.append(f"**{title}**\n```\n{header}\n" + "\n".join(chunk) + "\n```")
            chunk, size = [], 0
        chunk.append(row)
        size += len(row) + 1
    parts.append(f"**{title}**\n```\n{header}\n" + "\n".join(chunk) + "\n```")
    return parts


def _pack(parts):
    """Join parts into as few messages as fit, never splitting a part."""
    messages, current = [], ""
    for part in parts:
        if current and len(current) + 1 + len(part) > MAX_MESSAGE:
            messages.append(current)
            current = ""
        current = f"{current}\n{part}" if current else part
    if current:
        messages.append(current)
    return messages


def _player_title(username, site, month, full, so_far=True):
    """The heading of a player's summary; a finished month isn't "so far"."""
    return f"`{username}` · {SITE_NAMES.get(site, site)} · {month_title(month)}" + (" so far" if so_far else "") + (" · full" if full else "")


def verdict_line(v):
    """One line naming the best and worst opening, or saying why it can't yet."""
    if v.eligible == 0:
        return f"No opening has {v.min_games}+ games yet, so no best or worst."
    if v.eligible == 1:
        return f"Only {v.best.label} has {v.min_games}+ games ({_pct(v.best.score)})."
    if v.best.score == v.worst.score:
        return f"Every opening with {v.min_games}+ games scores {_pct(v.best.score)}."
    return (
        f"Best: {v.best.label} {_pct(v.best.score)} ({v.best.games} games) · "
        f"Worst: {v.worst.label} {_pct(v.worst.score)} ({v.worst.games} games)"
    )


def render_mystats(username, site, month, results, openings, verdicts=None, analysis_text=None, so_far=True, note=None):
    """The default summary: the results block, then opening tables as White and Black.

    `verdicts` (stats.opening_verdicts) adds a best and worst opening line under each table, and `analysis_text`
    (render_analysis.mystats_part) is put in after the results block. `note` is a line under the title, such as
    the one saying a month comes from before the player registered.
    """
    parts = [f"{_player_title(username, site, month, False, so_far)}{_note_line(note)}\n```\n{results_block(results)}\n```"]
    if analysis_text:
        parts.append(analysis_text)
    if results.games == 0:
        parts.append("No rated blitz games yet this month." if so_far else "No rated blitz games that month.")
        return _pack(parts)
    for colour, title in (("white", "As White"), ("black", "As Black")):
        rows = openings[colour]
        if rows:
            parts += _table_parts(title, tally_table(rows, "Opening"))
            if verdicts:
                parts[-1] += "\n" + verdict_line(verdicts[colour])  # stays with the table's last part
        else:
            parts.append(f"**{title}**\nNo games.")
    return _pack(parts)


def _note_line(note):
    return f"\n{note}" if note else ""


def records_block(rec):
    def line(label, e, tag=""):
        return f"{label:<19}" + ("-" if e is None else f"{e.rating}  {e.opponent}{tag}")

    def mate(label, moves):
        return f"{label:<19}" + ("-" if moves is None else f"{moves} moves")

    return "\n".join(
        [
            line("Best win", rec.best_win),
            line("Worst loss", rec.worst_loss),
            line("Strongest opponent", rec.strongest_opponent, f" ({rec.strongest_opponent.result})" if rec.strongest_opponent else ""),
            line("Weakest opponent", rec.weakest_opponent, f" ({rec.weakest_opponent.result})" if rec.weakest_opponent else ""),
            mate("Quickest mate won", rec.quickest_mate_won),
            mate("Quickest mate lost", rec.quickest_mate_lost),
        ]
    )


def render_mystatsfull(username, site, month, results, records, splits, so_far=True, note=None):
    """The full summary: records, then the splits by opponent rating, colour, weekday and time of day."""
    parts = [f"{_player_title(username, site, month, True, so_far)}{_note_line(note)}\n```\n{records_block(records)}\n```"]
    if results.games == 0:
        parts.append("No rated blitz games yet this month." if so_far else "No rated blitz games that month.")
        return _pack(parts)
    for title, rows, header, labels in (
        ("By opponent rating", splits.by_opponent_rating, "Opponent", OPPONENT_LABELS),
        ("By colour", splits.by_colour, "Colour", None),
        ("By weekday", splits.by_weekday, "Day", None),
        ("By time of day (UTC)", splits.by_time_of_day, "Time", TIME_OF_DAY_LABELS),
    ):
        if rows:
            parts += _table_parts(title, tally_table(rows, header, labels))
    return _pack(parts)


def _split(title, header, rule, lines, footer):
    """Pack the rows into code blocks that fit a message, repeating the header on each."""
    fence_cost = len("```\n") * 2 + len(header) + len(rule) + 2
    messages, block, size, first = [], [], 0, True

    def flush():
        nonlocal block, size, first
        heading = f"{title}\n" if first else ""
        messages.append(heading + "```\n" + header + "\n" + rule + "\n" + "\n".join(block) + "\n```")
        block, size, first = [], 0, False

    for line in lines:
        room = MAX_MESSAGE - fence_cost - (len(title) + 1 if first else 0)
        if block and size + len(line) + 1 > room:
            flush()
        block.append(line)
        size += len(line) + 1
    flush()

    if len(messages[-1]) + len(footer) + 1 <= MAX_MESSAGE:
        messages[-1] += "\n" + footer
    else:
        messages.extend(_fit(footer))
    return messages


def _fit(text):
    """Cut text into pieces that each fit a message, on line breaks where possible."""
    pieces, current = [], ""
    for line in text.split("\n"):
        while len(line) > MAX_MESSAGE:  # one enormous line (a very long list of names)
            if current:
                pieces.append(current)
                current = ""
            pieces.append(line[:MAX_MESSAGE])
            line = line[MAX_MESSAGE:]
        if current and len(current) + 1 + len(line) > MAX_MESSAGE:
            pieces.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    if current:
        pieces.append(current)
    return pieces


fit = _fit  # for callers outside this module that need to cut a long text into messages


def move_label(ply):
    """A ply as a chess move number: ply 1 is "1.", ply 2 is "1...", ply 45 is "23.", ply 46 is "23...". The dots mark
    Black's move. Shared by render_obit.py (moved here, not duplicated, so render_analysis.py can use it too without
    render_analysis importing render_obit, which would be circular: render_obit already imports render_analysis)."""
    number = (ply + 1) // 2  # two plies to a move number
    return f"{number}." if ply % 2 else f"{number}..."


# --- history: !history ------------------------------------------------------------------------------------------------


def _short_month(month):
    return datetime.strptime(month, "%Y-%m").strftime("%b %Y")


def render_history(username, site, rows, target, accuracy=None, current=None):
    """A player's months, newest first, one line each. `rows` is store.player_history, `accuracy` is
    analysis_reports.monthly_accuracy, and `current` the present month, which is marked as still open."""
    accuracy = accuracy or {}
    title = f"`{username}` · {SITE_NAMES.get(site, site)} · month by month"
    if not rows:
        return [f"{title}\nNo months held yet."]
    labels = [_short_month(r["month"]) + ("*" if r["month"] == current else "") for r in rows]
    games = [str(r["games"]) for r in rows]
    record = [f"{r['wins']}-{r['draws']}-{r['losses']}" for r in rows]
    rating = [f"{r['start_rating']}→{r['end_rating']}" for r in rows]
    net = [_signed(r["end_rating"] - r["start_rating"]) for r in rows]
    acc = [_pct_whole(accuracy[r["month"]][1]) if r["month"] in accuracy else "-" for r in rows]
    show_challenge = target > 0
    challenge = []
    for r in rows:
        if not show_challenge or not r["in_100gob"]:
            challenge.append("")
        else:
            challenge.append("✅" if r["games"] >= target else f"{r['games']}/{target}")
    widths = [max(len(head), *map(len, column)) for head, column in
              (("Month", labels), ("Gm", games), ("W-D-L", record), ("Rating", rating), ("Net", net), ("Acc", acc))]
    chal_hdr = "  100GOB" if show_challenge else ""
    header = (f"{'Month':<{widths[0]}}  {'Gm':>{widths[1]}}  {'W-D-L':>{widths[2]}}  {'Rating':>{widths[3]}}  "
              f"{'Net':>{widths[4]}}  {'Acc':>{widths[5]}}{chal_hdr}")
    lines = [header]
    for i in range(len(rows)):
        chal_col = f"  {challenge[i]}" if show_challenge else ""
        lines.append((f"{labels[i]:<{widths[0]}}  {games[i]:>{widths[1]}}  {record[i]:>{widths[2]}}  {rating[i]:>{widths[3]}}  "
                      f"{net[i]:>{widths[4]}}  {acc[i]:>{widths[5]}}{chal_col}").rstrip())
    note = "\n* still open: the month so far" if any(r["month"] == current for r in rows) else ""
    parts = _table_parts(title, lines)
    parts[-1] += note
    return _pack(parts)


def render_myhistory(username, site, rows, current=None):
    """One of the caller's own accounts, one line per month `export_data.monthly_summaries` found - the analysis side
    of things (`game_analysis`), not `store.player_history`/`!history`'s `monthly_results`, so this can show a month
    pulled in by `!backfill` that `!history` cannot, and its figures can differ from `!history`'s own."""
    title = f"`{username}` · {SITE_NAMES.get(site, site)} · analysis history"
    if not rows:
        return [f"{title}\nNo months held yet."]
    labels = [_short_month(r["month"]) + ("*" if r["month"] == current else "") for r in rows]
    games = [str(r["games"]) for r in rows]
    analysed = [str(r["analysed"]) for r in rows]
    record = [f"{r['wins']}-{r['draws']}-{r['losses']}" for r in rows]
    rating = [f"{r['rating_start']}→{r['rating_end']}" if r["rating_start"] is not None and r["rating_end"] is not None else "-" for r in rows]
    net = [_signed(r["rating_end"] - r["rating_start"]) if r["rating_start"] is not None and r["rating_end"] is not None else "-" for r in rows]
    acc = [_pct_whole(r["avg_accuracy"]) if r["avg_accuracy"] is not None else "-" for r in rows]
    widths = [max(len(head), *map(len, column)) for head, column in
              (("Month", labels), ("Gm", games), ("An", analysed), ("W-D-L", record), ("Rating", rating), ("Net", net), ("Acc", acc))]
    header = (f"{'Month':<{widths[0]}}  {'Gm':>{widths[1]}}  {'An':>{widths[2]}}  {'W-D-L':>{widths[3]}}  "
              f"{'Rating':>{widths[4]}}  {'Net':>{widths[5]}}  {'Acc':>{widths[6]}}")
    lines = [header]
    for i in range(len(rows)):
        lines.append((f"{labels[i]:<{widths[0]}}  {games[i]:>{widths[1]}}  {analysed[i]:>{widths[2]}}  {record[i]:>{widths[3]}}  "
                      f"{rating[i]:>{widths[4]}}  {net[i]:>{widths[5]}}  {acc[i]:>{widths[6]}}").rstrip())
    note = "\n* still open: the month so far" if any(r["month"] == current for r in rows) else ""
    parts = _table_parts(title, lines)
    parts[-1] += note
    return _pack(parts)


def _pct_whole(score):
    return f"{int(score + 0.5)}%"

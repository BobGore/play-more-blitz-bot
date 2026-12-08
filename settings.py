"""Every setting you might want to change, in one place.

Each value has a default below. To change one without touching the code, put a line with the
same name in `.env` (for instance `COOLDOWN_SECONDS=300`, or `ALLOWED_CHANNEL_IDS=123,456`) and
restart the bot. A setting that is present but not valid stops the bot at startup with a message
saying which one, rather than being guessed at. The README has a table of them all.

Not here on purpose: the Discord token, CONTACT address and Lichess token (private, `.env` only, read where they
are used), and constants that are facts about Discord, the two sites or the code rather than choices.
"""

import os
from pathlib import Path


def _fail(name, raw, wanted):
    raise SystemExit(f"Setting {name}={raw!r} is not valid: it must be {wanted}.")


def _number(name, default, kind, minimum, wanted, env):
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = kind(raw.strip())
    except ValueError:
        _fail(name, raw, wanted)
    if value < minimum:
        _fail(name, raw, wanted)
    return value


def whole_number(name, default, minimum=1, env=os.environ):
    return _number(name, default, int, minimum, f"a whole number, {minimum} or more", env)


def seconds(name, default, minimum=0.1, env=os.environ):
    return _number(name, default, float, minimum, f"a number of seconds, {minimum} or more", env)


def text(name, default="", env=os.environ):
    """A free-text setting, trimmed; the default if it is missing or blank."""
    raw = env.get(name)
    return raw.strip() if raw is not None and raw.strip() else default


def flag(name, default, env=os.environ):
    """A yes/no setting: 1, true, yes or on; 0, false, no or off, in any capitals."""
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    word = raw.strip().lower()
    if word in ("1", "true", "yes", "on"):
        return True
    if word in ("0", "false", "no", "off"):
        return False
    _fail(name, raw, "yes or no (1, true, yes, on, 0, false, no or off)")


def day_numbers(name, default, env=os.environ):
    """Days of the month, e.g. "10,20", as a sorted tuple. 1 to 28, so every day exists in every month."""
    raw = env.get(name)
    if raw is None or not raw.strip():
        return tuple(default)
    try:
        days = {int(part) for part in raw.split(",") if part.strip()}
    except ValueError:
        _fail(name, raw, "days of the month from 1 to 28, separated by commas")
    if not days or any(d < 1 or d > 28 for d in days):
        _fail(name, raw, "days of the month from 1 to 28, separated by commas")
    return tuple(sorted(days))


def discord_ids(name, default, env=os.environ):
    raw = env.get(name)
    if raw is None or not raw.strip():
        return set(default)
    try:
        ids = {int(part) for part in raw.replace(" ", "").split(",") if part}
    except ValueError:
        _fail(name, raw, "Discord IDs separated by commas")
    if not ids or any(i <= 0 for i in ids):
        _fail(name, raw, "one or more Discord IDs separated by commas")
    return ids


# --- Who and where ---------------------------------------------------------------------------------

# Every command only works in one of these channels. A channel ID only ever belongs to one server, so
# this also keeps the bot inert everywhere else it might get invited to, and in DMs.
ALLOWED_CHANNEL_IDS = discord_ids("ALLOWED_CHANNEL_IDS", {
    1550558058793533471,  # test
})

# Where the bot's own scheduled posts go (the sign-up call and the month-end table). Should be one of
# the allowed channels.
POST_CHANNEL_ID = whole_number("POST_CHANNEL_ID", 1550558058793533471)  # test

# Can !remove any entry, add for others and run !closemonth, and are exempt from the cooldown.
ADMIN_USER_IDS = discord_ids("ADMIN_USER_IDS", {
    810486671174795274,  # the main admin
    315229727629508609,  # the second admin
})

# Who is sent a private message when something needs attention: an unexpected error, a silent analysis worker, a missing
# backup, refreshes that keep failing. By default only the main admin; add the second admin's ID here once the bot is live.
ALERT_USER_IDS = discord_ids("ALERT_USER_IDS", {
    810486671174795274,  # the main admin
})

# An address the bot pings once a minute to say it is alive. A monitoring service (Healthchecks.io has a free one) can then
# tell you if the pings stop, which is how you hear that the bot itself is down. Empty means no pings. The address is a secret
# of a sort: keep it in `.env`, not in the code.
HEARTBEAT_URL = text("HEARTBEAT_URL")
if HEARTBEAT_URL and not HEARTBEAT_URL.startswith("https://"):
    _fail("HEARTBEAT_URL", HEARTBEAT_URL, "an address starting with https://")

# --- Time control & display ------------------------------------------------------------------------

PERFS = ("blitz", "rapid", "classical")
PERF = text("PERF", "blitz").lower()
if PERF not in PERFS:
    _fail("PERF", os.environ.get("PERF"), "one of: blitz, rapid, classical")

# Hide players with 0 games from !results (off for blitz, on by default for rapid/classical).
HIDE_ZERO_GAMES = flag("HIDE_ZERO_GAMES", PERF != "blitz")

# Show a Discord display-name column in !results.
SHOW_DISCORD_NAME = flag("SHOW_DISCORD_NAME", False)

# Minimum games required (strictly greater than) to appear in !topgainers.
_MIN_GAINER_DEFAULTS = {"blitz": 20, "rapid": 8, "classical": 4}
MIN_GAINER_GAMES = whole_number("MIN_GAINER_GAMES", _MIN_GAINER_DEFAULTS[PERF], minimum=0)

# --- The challenge and the timing ------------------------------------------------------------------

GOB_TARGET = whole_number("GOB_TARGET", 100 if PERF == "blitz" else 0, minimum=0)  # 0 disables the challenge
REFRESH_INTERVAL_MINUTES = whole_number("REFRESH_INTERVAL_MINUTES", 30)  # how often totals are brought up to date
COOLDOWN_SECONDS = whole_number("COOLDOWN_SECONDS", 600, minimum=0)  # per user, on commands that call the sites
POST_HOUR_UK = whole_number("POST_HOUR_UK", 9, minimum=0)  # scheduled posts go out at this hour, UK time (0-23)
if POST_HOUR_UK > 23:
    _fail("POST_HOUR_UK", os.environ.get("POST_HOUR_UK"), "an hour from 0 to 23")
CALL_DAYS_BEFORE = whole_number("CALL_DAYS_BEFORE", 7)  # the sign-up call goes out this many days before the month

# Switches for the bot's own posts in the channel, so a kind can be turned off without a code change. ANNOUNCEMENTS is
# the 100GOB sign-up call and the month-end final table; RESULTS_UPDATES is the table posted during the month, on
# RESULTS_UPDATE_DAYS and again on the day of the sign-up call. The month is still closed either way, and the notice
# that a month couldn't be closed is always posted.
ANNOUNCEMENTS = flag("ANNOUNCEMENTS", True)
RESULTS_UPDATES = flag("RESULTS_UPDATES", True)
RESULTS_UPDATE_DAYS = day_numbers("RESULTS_UPDATE_DAYS", (10, 20))  # days of the month, 1 to 28

# --- Game analysis (the queue the EliteDesk worker draws from) ------------------------------------------

# Whether the bot puts members' games in the analysis queue. Off until the analysis worker is set up: with it off
# nothing about a game is kept beyond the running totals, as before.
ANALYSIS_ENABLED = flag("ANALYSIS_ENABLED", False)

# Per player per UTC month, counting their games in the order played: up to the first number they are analysed
# as usual; from there up to the second they go to the back of the queue (analysed when nothing else is
# waiting); beyond that they are not analysed at all.
ANALYSIS_FULL_PRIORITY_GAMES = whole_number("ANALYSIS_FULL_PRIORITY_GAMES", 500)
ANALYSIS_MAX_GAMES = whole_number("ANALYSIS_MAX_GAMES", 1000)
if ANALYSIS_FULL_PRIORITY_GAMES > ANALYSIS_MAX_GAMES:
    raise SystemExit(f"Settings ANALYSIS_FULL_PRIORITY_GAMES ({ANALYSIS_FULL_PRIORITY_GAMES}) and ANALYSIS_MAX_GAMES "
                     f"({ANALYSIS_MAX_GAMES}) are not valid: the first can't be larger than the second.")
ANALYSIS_CLAIM_MINUTES = whole_number("ANALYSIS_CLAIM_MINUTES", 30)  # a claimed game not finished by then goes back in the queue
ANALYSIS_MAX_ATTEMPTS = whole_number("ANALYSIS_MAX_ATTEMPTS", 5)  # tries before a game is marked failed
# Workers too slow to analyse a game a member is waiting for (names as in authorized_keys, separated by commas): they
# are never handed an urgent game, so a review waits a few seconds for a faster worker instead of minutes for these.
ANALYSIS_SLOW_WORKERS = frozenset(w for w in text("ANALYSIS_SLOW_WORKERS").replace(" ", "").split(",") if w)

# --- The blunder map (!blundermap) -------------------------------------------------------------------

# The good-move counts the blunder map is drawn from (blundermap.db, filled by the counting machines, outside the bot; the
# bot only reads it). Empty means !blundermap is off. BLUNDERMAP_USERS are the members who may use it while it is being
# tried out (admins always may); BLUNDERMAP_EVERYONE opens it to every member.
BLUNDERMAP_DB = text("BLUNDERMAP_DB")
BLUNDERMAP_USERS = discord_ids("BLUNDERMAP_USERS", set())
BLUNDERMAP_EVERYONE = flag("BLUNDERMAP_EVERYONE", False)

# --- What the summaries show -----------------------------------------------------------------------

MIN_OPENING_GAMES = whole_number("MIN_OPENING_GAMES", 2)  # fewer games than this and an opening goes into "All others"
MIN_BEST_WORST_GAMES = whole_number("MIN_BEST_WORST_GAMES", 3)  # games an opening needs before it can be best or worst
SIMILAR_RATING_BAND = whole_number("SIMILAR_RATING_BAND", 50, minimum=0)  # rating points either side that count as similar
STATS_CACHE_PLAYERS = whole_number("STATS_CACHE_PLAYERS", 64)  # players' games kept in memory; least recently used dropped

# --- Being polite to Chess.com and Lichess ---------------------------------------------------------

REQUEST_TIMEOUT_SECONDS = seconds("REQUEST_TIMEOUT_SECONDS", 10.0)  # any ordinary site request
# Lichess streams a game export at about 11-12 games a second, so a busy month (375 games took 33s)
# can't have a short flat limit: a generous overall cap plus a short limit on the stream stalling.
MONTH_TIMEOUT_SECONDS = seconds("MONTH_TIMEOUT_SECONDS", 300.0)  # a whole month's fetch
MONTH_STALL_SECONDS = seconds("MONTH_STALL_SECONDS", 30.0)  # a fetch that goes quiet this long is abandoned
LICHESS_EXPORT_MIN_INTERVAL = seconds("LICHESS_EXPORT_MIN_INTERVAL", 2.0, minimum=0)  # gap between two Lichess exports

# --- Storage ---------------------------------------------------------------------------------------

# Where the database file lives; by default beside the code. To keep it on a larger disk give a file in
# a folder that already exists there: the bot refuses to start if that folder is missing.
DB_PATH = Path(os.environ.get("PLAYMOREBLITZ_DB") or Path(__file__).with_name("playmoreblitz.db"))
# Nightly backups (backup.py): the folder they go in, which must already exist (it is on another disk from the
# database, and the backup refuses to run if it is missing), and how many days of them to keep.
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR") or Path(__file__).with_name("backups"))
BACKUP_KEEP_DAYS = whole_number("BACKUP_KEEP_DAYS", 100)
DB_LOCK_TIMEOUT = seconds("DB_LOCK_TIMEOUT", 5.0)  # how long to wait for another write to finish before giving up

# The names above that can be set in `.env` (PLAYMOREBLITZ_DB is the environment name for DB_PATH).
# Tests keep the README and .env.example in step with this list.
NAMES = (
    "PERF", "HIDE_ZERO_GAMES", "SHOW_DISCORD_NAME", "MIN_GAINER_GAMES",
    "ALLOWED_CHANNEL_IDS", "POST_CHANNEL_ID", "ADMIN_USER_IDS", "ALERT_USER_IDS", "HEARTBEAT_URL",
    "GOB_TARGET", "REFRESH_INTERVAL_MINUTES", "COOLDOWN_SECONDS", "POST_HOUR_UK", "CALL_DAYS_BEFORE",
    "ANNOUNCEMENTS", "RESULTS_UPDATES", "RESULTS_UPDATE_DAYS",
    "MIN_OPENING_GAMES", "MIN_BEST_WORST_GAMES", "SIMILAR_RATING_BAND", "STATS_CACHE_PLAYERS",
    "REQUEST_TIMEOUT_SECONDS", "MONTH_TIMEOUT_SECONDS", "MONTH_STALL_SECONDS", "LICHESS_EXPORT_MIN_INTERVAL",
    "PLAYMOREBLITZ_DB", "DB_LOCK_TIMEOUT", "BACKUP_DIR", "BACKUP_KEEP_DAYS",
    "ANALYSIS_ENABLED", "ANALYSIS_FULL_PRIORITY_GAMES", "ANALYSIS_MAX_GAMES", "ANALYSIS_CLAIM_MINUTES", "ANALYSIS_MAX_ATTEMPTS",
    "ANALYSIS_SLOW_WORKERS",
    "BLUNDERMAP_DB", "BLUNDERMAP_USERS", "BLUNDERMAP_EVERYONE",
)

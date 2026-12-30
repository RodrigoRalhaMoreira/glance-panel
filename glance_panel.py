#!/usr/bin/python3
"""A strip on the left edge of the screen, always in sight, that other windows do not cover.

It shows the time, how the computer is, unread email, new Telegram messages, the day from Google Calendar, and how much of the Claude plan is used.

    systemctl --user restart glance-panel     after a change here or in the settings
    systemctl --user kill --kill-who=main -s USR1 glance-panel     fold it to a thin strip, or open it (the arrow does the same)
    glance_panel.py --image out.png [height]  draws it with example data, opens nothing

Settings: ~/.config/glance-panel/config.ini (see config.example.ini). Everything is read only, nothing that is read is written to disk, and
no title, name or message goes to the log.
Calendar: the Google account connected in GNOME's Online Accounts. Email: IMAP (`unread_mail.py`). Usage: `claude -p /usage`, which spends
no tokens. Telegram: the notifications that its program sends to the desktop, seen as they pass, so muted chats never count. It takes them
back when the chat is read, on any device. What came while the panel was off is not known. Vitals: /proc and /sys.
It is a "dock" window with a strut, so the window manager keeps maximised windows beside it. Full screen (F11, a video) covers it.
"""
import configparser, datetime as dt, glob, json, math, os, re, shutil, signal, subprocess, sys, tempfile, threading, time, urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

import cairo, gi

import unread_mail
gi.require_version("Gtk", "3.0"); gi.require_version("Gdk", "3.0"); gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango, PangoCairo

WIDTH, HIDDEN, PAD = 300, 18, 14
CALENDAR_EVERY, USAGE_EVERY, VITALS_EVERY, AGAIN = 120, 600, 3, 60  # seconds; AGAIN after one that failed
CLAUDE = shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
CONFIG = os.path.expanduser(os.environ.get("GLANCE_PANEL_CONFIG") or "~/.config/glance-panel/config.ini")
TELEGRAM, MAIL, VITALS = "org.telegram.desktop", "mail", "vitals"
CALENDAR_PAGE = "https://calendar.google.com/calendar/r/day"
USAGE_PAGE = "https://claude.ai/settings/usage"
TEXTS = dict(
    days=["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"], date="{day}, {number} {month}",
    months=["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
    cpu="CPU", memory="Memory", temperature="Temp", disk="Disk", untitled="(no title)", session="5 h session", week="Week", offline="offline", reading="reading", nothing="nothing unread", today="Today",
    calendar_reading="Reading the calendar", calendar_offline="The calendar does not answer", seen="seen at {}", renews="renews {}",
    usage_offline="Claude does not answer", usage_reading="Reading the usage", sign_in="Sign in to Google again: Settings, Online Accounts")


def read_settings(path=CONFIG):
    file = configparser.ConfigParser(interpolation=None)
    file.read(path, encoding="utf-8")
    return dict(browser=file.get("panel", "browser", fallback="xdg-open"),
                telegram=file.getboolean("panel", "telegram", fallback=True), claude=file.getboolean("panel", "claude", fallback=True),
                vitals=file.getboolean("panel", "vitals", fallback=True),
                mail_page=file.get("mail", "page", fallback=""), mail_command=file.get("mail", "command", fallback=""),
                accounts=[dict(file[name]) for name in file.sections() if name.startswith("mail.")])


SET = read_settings()


def say(key, *values):
    return TEXTS[key].format(*values) if values else TEXTS[key]


GROUND, PANEL, LINE = (.094, .098, .106), (.137, .141, .153), (.21, .215, .23)
TEXT, SOFT, FAINT = (.95, .95, .955), (.68, .69, .71), (.50, .51, .53)
GREEN, AMBER, RED = (.36, .72, .50), (.93, .68, .27), (.93, .40, .37)


# --- Data -----------------------------------------------------------------------------------------------------------------

class SignIn(Exception):
    """The Google account needs a new sign in."""


def google_token():
    call = ["gdbus", "call", "--session", "--timeout", "20", "--dest", "org.gnome.OnlineAccounts", "--object-path"]
    found = subprocess.run(call + ["/org/gnome/OnlineAccounts", "--method", "org.freedesktop.DBus.ObjectManager.GetManagedObjects"],
                           capture_output=True, text=True, timeout=30).stdout
    account = re.search(r"/org/gnome/OnlineAccounts/Accounts/\w+", found)
    if not account:
        raise SignIn
    out = subprocess.run(call + [account.group(), "--method", "org.gnome.OnlineAccounts.OAuth2Based.GetAccessToken"],
                         capture_output=True, text=True, timeout=30)
    token = re.search(r"'([^']+)'", out.stdout)
    if token:
        return token.group(1)
    raise SignIn if "NotAuthorized" in out.stderr else OSError("no token")


def google(path, token, **query):
    request = urllib.request.Request(f"https://www.googleapis.com/calendar/v3/{path}?{urllib.parse.urlencode(query)}",
                                     headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        raise SignIn if error.code == 401 else error


def moment(value):
    """(when, is it a whole day) from Google's start or end."""
    if "dateTime" in value:
        return dt.datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00")).astimezone(), False
    return dt.datetime.combine(dt.date.fromisoformat(value["date"]), dt.time()).astimezone(), True


def read_events(items, colour):
    events = []
    for item in items:
        declined = any(p.get("self") and p.get("responseStatus") == "declined" for p in item.get("attendees", []))
        if item.get("status") == "cancelled" or declined or "start" not in item or item.get("eventType") == "workingLocation":
            continue
        start, whole = moment(item["start"])
        events.append(dict(id=item.get("iCalUID", item.get("id")), title=item.get("summary") or say("untitled"), start=start,
                           end=moment(item["end"])[0], whole=whole, colour=colour, link=item.get("htmlLink", CALENDAR_PAGE)))
    return events


def fetch_calendar():
    token = google_token()
    today = dt.datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    seen, events = set(), []
    for calendar in google("users/me/calendarList", token).get("items", []):
        if not calendar.get("selected"):  # the ones left ticked in Google Calendar
            continue
        found = google("calendars/%s/events" % urllib.parse.quote(calendar["id"], safe=""), token, singleEvents="true", orderBy="startTime",
                       maxResults=100, timeMin=today.isoformat(), timeMax=(today + dt.timedelta(days=2)).isoformat())
        for event in read_events(found.get("items", []), calendar.get("backgroundColor", "#9fc6e7")):
            if (event["id"], event["start"]) not in seen:  # the same meeting in two calendars
                seen.add((event["id"], event["start"]))
                events.append(event)
    return sorted(events, key=lambda e: (e["start"], e["end"]))


USAGE_RE = re.compile(r"^Current (session|week)(?: \(([^)]+)\))?: (\d+)% used(?:.*? · resets (.+?) \(([\w/+-]+)\))?.*$", re.M)


def parse_reset(text, zone, now):
    """'Dec 30, 11:30am', 'Jan 3, 2027, 8am' or '11:30am'."""
    match = re.fullmatch(r"(?:([A-Z][a-z]{2}) (\d+),? (?:(\d{4}),? )?(?:at )?)?(\d+)(?::(\d\d))?([ap]m)", text)
    if not match:
        return None
    month, day, year, hour, minute, half = match.groups()
    now = now.astimezone(ZoneInfo(zone))
    at = now.replace(hour=int(hour) % 12 + (12 if half == "pm" else 0), minute=int(minute or 0), second=0, microsecond=0)
    if month:
        number = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split().index(month) + 1
        at = at.replace(year=int(year or now.year), month=number, day=int(day))
        if not year and at < now - dt.timedelta(days=180):
            at = at.replace(year=at.year + 1)
    elif at < now:
        at += dt.timedelta(days=1)
    return at.astimezone()


def parse_usage(text, now):
    limits = []
    for kind, scope, percent, reset, zone in USAGE_RE.findall(text):
        main = kind == "session" or scope == "all models"
        if main or int(percent):  # a limit of one model only shows once it is used
            limits.append(dict(name=say("session") if kind == "session" else say("week") if main else f"{say('week')}, {scope}", percent=int(percent),
                               resets=parse_reset(reset, zone, now) if reset else None,
                               window=dt.timedelta(hours=5) if kind == "session" else dt.timedelta(days=7)))
    return limits


def fetch_usage():
    # No settings: hooks must not run every ten minutes. An empty folder: no project is read.
    with tempfile.TemporaryDirectory() as folder:
        out = subprocess.run([CLAUDE, "-p", "/usage", "--output-format", "json", "--no-session-persistence", "--strict-mcp-config",
                              "--setting-sources", ""], capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL, cwd=folder)
    limits = parse_usage(json.loads(out.stdout).get("result", ""), dt.datetime.now().astimezone())
    if not limits:
        raise ValueError("no limits in the answer")
    return limits


def cpu_times(text):
    """(busy, all) since the computer started, from /proc/stat."""
    times = [int(n) for n in text.split("\n", 1)[0].split()[1:9]]
    return sum(times) - times[3] - times[4], sum(times)  # without idle and waiting for the disk


def memory_used(text):
    """Percent that programs cannot get, from /proc/meminfo. What only keeps files at hand counts as free."""
    size = {name: int(value) for name, value in re.findall(r"^(\w+):\s+(\d+)", text, re.M)}
    return 100 * (1 - size["MemAvailable"] / size["MemTotal"])


def temperature_file(root="/sys/class/hwmon"):
    """Where the processor says how hot it is: Intel, AMD, small boards, and last what the firmware says. None: it does not say."""
    chips = {}
    for path in sorted(glob.glob(root + "/hwmon*/name")):
        with open(path) as file:
            chips.setdefault(file.read().strip(), os.path.join(os.path.dirname(path), "temp1_input"))
    return next((chips[name] for name in ("coretemp", "k10temp", "zenpower", "cpu_thermal", "acpitz") if os.path.exists(chips.get(name, ""))), None)


class Vitals:
    """read() gives [{"name", "value", "unit", "amber", "red"}]: a value of None is not known yet, and what the computer cannot tell is left out."""

    def __init__(self):
        self.before, self.heat = None, temperature_file()

    def read(self):
        with open("/proc/stat") as file:
            now = cpu_times(file.read())
        with open("/proc/meminfo") as file:
            memory = memory_used(file.read())
        cpu = 100 * (now[0] - self.before[0]) / max(1, now[1] - self.before[1]) if self.before else None
        self.before = now
        disk = shutil.disk_usage(os.path.expanduser("~"))
        found = [("cpu", cpu, "%", 75, 90), ("memory", memory, "%", 75, 90)]
        try:
            with open(self.heat or "") as file:
                found.append(("temperature", int(file.read()) / 1000, "°", 80, 90))
        except (OSError, ValueError):  # no sensor, or it does not answer now
            pass
        found.append(("disk", 100 * disk.used / (disk.used + disk.free), "%", 85, 95))
        return [dict(name=say(name), value=None if value is None else min(999, max(0, round(value))), unit=unit, amber=amber, red=red)
                for name, value, unit, amber, red in found]


def follow_mail(tell):
    """tell({"count": n, "newest": [{"who", "what", "at"}]}) at each change, from the accounts in the settings or from a command that writes
    it as JSON, one line each time. Ends when the command does, or with an error."""
    def told(mail):
        tell(dict(count=mail["count"], newest=[{**m, "at": dt.datetime.fromisoformat(m["at"]).astimezone()} for m in mail["newest"]]))

    if SET["mail_command"]:
        with subprocess.Popen(SET["mail_command"], shell=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True) as run:
            for line in run.stdout:
                told(json.loads(line))
        if run.returncode:
            raise OSError("the mail command failed")
        return
    boxes = []
    try:
        for account in SET["accounts"]:
            boxes.append(unread_mail.sign_in(account))
        unread_mail.watch(boxes, told)
    finally:
        unread_mail.close(boxes)


def telegram_change(waiting, member, body, now):
    """One notification sent to the desktop, or taken back. True when the panel must be drawn again."""
    if len(body) < 2 or body[0] != TELEGRAM:
        return False
    if member == "RemoveNotification":
        return waiting.pop(body[1], None) is not None
    if member == "AddNotification":
        what = " ".join(str(body[2].get("body", "")).split())
        waiting[body[1]] = dict(who=str(body[2].get("title", "Telegram")), what=what, at=now)
        return True
    return False


def watch_telegram(seen):
    """Calls seen(member, body) in the main loop for each notification. A connection of its own: one that watches can do nothing else."""
    flags = Gio.DBusConnectionFlags
    bus = Gio.DBusConnection.new_for_address_sync(Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION),
                                                  flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION)

    def passing(_, message, incoming):
        if incoming and message.get_message_type() == Gio.DBusMessageType.METHOD_CALL:
            if message.get_interface() == "org.gtk.Notifications" and message.get_body():
                GLib.idle_add(lambda *call: seen(*call) and False, message.get_member(), message.get_body().unpack())
            return None  # never answered from here: it was sent to somebody else
        return message

    bus.add_filter(passing)
    rule = "type='method_call',interface='org.gtk.Notifications'"
    bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus.Monitoring", "BecomeMonitor",
                  GLib.Variant("(asu)", ([rule], 0)), None, 0, 5000, None)
    return bus


# --- Drawing --------------------------------------------------------------------------------------------------------------

def rgb(colour):
    return tuple(int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5))


def columns(events):
    """Side by side when they overlap: [(event, column, how many)]."""
    out, group, ends = [], [], []
    for event in events + [None]:
        if event is None or (ends and event["start"] >= max(ends)):
            out += [(e, c, len(ends)) for e, c in group]
            group, ends = [], []
        if event is None:
            break
        free = next((i for i, end in enumerate(ends) if end <= event["start"]), len(ends))
        ends[free:free + 1] = [event["end"]]
        group.append((event, free))
    return out


class Paint:
    """One picture of the panel. `hits` holds what can be pressed: (x, y, w, h, what)."""

    def __init__(self, cr, height, state, now, pressed=None):
        self.cr, self.height, self.state, self.now, self.pressed, self.hits = cr, height, state, now, pressed, []

    def box(self, x, y, w, h, colour, radius=7, alpha=1):
        cr = self.cr
        r = max(0, min(radius, h / 2, w / 2))
        cr.new_sub_path()
        for cx, cy, a in ((x + w - r, y + r, -90), (x + w - r, y + h - r, 0), (x + r, y + h - r, 90), (x + r, y + r, 180)):
            cr.arc(cx, cy, r, math.radians(a), math.radians(a + 90))
        cr.close_path()
        cr.set_source_rgba(*colour, alpha)
        cr.fill()

    def text(self, x, y, text, size=13, colour=TEXT, weight=400, width=None, right=False, lines=1):
        """Draws from the top of the line and gives back (width, height)."""
        layout = PangoCairo.create_layout(self.cr)
        font = Pango.FontDescription("Fira Sans, Ubuntu, sans-serif")
        font.set_absolute_size(size * Pango.SCALE)
        font.set_weight(weight)
        layout.set_font_description(font)
        layout.set_text(text, -1)
        if width:
            layout.set_width(int(width * Pango.SCALE))
            layout.set_ellipsize(Pango.EllipsizeMode.END)
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
            layout.set_height(-lines)
        w, h = layout.get_pixel_size()
        self.cr.move_to(x - w if right else x, y)
        self.cr.set_source_rgb(*colour)
        PangoCairo.show_layout(self.cr, layout)
        return w, h

    def press(self, x, y, w, h, what):
        self.hits.append((x, y, w, h, what))
        if self.pressed == what:
            self.box(x, y, w, h, (1, 1, 1), 6, .08)

    def day(self, offset):
        start = (self.now + dt.timedelta(days=offset)).replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + dt.timedelta(days=1)
        return start, [e for e in self.state["events"] or [] if e["start"] < end and e["end"] > start]

    def all(self):
        self.cr.set_source_rgb(*GROUND)
        self.cr.paint()
        self.header()
        usage = self.usage_height()
        bottom = self.height - 10 - usage
        if usage:
            self.usage(bottom, usage)
        top = 84
        if self.state["vitals_shown"]:
            top = self.vitals(top) + 8
        top = self.messages(top)
        self.timeline(top + 8, bottom - 8 - top - 8)
        return self.hits

    def header(self):
        now = self.now
        self.press(6, 6, WIDTH - 50, 72, CALENDAR_PAGE)
        self.text(PAD, 8, f"{now:%H:%M}", 40, weight=500)
        self.text(PAD, 56, TEXTS["date"].format(day=TEXTS["days"][now.weekday()], number=now.day, month=TEXTS["months"][now.month - 1]), 14, SOFT)
        self.press(WIDTH - 40, 10, 32, 32, "hide")
        self.arrow(WIDTH - 24, 26, -1)

    def arrow(self, x, y, way):
        cr = self.cr
        cr.set_source_rgb(*SOFT)
        cr.set_line_width(1.8)
        cr.move_to(x - way * 3, y - 6); cr.line_to(x + way * 3, y); cr.line_to(x - way * 3, y + 6)
        cr.stroke()

    def vitals(self, y):
        """How the computer is, side by side in one row. Returns where it ends."""
        found, x, gap, height = self.state["vitals"] or [], PAD + 6, 12, 66
        self.box(8, y, WIDTH - 16, height, PANEL)
        self.press(8, y, WIDTH - 16, height, VITALS)
        w = (WIDTH - 2 * PAD - 12 - gap * (len(found) - 1)) / max(1, len(found))
        for i, vital in enumerate(found):
            left, value = x + i * (w + gap), vital["value"]
            colour = None if value is None else RED if value >= vital["red"] else AMBER if value >= vital["amber"] else None
            self.text(left, y + 8, vital["name"], 12, SOFT, width=w)
            self.text(left, y + 22, "–" if value is None else f"{value}{vital['unit']}", 20, colour or TEXT, 600)
            self.box(left, y + 51, w, 5, LINE, 3)
            if value:
                self.box(left, y + 51, max(5, w * min(value, 100) / 100), 5, colour or GREEN, 3)
        return y + height

    def messages(self, y):
        """Unread email and new Telegram messages, the largest thing after the hour. Returns where it ends."""
        mail, waiting = self.state["mail"], list(self.state["telegram"].values())[::-1]
        x, w, rows = PAD + 6, WIDTH - 2 * PAD - 12, 4 if self.height > 1000 else 1
        parts = []
        if self.state["mail_shown"]:
            parts.append(("Email", MAIL, mail["count"] if mail else None, mail["newest"] if mail else [], self.state["mail_error"]))
        if self.state["telegram_shown"]:
            on = self.state["telegram_on"]
            parts.append(("Telegram", TELEGRAM, len(waiting) if on else None, waiting, not on))
        for name, target, count, newest, error in parts:
            newest = newest[:rows]
            height = 44 + 46 * len(newest) + (4 if newest else 0)
            self.box(8, y, WIDTH - 16, height, PANEL)
            self.press(8, y, WIDTH - 16, height, target)
            self.count(x, x + w, y + 11, name, count, error)
            for i, message in enumerate(newest):
                line = y + 44 + i * 46
                today = message["at"].date() == self.now.date()
                shown, _ = self.text(x + w, line + 2, f"{message['at']:%H:%M}" if today else f"{message['at']:%d/%m}", 13, SOFT, right=True)
                self.text(x, line, message["who"], 15, weight=500, width=w - shown - 10)
                self.text(x, line + 20, message["what"], 14, SOFT, width=w)
            y += height + 8
        return y - 8

    def count(self, x, right, y, name, count, error):
        self.text(x, y, name, 17, weight=600)
        if count:
            shown, _ = self.text(right, y - 4, str(count), 22, AMBER if error else TEXT, 600, right=True)
            if not error:
                self.box(right - shown - 17, y + 6, 9, 9, GREEN, 5)
        else:
            words = say("offline" if error else "reading" if count is None else "nothing")
            self.text(right, y + 3, words, 14, AMBER if error else FAINT, right=True)

    def timeline(self, y, height):
        self.box(8, y, WIDTH - 16, height, PANEL)
        midnight, events = self.day(0)
        whole, timed = [e for e in events if e["whole"]], [e for e in events if not e["whole"]]
        self.text(PAD + 6, y + 9, say("today"), 13, weight=600)
        if self.state["events"] is None:
            self.text(PAD + 48, y + 9, self.state["calendar_error"] or say("calendar_reading"), 12, AMBER if self.state["calendar_error"] else SOFT,
                      width=WIDTH - 2 * PAD - 54, lines=2)
        elif self.state["calendar_error"]:
            self.text(WIDTH - PAD - 6, y + 10, say("seen", f"{self.state['calendar_at']:%H:%M}"), 12, AMBER, right=True)
        elif whole:
            more = f" +{len(whole) - 1}" if len(whole) > 1 else ""
            self.text(PAD + 48, y + 10, whole[0]["title"] + more, 12, SOFT, width=WIDTH - 2 * PAD - 56)
        hour = lambda when: (when - midnight).total_seconds() / 3600
        first = max(0, min([8, math.floor(hour(self.now))] + [math.floor(hour(e["start"])) for e in timed]))
        last = min(24, max([20, math.ceil(hour(self.now))] + [math.ceil(hour(e["end"])) for e in timed]))
        top, size = y + 40, (height - 54) / (last - first)
        at = lambda value: top + (min(max(value, first), last) - first) * size
        left, wide, cr = PAD + 34, WIDTH - PAD - 6 - PAD - 34, self.cr
        step = 1 if size >= 18 else 2
        for h in range(first, last + 1, step):
            cr.set_source_rgb(*LINE)
            cr.rectangle(left, round(at(h)), wide, 1)
            cr.fill()
            self.text(PAD + 26, at(h) - 7, f"{h:02d}", 11, FAINT, right=True)
        titles = []  # written last, so that the line of the hour never crosses them
        for event, column, many in columns(timed):
            a, b = at(hour(event["start"])), at(hour(event["end"]))
            w, h = wide / many, max(15, b - a - 2)
            x, past = left + column * w, event["end"] <= self.now
            colour = tuple(p + (c - p) * (.16 if past else .42) for p, c in zip(PANEL, rgb(event["colour"])))
            self.box(x + 1, a + 1, w - 2, h, colour, 5)
            self.press(x + 1, a + 1, w - 2, h, event["link"])
            titles.append((event["title"], x, a, w, h, FAINT if past else TEXT))
        line = at(hour(self.now))
        self.box(left - 3, line - 1, wide + 3, 2, RED, 0, .75)
        self.box(left - 6, line - 4, 8, 8, RED, 4)
        for title, x, a, w, h, colour in titles:
            tight = h < 18
            cr.save(); cr.rectangle(x, a, w, h + 1); cr.clip()
            self.text(x + 7, a + (1 if tight else 3), title, 11 if tight else 12.5, colour, 500, width=w - 12, lines=min(3, max(1, int((h - 4) // 16))))
            cr.restore()

    def usage_height(self):
        return 0 if not self.state["claude_shown"] else 36 + 46 * max(1, len(self.state["limits"] or []))

    def usage(self, y, height):
        x, w, state = PAD + 6, WIDTH - 2 * PAD - 12, self.state
        self.box(8, y, WIDTH - 16, height, PANEL)
        self.press(8, y, WIDTH - 16, height, USAGE_PAGE)
        self.text(x, y + 9, "Claude", 13, weight=600)
        if state["limits"] is None:
            self.text(x, y + 36, say("usage_offline" if state["usage_error"] else "usage_reading"), 13, SOFT)
            return
        if state["usage_error"]:
            self.text(x + w, y + 10, say("seen", f"{state['usage_at']:%H:%M}"), 12, AMBER, right=True)
        for i, limit in enumerate(state["limits"]):
            row, percent, resets = y + 34 + i * 46, limit["percent"], limit["resets"]
            self.text(x, row, limit["name"], 13)
            shown, _ = self.text(x + w, row - 2, f"{percent}%", 15, weight=600, right=True)
            if resets:
                day = "" if resets.date() == self.now.date() else TEXTS["days"][resets.weekday()] + " "
                self.text(x + w - shown - 10, row + 1, say("renews", f"{day}{resets:%H:%M}"), 12, SOFT, right=True)
            self.box(x, row + 23, w, 8, LINE, 4)
            if percent:
                self.box(x, row + 23, max(8, w * min(percent, 100) / 100), 8, RED if percent >= 90 else AMBER if percent >= 75 else GREEN, 4)
            if resets:  # the white mark: how much of the time has passed. A bar behind it means there is usage to spare
                gone = 1 - (resets - self.now) / limit["window"]
                self.box(x + (w - 2) * min(1, max(0, gone)), row + 20, 2, 14, TEXT, 1)


# --- Window ---------------------------------------------------------------------------------------------------------------

def new_state():
    return dict(events=None, calendar_error=None, calendar_at=None, limits=None, usage_error=None, usage_at=None,
                mail=None, mail_error=None, mail_at=None, telegram={}, telegram_on=False,
                mail_shown=bool(SET["mail_command"] or SET["accounts"]), telegram_shown=SET["telegram"], claude_shown=SET["claude"],
                vitals=None, vitals_shown=SET["vitals"])


class Panel(Gtk.Window):
    def __init__(self):
        super().__init__(title="Glance panel", type_hint=Gdk.WindowTypeHint.DOCK, decorated=False, resizable=False, accept_focus=False,
                         skip_taskbar_hint=True, skip_pager_hint=True)
        self.state, self.hits, self.pressed, self.hidden = new_state(), [], None, False
        self.stick(); self.set_keep_above(True)
        self.area = Gtk.DrawingArea()
        self.area.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK)
        self.area.connect("draw", self.on_draw)
        self.area.connect("button-press-event", self.on_press)
        self.area.connect("button-release-event", self.on_release)
        self.add(self.area)
        self.connect("destroy", Gtk.main_quit)
        for change in ("monitors-changed", "size-changed"):  # the big screen plugged in or taken away
            self.get_screen().connect(change, lambda *_: GLib.timeout_add(1500, self.place))
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, self.fold)
        self.show_all()
        self.place()
        self.every(CALENDAR_EVERY, "calendar", fetch_calendar, "events")
        if self.state["mail_shown"]:
            threading.Thread(target=self.mail, daemon=True).start()
        if self.state["telegram_shown"]:
            self.listen()
        if self.state["claude_shown"]:
            self.every(USAGE_EVERY, "usage", fetch_usage, "limits")
        if self.state["vitals_shown"]:
            self.reader = Vitals()
            self.look()
        self.tick()

    def look(self):
        """The vitals, drawn again only when a number changed."""
        found = self.reader.read()
        if found != self.state["vitals"]:
            self.state["vitals"] = found
            if not self.hidden:
                self.area.queue_draw()
        GLib.timeout_add_seconds(VITALS_EVERY, self.look)
        return False

    def place(self):
        """The left edge of the leftmost screen, and the strip of it that other windows leave free."""
        display = Gdk.Display.get_default()
        monitor = min((display.get_monitor(i) for i in range(display.get_n_monitors())), key=lambda m: m.get_geometry().x)
        whole, free, width = monitor.get_geometry(), monitor.get_workarea(), HIDDEN if self.hidden else WIDTH
        self.area.set_size_request(width, free.height)
        self.resize(width, free.height)
        self.move(whole.x, free.y)
        scale = self.get_scale_factor()
        reserve(self.get_window().get_xid(), width * scale, free.y * scale, (free.y + free.height) * scale - 1)
        self.area.queue_draw()
        return False

    def mail(self):
        """Runs apart for ever. After an error it signs in again: soon the first time (the computer woke up), then every minute."""
        def show(mail, error):
            self.state["mail_error"] = error
            self.state["mail"] = mail or self.state["mail"]
            self.area.queue_draw()

        failed = 0
        while True:
            def tell(mail):
                nonlocal failed
                failed = 0
                GLib.idle_add(show, mail, None)

            try:
                follow_mail(tell)
                time.sleep(AGAIN)
            except Exception as problem:  # no network, or the mailbox refused
                print(f"mail: {type(problem).__name__}", file=sys.stderr, flush=True)
                failed += 1
                if failed > 1:
                    GLib.idle_add(show, None, "offline")
                time.sleep(10 if failed < 3 else AGAIN)

    def listen(self):
        def seen(member, body):
            if telegram_change(self.state["telegram"], member, body, dt.datetime.now().astimezone()):
                self.area.queue_draw()

        try:
            self.bus = watch_telegram(seen)
        except GLib.Error as problem:
            print(f"telegram: {problem.domain}", file=sys.stderr, flush=True)
            GLib.timeout_add_seconds(AGAIN, lambda: self.listen() and False)
            return
        self.bus.connect("closed", lambda *_: self.lost())
        self.state["telegram_on"] = True
        self.area.queue_draw()

    def lost(self):
        self.state["telegram_on"] = False
        self.area.queue_draw()
        GLib.timeout_add_seconds(AGAIN, lambda: self.listen() and False)

    def fold(self):
        self.hidden = not self.hidden
        self.place()
        return True

    def every(self, seconds, name, fetch, key):
        def work():
            try:
                result, error = fetch(), None
            except SignIn:
                result, error = None, say("sign_in")
            except Exception as problem:  # no network, or the other side changed: keep what was seen, and say since when
                print(f"{name}: {type(problem).__name__}", file=sys.stderr, flush=True)
                result, error = None, say("calendar_offline")
            GLib.idle_add(done, result, error)

        def done(result, error):
            self.state[name + "_error"] = error
            if error is None:
                self.state[key], self.state[name + "_at"] = result, dt.datetime.now().astimezone()
            self.area.queue_draw()
            GLib.timeout_add_seconds(AGAIN if error else seconds, start)

        def start():
            threading.Thread(target=work, daemon=True).start()
            return False

        start()

    def tick(self):
        self.area.queue_draw()
        GLib.timeout_add(int((60 - dt.datetime.now().timestamp() % 60) * 1000) + 50, self.tick)
        return False

    def on_draw(self, area, cr):
        height = area.get_allocated_height()
        paint = Paint(cr, height, self.state, dt.datetime.now().astimezone(), self.pressed)
        if self.hidden:
            cr.set_source_rgb(*GROUND); cr.paint()
            paint.arrow(HIDDEN / 2, height / 2, 1)
            self.hits = [(0, 0, HIDDEN, height, "show")]
        else:
            self.hits = paint.all()

    def under(self, event):
        return next((what for x, y, w, h, what in reversed(self.hits) if x <= event.x < x + w and y <= event.y < y + h), None)

    def on_press(self, _, event):
        if event.button == 1 and event.type == Gdk.EventType.BUTTON_PRESS:
            self.pressed = self.under(event)
            self.area.queue_draw()

    def on_release(self, _, event):
        what, self.pressed = self.pressed, None
        self.area.queue_draw()
        if not what or what != self.under(event):
            return
        if what in ("hide", "show"):
            self.fold()
        elif what == TELEGRAM:
            subprocess.Popen(["systemd-run", "--user", "--quiet", "--collect", "flatpak", "run", TELEGRAM])
            self.state["telegram"].clear()  # they are about to be read
        elif what == VITALS:
            if shutil.which("gnome-system-monitor"):
                subprocess.Popen(["systemd-run", "--user", "--quiet", "--collect", "gnome-system-monitor", "--show-processes-tab"])
        elif what == MAIL or what.startswith("https://"):
            page = SET["mail_page"] if what == MAIL else what
            if page.startswith("https://"):
                subprocess.Popen(["systemd-run", "--user", "--quiet", "--collect", SET["browser"], page])  # the browser outlives a restart of the panel


def reserve(xid, width, top, bottom):
    from Xlib import Xatom, display
    screen = display.Display()
    window = screen.create_resource_object("window", xid)
    window.change_property(screen.intern_atom("_NET_WM_STRUT_PARTIAL"), Xatom.CARDINAL, 32, [width, 0, 0, 0, top, bottom, 0, 0, 0, 0, 0, 0])
    window.change_property(screen.intern_atom("_NET_WM_STRUT"), Xatom.CARDINAL, 32, [width, 0, 0, 0])
    screen.close()


def example(now):
    at = lambda day, h, m=0: (now + dt.timedelta(days=day)).replace(hour=h, minute=m, second=0, microsecond=0)
    event = lambda title, a, b, colour="#9fe1e7", whole=False: dict(id=title, title=title, start=a, end=b, colour=colour, whole=whole, link=CALENDAR_PAGE + "?" + title)
    state = new_state()
    state.update(calendar_at=now, usage_at=now, events=[
        event("Bank holiday", at(0, 0), at(1, 0), "#16a765", True),
        event("Morning run", at(0, 7), at(0, 7, 45)), event("Write the first draft of the report", at(0, 9, 30), at(0, 11, 30)),
        event("Call with the design team about the new home page", at(0, 10), at(0, 11), "#f691b2"),
        event("Lunch with Ana", at(0, 12, 30), at(0, 13, 30)), event("Quick check", at(0, 14, 30), at(0, 14, 45), "#ffad46"),
        event("Review the report", at(0, 16), at(0, 17, 30))])
    message = lambda who, what, h, m, day=0: dict(who=who, what=what, at=at(day, h, m))
    state.update(mail_shown=True, telegram_shown=True, claude_shown=True, telegram_on=True, vitals_shown=True,
                 vitals=[dict(name=say(name), value=value, unit=unit, amber=amber, red=red) for name, value, unit, amber, red in (
                     ("cpu", 34, "%", 75, 90), ("memory", 58, "%", 75, 90), ("temperature", 83, "°", 80, 90), ("disk", 47, "%", 85, 95))],
                 telegram={"1": message("Book club with a long name", "Are we still on for today?", 9, 58), "2": message("Ana", "Yes, 12:30 is perfect", 10, 21)},
                 mail=dict(count=12, newest=[message("Example Company, Ltd", "Re: the proposal we talked about", 10, 12), message("Zoë", "Invoice", 8, 40),
                                             message("no-reply@very-long-address.example.com", "Your report is ready", 18, 5, -1)]))
    state["limits"] = [dict(name=say("session"), percent=20, resets=now + dt.timedelta(hours=1.5), window=dt.timedelta(hours=5)),
                       dict(name=say("week"), percent=78, resets=now + dt.timedelta(days=3), window=dt.timedelta(days=7))]
    return state


def picture(path, height, state, now):
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, WIDTH, height)
    hits = Paint(cairo.Context(surface), height, state, now).all()
    surface.write_to_png(path)
    return hits


if __name__ == "__main__":
    if sys.argv[1:2] == ["--image"]:
        moment_now = dt.datetime.now().astimezone().replace(hour=10, minute=25)
        picture(sys.argv[2], int((sys.argv[3:] or [1440])[0]), example(moment_now), moment_now)
    else:
        Panel()
        Gtk.main()

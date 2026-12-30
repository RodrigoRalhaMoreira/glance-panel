"""What the panel reads, and that everything stays in sight on a low screen. Run with the system Python: /usr/bin/python3"""
import datetime as dt, os, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["SIDE_PANEL_CONFIG"] = "/nonexistent"  # never the settings of who runs the tests
try:
    import cairo
    import side_panel as sp
except ImportError as error:  # needs the system Python: /usr/bin/python3
    raise unittest.SkipTest(str(error))
from zoneinfo import ZoneInfo

NOW = dt.datetime(2026, 12, 30, 10, 25, tzinfo=ZoneInfo("Europe/Lisbon"))
ANSWER = """You are currently using your subscription
Current session: 20% used · resets Dec 30, 11:30am (Europe/Lisbon)
Current week (all models): 26% used · resets Jan 3, 2027, 8am (Europe/Lisbon)
Current week (Fable): %s used · resets Jan 3, 2027, 8am (Europe/Lisbon)
  72%%  Start fresh when you switch tasks"""


class SidePanel(unittest.TestCase):
    def setUp(self):
        sp.SET["text"] = sp.TEXTS["en"]

    def test_usage(self):
        session, week = sp.parse_usage(ANSWER.replace("%s", "0%").replace("%%", "%"), NOW)
        self.assertEqual((session["percent"], week["percent"]), (20, 26))
        self.assertEqual(session["resets"], NOW.replace(hour=11, minute=30))
        self.assertEqual(week["resets"], dt.datetime(2027, 1, 3, 8, tzinfo=NOW.tzinfo))
        self.assertEqual(len(sp.parse_usage(ANSWER.replace("%s", "7%"), NOW)), 3)
        self.assertEqual(sp.parse_usage("Not logged in", NOW), [])
        # Run by the service, the same command writes one more part in the line
        longer = ANSWER.replace("%s", "0%").replace("20% used", "20% used · 3h 34m of 5h").replace("26% used", "26% used · day 4 of 7")
        self.assertEqual(sp.parse_usage(longer, NOW), [session, week])

    def test_reset_next_day_and_year(self):
        self.assertEqual(sp.parse_reset("12am", "Europe/Lisbon", NOW), NOW.replace(day=31, hour=0, minute=0))
        self.assertEqual(sp.parse_reset("Jan 2, 9am", "Europe/Lisbon", NOW).year, 2027)

    def test_events_refused_or_cancelled_are_left_out(self):
        when = {"start": {"dateTime": "2026-12-30T09:30:00Z"}, "end": {"dateTime": "2026-12-30T10:30:00Z"}}
        items = [{"id": "a", "summary": "Kept", **when}, {"id": "b", "status": "cancelled"},
                 {"id": "c", **when, "attendees": [{"self": True, "responseStatus": "declined"}]},
                 {"id": "d", "start": {"date": "2026-12-31"}, "end": {"date": "2027-01-01"}}]
        self.assertEqual([(e["title"], e["whole"]) for e in sp.read_events(items, "#ffffff")], [("Kept", False), ("(no title)", True)])

    def test_overlapping_events_go_side_by_side(self):
        event = lambda a, b: {"start": NOW.replace(hour=a), "end": NOW.replace(hour=b)}
        self.assertEqual([(c, n) for _, c, n in sp.columns([event(9, 12), event(10, 11), event(11, 12), event(12, 13)])], [(0, 2), (1, 2), (1, 2), (0, 1)])

    def test_telegram_counts_only_telegram_and_forgets_what_was_read(self):
        waiting = {}
        self.assertTrue(sp.telegram_change(waiting, "AddNotification", (sp.TELEGRAM, "a", {"title": "Ana", "body": "one\ntwo"}), NOW))
        self.assertFalse(sp.telegram_change(waiting, "AddNotification", ("org.example.other", "b", {"title": "x"}), NOW))
        self.assertEqual([(m["who"], m["what"]) for m in waiting.values()], [("Ana", "one two")])
        self.assertTrue(sp.telegram_change(waiting, "RemoveNotification", (sp.TELEGRAM, "a"), NOW))
        self.assertFalse(sp.telegram_change(waiting, "RemoveNotification", (sp.TELEGRAM, "a"), NOW))
        self.assertEqual(waiting, {})

    def test_mail_is_only_looked_at(self):
        import unread_mail
        calls = []

        class Box:
            def select(self, folder, readonly=False):
                calls.append(("select", readonly)); return "OK", []

            def uid(self, *call):
                calls.append(call)
                if call[0] == "SEARCH":
                    return "OK", [b"3 4 5 6 7 8 9"]
                return "OK", [(b"9", b"From: =?utf-8?q?Jo=C3=A3o?= <j@example.com>\r\nSubject: Ol=\r\nDate: Wed, 30 Dec 2026 10:00:00 +0000\r\n\r\n"), b")"]

        count, newest = unread_mail.unread(Box())
        self.assertEqual((count, newest[0]["who"], newest[0]["at"]), (7, "João", "2026-12-30T10:00:00+00:00"))
        self.assertEqual(calls[0], ("select", True))
        self.assertTrue(calls[2][2].startswith("(BODY.PEEK[HEADER"))
        self.assertEqual(calls[2][1], "5,6,7,8,9")

    def test_mail_from_several_accounts_is_joined(self):
        import unread_mail
        at = lambda hour: dict(who="x", what=str(hour), at=f"2026-12-30T{hour:02d}:00:00+00:00")
        joined = unread_mail.join([(9, [at(8), at(10)]), (1, [at(9)])])
        self.assertEqual((joined["count"], [m["what"] for m in joined["newest"]]), (10, ["10", "9", "8"]))

    def test_mail_signs_in_with_the_password_of_the_command(self):
        import unread_mail
        from unittest import mock
        with mock.patch.object(unread_mail.imaplib, "IMAP4_SSL") as server:
            box = server.return_value.__enter__.return_value
            box.select.return_value, box.uid.return_value = ("OK", []), ("OK", [b""])
            answer = unread_mail.fetch([dict(host="imap.example.com", user="me", password_command="echo 'a b%c'")])
        self.assertEqual((answer, server.call_args[0], box.login.call_args[0]), (dict(count=0, newest=[]), ("imap.example.com", 993), ("me", "a b%c")))

    def test_settings(self):
        with tempfile.NamedTemporaryFile("w", suffix=".ini") as file:
            file.write("[panel]\nlanguage = pt\ntelegram = no\n[mail]\npage = https://mail.example.com\n[mail.home]\nhost = imap.example.com\nuser = me\npassword_command = printf 100%%\n".replace("%%", "%"))
            file.flush()
            read = sp.read_settings(file.name)
        self.assertEqual((read["text"]["today"], read["telegram"], read["claude"], read["accounts"][0]["password_command"]), ("Hoje", False, True, "printf 100%"))
        self.assertEqual(sp.read_settings("/nonexistent")["accounts"], [])
        self.assertEqual(sp.TEXTS["en"].keys(), sp.TEXTS["pt"].keys())

    def test_everything_fits(self):
        for height in (688, 720, 1440, 1568):
            canvas = cairo.Context(cairo.ImageSurface(cairo.FORMAT_RGB24, sp.WIDTH, height))
            for state in (sp.example(NOW), {**sp.example(NOW), "mail_shown": False, "telegram_shown": False, "claude_shown": False}, sp.new_state(), {**sp.new_state(), "events": [], "limits": []}):
                for hour in (0, 10, 13, 23):
                    for x, y, w, h, what in sp.Paint(canvas, height, state, NOW.replace(hour=hour)).all():
                        self.assertTrue(0 <= x and x + w <= sp.WIDTH and 0 <= y and y + h <= height, (height, hour, what, y, h))


if __name__ == "__main__":
    unittest.main()

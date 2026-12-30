"""Unread email over IMAP, for the glance panel.

Read only: the folder is opened read only and only headers are fetched (PEEK), so nothing is marked as read, saved or sent.
The password is never in the settings: `password_command` is a command that writes it, for example `secret-tool lookup ...`.
"""
import datetime as dt, email, email.header, email.utils, imaplib, subprocess

NEWEST = 5


def words(value):
    try:
        return " ".join(str(email.header.make_header(email.header.decode_header(value or ""))).split())
    except (LookupError, UnicodeError, ValueError):
        return str(value or "")


def read_header(raw):
    message = email.message_from_bytes(raw)
    name, address = email.utils.parseaddr(words(message["From"]))
    try:
        when = email.utils.parsedate_to_datetime(message["Date"])
        when = when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        when = dt.datetime.now(dt.timezone.utc)
    return dict(who=name or address, what=words(message["Subject"]) or "(sem assunto)", at=when.isoformat())


def unread(imap):
    state, _ = imap.select("INBOX", readonly=True)
    if state != "OK":
        raise OSError("folder did not open")
    uids = (imap.uid("SEARCH", None, "UNSEEN")[1][0] or b"").split()
    if not uids:
        return 0, []
    parts = imap.uid("FETCH", b",".join(uids[-NEWEST:]).decode(), "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")[1]
    return len(uids), [read_header(part[1]) for part in parts if isinstance(part, tuple)]


def join(boxes):
    """One answer from the (count, newest) of each mailbox."""
    newest = sorted((m for _, headers in boxes for m in headers), key=lambda m: dt.datetime.fromisoformat(m["at"]), reverse=True)
    return dict(count=sum(count for count, _ in boxes), newest=newest[:NEWEST])


def fetch(accounts):
    boxes = []
    for account in accounts:
        password = subprocess.run(account["password_command"], shell=True, capture_output=True, text=True, timeout=30,
                                  stdin=subprocess.DEVNULL, check=True).stdout.rstrip("\n")
        with imaplib.IMAP4_SSL(account["host"], int(account.get("port", 993)), timeout=30) as imap:
            imap.login(account["user"], password)
            boxes.append(unread(imap))
    return join(boxes)

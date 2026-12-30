"""Unread email over IMAP, for the glance panel.

Read only: the folder is opened read only and only headers are fetched (PEEK), so nothing is marked as read, saved or sent.
It stays connected, so the server tells it of a new message at once (IMAP IDLE). It also reads again every minute, for servers that do not.
The password is never in the settings: `password_command` is a command that writes it, for example `secret-tool lookup ...`.
"""
import datetime as dt, email, email.header, email.utils, imaplib, re, select, subprocess, time

NEWEST, AGAIN = 5, 60  # messages shown; seconds between reads when the server says nothing
CHANGED = re.compile(rb"^\* \d+ (EXISTS|EXPUNGE|FETCH)", re.I)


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
    return dict(who=name or address, what=words(message["Subject"]) or "(no subject)", at=when.isoformat())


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


def sign_in(account):
    password = subprocess.run(account["password_command"], shell=True, capture_output=True, text=True, timeout=30,
                              stdin=subprocess.DEVNULL, check=True).stdout.rstrip("\n")
    imap = imaplib.IMAP4_SSL(account["host"], int(account.get("port", 993)), timeout=30)
    imap.login(account["user"], password)
    return imap


def different(boxes):
    """Two addresses can open the same mailbox (an alias): it counts once. The same newest messages, with the same numbers, say so."""
    kept, seen = [], set()
    for imap in boxes:
        total = imap.select("INBOX", readonly=True)[1][0]
        newest = imap.fetch(f"{max(1, int(total) - 4)}:*", "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")[1] if int(total) else []
        what = (total, *(part for part in newest if isinstance(part, tuple)))
        if int(total) and what in seen:
            continue
        seen.add(what)
        kept.append(imap)
    return kept


def wait(boxes, seconds):
    """Until a server says that something changed, or the time passes."""
    waiting, until = {}, time.monotonic() + seconds
    for imap in boxes:
        if "IDLE" in imap.capabilities:
            tag = imap._new_tag()
            imap.send(tag + b" IDLE\r\n")
            while not (line := imap.readline()).startswith(b"+"):
                if not line or line.startswith(tag):
                    raise OSError("the server did not wait")
            waiting[imap.sock] = imap, tag
    changed = False
    while not changed and (left := until - time.monotonic()) > 0:
        if not waiting:
            time.sleep(left)
            break
        for sock in [s for s in waiting if s.pending()] or select.select(list(waiting), [], [], left)[0]:
            line = waiting[sock][0].readline()
            if not line:
                raise OSError("the server closed")
            changed = changed or bool(CHANGED.match(line))
    for imap, tag in waiting.values():
        imap.send(b"DONE\r\n")
        while not (line := imap.readline()).startswith(tag):
            if not line:
                raise OSError("the server closed")


def watch(boxes, tell):
    """tell({"count", "newest"}) now, at each change and every minute. Ends only with an error: then sign in again."""
    boxes = different(boxes)
    while True:
        tell(join([unread(imap) for imap in boxes]))
        wait(boxes, AGAIN)


def close(boxes):
    for imap in boxes:
        try:
            imap.shutdown()
        except OSError:
            pass

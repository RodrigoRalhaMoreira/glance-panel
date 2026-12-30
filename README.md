# Glance panel

A strip on the left edge of your Linux desktop that is always in sight. Other windows stop at its edge instead of covering it, so what you
check all day is one glance away, not one more tab.

<img src="docs/screenshot.png" alt="The panel: time, computer vitals, unread email, Telegram messages, today's calendar and Claude usage" width="300">

- **Vitals**: processor, memory, processor temperature in °C and disk, every 3 seconds. A number turns amber, then red, when it gets high
- **Email**: how many are unread, and the newest ones. Any IMAP mailbox, several at once
- **Telegram**: who wrote, as it arrives. Muted chats do not count, and a message leaves when you read it
- **Today**: your Google Calendar as a timeline, with a line at the present hour
- **Claude**: how much of your 5-hour session and of your week is used, and when each renews. The white mark is how much of the time has
  passed: a bar behind it means you have usage to spare

Press a block to open it. The arrow folds the panel to a thin strip, which is worth doing before you share your screen.

## What you need

**GNOME on X11** (made on Pop!_OS 22.04). To see yours: `echo $XDG_SESSION_TYPE`. On Ubuntu, choose "Ubuntu on Xorg" at the login screen, if
your version has it. It does not work on Wayland, where a window cannot choose its place this way.

## Install

    sudo apt install python3-gi python3-gi-cairo python3-cairo python3-xlib gir1.2-gtk-3.0
    git clone https://github.com/RodrigoRalhaMoreira/glance-panel.git
    cd glance-panel
    ./install.sh

It starts now and with every session. `./install.sh --check` says at any time what is connected and what is missing. Keep the folder: the
panel runs from it.

## Connect your accounts

Each one is optional. The settings are in `~/.config/glance-panel/config.ini`, which the installer makes from
[config.example.ini](config.example.ini). After a change:

    systemctl --user restart glance-panel

### Google Calendar

1. Open **Settings, Online Accounts, Google** and sign in.
2. Leave **Calendar** on.

The panel shows the calendars that are ticked in Google Calendar.

### Email

1. Get an **app password** from your email provider. Most of them, Gmail included, refuse your normal password here.
   For Gmail: turn on 2-Step Verification, then make one at <https://myaccount.google.com/apppasswords>.
   Some providers also need IMAP turned on in their settings.
2. Keep it in your computer's keyring. This asks for it and does not show it:

       sudo apt install libsecret-tools
       secret-tool store --label="Glance panel" glance-panel personal

3. Add the mailbox to the settings:

       [mail]
       page = https://mail.google.com

       [mail.personal]
       host = imap.gmail.com
       user = you@example.com
       password_command = secret-tool lookup glance-panel personal

For a second mailbox, repeat steps 2 and 3 with another name, such as `[mail.work]`. The host is in your provider's help, under "IMAP".

New mail shows within seconds when the server supports IMAP IDLE, as most do, and within a minute otherwise. No browser tab has to be open.

If your mail is somewhere else, `command = ...` under `[mail]` can run any program that writes, in one line,
`{"count": 2, "newest": [{"who": "Ana", "what": "Subject", "at": "2026-01-31T10:00:00+00:00"}]}`.
It may go on running and write a new line at each change. One that ends is run again every minute.

### Telegram

1. Install the Flatpak version and sign in. Others send their notifications another way, which the panel does not read:

       flatpak install flathub org.telegram.desktop

2. In Telegram, **Settings, Notifications and Sounds**: leave desktop notifications on, with the name and the text.
3. Leave Telegram running. The panel only knows of messages that arrive while both are open.

It works with "Do Not Disturb" on. To leave this part out: `telegram = no` under `[panel]`.

### Claude

1. Install [Claude Code](https://claude.com/claude-code).
2. Run `claude` once and sign in with your Claude subscription.

The panel asks `claude -p /usage` every 10 minutes, which spends no tokens. No Claude plan: `claude = no` under `[panel]`.

### Vitals

Nothing to connect. The numbers come from the Linux kernel. Memory counts only what programs cannot get back, and disk is the one your home
folder is on. A computer without a processor sensor, such as a virtual machine, shows the other three. Pressing the block opens System Monitor.
To leave this part out: `vitals = no` under `[panel]`.

## Your data

Everything stays on your computer. The panel talks only to Google, to your mail server and, through Claude Code, to Anthropic. It only reads: nothing is marked as
read, changed or sent. It writes no titles, names or messages to disk or to the log, and keeps no passwords.

## Good to know

| | |
|---|---|
| Another browser | `browser = firefox` under `[panel]` |
| Fold or open it from a keyboard shortcut | `systemctl --user kill --kill-who=main -s USR1 glance-panel` |
| Something is wrong | `./install.sh --check`, then `journalctl --user -u glance-panel` |
| Turn it off for good | `systemctl --user disable --now glance-panel` |
| Run the tests | `/usr/bin/python3 test_glance_panel.py` |
| Draw it with example data | `./glance_panel.py --image out.png` |

Full screen (F11, a video) covers the panel. The width and the times between reads are at the top of [glance_panel.py](glance_panel.py).

A personal project, shared as it is. Not affiliated with Google, Telegram or Anthropic.

## License

[MIT](LICENSE)

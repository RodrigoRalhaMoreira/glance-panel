#!/bin/bash
# Puts the glance panel to work on this computer, and starts it with the session. Safe to run again.
#   ./install.sh          check, install the service, start it
#   ./install.sh --check  only say what is missing
# It never asks for a password: what needs one is written for you to run.
here=$(cd "$(dirname "$0")" && pwd)
stop=0
ok() { echo "  ok       $1"; }
missing() { echo "  MISSING  $1"; stop=1; }
later() { echo "  later    $1"; }

echo "Needed:"
if [ "$XDG_SESSION_TYPE" = x11 ]; then ok "X11 session"
else missing "an X11 session (this one is '${XDG_SESSION_TYPE:-unknown}'). On Wayland the panel cannot keep its place: see README"; fi
if /usr/bin/python3 -c 'import gi, cairo, Xlib
gi.require_version("Gtk", "3.0"); gi.require_version("PangoCairo", "1.0")
from gi.repository import Gtk, PangoCairo' 2>/dev/null; then ok "Python and GTK 3"
else missing "packages: sudo apt install python3-gi python3-gi-cairo python3-cairo python3-xlib gir1.2-gtk-3.0"; fi

echo "Each part of the panel (it works without them):"
if gdbus call --session --dest org.gnome.OnlineAccounts --object-path /org/gnome/OnlineAccounts \
     --method org.freedesktop.DBus.ObjectManager.GetManagedObjects 2>/dev/null | grep -q "'ProviderType': <'google'>"; then ok "calendar: Google account"
else later "calendar: add the Google account in Settings, Online Accounts, with Calendar on"; fi
if command -v claude >/dev/null || [ -x ~/.local/bin/claude ]; then ok "usage: Claude Code"; else later "usage: install Claude Code and sign in"; fi
config=${GLANCE_PANEL_CONFIG:-$HOME/.config/glance-panel/config.ini}
if grep -qE '^\[mail\.|^command *=' "$config" 2>/dev/null; then ok "email: in the settings"; else later "email: add your account to $config"; fi
if flatpak info org.telegram.desktop >/dev/null 2>&1; then ok "Telegram"; else later "Telegram: flatpak install flathub org.telegram.desktop, and sign in"; fi

[ "$1" = --check ] && exit $stop
[ $stop = 1 ] && { echo "Not installed."; exit 1; }
units=~/.config/systemd/user
mkdir -p "$units"
rm -f "$units/glance-panel.service"
[ -e "$config" ] || { mkdir -p "$(dirname "$config")" && cp "$here/config.example.ini" "$config" && echo "Settings: $config"; }
cat > "$units/glance-panel.service" <<UNIT
# Written by $here/install.sh
[Unit]
Description=Glance panel: always on the left of the screen
PartOf=graphical-session.target
After=graphical-session.target

[Service]
Environment="GLANCE_PANEL_CONFIG=$config"
ExecStart=/usr/bin/python3 -u "$here/glance_panel.py"
Restart=on-failure
RestartSec=5

[Install]
WantedBy=graphical-session.target
UNIT
systemctl --user daemon-reload && systemctl --user reenable --quiet glance-panel && systemctl --user restart glance-panel && sleep 2 &&
  systemctl --user is-active --quiet glance-panel && echo "Running." || { echo "It did not start: journalctl --user -u glance-panel"; exit 1; }

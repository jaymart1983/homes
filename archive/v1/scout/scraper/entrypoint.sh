#!/usr/bin/env bash
# Xvfb (virtual display) -> x11vnc (VNC server) -> websockify/noVNC (browser VNC)
# -> uvicorn (scrape control API). The relay surfaces the headful browser at
# http://<host>:6080/vnc.html so the Press-&-Hold can be solved from the phone.
set -e
export DISPLAY=:99

# Clear any stale X lock left by a container restart, else Xvfb refuses to start.
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99 2>/dev/null || true

# Screen geometry drives how big the CAPTCHA looks on the phone: noVNC scales the
# whole desktop to fit, so a smaller/portrait screen = a much bigger Press-&-Hold.
# Kept >=900 wide so sites still serve desktop layouts (scraper selectors depend on it).
Xvfb :99 -screen 0 "${SCRAPER_SCREEN:-900x1200x24}" -nolisten tcp &
sleep 1
x11vnc -display :99 -forever -shared -nopw -rfbport 5900 -bg -quiet
websockify --web=/usr/share/novnc 6080 localhost:5900 >/tmp/novnc.log 2>&1 &

exec uvicorn app.main:app --host 0.0.0.0 --port 9100

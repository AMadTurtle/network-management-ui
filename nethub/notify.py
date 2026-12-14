"""Relay NetHub events to a Matrix room (client-server API, access token). Sending runs in a background thread so a slow or
unreachable homeserver never delays polling; messages are rate-limited and the token is stored encrypted and never logged."""
import html
import json
import logging
import re
import threading
import time
import urllib.parse
from collections import deque

from . import crypto, db

log = logging.getLogger("nethub.notify")
RANK = {"info": 0, "warning": 1, "critical": 2}
ICON = {"critical": "\U0001F534", "warning": "\U0001F7E0", "info": "\U0001F7E2"}
RECOVERY = {"device_up", "link_up"}
ROOM_RE = re.compile(r"^[!#][^\s:]+:[A-Za-z0-9.\-\[\]:]+$")
MAX_PER_MIN = 20
_lock, _room_cache = threading.Lock(), {}
_sent = {"matrix": deque(), "discord": deque()}
_suppressed = {"matrix": [0], "discord": [0]}
WEBHOOK_RE = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d{5,25}/[A-Za-z0-9_\-]{20,120}$")
COLOR = {"critical": 0xE74C3C, "warning": 0xF39C12, "info": 0x2ECC71}


class MatrixError(Exception):
    pass


def valid_homeserver(u):
    return bool(re.match(r"^https?://[^\s/]+(/[^\s]*)?$", u or ""))


def token():
    enc = db.get_settings().get("matrix_token_enc")
    return crypto.dec(enc).get("t", "") if enc else ""


def store_token(t):
    db.set_settings({"matrix_token_enc": crypto.enc({"t": t}) if t else ""})


def _http(method, st, path, tok, body=None):
    import requests
    url = st["matrix_homeserver"].rstrip("/") + path
    for attempt in (0, 1):
        try:
            r = requests.request(method, url, json=body, headers={"Authorization": "Bearer " + tok}, timeout=10, verify=bool(st.get("matrix_verify_tls", True)))
        except requests.RequestException as e:
            if attempt:
                raise MatrixError(f"homeserver unreachable: {type(e).__name__}")
            time.sleep(1)
            continue
        if r.status_code == 429 and not attempt:
            try:
                time.sleep(min(10, int(r.json().get("retry_after_ms", 1000)) / 1000))
            except (ValueError, TypeError):
                time.sleep(2)
            continue
        if r.status_code in (401, 403):
            raise MatrixError(f"Matrix refused the access token or the room ({r.status_code}): check the token and that the account has joined the room")
        if r.status_code >= 400:
            raise MatrixError(f"Matrix error {r.status_code}: {r.text[:150]}")
        return r.json()


def _room_id(st, tok):
    room = st["matrix_room"]
    if room.startswith("!"):
        return room
    key = (st["matrix_homeserver"], room)
    if key not in _room_cache:
        _room_cache[key] = _http("GET", st, "/_matrix/client/v3/directory/room/" + urllib.parse.quote(room, safe=""), tok)["room_id"]
    return _room_cache[key]


def send_text(st, tok, text, html_text=None):
    if not valid_homeserver(st.get("matrix_homeserver")):
        raise MatrixError("homeserver must be a URL like https://matrix.example.org")
    if not ROOM_RE.match(st.get("matrix_room") or ""):
        raise MatrixError("room must look like !abc123:example.org or #alerts:example.org")
    if not tok:
        raise MatrixError("no access token saved")
    rid = _room_id(st, tok)
    content = {"msgtype": "m.text", "body": text}
    if html_text:
        content.update(format="org.matrix.custom.html", formatted_body=html_text)
    txn = f"nethub-{int(time.time() * 1000)}-{threading.get_ident()}"
    path = f"/_matrix/client/v3/rooms/{urllib.parse.quote(rid, safe='')}/send/m.room.message/{txn}"
    return _http("PUT", st, path, tok, content).get("event_id")


def _record(ok, err=""):
    db.set_settings({"matrix_last": json.dumps({"ts": time.time(), "ok": ok, "error": err[:300]})})


def format_event(sev, kind, msg, suppressed=0):
    head = f"{ICON.get(sev, '')} {sev.upper()}"
    text = f"{head}: {msg}" + (f"  (+{suppressed} more alerts held back)" if suppressed else "")
    htm = f"<b>{html.escape(head)}</b>: {html.escape(msg)}" + (f"<br/><i>+{suppressed} more alerts held back</i>" if suppressed else "")
    return text, htm


def wanted(st, sev, kind, ch="matrix"):
    if not st.get(ch + "_enabled"):
        return False
    if RANK.get(sev, 0) >= RANK.get(st.get(ch + "_min_severity", "warning"), 1):
        return True
    return bool(st.get(ch + "_recoveries")) and kind in RECOVERY


def event_created(sev, kind, msg):
    """Called by db.add_event for every stored event; returns immediately."""
    try:
        st = db.get_settings()
        chans = [c for c in ("matrix", "discord") if wanted(st, sev, kind, c)]
    except Exception:
        return
    for ch in chans:
        threading.Thread(target=_deliver, args=(ch, st, sev, kind, msg), daemon=True).start()


def _deliver(ch, st, sev, kind, msg):
    now = time.time()
    with _lock:
        q = _sent[ch]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= MAX_PER_MIN:
            _suppressed[ch][0] += 1
            return
        q.append(now)
        held, _suppressed[ch][0] = _suppressed[ch][0], 0
    try:
        if ch == "matrix":
            text, htm = format_event(sev, kind, msg, held)
            send_text(st, token(), text, htm)
            _record(True)
        else:
            discord_send(webhook(), sev, msg, held)
            _record_discord(True)
    except Exception as e:
        log.warning("%s delivery failed: %s", ch, e)
        (_record if ch == "matrix" else _record_discord)(False, str(e))


# ---- Discord (incoming webhook) -------------------------------------------------------------------
def webhook():
    enc = db.get_settings().get("discord_webhook_enc")
    return crypto.dec(enc).get("u", "") if enc else ""


def store_webhook(u):
    db.set_settings({"discord_webhook_enc": crypto.enc({"u": u}) if u else ""})


def _record_discord(ok, err=""):
    db.set_settings({"discord_last": json.dumps({"ts": time.time(), "ok": ok, "error": re.sub(r"https://\S+", "<webhook>", err)[:300]})})


def md_escape(t):
    return re.sub(r"([\\*_`~|>#\[\]()@])", r"\\\1", t)       # a device name must not turn into bold text or an @mention


def discord_send(url, sev, msg, held=0, title=None):
    import requests
    if not WEBHOOK_RE.match(url or ""):
        raise MatrixError("no valid Discord webhook saved (it looks like https://discord.com/api/webhooks/123.../abc...)")
    desc = md_escape(msg)[:3800] + (f"\n_+{held} more alerts held back_" if held else "")
    payload = {"username": "NetHub", "allowed_mentions": {"parse": []},
               "embeds": [{"title": title or f"{ICON.get(sev, '')} {sev.upper()}", "description": desc, "color": COLOR.get(sev, 0x95A5A6),
                           "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())}]}
    for attempt in (0, 1):
        try:
            r = requests.post(url, json=payload, timeout=10)
        except requests.RequestException as e:
            if attempt:
                raise MatrixError(f"Discord unreachable: {type(e).__name__}")
            time.sleep(1)
            continue
        if r.status_code == 429 and not attempt:
            try:
                time.sleep(min(10, float(r.json().get("retry_after", 1))))
            except (ValueError, TypeError):
                time.sleep(2)
            continue
        if r.status_code in (401, 403, 404):
            raise MatrixError(f"Discord rejected the webhook ({r.status_code}): it was probably deleted or the URL is wrong")
        if r.status_code >= 400:
            raise MatrixError(f"Discord error {r.status_code}")
        return True

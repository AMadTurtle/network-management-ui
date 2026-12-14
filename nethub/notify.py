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
_sent, _lock, _suppressed, _room_cache = deque(), threading.Lock(), [0], {}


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


def wanted(st, sev, kind):
    if not st.get("matrix_enabled"):
        return False
    if RANK.get(sev, 0) >= RANK.get(st.get("matrix_min_severity", "warning"), 1):
        return True
    return bool(st.get("matrix_recoveries")) and kind in RECOVERY


def event_created(sev, kind, msg):
    """Called by db.add_event for every stored event; returns immediately."""
    try:
        st = db.get_settings()
        if not wanted(st, sev, kind):
            return
    except Exception:
        return
    threading.Thread(target=_deliver, args=(st, sev, kind, msg), daemon=True).start()


def _deliver(st, sev, kind, msg):
    now = time.time()
    with _lock:
        while _sent and now - _sent[0] > 60:
            _sent.popleft()
        if len(_sent) >= MAX_PER_MIN:
            _suppressed[0] += 1
            return
        _sent.append(now)
        held, _suppressed[0] = _suppressed[0], 0
    try:
        tok = token()
        text, htm = format_event(sev, kind, msg, held)
        send_text(st, tok, text, htm)
        _record(True)
    except Exception as e:
        log.warning("matrix delivery failed: %s", e)
        _record(False, str(e))

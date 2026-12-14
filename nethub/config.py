"""Runtime configuration (environment driven) and tunable defaults."""
import os
from pathlib import Path


def _p(name, default):
    return Path(os.environ.get(name, default))


DATA_DIR = _p("NETHUB_DATA_DIR", "/var/lib/nethub")
DB_PATH = os.environ.get("NETHUB_DB", str(DATA_DIR / "nethub.db"))
KEY_FILE = _p("NETHUB_KEY_FILE", "/etc/nethub/secret.key")
PLUGIN_DIR = _p("NETHUB_PLUGIN_DIR", str(DATA_DIR / "plugins"))
KNOWN_HOSTS = _p("NETHUB_KNOWN_HOSTS", str(DATA_DIR / "known_hosts"))
SECURE_COOKIES = os.environ.get("NETHUB_SECURE_COOKIES", "1") == "1"
# Number of reverse proxies in front (nginx = 1). Only then is X-Forwarded-For trusted; otherwise it could be spoofed.
PROXY_HOPS = int(os.environ.get("NETHUB_PROXY_HOPS", "1" if os.environ.get("NETHUB_BEHIND_PROXY", "0") == "1" else "0") or 0)
IDLE_TIMEOUT = int(os.environ.get("NETHUB_IDLE_TIMEOUT", str(4 * 3600)))

# Runtime-editable (stored in the settings table, these are the defaults).
DEFAULT_SETTINGS = {
    "poll_interval": 60,         # seconds between polls of each device
    "down_after": 2,             # consecutive failed polls before "down"
    "err_threshold": 10,         # new errors in one poll cycle that raise an event
    "workers": 32,               # poller thread pool size (per poller process)
    "metric_retention_days": 30,
    "event_retention_days": 90,
    "backup_interval_hours": 24, # 0 disables scheduled config backups
    "snmp_timeout": 3,
    "event_cooldown": 900,
    "verify_tls": False,         # HTTPS to devices/controllers: False = accept self-signed/mismatched certs
    "matrix_enabled": False,     # relay events to a Matrix room
    "matrix_homeserver": "",     # https://matrix.example.org
    "matrix_room": "",           # !roomid:server or #alias:server
    "matrix_min_severity": "warning",   # info | warning | critical
    "matrix_recoveries": True,   # also send "device is reachable again" / "link up" when a lower threshold hides info events
    "matrix_verify_tls": True,
    "matrix_token_enc": "",      # access token, Fernet-encrypted; never returned by the API
    "matrix_last": "",           # JSON of the last delivery attempt, shown in Settings
    "discord_enabled": False,    # relay events to a Discord channel through a webhook
    "discord_min_severity": "warning",
    "discord_recoveries": True,
    "discord_webhook_enc": "",   # the webhook URL contains a secret token: stored Fernet-encrypted, never returned by the API
    "discord_last": "",
    "ssh_verify_hostkeys": True, # False = also accept changed SSH host keys (e.g. after a reflash)       # seconds before an identical event repeats
}

# Signed self-update (see deploy/nethub-update): the root updater writes the status, the web UI only reads it and drops request files.
UPDATE_STATUS = _p("NETHUB_UPDATE_STATUS", "/var/lib/nethub-update/status.json")
UPDATE_CONF = _p("NETHUB_UPDATE_CONF", "/etc/nethub/update.conf")
UPDATE_SIGNERS = _p("NETHUB_UPDATE_SIGNERS", "/etc/nethub/update-signers.pem")
UPDATE_REQUEST = _p("NETHUB_UPDATE_REQUEST", str(DATA_DIR / "update-request"))

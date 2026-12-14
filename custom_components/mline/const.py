"""Constants for the Alphatel M-LINE integration."""

from __future__ import annotations

DOMAIN = "mline"
MANUFACTURER = "Alphatel"
MODEL = "M-LINE"

CONF_PORT = "port"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_EXTENSIONS = "extensions"
CONF_TRUNKS = "trunks"
CONF_SYNC_TIME_DAILY = "sync_time_daily"
CONF_RESTORE = "restore_after_power_loss"

DEFAULT_SCAN_INTERVAL = 3  # seconds
# Failing this long, the entry is reloaded and shows the error itself.
LOST_AFTER = 60
# Call log and clock are read only every N seconds (one record = 16 bytes at 2400 Bd).
CALLLOG_INTERVAL = 30
MAX_RECORDS_PER_POLL = 40
# Services (redirects, alarms, ...) can also be changed from the phones.
SERVICES_INTERVAL = 60
# Configuration only changes from the exchange's own buttons or from HA.
CONFIG_INTERVAL = 300
# The ringing flags follow the ring cadence; hold "ringing" this many seconds
# after the last ring was seen (TSET ORs 8 polls for the same reason).
RING_HOLD = 9

EVENT_CALL = f"{DOMAIN}_call"
EVENT_RESTORED = f"{DOMAIN}_restored"

# A clock this far behind means the exchange lost power (its clock restarts
# from an old default date when the backup battery is dead).
CLOCK_LOST_DAYS = 30
RESTORE_RETRY = 300  # seconds between restore attempts

SERVICE_SYNC_TIME = "sync_time"
SERVICE_READ_MEMORY = "read_memory"
SERVICE_SET_REDIRECT = "set_redirect"
SERVICE_SET_ALARM = "set_alarm"
SERVICE_SET_ACCESS = "set_access"
SERVICE_CANCEL = "cancel"

REDIRECT_OPTIONS = {
    "off": None,
    "always": 53,
    "busy": 54,
    "no_answer": 55,
    "busy_no_answer": 56,
}
REDIRECT_LABELS = {
    "off": "vypnuto",
    "always": "vždy (53)",
    "busy": "při obsazení (54)",
    "no_answer": "při nepřítomnosti (55)",
    "busy_no_answer": "obsazení i nepřítomnost (56)",
}

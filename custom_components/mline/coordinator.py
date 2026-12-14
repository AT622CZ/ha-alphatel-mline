"""Polling coordinator for the Alphatel M-LINE exchange."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
import logging
import time

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.components import persistent_notification
from homeassistant.util import dt as dt_util
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CALLLOG_INTERVAL,
    CLOCK_LOST_DAYS,
    CONFIG_INTERVAL,
    CONF_RESTORE,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_CALL,
    EVENT_RESTORED,
    LOST_AFTER,
    MAX_RECORDS_PER_POLL,
    RESTORE_RETRY,
    RING_HOLD,
    SERVICES_INTERVAL,
)
from .link import LinkMonitor
from .protocol import (
    EXTENSIONS,
    RESTORED_SERVICES,
    TRUNKS,
    CallRecord,
    MLineClient,
    MLineError,
    RawStatus,
    Services,
    calllog_contains,
    calllog_count,
    calllog_previous,
    calllog_valid_ptr,
    extensions_in,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1


@dataclass
class MLineData:
    """State of the exchange after one poll."""

    raw: RawStatus
    off_hook: set[int]
    ringing: set[int]
    trunk_seized: set[int]
    trunk_ringing: set[int]
    version: int | None = None
    clock: datetime | None = None
    calls_in_memory: int | None = None
    last_call: CallRecord | None = None
    services: Services | None = None
    config: dict[str, bytes] | None = None


@dataclass
class _PollResult:
    raw: RawStatus
    version: int | None = None
    clock: datetime | None = None
    calls_in_memory: int | None = None
    new_calls: list[CallRecord] = field(default_factory=list)
    previous_call: CallRecord | None = None
    call_ptr: int | None = None
    services: Services | None = None
    clock_read: bool = False
    config: dict[str, bytes] | None = None


class MLineCoordinator(DataUpdateCoordinator[MLineData]):
    """Reads live state and new call records from the exchange."""

    config_entry: ConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: MLineClient
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
        )
        self.client = client
        self.link = LinkMonitor(lost_after=LOST_AFTER)
        self.last_ok: datetime | None = None
        self.last_error: str | None = None
        self._store: Store[dict] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._call_ptr: int | None = None
        self._last_calllog_read = 0.0
        # monotonic time each extension / trunk was last seen ringing
        self._ring_seen: dict[int, float] = {}
        self._trunk_ring_seen: dict[int, float] = {}
        self._version: int | None = None
        self._clock: datetime | None = None
        self._calls_in_memory: int | None = None
        self._last_call: CallRecord | None = None
        self._services: Services | None = None
        # Last time of each alarm ("21_once" -> "06:30"), kept while it is off.
        self.alarm_memory: dict[str, str] = {}
        # Services as last seen while the exchange clock was valid (hex).
        self._snapshot: dict[str, str] = {}
        self._last_restore = -RESTORE_RETRY
        self._config: dict[str, bytes] | None = None
        self._last_config_read = -CONFIG_INTERVAL
        self.power_lost = False
        self._last_services_read = -SERVICES_INTERVAL

    # -- communication check --

    @property
    def _issue_id(self) -> str:
        return f"no_communication_{self.config_entry.entry_id}"

    @callback
    def report_lost(self) -> None:
        """Show the loss in Settings > Repairs."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="no_communication",
            translation_placeholders={
                "port": self.client.port,
                "error": self.last_error or "-",
            },
        )

    @callback
    def _link_ok(self) -> None:
        self.link.ok()
        self.last_ok = dt_util.utcnow()
        self.last_error = None
        ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)

    @callback
    def _link_failed(self, err: Exception) -> None:
        self.last_error = str(err)
        if self.link.failed() and self.config_entry.state is ConfigEntryState.LOADED:
            # A reload repeats the setup check. It fails while the device is
            # silent, so the integration itself shows the error until it answers.
            _LOGGER.error("M-LINE: communication lost (%s), reloading", err)
            self.report_lost()
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    async def async_verify(self) -> None:
        """Ask the device right now; raises when it does not answer."""
        try:
            await self.hass.async_add_executor_job(self.client.ping)
        except MLineError as err:
            await self.async_request_refresh()
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_communication",
                translation_placeholders={"port": self.client.port, "error": str(err)},
            ) from err
        await self.async_request_refresh()

    async def async_load(self) -> None:
        stored = await self._store.async_load()
        if stored and calllog_valid_ptr(stored.get("call_ptr", -1)):
            self._call_ptr = stored["call_ptr"]
        if stored:
            self.alarm_memory = dict(stored.get("alarms", {}))
            self._snapshot = dict(stored.get("snapshot", {}))

    async def _save(self) -> None:
        await self._store.async_save(
            {
                "call_ptr": self._call_ptr,
                "alarms": self.alarm_memory,
                "snapshot": self._snapshot,
            }
        )

    @staticmethod
    def _alarm_key(ext: int, daily: bool) -> str:
        return f"{ext}_{'daily' if daily else 'once'}"

    def remembered_alarm(self, ext: int, daily: bool) -> tuple[int, int] | None:
        text = self.alarm_memory.get(self._alarm_key(ext, daily))
        if not text:
            return None
        hour, _, minute = text.partition(":")
        return int(hour), int(minute)

    async def async_remember_alarm(
        self, ext: int, daily: bool, hour_minute: tuple[int, int]
    ) -> None:
        self.alarm_memory[self._alarm_key(ext, daily)] = "%02d:%02d" % hour_minute
        await self._save()
        self.async_update_listeners()

    def _poll(self) -> _PollResult:
        """Runs in the executor."""
        with self.client.session() as pbx:
            result = _PollResult(raw=pbx.read_status())
            if self._version is None:
                result.version = pbx.read_version()
            if time.monotonic() - self._last_calllog_read >= CALLLOG_INTERVAL:
                self._last_calllog_read = time.monotonic()
                result.clock = pbx.read_clock()
                result.clock_read = True
                oldest, write_ptr = pbx.read_calllog_pointers()
                if calllog_valid_ptr(oldest) and calllog_valid_ptr(write_ptr):
                    result.calls_in_memory = calllog_count(oldest, write_ptr)
                    ptr = self._call_ptr
                    if ptr is None or not calllog_contains(ptr, oldest, write_ptr):
                        # First start or log was cleared: don't replay history.
                        result.call_ptr = write_ptr
                    elif ptr != write_ptr:
                        result.new_calls, result.call_ptr = pbx.read_call_records(
                            ptr, write_ptr, MAX_RECORDS_PER_POLL
                        )
                    if (
                        self._last_call is None
                        and not result.new_calls
                        and oldest != write_ptr
                    ):
                        # After a restart show the newest call the exchange holds.
                        newest = calllog_previous(write_ptr)
                        records, _ = pbx.read_call_records(newest, write_ptr, 1)
                        result.previous_call = records[-1] if records else None
                else:
                    _LOGGER.debug(
                        "unexpected call log pointers %#06x %#06x", oldest, write_ptr
                    )
            if time.monotonic() - self._last_services_read >= SERVICES_INTERVAL:
                result.services = pbx.read_services()
                self._last_services_read = time.monotonic()
                if not result.clock_read:  # services are only trusted with a valid clock
                    result.clock = pbx.read_clock()
                    result.clock_read = True
            if time.monotonic() - self._last_config_read >= CONFIG_INTERVAL:
                result.config = pbx.read_config()
                self._last_config_read = time.monotonic()
        return result

    async def _async_update_data(self) -> MLineData:
        try:
            result = await self.hass.async_add_executor_job(self._poll)
        except MLineError as err:
            self._link_failed(err)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="no_communication",
                translation_placeholders={"port": self.client.port, "error": str(err)},
            ) from err
        self._link_ok()

        if result.version is not None:
            self._version = result.version
        if result.clock is not None:
            self._clock = result.clock
        if result.calls_in_memory is not None:
            self._calls_in_memory = result.calls_in_memory
        if result.previous_call is not None:
            self._last_call = result.previous_call  # shown only, no event
        for record in result.new_calls:
            self._last_call = record
            self.fire(EVENT_CALL, record.as_dict())
        if result.config is not None:
            self._config = result.config
        save = False
        if result.clock_read:
            self.power_lost = self._clock_lost(result.clock)
        if self.power_lost:
            await self._async_restore()
        if result.services is not None:
            self._services = result.services
            if result.clock_read and not self.power_lost:
                snapshot = {k: result.services.raw[k].hex() for k in RESTORED_SERVICES}
                if snapshot != self._snapshot:
                    self._snapshot = snapshot
                    save = True
            # Alarms set from the phones become the remembered times.
            for ext in EXTENSIONS:
                for daily in (False, True):
                    alarm = result.services.alarm(ext, daily)
                    key = self._alarm_key(ext, daily)
                    if alarm and self.alarm_memory.get(key) != "%02d:%02d" % alarm:
                        self.alarm_memory[key] = "%02d:%02d" % alarm
                        save = True
        if result.call_ptr is not None and result.call_ptr != self._call_ptr:
            self._call_ptr = result.call_ptr
            save = True
        if save:
            await self._save()

        raw = result.raw
        # The ringing flags follow the ring cadence (1 s on, 4 s off), so a
        # line counts as ringing until it has been quiet for the hold time.
        now = time.monotonic()
        interval = self.update_interval.total_seconds() if self.update_interval else 0
        hold = max(RING_HOLD, 2 * interval + 1)
        ring_mask = raw.ring_mask
        for index, trunk in enumerate(TRUNKS):
            ring_mask |= raw.trunk_ring_mask(index)
            if raw.trunk_ringing(index):
                self._trunk_ring_seen[trunk] = now
            if raw.trunk_seized(index):
                self._trunk_ring_seen.pop(trunk, None)  # answered
        for ext in extensions_in(ring_mask):
            self._ring_seen[ext] = now
        for ext in raw.off_hook:
            self._ring_seen.pop(ext, None)  # picked up
        ringing = {e for e, seen in self._ring_seen.items() if now - seen <= hold}
        trunk_ringing = {
            t for t, seen in self._trunk_ring_seen.items() if now - seen <= hold
        }

        return MLineData(
            raw=raw,
            off_hook=raw.off_hook,
            ringing=ringing,
            trunk_seized={t for i, t in enumerate(TRUNKS) if raw.trunk_seized(i)},
            trunk_ringing=trunk_ringing,
            version=self._version,
            clock=self._clock,
            calls_in_memory=self._calls_in_memory,
            last_call=self._last_call,
            services=self._services,
            config=self._config,
        )

    @property
    def signal(self) -> str:
        """Dispatcher signal carrying (event type, data) for the event entities."""
        return f"{DOMAIN}_{self.config_entry.entry_id}_event"

    def fire(self, event_type: str, data: dict) -> None:
        self.hass.bus.async_fire(event_type, data)
        async_dispatcher_send(self.hass, self.signal, event_type, data)

    @staticmethod
    def _clock_lost(clock: datetime | None) -> bool:
        if clock is None:
            return True
        now = dt_util.now().replace(tzinfo=None)
        return clock < now - timedelta(days=CLOCK_LOST_DAYS)

    async def _async_restore(self) -> None:
        """The exchange forgot everything: write the clock and services back."""
        if not self.config_entry.options.get(CONF_RESTORE, False) or not self._snapshot:
            return
        if time.monotonic() - self._last_restore < RESTORE_RETRY:
            return
        self._last_restore = time.monotonic()
        snapshot = {k: bytes.fromhex(v) for k, v in self._snapshot.items()}
        now = dt_util.now().replace(tzinfo=None)
        try:
            await self.hass.async_add_executor_job(
                self.client.restore_services, snapshot, now
            )
        except (MLineError, ValueError) as err:
            _LOGGER.warning("restore after power loss failed, will retry: %s", err)
            return
        self.power_lost = False
        self._last_services_read = -SERVICES_INTERVAL
        self._last_calllog_read = -CALLLOG_INTERVAL
        _LOGGER.warning("exchange lost power; clock and services restored from HA")
        self.fire(EVENT_RESTORED, {"time": now.isoformat()})
        persistent_notification.async_create(
            self.hass,
            "Ústředna byla bez napájení. Hodiny, přesměrování, buzení a "
            "zpřístupnění státních linek byly obnoveny z Home Assistantu.",
            title="Alphatel M-LINE",
            notification_id=f"{self.config_entry.entry_id}_restored",
        )

    async def async_run(self, method: Callable[..., None], *args) -> None:
        """Run a writing client method, then re-read the services."""
        try:
            await self.hass.async_add_executor_job(method, *args)
        except (MLineError, ValueError) as err:
            raise HomeAssistantError(f"M-LINE: {err}") from err
        self._last_services_read = -SERVICES_INTERVAL
        self._last_config_read = -CONFIG_INTERVAL
        await self.async_request_refresh()

    def data_with(self, services: Services) -> MLineData | None:
        return replace(self.data, services=services) if self.data else None

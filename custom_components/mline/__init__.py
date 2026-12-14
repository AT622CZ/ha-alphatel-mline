"""Alphatel M-LINE / T-LINE PBX integration."""

from __future__ import annotations

import re

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .const import (
    CONF_EXTENSIONS,
    CONF_PORT,
    CONF_SYNC_TIME_DAILY,
    CONF_TRUNKS,
    DOMAIN,
    REDIRECT_OPTIONS,
    SERVICE_CANCEL,
    SERVICE_READ_MEMORY,
    SERVICE_SET_ACCESS,
    SERVICE_SET_ALARM,
    SERVICE_SET_REDIRECT,
    SERVICE_SYNC_TIME,
)
from .coordinator import MLineCoordinator
from .protocol import EXTENSIONS, TRUNKS, MLineClient, MLineError

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TIME,
]

type MLineConfigEntry = ConfigEntry[MLineCoordinator]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

READ_MEMORY_SCHEMA = vol.Schema(
    {
        vol.Required("address"): vol.All(vol.Coerce(int), vol.Range(0, 0xFFFF)),
        vol.Optional("length", default=16): vol.All(
            vol.Coerce(int), vol.Range(1, 256)
        ),
    }
)
_LINE = vol.All(vol.Coerce(int), vol.In(EXTENSIONS))
_TRUNK = vol.All(vol.Coerce(int), vol.In(TRUNKS))
SET_REDIRECT_SCHEMA = vol.Schema(
    {
        vol.Required("line"): _LINE,
        vol.Required("mode"): vol.In(list(REDIRECT_OPTIONS)),
        vol.Optional("target"): _LINE,
    }
)
SET_ALARM_SCHEMA = vol.Schema(
    {
        vol.Required("line"): _LINE,
        vol.Optional("daily", default=False): cv.boolean,
        vol.Optional("time"): vol.Any(None, cv.time),
    }
)
SET_ACCESS_SCHEMA = vol.Schema(
    {
        vol.Required("line"): _LINE,
        vol.Required("trunk"): _TRUNK,
        vol.Required("enabled"): cv.boolean,
    }
)
CANCEL_SCHEMA = vol.Schema(
    {
        vol.Required("what"): vol.In(
            ["redirects", "callbacks", "access", "alarms", "general", "parking"]
        ),
        vol.Optional("line"): _LINE,
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration services."""

    def _coordinators() -> list[MLineCoordinator]:
        return [
            entry.runtime_data
            for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        ]

    async def sync_time(call: ServiceCall) -> None:
        for coordinator in _coordinators():
            await async_sync_time(hass, coordinator)

    async def read_memory(call: ServiceCall) -> ServiceResponse:
        coordinators = _coordinators()
        if not coordinators:
            raise HomeAssistantError("M-LINE is not loaded")
        address = call.data["address"]
        length = min(call.data["length"], 0x10000 - address)
        try:
            data = await hass.async_add_executor_job(
                coordinators[0].client.dump, address, length
            )
        except MLineError as err:
            raise HomeAssistantError(str(err)) from err
        return {"address": f"{address:#06x}", "hex": data.hex(" ")}

    def _first() -> MLineCoordinator:
        coordinators = _coordinators()
        if not coordinators:
            raise HomeAssistantError("M-LINE is not loaded")
        return coordinators[0]

    async def set_redirect(call: ServiceCall) -> None:
        coordinator = _first()
        code = REDIRECT_OPTIONS[call.data["mode"]]
        if code is not None and "target" not in call.data:
            raise HomeAssistantError("target is required for a redirect")
        await coordinator.async_run(
            coordinator.client.set_redirect, call.data["line"], code, call.data.get("target")
        )

    async def set_alarm(call: ServiceCall) -> None:
        coordinator = _first()
        when = call.data.get("time")
        await coordinator.async_run(
            coordinator.client.set_alarm,
            call.data["line"],
            call.data["daily"],
            (when.hour, when.minute) if when else None,
        )

    async def set_access(call: ServiceCall) -> None:
        coordinator = _first()
        await coordinator.async_run(
            coordinator.client.set_access,
            call.data["line"],
            call.data["trunk"],
            call.data["enabled"],
        )

    async def cancel(call: ServiceCall) -> None:
        coordinator = _first()
        client = coordinator.client
        what, line = call.data["what"], call.data.get("line")
        if what == "parking":
            await coordinator.async_run(client.clear_parking)
        elif what == "general":
            await coordinator.async_run(client.cancel_general, None)
        elif line is None:
            await coordinator.async_run(client.cancel_all, what)
        elif what == "redirects":
            await coordinator.async_run(client.set_redirect, line, None, None)
        elif what == "callbacks":
            await coordinator.async_run(client.cancel_callback, line)
        elif what == "alarms":
            await coordinator.async_run(client.set_alarm, line, False, None)
            await coordinator.async_run(client.set_alarm, line, True, None)
        elif what == "access":
            for trunk in TRUNKS:
                await coordinator.async_run(client.set_access, line, trunk, False)

    hass.services.async_register(
        DOMAIN, SERVICE_SET_REDIRECT, set_redirect, schema=SET_REDIRECT_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_SET_ALARM, set_alarm, schema=SET_ALARM_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_SET_ACCESS, set_access, schema=SET_ACCESS_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_CANCEL, cancel, schema=CANCEL_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_SYNC_TIME, sync_time)
    hass.services.async_register(
        DOMAIN,
        SERVICE_READ_MEMORY,
        read_memory,
        schema=READ_MEMORY_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    return True


async def async_sync_time(hass: HomeAssistant, coordinator: MLineCoordinator) -> None:
    """Write the current local time into the exchange."""
    try:
        await hass.async_add_executor_job(
            coordinator.client.set_clock, dt_util.now().replace(tzinfo=None)
        )
    except MLineError as err:
        raise HomeAssistantError(f"M-LINE: {err}") from err


async def async_setup_entry(hass: HomeAssistant, entry: MLineConfigEntry) -> bool:
    """Set up the exchange from a config entry."""
    client = MLineClient(entry.data[CONF_PORT])
    coordinator = MLineCoordinator(hass, entry, client)
    await coordinator.async_load()
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        # Shown as an error of the integration; HA keeps retrying on its own.
        coordinator.report_lost()
        await hass.async_add_executor_job(client.close)  # free the port
        raise
    entry.runtime_data = coordinator

    if entry.options.get(CONF_SYNC_TIME_DAILY, False):

        @callback
        def _daily_sync(now) -> None:
            entry.async_create_background_task(
                hass, async_sync_time(hass, coordinator), "mline_daily_time_sync"
            )

        entry.async_on_unload(
            async_track_time_change(hass, _daily_sync, hour=3, minute=5, second=0)
        )

    _remove_stale_entities(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


# Buttons replaced by the alarm switches.
_OBSOLETE_KEYS = re.compile(r"^cancel_alarm_(once|daily)_\d+$")


@callback
def _remove_stale_entities(hass: HomeAssistant, entry: MLineConfigEntry) -> None:
    """Drop entities of lines that were unticked in the options."""
    extensions = {int(e) for e in entry.options.get(CONF_EXTENSIONS, EXTENSIONS)}
    trunks = {int(t) for t in entry.options.get(CONF_TRUNKS, TRUNKS)}
    registry = er.async_get(hass)
    prefix = f"{entry.entry_id}_"
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        key = entity.unique_id.removeprefix(prefix)
        lines = [int(n) for n in re.findall(r"(?<=_)\d{2}(?=_|$)", key)]
        stale = any(
            (n in EXTENSIONS and n not in extensions) or (n in TRUNKS and n not in trunks)
            for n in lines
        )
        if stale or _OBSOLETE_KEYS.match(key):
            registry.async_remove(entity.entity_id)


async def async_unload_entry(hass: HomeAssistant, entry: MLineConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await hass.async_add_executor_job(entry.runtime_data.client.close)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Forget the "no communication" issue together with the entry."""
    ir.async_delete_issue(hass, DOMAIN, f"no_communication_{entry.entry_id}")

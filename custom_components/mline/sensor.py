"""Sensors of the Alphatel M-LINE exchange."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import MLineConfigEntry
from .coordinator import MLineCoordinator
from .entity import MLineEntity
from .protocol import CALLLOG_CAPACITY
from .services_entities import ServiceEntity, configured_lines


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MLineConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [
            LastCallSensor(coordinator),
            CallsInMemorySensor(coordinator),
            ClockSensor(coordinator),
            VersionSensor(coordinator),
            RawStatusSensor(coordinator),
            ParkedSensor(coordinator),
            RawServicesSensor(coordinator),
            *(CallbackSensor(coordinator, ext) for ext in configured_lines(entry)[0]),
        ]
    )


class CallbackSensor(ServiceEntity, SensorEntity):
    """Pending call-back (service 4): the line that will be rung back."""

    _attr_icon = "mdi:phone-return"

    def __init__(self, coordinator: MLineCoordinator, ext: int) -> None:
        super().__init__(coordinator, f"callback_{ext}")
        self._attr_name = f"Linka {ext} zpětné vyzvonění"
        self.ext = ext

    @property
    def native_value(self) -> str | None:
        services = self.services
        if services is None:
            return None
        target = services.callback(self.ext)
        return str(target) if target else "žádné"


class ParkedSensor(ServiceEntity, SensorEntity):
    """Calls waiting on parking places 1..6."""

    _attr_icon = "mdi:parking"
    _attr_name = "Zaparkované hovory"

    def __init__(self, coordinator: MLineCoordinator) -> None:
        super().__init__(coordinator, "parked")

    @property
    def native_value(self) -> int | None:
        services = self.services
        return services.parked if services else None


class RawServicesSensor(ServiceEntity, SensorEntity):
    """Raw service bytes, for checking the decoding."""

    _attr_icon = "mdi:code-braces"
    _attr_name = "Surová data služeb"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: MLineCoordinator) -> None:
        super().__init__(coordinator, "raw_services")

    @property
    def native_value(self) -> str | None:
        return "ok" if self.services else None

    @property
    def extra_state_attributes(self) -> dict[str, str] | None:
        services = self.services
        return services.as_dict() if services else None


class LastCallSensor(MLineEntity, SensorEntity):
    """Last call taken from the call log (evidence hovorů)."""

    _attr_icon = "mdi:phone-outgoing"
    _attr_name = "Poslední odchozí hovor"

    def __init__(self, coordinator: MLineCoordinator) -> None:
        super().__init__(coordinator, "last_call")

    @property
    def native_value(self) -> str | None:
        call = self.coordinator.data.last_call if self.coordinator.data else None
        return call.number if call else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        call = self.coordinator.data.last_call if self.coordinator.data else None
        return call.as_dict() if call else None


class CallsInMemorySensor(MLineEntity, SensorEntity):
    """Number of records in the exchange call log."""

    _attr_icon = "mdi:database"
    _attr_name = "Záznamy hovorů v paměti"
    _attr_native_unit_of_measurement = "záznamů"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: MLineCoordinator) -> None:
        super().__init__(coordinator, "calls_in_memory")

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data.calls_in_memory if self.coordinator.data else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"capacity": CALLLOG_CAPACITY}


class ClockSensor(MLineEntity, SensorEntity):
    """Real time clock of the exchange."""

    _attr_icon = "mdi:clock-outline"
    _attr_name = "Čas ústředny"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: MLineCoordinator) -> None:
        super().__init__(coordinator, "clock")

    @property
    def native_value(self) -> str | None:
        clock = self.coordinator.data.clock if self.coordinator.data else None
        return clock.strftime("%d.%m.%Y %H:%M") if clock else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        clock = self.coordinator.data.clock if self.coordinator.data else None
        if clock is None:
            return None
        now = dt_util.now().replace(tzinfo=None)
        return {"drift_minutes": round((clock - now).total_seconds() / 60)}


class VersionSensor(MLineEntity, SensorEntity):
    """Firmware version byte."""

    _attr_icon = "mdi:chip"
    _attr_name = "Verze firmware"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: MLineCoordinator) -> None:
        super().__init__(coordinator, "version")

    @property
    def native_value(self) -> str | None:
        version = self.coordinator.data.version if self.coordinator.data else None
        return f"{version:#04x}" if version is not None else None


class RawStatusSensor(MLineEntity, SensorEntity):
    """Raw status bytes, for verifying the decoding."""

    _attr_icon = "mdi:code-braces"
    _attr_name = "Surový stav"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: MLineCoordinator) -> None:
        super().__init__(coordinator, "raw_status")

    @property
    def native_value(self) -> str | None:
        if self.coordinator.data is None:
            return None
        return " ".join(self.coordinator.data.raw.as_dict().values())

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.raw.as_dict()

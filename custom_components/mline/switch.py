"""Trunk access per extension (services 5 91..94 / 6 91..94)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MLineConfigEntry
from .config_entities import config_entities
from .coordinator import MLineCoordinator
from .protocol import BitField
from .services_entities import ServiceEntity, configured_lines


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MLineConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    extensions, trunks = configured_lines(entry)
    entities: list[SwitchEntity] = [
        AccessSwitch(coordinator, ext, trunk) for ext in extensions for trunk in trunks
    ]
    entities += [
        AlarmSwitch(coordinator, ext, daily) for ext in extensions for daily in (False, True)
    ]
    entities += config_entities(coordinator, BitField)
    async_add_entities(entities)


class AlarmSwitch(ServiceEntity, SwitchEntity):
    """On = the exchange will ring this extension at the alarm time."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MLineCoordinator, ext: int, daily: bool) -> None:
        super().__init__(coordinator, f"alarm_{'daily' if daily else 'once'}_on_{ext}")
        self._attr_name = f"Linka {ext} buzení {'denně' if daily else 'jednou'} zapnuto"
        self._attr_icon = "mdi:alarm-check"
        self.ext = ext
        self.daily = daily

    @property
    def is_on(self) -> bool | None:
        services = self.services
        return services.alarm(self.ext, self.daily) is not None if services else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        hour_minute = self.coordinator.remembered_alarm(self.ext, self.daily)
        if hour_minute is None:
            raise HomeAssistantError("Nejdřív nastavte čas buzení.")
        await self.coordinator.async_run(
            self.coordinator.client.set_alarm, self.ext, self.daily, hour_minute
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_run(
            self.coordinator.client.set_alarm, self.ext, self.daily, None
        )


class AccessSwitch(ServiceEntity, SwitchEntity):
    """On = the extension rings for incoming calls on this trunk."""

    _attr_icon = "mdi:phone-incoming"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MLineCoordinator, ext: int, trunk: int) -> None:
        super().__init__(coordinator, f"access_{ext}_{trunk}")
        self._attr_name = f"Linka {ext} zvoní ze státní {trunk}"
        self.ext = ext
        self.trunk = trunk

    @property
    def is_on(self) -> bool | None:
        services = self.services
        return services.access(self.ext, self.trunk) if services else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_run(
            self.coordinator.client.set_access, self.ext, self.trunk, True
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_run(
            self.coordinator.client.set_access, self.ext, self.trunk, False
        )

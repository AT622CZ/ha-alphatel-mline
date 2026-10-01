"""Wake-up alarms (services 75 / 76) per extension."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MLineConfigEntry
from .config_entities import DayNightTime
from .coordinator import MLineCoordinator
from .services_entities import ServiceEntity, configured_lines


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MLineConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    extensions, _ = configured_lines(entry)
    entities: list[TimeEntity] = [
        AlarmTime(coordinator, ext, daily) for ext in extensions for daily in (False, True)
    ]
    entities += [DayNightTime(coordinator, False), DayNightTime(coordinator, True)]
    async_add_entities(entities)


class AlarmTime(ServiceEntity, TimeEntity):
    """Alarm time; the switch 'buzení ... zapnuto' turns the alarm on and off."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MLineCoordinator, ext: int, daily: bool) -> None:
        super().__init__(coordinator, f"alarm_{'daily' if daily else 'once'}_{ext}")
        self._attr_name = f"Linka {ext} buzení {'denně' if daily else 'jednou'}"
        self._attr_icon = "mdi:alarm-multiple" if daily else "mdi:alarm"
        self.ext = ext
        self.daily = daily

    @property
    def native_value(self) -> time | None:
        alarm = self._active or self.coordinator.remembered_alarm(self.ext, self.daily)
        return time(alarm[0], alarm[1]) if alarm else None

    @property
    def _active(self) -> tuple[int, int] | None:
        services = self.services
        return services.alarm(self.ext, self.daily) if services else None

    @property
    def extra_state_attributes(self) -> dict[str, bool]:
        return {"enabled": self._active is not None}

    async def async_set_value(self, value: time) -> None:
        hour_minute = (value.hour, value.minute)
        await self.coordinator.async_remember_alarm(self.ext, self.daily, hour_minute)
        if self._active is not None:  # running alarm: move it right away
            await self.coordinator.async_run(
                self.coordinator.client.set_alarm, self.ext, self.daily, hour_minute
            )

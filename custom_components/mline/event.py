"""Event entities: make the integration's events visible on the device page."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MLineConfigEntry
from .const import EVENT_CALL, EVENT_RESTORED
from .coordinator import MLineCoordinator
from .entity import MLineEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MLineConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    c = entry.runtime_data
    async_add_entities(
        [
            BusEvent(c, "event_call", "Odchozí hovor", "mdi:phone-outgoing", EVENT_CALL),
            BusEvent(c, "event_restored", "Obnova po výpadku napájení",
                     "mdi:power-plug", EVENT_RESTORED),
        ]  # fmt: skip
    )


class BusEvent(MLineEntity, EventEntity):
    """Mirrors one bus event (same name and data) as an entity."""

    def __init__(
        self, coordinator: MLineCoordinator, key: str, name: str, icon: str, event: str
    ) -> None:
        super().__init__(coordinator, key)
        self._attr_name = name
        self._attr_icon = icon
        self._attr_event_types = [event]
        self._event = event

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self.coordinator.signal, self._handle)
        )

    @callback
    def _handle(self, event_type: str, data: dict) -> None:
        if event_type == self._event:
            self._trigger_event(event_type, data)
            self.async_write_ha_state()

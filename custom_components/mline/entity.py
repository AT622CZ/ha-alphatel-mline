"""Base entity for the Alphatel M-LINE integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL
from .coordinator import MLineCoordinator


class MLineEntity(CoordinatorEntity[MLineCoordinator]):
    """Entity attached to the exchange device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: MLineCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        version = coordinator.data.version if coordinator.data else None
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=f"{MANUFACTURER} {MODEL}",
            sw_version=f"{version:#04x}" if version is not None else None,
        )

"""Line state sensors of the Alphatel M-LINE exchange."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MLineConfigEntry
from .const import CONF_EXTENSIONS, CONF_TRUNKS
from .coordinator import MLineCoordinator, MLineData
from .entity import MLineEntity
from .protocol import EXTENSIONS, TRUNKS
from .services_entities import ServiceEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MLineConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    extensions = [int(e) for e in entry.options.get(CONF_EXTENSIONS, EXTENSIONS)]
    trunks = [int(t) for t in entry.options.get(CONF_TRUNKS, TRUNKS)]
    entities: list[BinarySensorEntity] = [CommunicationSensor(coordinator)]
    for ext in extensions:
        entities.append(ExtensionOffHook(coordinator, ext))
        entities.append(ExtensionRinging(coordinator, ext))
    for trunk in trunks:
        entities.append(TrunkSeized(coordinator, trunk))
        entities.append(TrunkRinging(coordinator, trunk))
        entities.append(GeneralAccess(coordinator, trunk))
    entities.append(RedirectLock(coordinator))
    async_add_entities(entities)


class CommunicationSensor(MLineEntity, BinarySensorEntity):
    """On while the device really answers; stays available when it does not."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Komunikace"

    def __init__(self, coordinator: MLineCoordinator) -> None:
        super().__init__(coordinator, "communication")

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.last_update_success

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        # last_ok only while lost: it would otherwise change with every poll.
        lost = not self.coordinator.last_update_success
        return {
            "port": self.coordinator.client.port,
            "last_ok": self.coordinator.last_ok if lost else None,
            "error": self.coordinator.last_error if lost else None,
        }


class GeneralAccess(ServiceEntity, BinarySensorEntity):
    """Service 7 91..94: all phones ring for this trunk."""

    _attr_icon = "mdi:phone-ring-outline"
    _attr_translation_key = "yes_no"

    def __init__(self, coordinator: MLineCoordinator, trunk: int) -> None:
        super().__init__(coordinator, f"general_access_{trunk}")
        self._attr_name = f"Státní linka {trunk} generální zpřístupnění"
        self.trunk = trunk

    @property
    def is_on(self) -> bool | None:
        services = self.services
        return services.general(self.trunk) if services else None


class RedirectLock(ServiceEntity, BinarySensorEntity):
    """Service 73 2: redirects cannot be changed from the phones."""

    _attr_icon = "mdi:lock"
    _attr_name = "Blokování přesměrování"
    _attr_translation_key = "yes_no"

    def __init__(self, coordinator: MLineCoordinator) -> None:
        super().__init__(coordinator, "redirect_lock")

    @property
    def is_on(self) -> bool | None:
        services = self.services
        return services.redirect_locked if services else None


class _LineSensor(MLineEntity, BinarySensorEntity):
    _attr_translation_key = "yes_no"
    _icon_on = "mdi:phone"
    _icon_off = "mdi:phone"

    def __init__(self, coordinator: MLineCoordinator, line: int, key: str) -> None:
        super().__init__(coordinator, f"{key}_{line}")
        self.line = line

    def _value(self, data: MLineData) -> bool:
        raise NotImplementedError

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return self._value(self.coordinator.data)

    @property
    def icon(self) -> str:
        return self._icon_on if self.is_on else self._icon_off


class ExtensionOffHook(_LineSensor):
    """Handset lifted."""

    _icon_on = "mdi:phone-in-talk"
    _icon_off = "mdi:phone-hangup"

    def __init__(self, coordinator: MLineCoordinator, line: int) -> None:
        super().__init__(coordinator, line, "offhook")
        self._attr_name = f"Linka {line} vyvěšeno"

    def _value(self, data: MLineData) -> bool:
        return self.line in data.off_hook


class ExtensionRinging(_LineSensor):
    """Extension is ringing."""

    _icon_on = "mdi:phone-ring"
    _icon_off = "mdi:phone-outline"

    def __init__(self, coordinator: MLineCoordinator, line: int) -> None:
        super().__init__(coordinator, line, "ringing")
        self._attr_name = f"Linka {line} zvoní"

    def _value(self, data: MLineData) -> bool:
        return self.line in data.ringing


class TrunkSeized(_LineSensor):
    """Trunk (státní linka) is in use."""

    _icon_on = "mdi:phone-classic"
    _icon_off = "mdi:phone-classic-off"

    def __init__(self, coordinator: MLineCoordinator, line: int) -> None:
        super().__init__(coordinator, line, "trunk_seized")
        self._attr_name = f"Státní linka {line} obsazena"

    def _value(self, data: MLineData) -> bool:
        return self.line in data.trunk_seized

    @property
    def extra_state_attributes(self) -> dict[str, str] | None:
        if self.coordinator.data is None:
            return None
        state = self.coordinator.data.raw.trunk_state[TRUNKS.index(self.line)]
        return {"raw_state": f"{state:#04x}"}


class TrunkRinging(_LineSensor):
    """Incoming call on a trunk."""

    _icon_on = "mdi:phone-incoming"
    _icon_off = "mdi:phone-classic"

    def __init__(self, coordinator: MLineCoordinator, line: int) -> None:
        super().__init__(coordinator, line, "trunk_ringing")
        self._attr_name = f"Státní linka {line} příchozí"

    def _value(self, data: MLineData) -> bool:
        return self.line in data.trunk_ringing

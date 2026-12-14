"""Buttons of the Alphatel M-LINE exchange."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MLineConfigEntry, async_sync_time
from .coordinator import MLineCoordinator
from .entity import MLineEntity
from .services_entities import ServiceEntity, configured_lines

GLOBAL_CANCELS = {
    "redirects": ("Zrušit všechna přesměrování", "mdi:phone-remove"),
    "callbacks": ("Zrušit všechna zpětná vyzvonění", "mdi:phone-return"),
    "access": ("Zrušit všechna zpřístupnění", "mdi:phone-off"),
    "alarms": ("Zrušit všechna buzení", "mdi:alarm-off"),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MLineConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    c = entry.runtime_data
    client = c.client
    extensions, _ = configured_lines(entry)
    entities: list[ButtonEntity] = [SyncTimeButton(c), VerifyButton(c)]
    for ext in extensions:
        entities += [
            ActionButton(c, f"cancel_callback_{ext}", f"Linka {ext} zrušit zpětné vyzvonění",
                         "mdi:phone-return", client.cancel_callback, ext),
        ]  # fmt: skip
    for kind, (name, icon) in GLOBAL_CANCELS.items():
        entities.append(ActionButton(c, f"cancel_all_{kind}", name, icon, client.cancel_all, kind))
    entities += [
        ActionButton(c, "cancel_general", "Zrušit generální zpřístupnění", "mdi:phone-cancel",
                     client.cancel_general, None),
        ActionButton(c, "clear_parking", "Úklid parkoviště", "mdi:parking",
                     client.clear_parking),
    ]  # fmt: skip
    async_add_entities(entities)


class SyncTimeButton(MLineEntity, ButtonEntity):
    """Write Home Assistant's local time into the exchange."""

    _attr_icon = "mdi:clock-check-outline"
    _attr_name = "Nastavit čas ústředny"

    def __init__(self, coordinator: MLineCoordinator) -> None:
        super().__init__(coordinator, "sync_time")

    async def async_press(self) -> None:
        await async_sync_time(self.hass, self.coordinator)


class VerifyButton(MLineEntity, ButtonEntity):
    """Ask the device now; pressing fails with an error when it is silent."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:lan-check"
    _attr_name = "Ověřit komunikaci"

    def __init__(self, coordinator: MLineCoordinator) -> None:
        super().__init__(coordinator, "verify_communication")

    @property
    def available(self) -> bool:
        return True

    async def async_press(self) -> None:
        await self.coordinator.async_verify()


class ActionButton(ServiceEntity, ButtonEntity):
    """Runs one service-changing client method."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: MLineCoordinator,
        key: str,
        name: str,
        icon: str,
        method: Callable[..., None | Awaitable[None]],
        *args,
    ) -> None:
        super().__init__(coordinator, key)
        self._attr_name = name
        self._attr_icon = icon
        self._method = method
        self._args = args

    async def async_press(self) -> None:
        await self.coordinator.async_run(self._method, *self._args)

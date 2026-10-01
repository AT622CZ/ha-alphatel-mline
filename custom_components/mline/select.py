"""Call redirection (services 53..56) per extension."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MLineConfigEntry
from .config_entities import config_entities
from .const import REDIRECT_LABELS, REDIRECT_OPTIONS
from .protocol import ChoiceField
from .coordinator import MLineCoordinator
from .services_entities import ServiceEntity, configured_lines

_LABEL_TO_KEY = {label: key for key, label in REDIRECT_LABELS.items()}
_CODE_TO_KEY = {code: key for key, code in REDIRECT_OPTIONS.items() if code}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MLineConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    extensions, _ = configured_lines(entry)
    entities: list[SelectEntity] = []
    for ext in extensions:
        targets = [e for e in extensions if e != ext]
        mode = RedirectModeSelect(coordinator, ext, targets)
        entities += [mode, RedirectTargetSelect(coordinator, ext, targets, mode)]
    entities += config_entities(coordinator, ChoiceField)
    async_add_entities(entities)


class RedirectModeSelect(ServiceEntity, SelectEntity):
    """Linka X přesměrování: vypnuto / vždy / při obsazení / ..."""

    _attr_icon = "mdi:phone-forward"
    _attr_options = list(REDIRECT_LABELS.values())
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MLineCoordinator, ext: int, targets: list[int]) -> None:
        super().__init__(coordinator, f"redirect_mode_{ext}")
        self._attr_name = f"Linka {ext} přesměrování"
        self.ext = ext
        # Target chosen in the UI while the redirect is off.
        self.pending_target: int | None = targets[0] if targets else None

    @property
    def current_target(self) -> int | None:
        services = self.services
        redirect = services.redirect(self.ext) if services else None
        return redirect[1] if redirect else self.pending_target

    @property
    def current_option(self) -> str | None:
        services = self.services
        if services is None:
            return None
        redirect = services.redirect(self.ext)
        key = _CODE_TO_KEY[redirect[0]] if redirect else "off"
        return REDIRECT_LABELS[key]

    async def async_select_option(self, option: str) -> None:
        code = REDIRECT_OPTIONS[_LABEL_TO_KEY[option]]
        target = self.current_target
        if code is not None and target is None:
            raise HomeAssistantError("Nejdřív vyberte, kam přesměrovat.")
        await self.coordinator.async_run(
            self.coordinator.client.set_redirect, self.ext, code, target
        )


class RedirectTargetSelect(ServiceEntity, SelectEntity):
    """Linka X přesměrovat na 21..38."""

    _attr_icon = "mdi:phone-forward-outline"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: MLineCoordinator,
        ext: int,
        targets: list[int],
        mode: RedirectModeSelect,
    ) -> None:
        super().__init__(coordinator, f"redirect_target_{ext}")
        self._attr_name = f"Linka {ext} přesměrovat na"
        self._attr_options = [str(t) for t in targets]
        self.ext = ext
        self._mode = mode

    @property
    def current_option(self) -> str | None:
        target = self._mode.current_target
        return str(target) if target is not None else None

    async def async_select_option(self, option: str) -> None:
        target = int(option)
        services = self.services
        redirect = services.redirect(self.ext) if services else None
        self._mode.pending_target = target
        if redirect is None:
            self.async_write_ha_state()  # applied when a mode is chosen
            return
        await self.coordinator.async_run(
            self.coordinator.client.set_redirect, self.ext, redirect[0], target
        )

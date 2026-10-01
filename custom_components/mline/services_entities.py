"""Shared helpers for entities that show/change exchange services."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry

from .const import CONF_EXTENSIONS, CONF_TRUNKS
from .entity import MLineEntity
from .protocol import EXTENSIONS, TRUNKS, Services


def configured_lines(entry: ConfigEntry) -> tuple[list[int], list[int]]:
    extensions = [int(e) for e in entry.options.get(CONF_EXTENSIONS, EXTENSIONS)]
    trunks = [int(t) for t in entry.options.get(CONF_TRUNKS, TRUNKS)]
    return sorted(extensions), sorted(trunks)


class ServiceEntity(MLineEntity):
    """Available once the service block has been read."""

    @property
    def services(self) -> Services | None:
        data = self.coordinator.data
        return data.services if data else None

    @property
    def available(self) -> bool:
        return super().available and self.services is not None

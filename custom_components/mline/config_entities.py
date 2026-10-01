"""Entities for the exchange configuration (TSET "Nastavení").

Every entity is one field of a configuration region; a change rewrites only
that field and ends the session with the "apply configuration" command.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.time import TimeEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfTime

from .coordinator import MLineCoordinator
from .entity import MLineEntity
from .protocol import (
    BitField,
    ChoiceField,
    NumberField,
    decode_day_night,
    extension_fields,
    global_fields,
    night_line_fields,
    trunk_fields,
)
from .services_entities import configured_lines

CALL_CLASS_LABELS = {
    "local": "místní (nn)",
    "regional": "příměstské (9n)",
    "national": "meziměstské (0n)",
    "international": "mezistátní (00)",
}
CALL_LOG_LABELS = {"off": "ne", "pulses": "při impulsech 16 kHz", "always": "vždy"}
DIAL_IN_LABELS = {"off": "vypnutá", "day": "ve dne", "night": "v noci", "both": "ve dne i v noci"}
DAY_LABELS = {"sun": "v neděli", "mon": "v pondělí", "tue": "v úterý", "wed": "ve středu",
              "thu": "ve čtvrtek", "fri": "v pátek", "sat": "v sobotu"}  # fmt: skip
TIMER_LABELS = {
    "trunk_dial_delay": "Zpoždění volby na státní linku",
    "redirect_delay": "Zpoždění přesměrování (55, 56)",
    "ring_after_transfer": "Doba vyzvánění po přepojení",
    "ring_on_return": "Doba vyzvánění při návratu po přepojení",
    "wait_for_transfer": "Doba vyčkání na přepojení po napojení",
    "ring_after_dial_in": "Doba vyzvánění na pobočce po provolbě",
    "ring_after_failed_dial_in": "Doba vyzvánění po neúspěšné provolbě",
    "door_open": "Doba otevírání dveří el. zámkem",
    "trunk_flash": "Délka flash na státní lince",
}


@dataclass(frozen=True)
class _Spec:
    key: str  # unique id suffix
    name: str
    field: Any  # BitField | ChoiceField | NumberField
    labels: dict[str, str] | None = None
    icon: str | None = None
    enabled: bool = True


def _permission_specs(prefix: str, who: str, fields: dict) -> list[_Spec]:
    specs = [
        _Spec(f"{prefix}_class", f"{who} oprávnění volání", fields["call_class"],
              CALL_CLASS_LABELS, "mdi:phone-lock"),
        _Spec(f"{prefix}_service7", f"{who} napojení do hovoru a parkování",
              fields["service7"], icon="mdi:phone-plus"),
        _Spec(f"{prefix}_privileged", f"{who} privilegované služby",
              fields["privileged"], icon="mdi:shield-account"),
    ]  # fmt: skip
    return specs


def build_specs(entry: ConfigEntry) -> list[_Spec]:
    extensions, trunks = configured_lines(entry)
    specs: list[_Spec] = []
    for ext in extensions:
        f = extension_fields(ext)
        who = f"Linka {ext}"
        specs += _permission_specs(f"cfg_ext_{ext}", who, f)
        for trunk in trunks:
            specs += [
                _Spec(f"cfg_in_{ext}_{trunk}", f"{who} smí zpřístupnit státní {trunk}",
                      f[f"in_{trunk}"], icon="mdi:phone-incoming"),
                _Spec(f"cfg_out_{ext}_{trunk}", f"{who} smí volat přes státní {trunk}",
                      f[f"out_{trunk}"], icon="mdi:phone-outgoing"),
                _Spec(f"cfg_ring_day_{ext}_{trunk}", f"{who} zvoní ve dne ze státní {trunk}",
                      f[f"ring_day_{trunk}"], icon="mdi:weather-sunny"),
                _Spec(f"cfg_ring_night_{ext}_{trunk}", f"{who} zvoní v noci ze státní {trunk}",
                      f[f"ring_night_{trunk}"], icon="mdi:weather-night"),
            ]  # fmt: skip
        door = {"off": "nevyzvání"}
        specs += [
            _Spec(f"cfg_night00_{ext}", f"{who} v noci oprávnění podle linky 00",
                  f["night_by_00"], icon="mdi:weather-night"),
            _Spec(f"cfg_no_notify_{ext}",
                  f"{who} zákaz upozorňování, okružního a kódového volání",
                  f["no_notify"], icon="mdi:bell-off", enabled=False),
            _Spec(f"cfg_direct_trunk_{ext}", f"{who} přímý přístup ke státním linkám",
                  f["direct_trunk"], icon="mdi:phone-dial", enabled=False),
            _Spec(f"cfg_switch_m8_{ext}", f"{who} spíná univerzální spínač (mód M8)",
                  f["switch_m8"], icon="mdi:electric-switch", enabled=False),
            _Spec(f"cfg_flash_{ext}", f"{who} obsluha tlačítkem Flash",
                  f["flash"], icon="mdi:flash", enabled=False),
            _Spec(f"cfg_door1_{ext}", f"{who} vrátný 1 tlačítko", f["door1"], door,
                  "mdi:doorbell", enabled=False),
            _Spec(f"cfg_door2_{ext}", f"{who} vrátný 2 tlačítko", f["door2"], door,
                  "mdi:doorbell", enabled=False),
        ]  # fmt: skip

    night = night_line_fields()
    specs += _permission_specs("cfg_line00", "Noční linka 00", night)
    for trunk in trunks:
        specs.append(
            _Spec(f"cfg_line00_out_{trunk}", f"Noční linka 00 smí volat přes státní {trunk}",
                  night[f"out_{trunk}"], icon="mdi:phone-outgoing")
        )  # fmt: skip
        t = trunk_fields(trunk)
        who = f"Státní linka {trunk}"
        specs += [
            _Spec(f"cfg_call_log_{trunk}", f"{who} evidence hovorů", t["call_log"],
                  CALL_LOG_LABELS, "mdi:notebook"),
            _Spec(f"cfg_general_allowed_{trunk}",
                  f"{who} generální zpřístupnění a převzetí vyzvánění povoleno",
                  t["general_access_allowed"], icon="mdi:phone-ring-outline"),
            _Spec(f"cfg_dtmf_{trunk}", f"{who} tónová volba (DTMF)", t["dtmf"],
                  icon="mdi:dialpad"),
            _Spec(f"cfg_dial_in_{trunk}", f"{who} provolba", t["dial_in"], DIAL_IN_LABELS,
                  "mdi:phone-forward"),
        ]  # fmt: skip

    g = global_fields()
    fax = {"off": "vypnuto"}
    specs.append(_Spec("cfg_fax_line", "Rychlé přepojení (fax) na linku", g["fax_line"],
                       fax, "mdi:fax", enabled=False))  # fmt: skip
    for n in range(1, 5):
        specs.append(_Spec(f"cfg_switch_mode_{n}", f"Univerzální spínač {n} mód",
                           g[f"switch_mode_{n}"], None, "mdi:electric-switch",
                           enabled=False))  # fmt: skip
    for day, label in DAY_LABELS.items():
        specs.append(_Spec(f"cfg_night_{day}", f"Noční provoz celý den {label}",
                           g[f"night_{day}"], icon="mdi:weather-night"))  # fmt: skip
    for name, label in TIMER_LABELS.items():
        specs.append(_Spec(f"cfg_timer_{name}", label, g[f"timer_{name}"],
                           icon="mdi:timer-outline"))  # fmt: skip
    return specs


class ConfigEntity(MLineEntity):
    """Base: reads its field from the last configuration read."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MLineCoordinator, spec: _Spec) -> None:
        super().__init__(coordinator, spec.key)
        self._spec = spec
        self._attr_name = spec.name
        self._attr_icon = spec.icon
        self._attr_entity_registry_enabled_default = spec.enabled

    @property
    def _raw(self) -> dict[str, bytes] | None:
        data = self.coordinator.data
        return data.config if data else None

    @property
    def available(self) -> bool:
        return super().available and self._raw is not None

    async def _write(self, value) -> None:
        field = self._spec.field
        await self.coordinator.async_run(
            self.coordinator.client.modify_config,
            field.key,
            lambda old: field.apply(old, value),
        )


class ConfigSwitch(ConfigEntity, SwitchEntity):
    @property
    def is_on(self) -> bool | None:
        raw = self._raw
        return self._spec.field.get(raw) if raw else None

    async def async_turn_on(self, **kwargs) -> None:
        await self._write(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._write(False)


class ConfigSelect(ConfigEntity, SelectEntity):
    def __init__(self, coordinator: MLineCoordinator, spec: _Spec) -> None:
        super().__init__(coordinator, spec)
        labels = spec.labels or {}
        self._labels = {o: labels.get(o, o) for o in spec.field.options}
        self._options = {label: option for option, label in self._labels.items()}
        self._attr_options = list(self._options)

    @property
    def current_option(self) -> str | None:
        raw = self._raw
        option = self._spec.field.get(raw) if raw else None
        return self._labels.get(option) if option is not None else None

    async def async_select_option(self, option: str) -> None:
        await self._write(self._options[option])


class ConfigNumber(ConfigEntity, NumberEntity):
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0

    def __init__(self, coordinator: MLineCoordinator, spec: _Spec) -> None:
        super().__init__(coordinator, spec)
        self._attr_native_max_value = spec.field.maximum
        self._attr_native_step = spec.field.step

    @property
    def native_value(self) -> float | None:
        raw = self._raw
        return self._spec.field.get(raw) if raw else None

    async def async_set_native_value(self, value: float) -> None:
        await self._write(value)


class DayNightTime(MLineEntity, TimeEntity):
    """Time of the automatic switch to day (or night) mode."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MLineCoordinator, night: bool) -> None:
        super().__init__(coordinator, f"cfg_{'night' if night else 'day'}_start")
        self._attr_name = f"Začátek {'nočního' if night else 'denního'} provozu"
        self._attr_icon = "mdi:weather-night" if night else "mdi:weather-sunny"
        self._night = night

    @property
    def available(self) -> bool:
        data = self.coordinator.data
        return super().available and data is not None and data.config is not None

    @property
    def native_value(self) -> time | None:
        data = self.coordinator.data
        if data is None or data.config is None:
            return None
        value = decode_day_night(data.config["day_night"])[1 if self._night else 0]
        return time(value[0], value[1]) if value else None

    async def async_set_value(self, value: time) -> None:
        await self.coordinator.async_run(
            self.coordinator.client.set_day_night, self._night, (value.hour, value.minute)
        )


def config_entities(coordinator: MLineCoordinator, kind: type) -> list:
    """Entities of one platform (kind = BitField / ChoiceField / NumberField)."""
    cls = {BitField: ConfigSwitch, ChoiceField: ConfigSelect, NumberField: ConfigNumber}[kind]
    return [
        cls(coordinator, spec)
        for spec in build_specs(coordinator.config_entry)
        if isinstance(spec.field, kind)
    ]

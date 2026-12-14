"""Config flow for the Alphatel M-LINE integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_EXTENSIONS,
    CONF_PORT,
    CONF_RESTORE,
    CONF_SCAN_INTERVAL,
    CONF_SYNC_TIME_DAILY,
    CONF_TRUNKS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .protocol import EXTENSIONS, TRUNKS, MLineClient, MLineError

_LOGGER = logging.getLogger(__name__)


def _list_ports() -> list[str]:
    from serial.tools import list_ports  # pylint: disable=import-outside-toplevel

    import os  # pylint: disable=import-outside-toplevel

    ports: list[str] = []
    # Stable names first: by-id (adapter's serial number), by-path (USB socket).
    for folder in ("/dev/serial/by-id", "/dev/serial/by-path"):
        try:
            if os.path.isdir(folder):
                ports += [os.path.join(folder, n) for n in sorted(os.listdir(folder))]
        except OSError:
            pass
    ports += [p.device for p in list_ports.comports()]
    return ports


def _test_connection(port: str) -> int:
    client = MLineClient(port)
    try:
        with client.session() as pbx:
            return pbx.read_version()
    finally:
        client.close()


class MLineConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for the serial port and test it."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            port = user_input[CONF_PORT]
            await self.async_set_unique_id(port)
            self._abort_if_unique_id_configured()
            try:
                version = await self.hass.async_add_executor_job(
                    _test_connection, port
                )
            except MLineError as err:
                _LOGGER.warning("M-LINE on %s does not answer: %s", port, err)
                errors["base"] = "cannot_connect"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("unexpected error testing %s", port)
                errors["base"] = "unknown"
            else:
                _LOGGER.info("M-LINE found on %s, firmware %#04x", port, version)
                return self.async_create_entry(
                    title="Alphatel M-LINE", data={CONF_PORT: port}
                )

        ports = await self.hass.async_add_executor_job(_list_ports)
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_PORT, default=ports[0] if ports else "/dev/ttyUSB0"
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=ports,
                        custom_value=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick another serial port, e.g. after moving HA to new hardware."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            port = user_input[CONF_PORT]
            if port != entry.data[CONF_PORT]:
                if any(
                    e.data.get(CONF_PORT) == port
                    for e in self._async_current_entries()
                    if e.entry_id != entry.entry_id
                ):
                    return self.async_abort(reason="already_configured")
                try:
                    await self.hass.async_add_executor_job(_test_connection, port)
                except MLineError as err:
                    _LOGGER.warning("M-LINE on %s does not answer: %s", port, err)
                    errors["base"] = "cannot_connect"
                except Exception:  # pylint: disable=broad-except
                    _LOGGER.exception("unexpected error testing %s", port)
                    errors["base"] = "unknown"
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, unique_id=port, data_updates={CONF_PORT: port}
                )

        ports = await self.hass.async_add_executor_job(_list_ports)
        current = entry.data[CONF_PORT]
        schema = vol.Schema(
            {
                vol.Required(CONF_PORT, default=current): SelectSelector(
                    SelectSelectorConfig(
                        options=ports if current in ports else [current, *ports],
                        custom_value=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
        return self.async_show_form(
            step_id="reconfigure", data_schema=schema, errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return MLineOptionsFlow()


class MLineOptionsFlow(OptionsFlowWithReload):
    """Polling interval, installed lines, daily clock sync."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            user_input[CONF_SCAN_INTERVAL] = int(user_input[CONF_SCAN_INTERVAL])
            return self.async_create_entry(data=user_input)

        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=1, max=60, step=1, unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_EXTENSIONS,
                    default=options.get(CONF_EXTENSIONS, [str(e) for e in EXTENSIONS]),
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[str(e) for e in EXTENSIONS], multiple=True
                    )
                ),
                vol.Required(
                    CONF_TRUNKS,
                    default=options.get(CONF_TRUNKS, [str(t) for t in TRUNKS]),
                ): SelectSelector(
                    SelectSelectorConfig(options=[str(t) for t in TRUNKS], multiple=True)
                ),
                vol.Required(
                    CONF_SYNC_TIME_DAILY,
                    default=options.get(CONF_SYNC_TIME_DAILY, False),
                ): BooleanSelector(),
                vol.Required(
                    CONF_RESTORE, default=options.get(CONF_RESTORE, False)
                ): BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

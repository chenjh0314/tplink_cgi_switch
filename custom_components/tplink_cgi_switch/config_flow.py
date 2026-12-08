"""Config flow for TP-Link CGI switch."""
from __future__ import annotations

import logging

import voluptuous as vol
from aiohttp import ClientSession
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import SwitchAuthError, SwitchError, TPLinkCGISwitchClient
from .const import DEFAULT_HOST, DEFAULT_NAME, DEFAULT_UPDATE_INTERVAL, DEFAULT_USERNAME, DOMAIN

_LOGGER = logging.getLogger(__name__)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        defaults = {
            "name": DEFAULT_NAME,
            "host": DEFAULT_HOST,
            "username": DEFAULT_USERNAME,
            "password": "",
            "update_interval": DEFAULT_UPDATE_INTERVAL,
        }
        if user_input is not None:
            if not user_input.get("host"):
                errors["host"] = "请填写主机地址"
            if not user_input.get("username"):
                errors["username"] = "请填写用户名"
            if not user_input.get("password"):
                errors["password"] = "请填写密码"
            defaults = {**defaults, **user_input}

            if not errors:
                session: ClientSession = async_get_clientsession(self.hass)
                client = TPLinkCGISwitchClient(
                    session, user_input["host"], user_input["username"], user_input["password"]
                )
                try:
                    await client.authenticate()
                    status = await client.get_status()
                except SwitchAuthError:
                    errors["base"] = "登录失败：账号或密码错误"
                except SwitchError as e:
                    _LOGGER.warning("TP-Link CGI switch connection failed: %s", e)
                    errors["base"] = "登录失败：无法连接到交换机，请检查地址和网络"
                except Exception:
                    _LOGGER.exception("Unexpected error validating TP-Link CGI switch")
                    errors["base"] = "登录失败：未知错误"
                else:
                    await client.logout()
                    model = status.get("device", {}).get("model", "TP-Link Switch")
                    await self.async_set_unique_id(status.get("device", {}).get("mac"))
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=f"{model} ({user_input['host']})",
                        data=user_input,
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required("name", default=defaults["name"]): str,
                vol.Required("host", default=defaults["host"]): str,
                vol.Required("username", default=defaults["username"]): str,
                vol.Required("password", default=defaults["password"]): str,
                vol.Required("update_interval", default=defaults["update_interval"]): int,
            }),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return OptionsFlowHandler(config_entry)


class OptionsFlowHandler(config_entries.OptionsFlow):
    def __init__(self, config_entry=None):
        """Keep the entry private.

        Recent Home Assistant versions expose ``config_entry`` as a read-only
        property injected by the framework. Assigning to it here raises
        AttributeError, which makes the options flow fail with HTTP 500 when
        the gear icon is clicked. Store a private copy only as a fallback for
        older HA versions that still inject via the constructor.
        """
        super().__init__()
        self._config_entry = config_entry

    async def async_step_init(self, user_input=None):
        # Prefer the framework-provided property; fall back to the private
        # copy for older HA versions.
        entry = getattr(self, "config_entry", None) or self._config_entry
        data = {**entry.data, **entry.options}

        if user_input is not None:
            # Mirror the router integration exactly: write submitted values
            # back to BOTH data and options, then reload so the coordinator
            # re-authenticates immediately with the new host/credentials.
            self.hass.config_entries.async_update_entry(
                entry,
                data={**data, **user_input},
                options={**data, **user_input},
            )
            await self.hass.config_entries.async_reload(entry.entry_id)
            # ``title`` was removed from options flows in newer HA versions.
            return self.async_create_entry(data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Required("name", default=data.get("name", DEFAULT_NAME)): str,
                vol.Required("host", default=data.get("host", DEFAULT_HOST)): str,
                vol.Required("username", default=data.get("username", DEFAULT_USERNAME)): str,
                vol.Required("password", default=data.get("password", "")): str,
                vol.Required("update_interval", default=data.get("update_interval", DEFAULT_UPDATE_INTERVAL)): int,
            }),
        )

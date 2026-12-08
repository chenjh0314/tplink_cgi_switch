"""DataUpdateCoordinator for TP-Link CGI switch."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta

from aiohttp import ClientSession
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import (
    SessionLostError,
    SwitchAuthError,
    SwitchError,
    TPLinkCGISwitchClient,
)
from .const import CONNECTION_NETWORK_MAC, DOMAIN

_LOGGER = logging.getLogger(__name__)


class TPLinkCGISwitchCoordinator(DataUpdateCoordinator):
    def __init__(
        self,
        hass: HomeAssistant,
        session: ClientSession,
        host: str,
        username: str,
        password: str,
        interval: int,
        entry_id: str,
    ):
        self.host = host
        self.client = TPLinkCGISwitchClient(session, host, username, password)
        self.entry_id = entry_id
        self._device_info: DeviceInfo | None = None
        # Optimistic PoE state while the switch applies a change. Maps port
        # number -> (desired 0/1, monotonic timestamp). Keeping this lets the
        # UI hold the requested state until the device actually reports it,
        # instead of bouncing back to the old value on an early refresh.
        self._poe_pending: dict[int, tuple[int, float]] = {}
        self._poe_verify_task: asyncio.Task | None = None
        # Optimistic port-speed state, same pattern as PoE. Maps port number
        # -> (desired cfg value, monotonic timestamp) so the select holds the
        # requested option until the device confirms it.
        self._speed_pending: dict[int, tuple[int, float]] = {}
        self._speed_verify_task: asyncio.Task | None = None
        # Polling switch: when off, scheduled updates keep the cached data and
        # never log into the switch (avoids kicking out a web-session user).
        self.polling = True
        self.force_update = False
        self._refresh_task: asyncio.Task | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=max(5, interval)),
        )

    @property
    def device_info(self) -> DeviceInfo | None:
        return self._device_info

    def _build_device_info(self, data: dict) -> None:
        if self._device_info is not None:
            return
        dev = data.get("device", {})
        mac = dev.get("mac")
        if not mac:
            return
        self._device_info = DeviceInfo(
            configuration_url=self.host,
            connections={(CONNECTION_NETWORK_MAC, mac)},
            identifiers={(DOMAIN, mac)},
            manufacturer="TP-Link",
            model=dev.get("model"),
            name=f"TP-Link {dev.get('model')} ({self.host})",
            sw_version=dev.get("firmware"),
        )

    async def _async_update_data(self) -> dict:
        # Polling disabled: keep cached data, do not contact the switch. A
        # forced refresh (button/verify) still goes through.
        if not self.polling and not self.force_update:
            return self.data if self.data is not None else {}
        self.force_update = False
        try:
            data = await self.client.get_status()
        except (SwitchAuthError, SessionLostError):
            # Single-session takeover (browser login) or a dropped socket.
            # The client already retries once internally; if we still land
            # here, force a clean re-auth and one more read.
            try:
                self.client._invalidate_session()
                await self.client.authenticate()
                data = await self.client.get_status()
            except Exception as e:
                raise UpdateFailed(f"Authentication failed: {e}") from e
        except SwitchError as e:
            raise UpdateFailed(str(e)) from e
        self._build_device_info(data)
        return data

    def poe_optimistic_state(self, port_num: int) -> int | None:
        """Return the requested PoE state while a change is still settling."""
        pending = self._poe_pending.get(port_num)
        if pending is None:
            return None
        desired, ts = pending
        # Hold at most 15s; if the device never confirms, fall back to real data.
        if time.monotonic() - ts > 15:
            self._poe_pending.pop(port_num, None)
            return None
        return desired

    def speed_optimistic_state(self, port_num: int) -> int | None:
        """Return the requested speed cfg value while a change is settling."""
        pending = self._speed_pending.get(port_num)
        if pending is None:
            return None
        desired, ts = pending
        # Hold at most 15s; if the device never confirms, fall back to real data.
        if time.monotonic() - ts > 15:
            self._speed_pending.pop(port_num, None)
            return None
        return desired

    async def set_poe(self, port_num: int, enable: bool) -> None:
        desired = 1 if enable else 0
        # Set the optimistic state BEFORE writing so the UI flips instantly
        # and does not briefly show the old value.
        self._poe_pending[port_num] = (desired, time.monotonic())
        self._notify_poe_listeners()
        try:
            await self.client.set_poe(port_num, enable)
        except Exception:
            # Write failed: drop the optimistic state and re-read the real one.
            self._poe_pending.pop(port_num, None)
            self._notify_poe_listeners()
            raise
        # Let the switch settle, then verify with a real read. Do not refresh
        # immediately — an early read would return the pre-change state.
        if self._poe_verify_task and not self._poe_verify_task.done():
            self._poe_verify_task.cancel()
        self._poe_verify_task = self.hass.async_create_task(self._verify_poe())

    def _notify_poe_listeners(self) -> None:
        """Push current data + optimistic PoE state to the entities."""
        self.async_update_listeners()

    async def _verify_poe(self) -> None:
        """Wait for the device to apply the PoE change, then confirm by reading."""
        await asyncio.sleep(3)
        for attempt in range(3):
            try:
                self.force_update = True  # verify must fetch even if polling is off
                await self.async_refresh()
            except Exception:
                pass
            # Clear a pending entry once the device reports the requested state.
            data = self.data or {}
            for p in data.get("poe_ports", []):
                pn = p.get("port_num")
                if pn in self._poe_pending and int(p.get("enable", 0)) == self._poe_pending[pn][0]:
                    self._poe_pending.pop(pn, None)
            if not self._poe_pending:
                break
            await asyncio.sleep(2)
        # Whatever happens, stop holding optimistic states.
        self._poe_pending.clear()
        self._notify_poe_listeners()

    async def poe_repower(self, port_num: int) -> None:
        await self.client.poe_repower(port_num)
        await self.async_request_refresh()

    async def set_port_speed(self, port_num: int, speed: int) -> None:
        """Write a port's speed with an optimistic UI value, same as PoE.

        Set the optimistic state BEFORE writing so the select flips instantly
        and does not bounce back to the old value on an early refresh.
        """
        self._speed_pending[port_num] = (speed, time.monotonic())
        self.async_update_listeners()
        try:
            await self.client.set_port_speed(port_num, speed)
        except Exception:
            # Write failed: drop the optimistic state and re-read the real one.
            self._speed_pending.pop(port_num, None)
            self.async_update_listeners()
            raise
        # Let the switch apply the change, then verify with a real read. Do
        # not refresh immediately — an early read would return the old value.
        if self._speed_verify_task and not self._speed_verify_task.done():
            self._speed_verify_task.cancel()
        self._speed_verify_task = self.hass.async_create_task(
            self._verify_speed()
        )

    async def _verify_speed(self) -> None:
        """Wait for the port to apply the change, then confirm by reading.

        Clears each pending entry once the device reports the requested
        value, and drops all optimistic states when done (mirrors PoE).
        """
        await asyncio.sleep(2)
        for _ in range(3):
            try:
                self.force_update = True  # must fetch even if polling is off
                await self.async_refresh()
            except Exception:
                pass
            # Clear a pending entry once the device reports the requested cfg.
            data = self.data or {}
            for p in data.get("ports", []):
                pn = p.get("port_num")
                if (
                    pn in self._speed_pending
                    and int(p.get("cfg", 0)) == self._speed_pending[pn][0]
                ):
                    self._speed_pending.pop(pn, None)
            if not self._speed_pending:
                break
            await asyncio.sleep(2)
        # Whatever happens, stop holding optimistic states.
        self._speed_pending.clear()
        self.async_update_listeners()

    async def reboot(self) -> None:
        await self.client.reboot()
        # No immediate refresh: the switch is restarting and will drop the
        # session. The next scheduled poll will log in again.

    async def set_polling(self, value: bool) -> None:
        self.polling = value
        # Reflect the toggle instantly; do not block the UI on a login/fetch.
        self.async_update_listeners()
        if value and (self._refresh_task is None or self._refresh_task.done()):
            async def _reconnect_and_refresh() -> None:
                # Polling was off while a browser may have logged into the
                # device and taken over the single session. Drop any stale
                # session so the refresh performs a fresh login.
                self.client._invalidate_session()
                await self.async_refresh()

            self._refresh_task = self.hass.async_create_task(_reconnect_and_refresh())

    async def refresh(self) -> None:
        """Force one fetch even when polling is off (refresh button)."""
        self.force_update = True
        await self.async_refresh()

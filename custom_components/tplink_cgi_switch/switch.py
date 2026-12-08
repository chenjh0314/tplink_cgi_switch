"""Switch platform: PoE port on/off."""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TPLinkCGISwitchCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
    coordinator: TPLinkCGISwitchCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [PollingSwitch(coordinator)]
    for p in (coordinator.data or {}).get("poe_ports", []):
        if not p.get("enable") is not None:
            continue
        entities.append(PoESwitch(coordinator, p["port_num"]))
    async_add_entities(entities, False)


class PollingSwitch(CoordinatorEntity, SwitchEntity):
    """Enable/disable periodic polling of the switch."""
    _attr_has_entity_name = True
    _attr_name = "轮询状态"

    def __init__(self, coordinator: TPLinkCGISwitchCoordinator):
        super().__init__(coordinator)
        self.entity_id = f"switch.{DOMAIN}_polling_{coordinator.entry_id[:6]}"
        self._attr_unique_id = f"{DOMAIN}_polling_{coordinator.entry_id}"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool:
        return self.coordinator.polling

    @property
    def icon(self) -> str:
        return "mdi:toggle-switch-variant" if self.is_on else "mdi:toggle-switch-variant-off"

    @callback
    def _handle_coordinator_update(self):
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs):
        await self.coordinator.set_polling(True)

    async def async_turn_off(self, **kwargs):
        await self.coordinator.set_polling(False)


class PoESwitch(CoordinatorEntity, SwitchEntity):
    _attr_has_entity_name = True
    _attr_icon = "mdi:power-socket-eu"

    def __init__(self, coordinator: TPLinkCGISwitchCoordinator, port_num: int):
        super().__init__(coordinator)
        self._port = port_num
        self.entity_id = f"switch.{DOMAIN}_poe_port_{port_num}_{coordinator.entry_id[:6]}"
        self._attr_unique_id = f"{DOMAIN}_poe_port_{port_num}_{coordinator.entry_id}"
        self._attr_name = f"PoE 端口 {port_num}"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool:
        # While a write is settling, hold the requested state so the toggle
        # does not bounce back to the old value on an early device read.
        optimistic = self.coordinator.poe_optimistic_state(self._port)
        if optimistic is not None:
            return optimistic == 1
        for p in (self.coordinator.data or {}).get("poe_ports", []):
            if p["port_num"] == self._port:
                return int(p.get("enable", 0)) == 1
        return False

    @callback
    def _handle_coordinator_update(self):
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs):
        await self.coordinator.set_poe(self._port, True)

    async def async_turn_off(self, **kwargs):
        await self.coordinator.set_poe(self._port, False)

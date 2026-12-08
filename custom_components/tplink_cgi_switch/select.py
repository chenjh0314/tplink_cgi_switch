"""Select platform: per-port speed/duplex configuration."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    COPPER_SPEED_OPTIONS,
    DOMAIN,
    SFP_PORT_TYPES,
    SFP_SPEED_OPTIONS,
)
from .coordinator import TPLinkCGISwitchCoordinator


def _options_for(port_type: int) -> dict[str, int]:
    """Copper and SFP/Combo ports use different speed value tables."""
    return SFP_SPEED_OPTIONS if port_type in SFP_PORT_TYPES else COPPER_SPEED_OPTIONS


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    coordinator: TPLinkCGISwitchCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities = []
    for p in (coordinator.data or {}).get("ports", []):
        entities.append(PortSpeedSelect(coordinator, p["port_num"], p.get("port_type", 0)))
    async_add_entities(entities, False)


class PortSpeedSelect(CoordinatorEntity, SelectEntity):
    """Select the configured speed/duplex of one switch port."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:speedometer"

    def __init__(
        self, coordinator: TPLinkCGISwitchCoordinator, port_num: int, port_type: int
    ):
        super().__init__(coordinator)
        self._port = port_num
        self._options = _options_for(port_type)
        self._attr_options = list(self._options.keys())
        self.entity_id = f"select.{DOMAIN}_port_speed_{port_num}_{coordinator.entry_id[:6]}"
        self._attr_unique_id = f"{DOMAIN}_port_speed_{port_num}_{coordinator.entry_id}"
        self._attr_name = f"端口 {port_num} 速率"
        self._attr_device_info = coordinator.device_info

    def _port_cfg(self) -> int | None:
        for p in (self.coordinator.data or {}).get("ports", []):
            if p["port_num"] == self._port:
                return int(p.get("cfg", 0))
        return None

    @property
    def current_option(self) -> str | None:
        # While a write is settling, hold the requested option so the select
        # does not bounce back to the old value on an early device read.
        cfg = self.coordinator.speed_optimistic_state(self._port)
        if cfg is None:
            cfg = self._port_cfg()
        if cfg is None:
            return None
        # Reverse lookup: config value -> option label.
        for label, value in self._options.items():
            if value == cfg:
                return label
        return None

    @callback
    def _handle_coordinator_update(self):
        self.async_write_ha_state()

    async def async_select_option(self, option: str) -> None:
        if option not in self._options:
            return
        await self.coordinator.set_port_speed(self._port, self._options[option])

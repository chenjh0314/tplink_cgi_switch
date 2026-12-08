"""Button platform: refresh data, reboot switch, PoE port repower."""
from __future__ import annotations

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TPLinkCGISwitchCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
    coordinator: TPLinkCGISwitchCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [RefreshButton(coordinator), RebootButton(coordinator)]
    for p in (coordinator.data or {}).get("poe_ports", []):
        entities.append(RepowerButton(coordinator, p["port_num"]))
    async_add_entities(entities, False)


class RefreshButton(CoordinatorEntity, ButtonEntity):
    """Manually fetch data once, even when polling is off."""
    _attr_has_entity_name = True
    _attr_icon = "mdi:refresh"
    _attr_device_class = ButtonDeviceClass.UPDATE
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: TPLinkCGISwitchCoordinator):
        super().__init__(coordinator)
        self.entity_id = f"button.{DOMAIN}_refresh_{coordinator.entry_id[:6]}"
        self._attr_unique_id = f"{DOMAIN}_refresh_{coordinator.entry_id}"
        self._attr_name = "刷新数据"
        self._attr_device_info = coordinator.device_info

    async def async_press(self) -> None:
        await self.coordinator.refresh()


class RebootButton(CoordinatorEntity, ButtonEntity):
    """Reboot the whole switch."""
    _attr_has_entity_name = True
    _attr_icon = "mdi:restart"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: TPLinkCGISwitchCoordinator):
        super().__init__(coordinator)
        self.entity_id = f"button.{DOMAIN}_reboot_{coordinator.entry_id[:6]}"
        self._attr_unique_id = f"{DOMAIN}_reboot_{coordinator.entry_id}"
        self._attr_name = "重启交换机"
        self._attr_device_info = coordinator.device_info

    async def async_press(self) -> None:
        await self.coordinator.reboot()


class RepowerButton(CoordinatorEntity, ButtonEntity):
    _attr_has_entity_name = True
    _attr_icon = "mdi:power-cycle"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: TPLinkCGISwitchCoordinator, port_num: int):
        super().__init__(coordinator)
        self._port = port_num
        self.entity_id = f"button.{DOMAIN}_poe_repower_{port_num}_{coordinator.entry_id[:6]}"
        self._attr_unique_id = f"{DOMAIN}_poe_repower_{port_num}_{coordinator.entry_id}"
        self._attr_name = f"PoE 端口 {port_num} 重新上电"
        self._attr_device_info = coordinator.device_info

    async def async_press(self) -> None:
        await self.coordinator.poe_repower(self._port)

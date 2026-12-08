"""Sensor platform for TP-Link CGI switch."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import SPEED, DOMAIN
from .coordinator import TPLinkCGISwitchCoordinator


@dataclass
class Desc(SensorEntityDescription):
    kind: str = ""
    port: int = 0
    field: str = ""


def _global_sensors() -> list[Desc]:
    return [
        Desc(key="poe_limit", name="PoE 总功率上限", native_unit_of_measurement="W",
             device_class=SensorDeviceClass.POWER, state_class=SensorStateClass.MEASUREMENT,
             icon="mdi:flash", kind="global", field="limit_w"),
        Desc(key="poe_used", name="PoE 已用功率", native_unit_of_measurement="W",
             device_class=SensorDeviceClass.POWER, state_class=SensorStateClass.MEASUREMENT,
             icon="mdi:flash-outline", kind="global", field="used_w"),
        Desc(key="poe_remain", name="PoE 剩余功率", native_unit_of_measurement="W",
             device_class=SensorDeviceClass.POWER, state_class=SensorStateClass.MEASUREMENT,
             icon="mdi:flash-off", kind="global", field="remain_w"),
    ]


def _port_sensors(ports: list[dict]) -> list[Desc]:
    out: list[Desc] = []
    for p in ports:
        n = p["port_num"]
        su = p.get("poe_support", False)
        out.append(Desc(key=f"port_{n}_link", name=f"端口{n} 链路状态",
                        icon="mdi:lan", kind="link", port=n))
        out.append(Desc(key=f"port_{n}_cfg", name=f"端口{n} 配置状态",
                        icon="mdi:cog", kind="cfg", port=n))
        out.append(Desc(key=f"port_{n}_rx", name=f"端口{n} 接收速率",
                        native_unit_of_measurement="Mbps", icon="mdi:download",
                        kind="port", port=n, field="rx_kbps"))
        out.append(Desc(key=f"port_{n}_tx", name=f"端口{n} 发送速率",
                        native_unit_of_measurement="Mbps", icon="mdi:upload",
                        kind="port", port=n, field="tx_kbps"))
        if su:
            out.extend([
                Desc(key=f"poe_{n}_power", name=f"PoE端口{n} 功率", native_unit_of_measurement="W",
                     device_class=SensorDeviceClass.POWER, state_class=SensorStateClass.MEASUREMENT,
                     icon="mdi:flash", kind="poe", port=n, field="power_w"),
                Desc(key=f"poe_{n}_voltage", name=f"PoE端口{n} 电压", native_unit_of_measurement="V",
                     device_class=SensorDeviceClass.VOLTAGE, state_class=SensorStateClass.MEASUREMENT,
                     icon="mdi:flash-triangle", kind="poe", port=n, field="voltage_v"),
                Desc(key=f"poe_{n}_current", name=f"PoE端口{n} 电流", native_unit_of_measurement="mA",
                     icon="mdi:current-dc", kind="poe", port=n, field="current_ma"),
                Desc(key=f"poe_{n}_status", name=f"PoE端口{n} 供电状态",
                     icon="mdi:power-plug", kind="poe_str", port=n, field="powerstatus_str"),
                Desc(key=f"poe_{n}_class", name=f"PoE端口{n} PD类别",
                     icon="mdi:tag", kind="poe_str", port=n, field="pdclass_str"),
                Desc(key=f"poe_{n}_limit", name=f"PoE端口{n} 功率上限",
                     icon="mdi:flash-outline", kind="poe_str", port=n, field="powerlimit"),
            ])
    return out


def _counter_sensors(counters: list[dict]) -> list[Desc]:
    out: list[Desc] = []
    for c in counters:
        n = c["port_num"]
        for fld, label, icon in [
            ("tx_ok", "发送正确包", "mdi:upload"),
            ("tx_err", "发送错误包", "mdi:alert-circle-outline"),
            ("rx_ok", "接收正确包", "mdi:download"),
            ("rx_err", "接收错误包", "mdi:alert-circle"),
        ]:
            out.append(Desc(key=f"port_{n}_{fld}", name=f"端口{n} {label}",
                            state_class=SensorStateClass.TOTAL_INCREASING, icon=icon,
                            kind="counter", port=n, field=fld))
    return out


async def async_setup_entry(hass, entry: ConfigEntry, async_add_entities):
    coordinator: TPLinkCGISwitchCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data or {}
    descs = _global_sensors()
    descs += _port_sensors(data.get("ports", []))
    descs += _counter_sensors(data.get("counters", []))
    async_add_entities([SwitchSensor(coordinator, d) for d in descs], False)


class SwitchSensor(CoordinatorEntity, SensorEntity):
    entity_description: Desc
    _attr_has_entity_name = True

    def __init__(self, coordinator, description: Desc):
        super().__init__(coordinator)
        self.entity_description = description
        self.entity_id = f"sensor.{DOMAIN}_{description.key}_{coordinator.entry_id[:6]}"
        self._attr_unique_id = f"{DOMAIN}_{description.key}_{coordinator.entry_id}"
        self._attr_device_info = coordinator.device_info

    @callback
    def _handle_coordinator_update(self):
        self.async_write_ha_state()

    @property
    def native_value(self):
        data = self.coordinator.data or {}
        d = self.entity_description
        if d.kind == "global":
            return round(data.get("poe_global", {}).get(d.field, 0), 2)
        if d.kind == "port":
            for p in data.get("ports", []):
                if p["port_num"] == d.port:
                    return round(p.get(d.field, 0) / 1000, 3)  # kbps -> Mbps
            return 0
        if d.kind == "link":
            for p in data.get("ports", []):
                if p["port_num"] == d.port:
                    v = p.get("link", 0)
                    return SPEED[v] if 0 <= v < len(SPEED) else str(v)
            return None
        if d.kind == "cfg":
            for p in data.get("ports", []):
                if p["port_num"] == d.port:
                    v = p.get("cfg", 0)
                    return SPEED[v] if 0 <= v < len(SPEED) else str(v)
            return None
        if d.kind in ("poe", "poe_str"):
            for p in data.get("poe_ports", []):
                if p["port_num"] == d.port:
                    return p.get(d.field)
            return None
        if d.kind == "counter":
            for c in data.get("counters", []):
                if c["port_num"] == d.port:
                    return c.get(d.field, 0)
            return 0
        return None

    @property
    def extra_state_attributes(self):
        d = self.entity_description
        data = self.coordinator.data or {}
        if d.kind == "poe":
            for p in data.get("poe_ports", []):
                if p["port_num"] == d.port:
                    return {
                        "供电状态": p.get("powerstatus_str"),
                        "PD类别": p.get("pdclass_str"),
                        "功率上限": p.get("powerlimit"),
                    }
        return None

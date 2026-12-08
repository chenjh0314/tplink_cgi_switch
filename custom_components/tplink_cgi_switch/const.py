"""Constants for the TP-Link CGI Switch integration."""

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC

DOMAIN = "tplink_cgi_switch"

DEFAULT_HOST = "http://192.168.0.52"
DEFAULT_USERNAME = "admin"
DEFAULT_NAME = "TP-Link Switch"
DEFAULT_UPDATE_INTERVAL = 30

# PoE 供电状态映射（portConfig.powerstatus）
PWR_STATUS = [
    "未供电", "开启中", "供电", "过载", "短路", "非标准PD",
    "电压过高", "电压过低", "硬件错误", "温度过高",
]

# PD Class 映射
PD_CLASS = {
    12: "Class 0", 28: "Class 0d",
    1: "Class 1", 17: "Class 1d",
    2: "Class 2", 18: "Class 2d",
    3: "Class 3", 19: "Class 3d",
    4: "Class 4", 20: "Class 4d",
    5: "Class 5", 21: "Class 5d",
    6: "Class 6", 7: "Class 7", 8: "Class 8",
}

# 端口链路速率映射（port_info.spd_act / all_info.link_status）
SPEED = [
    "断开", "自动", "10M半双工", "10M全双工", "100M半双工",
    "100M全双工", "1000M全双工", "2.5G全双工", "10G全双工", "",
]

# 端口速率配置档位（port_setting.cgi 的 speed 值），抓包自 PortSetting.js
# 电口 RJ45 → speed_info 数组索引；光口 SFP/Combo → speed_info_sfp 索引。
# 两者数值含义不同，不能混用。字典 key 直接作为 HA select 的显示/选项值。
COPPER_SPEED_OPTIONS = {
    "自动": 1,
    "10M半双工": 2,
    "10M全双工": 3,
    "100M半双工": 4,
    "100M全双工": 5,
    "1000M全双工": 6,
    "2.5G全双工": 7,
    "10G全双工": 8,
}
SFP_SPEED_OPTIONS = {
    "自动": 1,
    "1000M全双工": 2,
    "2.5G全双工": 3,
    "10G全双工": 4,
}

# all_info.port_type: 3/4/5 = Combo/SFP 光口（用 SFP 档位），其余为电口
SFP_PORT_TYPES = (3, 4, 5)

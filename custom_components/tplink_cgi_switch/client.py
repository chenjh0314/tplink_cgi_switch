"""CGI client for old-style TP-Link PoE switches (TL-SE2106P / TL-SE2106PB).

These devices use form-based CGI pages, not the router JSON-RPC API:
  - login:   POST /logon.cgi  (username, password=TP-obfuscated, logon, code)
  - data:    GET  /MainRpm.htm, /PoeConfigRpm.htm, /PortStatisticsRpm.htm
  - writes:  POST /poe_port_config.cgi, GET /main_poe_port_reset.cgi
             port speed: GET /main_info_port_status_set.cgi?token=..&port_sel_N=..
             (no savingconfig on each write - it is a slow flash write)
Session is a single SessionID cookie; token (g_tid) is required on writes.
"""
from __future__ import annotations

import logging
import re
from urllib.parse import urlencode

import aiohttp

from .const import PD_CLASS, PWR_STATUS, SPEED

_LOGGER = logging.getLogger(__name__)

SALT = "RDpbLfCPsJZ7fiv"
TABLE = (
    "yLwVl0zKqws7LgKPRQ84Mdt708T1qQ3Ha7xv3H7NyU84p21BriUWBU43odz3iP4"
    "rBL3cD02KZciXTysVXiV8ngg6vL48rPJyAUw0HurW20xqxv9aYb4M9wK1Ae0wl"
    "ro510qXeU07kV57fQMc8L6aLgMLwygtc0F10a0Dg70TOoouyFhdysuRMO51yY5"
    "ZlOZZLEal1h0t9YQW0Ko7oBwmCAHoic4HYbUyVeU3sfQ1xtXcPcf1aT303wAQhv66qzW"
)


class SwitchError(Exception):
    """Generic switch communication error."""


class SwitchAuthError(Exception):
    """Authentication failed."""


class SessionLostError(Exception):
    """The device dropped the session (single-session takeover or disconnect)."""


_CONN_LOSS_TYPES = {
    "ServerDisconnectedError", "ClientConnectionError", "ClientConnectorError",
    "ClientOSError", "ClientPayloadError", "ConnectionResetError",
    "ConnectionAbortedError", "OSError", "RemoteProtocolError",
}


def _is_connection_loss(exc: BaseException) -> bool:
    """True when the error means the TCP session/socket was lost."""
    return type(exc).__name__ in _CONN_LOSS_TYPES


def tp_obfuscate(password: str) -> str:
    """TP-Link securityEncode: the 'hex_md5' used on the switch login form."""
    out = []
    for p in range(max(len(SALT), len(password))):
        low = high = 187
        if p >= len(SALT):
            high = ord(password[p])
        elif p >= len(password):
            low = ord(SALT[p])
        else:
            low, high = ord(SALT[p]), ord(password[p])
        out.append(TABLE[(low ^ high) % len(TABLE)])
    return "".join(out)


def _looks_obfuscated(password: str) -> bool:
    return bool(password) and all(c in TABLE for c in password) and len(password) >= 16


def get_var(text: str, name: str) -> str:
    """Return the body of `var name = ...;`."""
    m = re.search(r"var\s+" + re.escape(name) + r"\s*=\s*", text)
    if not m:
        return ""
    end = text.find(";", m.end())
    return text[m.end():end if end > 0 else None]


def get_array(text: str, key: str) -> list:
    m = re.search(re.escape(key) + r"\s*:\s*\[([^\]]*)\]", text)
    if not m:
        return []
    out = []
    for tok in m.group(1).split(","):
        tok = tok.strip().strip("'\"")
        if not tok:
            continue
        try:
            out.append(float(tok) if "." in tok else int(tok))
        except ValueError:
            out.append(tok)
    return out


def get_num(text: str, key: str, default=0):
    m = re.search(re.escape(key) + r"\s*:\s*(-?\d+(?:\.\d+)?)", text)
    return float(m.group(1)) if m else default


def get_strings(text: str, key: str) -> list:
    m = re.search(re.escape(key) + r"\s*:\s*\[([^\]]*)\]", text)
    if not m:
        return []
    return [s.strip().strip("'\"") for s in m.group(1).split(",") if s.strip()]


class TPLinkCGISwitchClient:
    def __init__(self, session: aiohttp.ClientSession, host: str, username: str, password: str):
        self._session = session
        self.host = host.rstrip("/")
        self.username = username
        self.password = password
        self.token: str | None = None
        self._logged_in = False
        # The switch issues a host-only, HttpOnly SessionID cookie on an IP
        # literal. HA's shared aiohttp session does not persist that cookie
        # reliably, so we manage it explicitly instead of relying on the jar.
        self._session_id: str | None = None

    def _url(self, path: str) -> str:
        return self.host + path

    def _headers(self, extra: dict | None = None) -> dict:
        headers = {"User-Agent": "Mozilla/5.0"}
        if self._session_id:
            headers["Cookie"] = f"SessionID={self._session_id}"
        if extra:
            headers.update(extra)
        return headers

    def _capture_cookie(self, resp) -> None:
        """Remember the SessionID issued by any response (login rotates it)."""
        set_cookie = resp.headers.get("Set-Cookie", "")
        m = re.search(r"SessionID=([^;]+)", set_cookie)
        if m:
            self._session_id = m.group(1)

    def _invalidate_session(self) -> None:
        """Forget the current (possibly taken-over) session."""
        self._logged_in = False
        self._session_id = None
        self.token = None

    @staticmethod
    def _looks_like_login_page(text: str) -> bool:
        """Data pages define JS arrays like port_info/info_ds; login page does not."""
        return ("port_info" not in text) and ("info_ds" not in text) and ("globalConfig" not in text)

    @staticmethod
    def _is_login_form(text: str) -> bool:
        """True if a write response is actually the login form (session lost).

        Unlike ``_looks_like_login_page`` this looks for *positive* markers of
        the login form rather than the absence of data-page variables, so an
        empty/OK CGI write response is not mistaken for a login page.
        """
        lowered = text.lower()
        return ("logon.cgi" in lowered
                or 'name="username"' in lowered
                or "logoninfo" in lowered)

    async def _run_with_reauth(self, operation, *args, **kwargs):
        """Run a request; on session loss, re-login once and retry.

        The firmware keeps a single management session. When a browser logs in
        to the device, our SessionID is dropped; further requests either return
        the login page or get disconnected. Detect that, log back in and retry
        so HA self-heals instead of showing stale/all-zero data forever.
        """
        try:
            return await operation(*args, **kwargs)
        except (SessionLostError, SwitchAuthError):
            self._invalidate_session()
            await self.authenticate()
            return await operation(*args, **kwargs)

    async def _ensure_write_session(self) -> None:
        """Check the single management session is still ours before a write.

        Especially with polling disabled, our session can expire or a browser
        can take over the device's single session (users often disable polling
        precisely so they can log into the web UI). Writing with a stale token
        makes the device drop the socket -> the UI shows "Server disconnected".
        A light probe up front lets us re-login first, so the write uses a
        valid token instead of failing and needing a retry mid-write.
        """
        if not self._logged_in:
            await self.authenticate()
            return
        try:
            probe = await self._get("/MainRpm.htm")
        except SessionLostError:
            self._invalidate_session()
            await self.authenticate()
            return
        if self._looks_like_login_page(probe):
            self._invalidate_session()
            await self.authenticate()

    async def _get(self, path: str) -> str:
        try:
            async with self._session.get(
                self._url(path),
                headers=self._headers(),
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                self._capture_cookie(resp)
                return await resp.text(encoding="utf-8", errors="replace")
        except Exception as e:
            if _is_connection_loss(e):
                raise SessionLostError(f"GET {path} disconnected: {e}") from e
            raise SwitchError(f"GET {path} failed: {type(e).__name__}: {e}") from e

    async def _post(self, path: str, fields: list[tuple]) -> str:
        data = urlencode(fields)
        try:
            async with self._session.post(
                self._url(path),
                data=data,
                headers=self._headers({
                    "Content-Type": "application/x-www-form-urlencoded",
                }),
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                self._capture_cookie(resp)
                return await resp.text(encoding="utf-8", errors="replace")
        except Exception as e:
            if _is_connection_loss(e):
                raise SessionLostError(f"POST {path} disconnected: {e}") from e
            raise SwitchError(f"POST {path} failed: {type(e).__name__}: {e}") from e

    async def _post_multipart(self, path: str, fields: list[tuple]) -> str:
        """POST as multipart/form-data (required by port_setting.cgi)."""
        form = aiohttp.FormData()
        for name, value in fields:
            form.add_field(name, str(value))
        try:
            async with self._session.post(
                self._url(path),
                data=form,
                headers=self._headers(),
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                self._capture_cookie(resp)
                return await resp.text(encoding="utf-8", errors="replace")
        except Exception as e:
            if _is_connection_loss(e):
                raise SessionLostError(f"POST {path} disconnected: {e}") from e
            raise SwitchError(f"POST {path} failed: {type(e).__name__}: {e}") from e

    async def authenticate(self) -> None:
        """Log in and capture the session token (g_tid)."""
        # Start clean: any prior SessionID may have been invalidated when a
        # browser logged into the device (single-session firmware).
        self._session_id = None
        self.token = None
        self._logged_in = False
        await self._get("/")  # warm up session cookie
        pwd = self.password if _looks_obfuscated(self.password) else tp_obfuscate(self.password)
        body = await self._post("/logon.cgi", [
            ("username", self.username),
            ("password", pwd),
            ("logon", "登录"),
            ("code", ""),
        ])
        if not re.search(r"logonInfo\s*=\s*new Array\(\s*0\s*,", body):
            raise SwitchAuthError("Login rejected: check username/password")
        root = await self._get("/")
        m = re.search(r"g_tid\s*=\s*(\d+)", root)
        if not m:
            raise SwitchError("Could not obtain session token (g_tid)")
        self.token = m.group(1)
        self._logged_in = True

    async def logout(self) -> None:
        if self._logged_in:
            try:
                await self._get("/Logout.htm")
            except Exception:
                pass
            self._logged_in = False

    async def _get_status_once(self) -> dict:
        if not self._logged_in:
            await self.authenticate()
        main = await self._get("/MainRpm.htm")
        if self._looks_like_login_page(main):
            raise SessionLostError("get_status received login page (session taken over)")
        poe = await self._get("/PoeConfigRpm.htm")
        try:
            stats = await self._get("/PortStatisticsRpm.htm")
        except SwitchError:
            stats = ""

        dev = get_var(main, "info_ds")
        title_m = re.search(r"g_title\s*=\s*'([^']+)'", await self._get("/"))
        model = (get_strings(dev, "hardwareStr") or ["?"])[0]

        port = get_var(main, "port_info")
        state = get_array(port, "state")
        spd_cfg = get_array(port, "spd_cfg")
        spd_act = get_array(port, "spd_act")
        rx_rate = get_array(port, "rx_rate")
        tx_rate = get_array(port, "tx_rate")
        is_poe = get_array(port, "is_poe_port")
        port_type = get_array(port, "port_type")
        nports = int(get_num(main, "max_port_num", 6))

        ports = []
        for i in range(nports):
            ports.append({
                "port_num": i + 1,
                "state": int(state[i]) if i < len(state) else 0,
                "cfg": int(spd_cfg[i]) if i < len(spd_cfg) else 0,
                "link": int(spd_act[i]) if i < len(spd_act) else 0,
                "rx_kbps": rx_rate[i] if i < len(rx_rate) else 0,
                "tx_kbps": tx_rate[i] if i < len(tx_rate) else 0,
                "poe_support": bool(is_poe[i]) if i < len(is_poe) else False,
                "port_type": int(port_type[i]) if i < len(port_type) else 0,
            })

        # PoE global
        gc = get_var(poe, "globalConfig")
        poe_global = {
            "limit_w": get_num(gc, "system_power_limit") / 10,
            "used_w": get_num(gc, "system_power_consumption") / 10,
            "remain_w": get_num(gc, "system_power_remain") / 10,
        }
        pc = get_var(poe, "portConfig")
        poe_fields = ["state", "power", "current", "voltage", "pdclass",
                      "powerstatus", "priority", "powerlimit"]
        cols = {f: get_array(pc, f) for f in poe_fields}
        poe_n = int(get_num(poe, "poe_port_num", 4))
        poe_ports = []
        for i in range(poe_n):
            def cv(field, default=0):
                v = cols[field][i] if i < len(cols[field]) else default
                return int(v) if not isinstance(v, float) or v == int(v) else v
            cls = int(cv("pdclass"))
            pst = int(cv("powerstatus"))
            lim = int(cv("powerlimit"))
            poe_ports.append({
                "port_num": i + 1,
                "enable": cv("state"),                 # 0=禁用 1=启用
                "power_w": cv("power") / 10,
                "current_ma": cv("current"),
                "voltage_v": cv("voltage") / 10,
                "pdclass": cls,
                "pdclass_str": PD_CLASS.get(cls, str(cls)),
                "powerstatus": pst,
                "powerstatus_str": PWR_STATUS[pst] if 0 <= pst < len(PWR_STATUS) else str(pst),
                "priority": cv("priority"),
                "powerlimit": "自动" if lim == 930 else f"{lim / 10:.1f}W",
            })

        # Packet counters
        counters = []
        if stats:
            si = get_var(stats, "all_info")
            link_status = get_array(si, "link_status")
            pkts = get_array(si, "pkts")
            for i in range(nports):
                b = 4 * i
                quad = [int(pkts[b + j]) if b + j < len(pkts) else 0 for j in range(4)]
                counters.append({
                    "port_num": i + 1,
                    "tx_ok": quad[0], "tx_err": quad[1],
                    "rx_ok": quad[2], "rx_err": quad[3],
                })

        return {
            "device": {
                "title": title_m.group(1) if title_m else model,
                "model": model,
                "firmware": (get_strings(dev, "firmwareStr") or ["?"])[0],
                "mac": (get_strings(dev, "macStr") or ["?"])[0],
                "ip": (get_strings(dev, "ipStr") or ["?"])[0],
                "uptime": (get_strings(dev, "workTime") or ["?"])[0],
            },
            "ports": ports,
            "poe_global": poe_global,
            "poe_ports": poe_ports,
            "counters": counters,
            "link_names": SPEED,
        }

    async def get_status(self) -> dict:
        """Fetch status, re-authenticating once if the session was taken over."""
        return await self._run_with_reauth(self._get_status_once)

    async def _set_poe_once(self, port_num: int, enable: bool) -> None:
        """Enable/disable PoE on a port (reversible write)."""
        if not self._logged_in:
            await self.authenticate()
        pstate = 2 if enable else 1  # 1=disable, 2=enable
        body = await self._post("/poe_port_config.cgi", [
            (f"sel_{port_num}", "1"),
            ("name_pstate", str(pstate)),
            ("name_ppriority", "7"),     # keep unchanged
            ("name_ppowerlimit", "7"),   # keep unchanged
            ("name_ppowerlimit2", ""),
            ("applay", "应用"),
            ("token", self.token or ""),
        ])
        if self._is_login_form(body):
            raise SessionLostError("set_poe received login form (session taken over)")

    async def set_poe(self, port_num: int, enable: bool) -> None:
        """PoE write, re-authenticating once if the session was taken over."""
        await self._run_with_reauth(self._set_poe_once, port_num, enable)

    async def _poe_repower_once(self, port_num: int) -> None:
        """Repower a PoE port (GET, requires port powered on)."""
        if not self._logged_in:
            await self.authenticate()
        body = await self._get(f"/main_poe_port_reset.cgi?reset_{port_num}&token={self.token}")
        if self._is_login_form(body):
            raise SessionLostError("poe_repower received login form (session taken over)")

    async def poe_repower(self, port_num: int) -> None:
        """PoE repower, re-authenticating once if the session was taken over."""
        await self._run_with_reauth(self._poe_repower_once, port_num)

    async def _set_port_speed_once(self, port_num: int, speed: int) -> None:
        """Set a port's speed/duplex from the dashboard dropdown.

        Captured from a real browser session on TL-SE2106P (firmware 1.8.2).
        The port-speed dropdown lives on the HOME page (MainRpm.htm), not on
        a separate PortSetting page. Changing it fires a simple GET:

            GET /main_info_port_status_set.cgi?token=<g_tid>&port_sel_<N>=<speed>

        where ``port_sel_<N>`` is the 1-based port number and ``speed`` uses
        the same 1..8 value table as ``spd_cfg`` (see const.SPEED_OPTIONS).

        IMPORTANT: this GET takes effect immediately (verified on real
        hardware by reading spd_cfg back). We deliberately do NOT call
        ``savingconfig.cgi`` after every change: that is an ~800ms flash
        write, and firing it on every rapid dropdown change overwhelmed the
        switch's web service ("froze" it), especially with polling disabled.
        PoE writes have always skipped savingconfig and stayed stable.
        Config persistence can be done once from the device's "配置保存"
        page if the user wants the speed to survive a reboot.
        """
        await self._ensure_write_session()
        body = await self._get(
            f"/main_info_port_status_set.cgi"
            f"?token={self.token}&port_sel_{port_num}={speed}"
        )
        if self._is_login_form(body):
            raise SessionLostError("set_port_speed received login form (session taken over)")

    async def set_port_speed(self, port_num: int, speed: int) -> None:
        """Set port speed, re-authenticating once if the session was taken over."""
        await self._run_with_reauth(self._set_port_speed_once, port_num, speed)

    async def reboot(self) -> None:
        """Reboot the whole switch.

        Captured from SystemRebootRpm.htm on TL-SE2106P/PB:
            POST /reboot.cgi
            reboot_op=reboot & save_op=true & token=<g_tid>
        The device drops the management session as it restarts, so clear our
        cached login state; the next poll will authenticate again.
        """
        if not self._logged_in:
            await self.authenticate()

        def fields():
            return [
                ("reboot_op", "reboot"),
                ("save_op", "true"),
                ("token", self.token or ""),
            ]

        body = await self._post("/reboot.cgi", fields())
        if self._is_login_form(body):
            # The session was taken over (e.g. a browser logged in), so the
            # reboot command was not accepted. Re-login ONCE and retry; this
            # is bounded and never loops. A connection drop, in contrast, is
            # the expected result of a successful reboot and is left alone.
            self._invalidate_session()
            await self.authenticate()
            body = await self._post("/reboot.cgi", fields())
            if self._is_login_form(body):
                self._invalidate_session()
                raise SessionLostError("reboot rejected: session could not be recovered")

        # The reboot invalidates the management session. Next poll logs in again.
        self._invalidate_session()

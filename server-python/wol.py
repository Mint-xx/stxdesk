# -*- coding: utf-8 -*-
"""网络唤醒（WOL）魔术包。

被控端能做什么、不能做什么
--------------------------
WOL 是**关机状态**下接收的：目标机器网卡在断电待机时监听 UDP 9。
所以"我在被控端进程里发 WOL 给自己"是没意义的 —— 进程都不在了。

真实用法有两条路，这里都实现：

① **被控端代为转发（推荐，开箱即用）**
   控制端连不上电脑时，说明电脑关机了。此时控制端还连着**中转**吗？
   没有。所以只能由「同一局域网里的另一台常开设备」发。
   实际产品（向日葵）的做法是让控制端在**同局域网**时直接广播魔术包。

② **APK 侧直接广播（最实用）**
   Android 连上 WiFi 后，向 `255.255.255.255:9` 发 UDP 魔术包。
   只要手机和电脑同一个二层网络，就能把电脑叫醒 —— 这不需要任何中转。
   所以本模块的核心是给 APK 提供**目标 MAC 地址**：
   `get_mac()` 让被控端在线时把自己的 MAC 报给控制端存起来，
   下次电脑关机，控制端用存下来的 MAC + 广播地址发包。

③ **第三方中转（Bonjour/Wake-on-LAN relay）**
   跨网络必须靠路由器上的静态 ARP + port forward，属于部署范畴。
   这里提供 `send_magic()` 让被控端能替**局域网内其它机器**发包
   （比如远程叫醒另一台电脑）。
"""
from __future__ import annotations

import logging
import re
import socket
import subprocess
import sys
import typing as t

log = logging.getLogger("wol")

WOL_PORT = 9
BROADCAST = "255.255.255.255"

MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")


def normalize_mac(mac: str) -> str:
    """统一成 AA:BB:CC:DD:EE:FF。"""
    m = re.sub(r"[^0-9A-Fa-f]", "", mac or "")
    if len(m) != 12:
        raise ValueError("invalid MAC: %s" % mac)
    return ":".join(m[i:i + 2].upper() for i in range(0, 12, 2))


def build_magic(mac: str) -> bytes:
    """6×0xFF + MAC×16 = 102 字节。"""
    hexmac = bytes.fromhex(re.sub(r"[^0-9A-Fa-f]", "", normalize_mac(mac)))
    return b"\xff" * 6 + hexmac * 16


def send_magic(mac: str, broadcast: str = BROADCAST,
               port: int = WOL_PORT, repeat: int = 3) -> t.Tuple[bool, str]:
    """发魔术包。重复 3 次是行业惯例（丢一个不至于叫不醒）。"""
    try:
        packet = build_magic(mac)
    except ValueError as e:
        return False, str(e)

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    except Exception as e:
        return False, "socket 创建失败: %s" % e

    sent = 0
    try:
        for _ in range(max(1, repeat)):
            try:
                s.sendto(packet, (broadcast, port))
                sent += 1
            except Exception as e:
                log.warning("wol send to %s failed: %s", broadcast, e)
    finally:
        s.close()

    if sent:
        log.info("wol -> %s (%d packet(s) to %s:%d)", mac, sent, broadcast, port)
        return True, "已向 %s 发送 %d 个魔术包" % (mac, sent)
    return False, "魔术包全部发送失败"


# ---------------------------------------------------------------- 本机 MAC
def _parse_ipconfig() -> t.List[dict]:
    """解析 ipconfig /all 拿到网卡名、MAC、IPv4、网关。"""
    out: t.List[dict] = []
    try:
        kw = {}
        if sys.platform == "win32":
            kw["creationflags"] = 0x08000000
        raw = subprocess.run(["ipconfig", "/all"], capture_output=True,
                             timeout=8, **kw)
        # 中文系统是 GBK，英文系统是 UTF-8/ASCII
        text = None
        for enc in ("gbk", "utf-8", "latin-1"):
            try:
                text = raw.stdout.decode(enc)
                break
            except Exception:
                continue
        if not text:
            return out

        cur: dict = {}
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            # 新网卡段落：顶格且以 "适配器" / "adapter" 开头
            if ("适配器" in line or line.lower().startswith("adapter")) \
                    and line.endswith(":"):
                if cur.get("mac"):
                    out.append(cur)
                cur = {"name": line.rstrip(":")}
                continue
            low = line.lower()
            if "物理地址" in line or "physical address" in low:
                m = re.search(r"([0-9A-Fa-f]{2}(-[0-9A-Fa-f]{2}){5})", line)
                if m:
                    cur["mac"] = m.group(1).replace("-", ":").upper()
            elif "ipv4" in low:
                m = re.search(r"(\d{1,3}(\.\d{1,3}){3})", line)
                if m and "ip" not in cur:
                    cur["ip"] = m.group(1)
            elif "默认网关" in line or "default gateway" in low:
                m = re.search(r"(\d{1,3}(\.\d{1,3}){3})", line)
                if m:
                    cur["gateway"] = m.group(1)
        if cur.get("mac"):
            out.append(cur)
    except Exception as e:
        log.warning("ipconfig parse failed: %s", e)
    return out


def get_mac() -> dict:
    """主网卡信息。优先返回有网关（真正能上网/能叫醒）的那块。"""
    adapters = _parse_ipconfig()
    if not adapters:
        return {"ok": False, "error": "无法读取网卡信息"}

    # 排除虚拟网卡
    virtual_kw = ("vmware", "virtualbox", "hyper-v", "loopback", "tap",
                  "tun", "vpn", "docker", "wsl", "bluetooth")
    real = [a for a in adapters
            if not any(k in a.get("name", "").lower() for k in virtual_kw)]
    pool = real or adapters

    with_gw = [a for a in pool if a.get("gateway")]
    pick = (with_gw or pool)[0]

    # 广播地址：优先用网关推 /24；没有网关就用自己 IP 推 /24
    # （家庭/小型办公网络 99% 是 /24，这个近似足够用）
    bcast = BROADCAST
    for base in (pick.get("gateway", ""), pick.get("ip", "")):
        parts = (base or "").split(".")
        if len(parts) == 4 and all(p.isdigit() for p in parts):
            bcast = "%s.%s.%s.255" % (parts[0], parts[1], parts[2])
            break

    return {
        "ok": True,
        "mac": pick.get("mac", ""),
        "ip": pick.get("ip", ""),
        "gateway": pick.get("gateway", ""),
        "broadcast": bcast,
        "name": pick.get("name", ""),
        "adapters": pool,
    }


def wake_self(delay_hint: str = "") -> t.Tuple[bool, str]:
    """给自己发一个魔术包（测试用）。注意：机器已关机时调不到这里。"""
    info = get_mac()
    if not info.get("ok"):
        return False, info.get("error", "unknown")
    return send_magic(info["mac"], info["broadcast"])


def info() -> dict:
    d = get_mac()
    d["port"] = WOL_PORT
    return d

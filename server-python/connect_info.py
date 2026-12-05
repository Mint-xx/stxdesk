# -*- coding: utf-8 -*-
"""极速连接凭据：二维码 / 局域网直连判定 / 连接串编解码。

连接串格式
----------
为了让手机扫码"一贴即连"，把所有必要信息塞进一个短串：

    stxdesk://connect?d=080555765&p=676713&h=xiaoxue1.cc.cd&o=443&t=1&l=192.168.1.5&m=00:23:24:48:91:53

字段
    d  device_id      9 位设备号
    p  pin            6 位访问码
    h  host           公网信令主机
    o  port           端口
    t  tls            1/0
    l  lan_ip         局域网 IP（同网段时优先用它，省掉隧道一圈）
    m  mac            网卡 MAC（用于 WOL）
    n  name           设备名（展示用）

为什么不加密
------------
这个串等价于"设备号+访问码"，本身就是凭据。二维码只在被控端本机屏幕上
显示，用户主动给谁看才给谁，和 ToDesk 显示一次性密码是同一个信任模型。
把它加密反而会让"手输设备号"的路径失效（用户看不清）。

要更强安全性就走「临时密码」：PIN 每 30 分钟轮换一次，旧码立即失效。
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import typing as t
from urllib.parse import parse_qs, urlencode, urlparse

log = logging.getLogger("connect")

SCHEME = "stxdesk"
DEFAULT_PATH = "connect"


# ---------------------------------------------------------------- 连接串
def build_uri(device_id: str, pin: str, host: str, port: int = 443,
              tls: bool = True, lan_ip: str = "", mac: str = "",
              name: str = "") -> str:
    q = {
        "d": device_id,
        "p": pin,
        "h": host,
        "o": str(port),
        "t": "1" if tls else "0",
    }
    if lan_ip:
        q["l"] = lan_ip
    if mac:
        q["m"] = mac
    if name:
        q["n"] = name
    return "%s://%s?%s" % (SCHEME, DEFAULT_PATH, urlencode(q))


def parse_uri(uri: str) -> dict:
    """解析连接串。解析失败返回 {}，调用方按"手输"路径处理。"""
    try:
        u = urlparse((uri or "").strip())
        if u.scheme.lower() != SCHEME:
            return {}
        q = parse_qs(u.query)
        if "d" not in q:
            return {}
        return {
            "device_id": q.get("d", [""])[0],
            "pin": q.get("p", [""])[0],
            "host": q.get("h", [""])[0],
            "port": int(q.get("o", ["443"])[0] or 443),
            "tls": q.get("t", ["1"])[0] == "1",
            "lan_ip": q.get("l", [""])[0],
            "mac": q.get("m", [""])[0],
            "name": q.get("n", [""])[0],
        }
    except Exception as e:
        log.debug("parse_uri failed: %s", e)
        return {}


# ---------------------------------------------------------------- 局域网判定
def local_ips() -> t.List[str]:
    """本机所有 IPv4 地址（排除回环与链路本地）。"""
    out = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith("127.") or ip.startswith("169.254."):
                continue
            if ip not in out:
                out.append(ip)
    except Exception:
        pass
    # 兜底：UDP 探一下默认出口地址（上面那招在部分机器上只拿到一个）
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and ip not in out and not ip.startswith("127."):
            out.insert(0, ip)
    except Exception:
        pass
    return out


def primary_lan_ip() -> str:
    ips = local_ips()
    return ips[0] if ips else "127.0.0.1"


def same_subnet(ip_a: str, ip_b: str, prefix: int = 24) -> bool:
    """粗略判定是否同一网段。/24 覆盖 99% 家庭/办公网络。"""
    try:
        a = ipaddress.ip_address(ip_a)
        b = ipaddress.ip_address(ip_b)
    except Exception:
        return False
    if a.version != b.version:
        return False
    net = ipaddress.ip_network("%s/%d" % (a, prefix), strict=False)
    return b in net


def connection_hints() -> dict:
    """给控制端 UI 的提示：走局域网还是走隧道。"""
    ips = local_ips()
    return {
        "lan_ips": ips,
        "lan_available": bool(ips),
        "primary": ips[0] if ips else "",
    }


def ping_lan(ip: str, port: int, timeout: float = 0.6) -> bool:
    """TCP 探活。控制端进画面之前先试局域网直连，通了就显示"极速直连"。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        ok = s.connect_ex((ip, port)) == 0
        s.close()
        return ok
    except Exception:
        return False

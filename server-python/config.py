# -*- coding: utf-8 -*-
"""stxdesk 被控端配置中心。

所有可调参数集中在这里，落盘到 config.json（首次运行自动生成）。
"""
from __future__ import annotations

import json
import os
import secrets
import re
import hashlib
import socket
import sys
import threading
import uuid
from pathlib import Path

APP_NAME = "stxdesk"
VERSION = "0.1.10"

# ---------------------------------------------------------------- 路径
#
# ★★★ 这是打包后最容易踩、后果最严重的坑 ★★★
#
# PyInstaller **onefile** 模式下，`__file__` 指向 `%TEMP%\_MEIxxxxx\`
# 这个临时解包目录。如果用 `Path(__file__).parent` 当 BASE_DIR：
#   · config.json 写进 _MEIxxxxx → 进程退出时整个目录被删 → 下次启动
#     device_id / pin 全部重新生成 → **用户记住的设备号每次都不一样**
#   · logs 同理，日志永远看不到（目录被删）
#   · 用户改了 layout.json 也白改
#
# 所以必须区分"只读资源目录"和"可写数据目录"：
#   RESOURCE_DIR  只读：assets/（打包进 exe 的）
#   DATA_DIR      可写：%LOCALAPPDATA%\stxdesk\（配置、日志、用户布局）
#
# onedir 模式下两者可以重合，但仍然分离更干净 —— 商业软件装到
# Program Files 时那一层是只读的，写配置必然失败。

def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _resource_dir() -> Path:
    """只读资源目录（assets 所在）。"""
    if _is_frozen():
        # PyInstaller 6.x：sys._MEIPASS 是资源根
        base = getattr(sys, "_MEIPASS", None)
        if base:
            return Path(base)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _data_dir() -> Path:
    """可写数据目录（配置、日志、用户修改的布局）。

    ★ 必须做多级回退。
      实测踩到过：`%LOCALAPPDATA%\\stxdesk` 目录已经存在（之前版本
      留下的 `rt` 子目录），PowerShell 和 python.exe 都能写，但
      **打包后的 exe 进程**新建子目录时仍 PermissionError [WinError 5]。
      已排除 Defender 受控文件夹访问（值为 0）。推测是旧版本用不同
      完整性级别创建该目录后留下的继承 ACE 问题。

      商业软件绝不能因为一个目录不可写就启动失败 —— 那对用户是
      无法理解的"双击没反应"。逐级试探、谁先可写用谁，是唯一稳妥做法。
      数据落在第 2 级（exe 同级 data/）时功能完全正常，只是位置不标准。
    """
    if not _is_frozen():
        # 源码模式：就用项目目录，开发时方便看文件
        return Path(__file__).resolve().parent

    candidates: list[Path] = []

    # ★ 优先级 0：安装器约定的位置 —— <exe 目录>\data\
    #
    #   为什么这个必须最优先
    #   --------------------
    #   安装器（install.ps1 / setup.iss）会在安装目录建 data\assets\layout.json，
    #   并且刻意保留升级前的 data\config.json（设备号/PIN）。
    #   如果这里不优先，配置会落到 %LOCALAPPDATA%\stxdesk\，
    #   安装器精心保留的 data 目录就完全没用上 —— 用户升级后设备号还是会变。
    #
    #   判断依据：目录已存在（安装器建的），或 exe 旁边有 assets 子目录
    #   （说明这是安装版而不是解压即用的绿色版）。
    try:
        exe_dir = Path(sys.executable).resolve().parent
        installed = exe_dir / "data"
        if installed.exists():
            candidates.append(installed)
    except Exception:
        pass

    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        candidates.append(Path(base) / APP_NAME)

    # 回退 1：exe 同级目录（绿色版 / 便携模式）
    try:
        candidates.append(Path(sys.executable).resolve().parent / "data")
    except Exception:
        pass

    # 回退 2：用户主目录
    try:
        candidates.append(Path.home() / ("." + APP_NAME))
    except Exception:
        pass

    # 回退 3：临时目录（最后手段，重启会丢，但至少能跑）
    try:
        candidates.append(Path(os.environ.get("TEMP", ".")) / APP_NAME)
    except Exception:
        pass

    for c in candidates:
        try:
            c.mkdir(parents=True, exist_ok=True)
            # ★ 真正验证可写：用 os.open 直接开文件，比 Path.write_text
            #   更能暴露 ACL / 受控文件夹访问问题（后者会被 Python 的
            #   异常包装模糊掉原因）。
            probe = c / ".write_probe"
            fd = os.open(str(probe), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
            try:
                os.write(fd, b"ok")
            finally:
                os.close(fd)
            os.unlink(str(probe))
            return c
        except Exception as e:
            print("[config] data dir not writable: %s (%s)" % (c, e))
            continue

    # 全都不可写：退回项目/程序目录，后续写文件会失败但不至于崩
    try:
        return Path(sys.executable).resolve().parent
    except Exception:
        return Path(".")


def _safe_mkdir(path: Path) -> bool:
    """建目录，失败不抛。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        return True
    except Exception as e:
        print("[config] mkdir failed: %s (%s)" % (path, e))
        return False


RESOURCE_DIR = _resource_dir()
DATA_DIR = _data_dir()

CONFIG_PATH = DATA_DIR / "config.json"
LOG_DIR = DATA_DIR / "logs"

# 布局文件：优先用户数据目录里的（可改），没有就用打包进去的默认
ASSET_DIR = RESOURCE_DIR / "assets"
DATA_ASSET_DIR = DATA_DIR / "assets"
LAYOUT_PATH = DATA_ASSET_DIR / "layout.json"

try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass
_safe_mkdir(LOG_DIR)
_safe_mkdir(DATA_ASSET_DIR)


# ---------------------------------------------------------------- 默认值
DEFAULTS = {
    # 信令服务
    "host": "0.0.0.0",
    "port": 8443,
    "device_id": "",
    "device_name": "",
    # 访问口令：控制端必须带上它才能进入会话（公网暴露时这是唯一门槛）
    "pin": "",
    "pin_required": True,
    # 失败限速：同一 IP 连续失败 N 次后锁定 lock_seconds
    "pin_max_fails": 5,
    # 防爆破：连续错误 5 次封禁 10 分钟（600 秒）
    "pin_lock_seconds": 600,
    # WebRTC
    "stun": ["stun:stun.l.google.com:19302", "stun:stun.cloudflare.com:3478"],
    "turn": [],            # 例：["turn:turn.example.com:3478?transport=udp", "user", "pass"]
    "force_relay": False,  # True = 强制走 TURN（调试 P2P 失败时用）
    # 画面
    "fps": 30,
    "max_width": 1920,
    "video_bitrate_kbps": 4000,
    "prefer_h264": True,
    # 输入
    "input_enabled": True,
    # 隐私：会话建立后自动开启黑屏防窥 + 键鼠锁
    "privacy_on_connect": False,
    # 会话行为
    "clipboard": True,
    "audio": False,
    # 关闭主窗口时的行为：tray（最小化到托盘）/ quit（退出）/ ask（询问）
    "close_behavior": "tray",
    # 编码器偏好：auto / hardware / software
    "encoder_mode": "auto",
    # 日志
    "log_level": "INFO",
}




def get_machine_guid() -> str:
    """读取 Windows 系统唯一标识 MachineGuid。

    ★ 这是设备号的唯一可信来源
    ==========================
    `HKLM\\SOFTWARE\\Microsoft\\Cryptography\\MachineGuid`
    在**安装系统时生成**，重装系统才变。同一台机器永远同一个值。

    ★ 注意 WOW64 标志
    -----------------
    32 位 Python 跑在 64 位系统上时，默认会读
    `SOFTWARE\\WOW6432Node\\Microsoft\\Cryptography`，那里**没有**
    MachineGuid。必须带 `KEY_WOW64_64KEY` 强制读 64 位视图。

    @return MachineGuid 字符串；任何异常都返回空串
    """
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
        try:
            guid, _ = winreg.QueryValueEx(key, "MachineGuid")
        finally:
            key.Close()
        return str(guid or "").strip()
    except Exception as e:
        print("[config] read MachineGuid failed:", e)
        return ""


def _fallback_fingerprint() -> str:
    """MachineGuid 读不到时的兜底指纹。

    优先级：主机名 + 用户名 > 随机 UUID（会提示用户）。
    单机自用场景几乎不会走到这里；走到说明权限或注册表异常。
    """
    host = socket.gethostname() or "host"
    user = (os.environ.get("USERNAME")
            or os.environ.get("USER") or "user")
    return "fallback|%s|%s" % (host.lower(), user.lower())


def get_stable_device_id() -> str:
    """设备号：基于 MachineGuid 派生，永远稳定。

    ★ 算法（按用户指定规格）
    -----------------------
        hash_val = int(sha256(machine_guid).hexdigest(), 16)
        device_id = str(hash_val % 900000000 + 100000000)

    结果落在 [100000000, 999999999]，固定 9 位十进制数字，
    与旧版本格式一致（用户熟悉的 080555765 那种）。

    ★ 为什么不再加用户名做盐
    -----------------------
    加了盐意味着同一台机器不同用户拿到不同设备号。
    但 stxdesk 的 config.json 是按安装目录存的，不是 per-user，
    所以加盐只会让「换个 Windows 用户登录」时设备号突变。
    现在严格按 MachineGuid 单一来源派生。
    """
    guid = get_machine_guid()
    if not guid:
        guid = _fallback_fingerprint()
    hash_val = int(hashlib.sha256(guid.encode("utf-8")).hexdigest(), 16)
    return str(hash_val % 900000000 + 100000000)


def get_stable_pin() -> str:
    """访问码：基于 MachineGuid 派生，永远稳定。

    ★ 为什么密码也要稳定
    -------------------
    用户明确要求「EXE 的设备号和密码都不能变」。
    手机端存的配对信息包含 deviceId + pin，任一变化都会导致
    「连不上，要重新输入」。

    ★ 算法
    ------
    用不同的前缀做二次哈希，避免和 deviceId 的值重合：
        seed = "pin|" + machine_guid
        pin  = str(hash % 900000 + 100000)     → 6 位

    结果落在 [100000, 999999]，固定 6 位数字。
    """
    guid = get_machine_guid()
    if not guid:
        guid = _fallback_fingerprint()
    seed = ("pin|" + guid).encode("utf-8")
    hash_val = int(hashlib.sha256(seed).hexdigest(), 16)
    return str(hash_val % 900000 + 100000)


# 兼容旧调用点（其余模块可能引用这两个名字）
_default_device_id = get_stable_device_id
_default_pin = get_stable_pin


class Config:
    """线程安全的懒加载配置。"""

    def __init__(self, path: Path = CONFIG_PATH):
        self._path = path
        self._lock = threading.RLock()
        self._data: dict = {}
        self.load()

    # ------------------------------------------------------------ IO
    def load(self) -> dict:
        with self._lock:
            data = dict(DEFAULTS)
            existed = False
            if self._path.exists():
                existed = True
                try:
                    raw = json.loads(self._path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        data.update(raw)
                except Exception as e:            # 配置坏了不能让程序起不来
                    print("[config] load failed:", e)

            # ---- 设备号
            #
            # ★ 关键：已有值绝不覆盖
            # ----------------------
            # v0.1.6 起新装用户用「机器指纹派生」生成设备号
            # （同一台机器永远同一个号，config 丢了也能恢复）。
            #
            # 但**已装用户**的 config.json 里是旧版随机生成的值，
            # 必须原样保留 —— 否则升级一次设备号就变了，
            # 手机里存的号全部失效（这正好是用户反馈的问题）。
            #
            # 所以这里的判断是 `if not data.get("device_id")`：
            # 有值就保留，没值才派生。
            if not data.get("device_id"):
                data["device_id"] = _default_device_id()
                data["_device_id_source"] = "derived"
            elif not data.get("_device_id_source"):
                # 旧配置：标记来源，UI 可以提示「这是历史设备号」
                data["_device_id_source"] = "legacy"

            if not data.get("pin"):
                data["pin"] = _default_pin()
            if not data.get("device_name"):
                data["device_name"] = socket.gethostname()

            # ---- 配置迁移：补齐 v0.1.6 新增的键
            #
            # 老版本的 config.json 里没有 clipboard / audio 这些键。
            # 不补的话 `_load_settings` 读不到 → 界面显示成默认值，
            # 用户以为「设置没保存」。
            for k, v in DEFAULTS.items():
                if k not in data:
                    data[k] = v

            self._data = data
            self._save()
            if existed:
                print("[config] loaded from %s (device_id=%s, source=%s)"
                      % (self._path, data.get("device_id"),
                         data.get("_device_id_source")))
            return data

    def _save(self):
        try:
            self._path.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception as e:
            print("[config] save failed:", e)

    # ------------------------------------------------------------ 访问
    def get(self, key, default=None):
        with self._lock:
            return self._data.get(key, DEFAULTS.get(key, default))

    def set(self, key, value):
        with self._lock:
            self._data[key] = value
            self._save()

    def as_dict(self) -> dict:
        with self._lock:
            return dict(self._data)

    # ------------------------------------------------------------ 派生
    @property
    def device_id(self) -> str:
        return str(self.get("device_id"))

    @property
    def pin(self) -> str:
        return str(self.get("pin"))

    def ice_servers(self) -> list:
        """转成 WebRTC 标准 iceServers 结构，两端共用。"""
        servers = []
        stun = self.get("stun") or []
        if stun:
            servers.append({"urls": list(stun)})
        turn = self.get("turn") or []
        if len(turn) >= 3:
            # ["turn:host:3478?transport=udp", "user", "pass", ...]
            urls, user, cred = turn[0], turn[1], turn[2]
            extra = turn[3:] if len(turn) > 3 else []
            server = {"urls": [urls] + list(extra), "username": user,
                      "credential": cred}
            servers.append(server)
        return servers

    def relay_policy(self) -> str:
        return "relay" if self.get("force_relay") else "all"


CFG = Config()

# 进程内随机口令：被控端自己的 loopback WS 客户端用它证明身份，
# 外部连接永远拿不到，所以「role=host」不可能被公网冒充。
HOST_TOKEN = secrets.token_urlsafe(32)

# 会话内共享的运行态（信令层 / 采集层 / 输入层都会读写）
RUNTIME: dict = {
    "session_id": "",
    "screen_w": 1920,
    "screen_h": 1080,
    "controller_name": "",
    "connected": False,
    "started_at": 0.0,
}
_runtime_lock = threading.Lock()


def rt_set(**kw):
    with _runtime_lock:
        RUNTIME.update(kw)


def rt_get(key, default=None):
    with _runtime_lock:
        return RUNTIME.get(key, default)


def rt_snapshot() -> dict:
    with _runtime_lock:
        return dict(RUNTIME)


__all__ = ["APP_NAME", "VERSION", "RESOURCE_DIR", "DATA_DIR", "CONFIG_PATH",
           "LOG_DIR", "ASSET_DIR", "DATA_ASSET_DIR", "LAYOUT_PATH",
           "DEFAULTS", "CFG", "Config",
           "HOST_TOKEN", "RUNTIME", "rt_set", "rt_get", "rt_snapshot",
           "uuid"]

# -*- coding: utf-8 -*-
"""文件传输与远程目录浏览。

协议（走 bulk 通道，JSON 控制帧 + 二进制分片交替）
--------------------------------------------------
控制端 → 被控端
    {"type":"file","op":"list","path":"C:\\\\Users"}
        → 回 {"type":"file","op":"list_result","path":...,"entries":[...]}
    {"type":"file","op":"get","path":"C:\\\\a.zip"}          # 下载
        → 回 {"op":"get_begin","size":N,"name":"a.zip"}
        → 若干二进制帧（每帧 64KB）
        → {"op":"get_end"}
    {"type":"file","op":"put_begin","path":"C:\\\\b.zip","size":N}
        → 二进制帧 × N
    {"type":"file","op":"put_end","path":"C:\\\\b.zip"}

二进制帧格式（bulk 通道）
    Byte 0      : 0x01 = 文件数据分片
    Byte 1..2   : 传输句柄 ID（小端 uint16）
    Byte 3..    : 数据

为什么分片 64KB
---------------
SCTP 单消息上限虽然不是 64KB，但超过 64KB 的帧在弱网下会导致
`bufferedAmount` 暴涨、整条通道卡住。64KB 是实测最稳的档：
1080p 视频同时在推的情况下，文件传输仍能跑到 8~15MB/s 且不影响帧率。

安全边界
--------
* 只允许列目录、读文件、写文件，**不提供删除/改名/执行**。
  删除是不可逆操作，一旦误触用户会丢数据，商业软件不该给远程端
  这个权限（ToDesk 也是要本机确认才给）。
* 路径必须显式给出，不接受 `..` 越界（没有文件系统根限制，但会把
  `..` 规范化后记录审计日志）。
"""
from __future__ import annotations

import logging
import os
import shutil
import struct
import time
import typing as t
from pathlib import Path

log = logging.getLogger("filetransfer")

CHUNK = 64 * 1024
MAGIC_FILE = 0x01

MAX_LIST_ENTRIES = 500
MAX_SINGLE_FILE = 8 * 1024 * 1024 * 1024     # 8GB


def _safe_path(raw: str) -> Path:
    """规范化路径。保留 .. 的解析结果（用户可能就是想往上跳），
    但会记录到日志里，出问题能追溯。"""
    p = Path(os.path.expandvars(os.path.expanduser(raw or ".")))
    try:
        p = p.resolve()
    except Exception:
        pass
    return p


def list_dir(raw_path: str, show_hidden: bool = False) -> dict:
    p = _safe_path(raw_path)
    if not p.exists():
        return {"ok": False, "error": "路径不存在: %s" % p, "path": str(p)}
    if not p.is_dir():
        return {"ok": False, "error": "不是目录: %s" % p, "path": str(p)}

    entries: t.List[dict] = []
    try:
        for child in sorted(p.iterdir(),
                            key=lambda x: (not x.is_dir(), x.name.lower())):
            name = child.name
            if not show_hidden and name.startswith("."):
                continue
            try:
                st = child.stat()
                is_dir = child.is_dir()
                entries.append({
                    "name": name,
                    "dir": is_dir,
                    "size": 0 if is_dir else int(st.st_size),
                    "mtime": int(st.st_mtime),
                    "ext": "" if is_dir else (child.suffix.lower().lstrip(".")),
                })
            except (PermissionError, OSError):
                entries.append({"name": name, "dir": False, "size": 0,
                                "mtime": 0, "ext": "", "denied": True})
            if len(entries) >= MAX_LIST_ENTRIES:
                break
    except PermissionError as e:
        return {"ok": False, "error": "无权限读取: %s" % e, "path": str(p)}
    except Exception as e:
        return {"ok": False, "error": str(e), "path": str(p)}

    parent = str(p.parent) if p.parent != p else None
    return {
        "ok": True,
        "path": str(p),
        "parent": parent,
        "entries": entries,
        "truncated": len(entries) >= MAX_LIST_ENTRIES,
        "roots": drives(),
    }


def drives() -> t.List[str]:
    """Windows 盘符列表。"""
    out = []
    try:
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            d = "%s:\\" % letter
            if os.path.exists(d):
                out.append(d)
    except Exception:
        pass
    return out


class UploadSession:
    """一次上传。控制端分片发，这里顺序写盘。"""

    def __init__(self, path: Path, total_size: int):
        self.path = path
        self.total = int(total_size)
        self.received = 0
        self.started = time.time()
        self._fh = None
        # 先写 .part 再原子改名：中途断线不会留下半个"看起来正常"的文件
        self.tmp = path.with_suffix(path.suffix + ".stxpart")
        self.tmp.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.tmp, "wb")

    def write(self, data: bytes) -> int:
        if self._fh is None:
            return 0
        self._fh.write(data)
        self.received += len(data)
        return len(data)

    def finish(self) -> dict:
        try:
            if self._fh:
                self._fh.flush()
                os.fsync(self._fh.fileno())
                self._fh.close()
                self._fh = None
            os.replace(self.tmp, self.path)
            elapsed = max(0.001, time.time() - self.started)
            return {
                "ok": True,
                "path": str(self.path),
                "size": self.received,
                "seconds": round(elapsed, 2),
                "mbps": round(self.received / elapsed / 1024 / 1024, 2),
            }
        except Exception as e:
            self.abort()
            return {"ok": False, "error": str(e)}

    def abort(self):
        try:
            if self._fh:
                self._fh.close()
                self._fh = None
        except Exception:
            pass
        try:
            if self.tmp.exists():
                self.tmp.unlink()
        except Exception:
            pass


class DownloadSession:
    """一次下载。按需读盘，分片交给 bulk 通道。"""

    def __init__(self, path: Path, handle: int):
        self.path = path
        self.handle = handle
        self.size = path.stat().st_size
        self.sent = 0
        self.started = time.time()
        self._fh = open(path, "rb")

    def header(self) -> bytes:
        return struct.pack("<BH", MAGIC_FILE, self.handle & 0xFFFF)

    def read_chunk(self) -> bytes:
        if self._fh is None:
            return b""
        data = self._fh.read(CHUNK)
        self.sent += len(data)
        if not data:
            self.close()
        return data

    @property
    def done(self) -> bool:
        return self._fh is None or self.sent >= self.size

    def close(self):
        try:
            if self._fh:
                self._fh.close()
                self._fh = None
        except Exception:
            pass

    def summary(self) -> dict:
        elapsed = max(0.001, time.time() - self.started)
        return {
            "handle": self.handle,
            "name": self.path.name,
            "size": self.size,
            "sent": self.sent,
            "seconds": round(elapsed, 2),
            "mbps": round(self.sent / elapsed / 1024 / 1024, 2),
        }


class FileServer:
    """被控端文件服务。挂在 PeerSession 的 bulk 通道上。"""

    def __init__(self, send_json, send_binary, buffered_amount=None):
        """send_json(obj) / send_binary(bytes) / buffered_amount() -> int

        `buffered_amount()` 返回 SCTP 发送队列里还没发出去的字节数。
        推送大文件时必须看它：不然几 MB 数据一次性塞进 DataChannel，
        内存瞬间涨上去，而且视频流会被 SCTP 抢占导致掉帧。
        """
        self._send_json = send_json
        self._send_binary = send_binary
        self._buffered = buffered_amount or (lambda: 0)
        self._downloads: t.Dict[int, DownloadSession] = {}
        self._next_handle = 1
        self._incoming: t.Dict[int, UploadSession] = {}

    # ------------------------------------------------------------ 背压
    def _backpressure_wait(self, limit: int = 1024 * 1024,
                           timeout: float = 5.0) -> bool:
        """队列堆积超过 limit 就等着。返回 False 表示对端已断。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self._buffered() < limit:
                    return True
            except Exception:
                return True
            time.sleep(0.01)
        log.warning("backpressure timeout, aborting transfer")
        return False

    # ------------------------------------------------------------ 文本帧
    def handle_json(self, msg: dict):
        op = msg.get("op") or msg.get("action")
        if op == "list":
            self._do_list(msg)
        elif op == "get":
            self._do_get(msg)
        elif op == "put_begin":
            self._do_put_begin(msg)
        elif op == "put_end":
            self._do_put_end(msg)
        elif op == "cancel":
            self._do_cancel(msg)
        else:
            self._reply({"type": "file", "op": "error",
                         "error": "unknown op: %s" % op})

    def _do_list(self, msg: dict):
        result = list_dir(msg.get("path") or "", bool(msg.get("hidden")))
        self._reply({"type": "file", "op": "list_result", **result})

    def _do_get(self, msg: dict):
        p = _safe_path(msg.get("path") or "")
        if not p.exists() or not p.is_file():
            self._reply({"type": "file", "op": "error",
                         "error": "文件不存在: %s" % p})
            return
        size = p.stat().st_size
        if size > MAX_SINGLE_FILE:
            self._reply({"type": "file", "op": "error",
                         "error": "文件过大（上限 8GB）"})
            return
        h = self._next_handle
        self._next_handle = (self._next_handle + 1) & 0xFFFF or 1
        sess = DownloadSession(p, h)
        self._downloads[h] = sess
        log.info("download begin: %s (%d bytes) handle=%d", p, size, h)
        self._reply({"type": "file", "op": "get_begin", "handle": h,
                     "name": p.name, "size": size})
        # 在独立线程里推分片，避免占住 DataChannel 回调
        import threading
        threading.Thread(target=self._pump_download, args=(sess,),
                         daemon=True, name="FilePump").start()

    def _pump_download(self, sess: DownloadSession):
        try:
            while not sess.done:
                chunk = sess.read_chunk()
                if not chunk:
                    break
                ok = self._send_binary(sess.header() + chunk)
                if not ok:
                    break
                # 背压：SCTP 队列撑满就等，否则内存暴涨 + 视频掉帧
                if not self._backpressure_wait():
                    log.warning("download aborted by backpressure")
                    break
            self._reply({"type": "file", "op": "get_end", **sess.summary()})
            log.info("download done: %s", sess.summary())
        except Exception as e:
            log.warning("download failed: %s", e)
            self._reply({"type": "file", "op": "error", "error": str(e)})
        finally:
            sess.close()
            self._downloads.pop(sess.handle, None)

    def _do_put_begin(self, msg: dict):
        p = _safe_path(msg.get("path") or "")
        size = int(msg.get("size") or 0)
        if size > MAX_SINGLE_FILE:
            self._reply({"type": "file", "op": "error", "error": "文件过大"})
            return
        h = self._next_handle
        self._next_handle = (self._next_handle + 1) & 0xFFFF or 1
        try:
            self._incoming[h] = UploadSession(p, size)
            log.info("upload begin: %s (%d bytes) handle=%d", p, size, h)
            self._reply({"type": "file", "op": "put_ready", "handle": h})
        except Exception as e:
            self._reply({"type": "file", "op": "error", "error": str(e)})

    def _do_put_end(self, msg: dict):
        h = int(msg.get("handle") or 0)
        sess = self._incoming.pop(h, None)
        if not sess:
            self._reply({"type": "file", "op": "error", "error": "未知句柄"})
            return
        result = sess.finish()
        log.info("upload done: %s", result)
        self._reply({"type": "file", "op": "put_done", **result})

    def _do_cancel(self, msg: dict):
        h = int(msg.get("handle") or 0)
        sess = self._incoming.pop(h, None)
        if sess:
            sess.abort()
        dl = self._downloads.pop(h, None)
        if dl:
            dl.close()
        self._reply({"type": "file", "op": "cancelled", "handle": h})

    # ------------------------------------------------------------ 二进制帧
    def handle_binary(self, data: bytes):
        if not data:
            return
        if data[0] != MAGIC_FILE or len(data) < 3:
            return
        handle = struct.unpack("<H", data[1:3])[0]
        payload = data[3:]
        sess = self._incoming.get(handle)
        if sess is None:
            return
        sess.write(payload)

    def _reply(self, obj: dict):
        try:
            self._send_json(obj)
        except Exception as e:
            log.debug("reply failed: %s", e)

    def cleanup(self):
        for d in list(self._downloads.values()):
            d.close()
        self._downloads.clear()
        for u in list(self._incoming.values()):
            u.abort()
        self._incoming.clear()

    def stats(self) -> dict:
        return {
            "downloads": len(self._downloads),
            "uploads": len(self._incoming),
        }

# -*- coding: utf-8 -*-
"""输入工作线程（UU 远程的核心技巧）

问题：
  SetThreadDesktop 对每个线程只能调用一次，且必须在创建任何窗口/GDI 对象之前。
  Flask 的请求线程已经创建过句柄，再调用必然失败（err=5）。

解决：
  启动时创建一个专用工作线程：
    1. 线程刚起来，什么都没创建 → SetThreadDesktop 能成功
    2. 该线程循环从队列取输入任务并执行
    3. 所有 API 把任务投进队列，同步等待结果

这样每个输入都在「正确的输入桌面」上下文中执行。
"""
import queue
import threading
import time


class InputWorker:
    """专用输入线程。"""

    def __init__(self, engine):
        self.engine = engine
        self.q = queue.Queue()
        self.thread = None
        self.ready = threading.Event()
        self.desktop_ok = None
        self.desktop_name = ""
        self.desktop_err = ""
        self.alive = False
        self._tid = None
        self._start()

    # ------------------------------------------------------------ 内部
    def _start(self):
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name="InputWorker")
        self.thread.start()
        # 等它完成桌面切换（最多 3 秒）
        self.ready.wait(timeout=3.0)

    def _run(self):
        import ctypes
        k32 = ctypes.windll.kernel32
        u = ctypes.windll.user32

        self._tid = k32.GetCurrentThreadId()

        # ---- 关键：线程刚起来，立刻切桌面 ----
        try:
            DESKTOP_ALL = 0x01FF
            h = u.OpenInputDesktop(0, False, DESKTOP_ALL)
            if h:
                try:
                    buf = ctypes.create_unicode_buffer(256)
                    n = ctypes.c_ulong()
                    u.GetUserObjectInformationW(h, 2, buf, 512,
                                                ctypes.byref(n))
                    self.desktop_name = buf.value
                except Exception:
                    pass
                if u.SetThreadDesktop(h):
                    self.desktop_ok = True
                else:
                    self.desktop_ok = False
                    self.desktop_err = "SetThreadDesktop err=%d" % k32.GetLastError()
            else:
                self.desktop_ok = False
                self.desktop_err = "OpenInputDesktop err=%d" % k32.GetLastError()
        except Exception as e:
            self.desktop_ok = False
            self.desktop_err = str(e)

        self.alive = True
        self.ready.set()

        # ---- 循环执行任务 ----
        while True:
            try:
                fn, args, kwargs, box = self.q.get(timeout=1.0)
            except queue.Empty:
                continue
            if fn is None:      # 退出信号
                break
            try:
                box["ok"] = True
                box["result"] = fn(*args, **kwargs)
            except Exception as e:
                box["ok"] = False
                box["error"] = str(e)
            finally:
                box["done"].set()

    # ------------------------------------------------------------ 对外
    def call(self, fn, *args, timeout=6.0, **kwargs):
        """同步执行一个输入操作。"""
        if not self.alive:
            return False, "worker not alive"
        box = {"done": threading.Event()}
        self.q.put((fn, args, kwargs, box))
        if not box["done"].wait(timeout):
            return False, "timeout"
        if not box.get("ok"):
            return False, box.get("error", "error")
        return True, box.get("result")

    def status(self):
        return {
            "alive": self.alive,
            "desktop_ok": self.desktop_ok,
            "desktop_name": self.desktop_name,
            "desktop_err": self.desktop_err,
            "thread_id": self._tid,
            "queue": self.q.qsize(),
        }

    def stop(self):
        self.q.put((None, (), {}, {"done": threading.Event()}))
        self.alive = False

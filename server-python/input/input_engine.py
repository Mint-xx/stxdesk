# -*- coding: utf-8 -*-
"""SYSm 远控 —— 输入引擎（参考 UU 远程的多策略方案）

SendInput 返回 0 的常见原因：
  1. 当前线程的桌面不是「输入桌面」（锁屏、UAC 弹窗、切换用户后）
  2. UIPI 限制（跨完整性级别）
  3. 被安全软件 hook 拦截
  4. 会话不是交互式

UU 远程等商业软件的做法：
  · OpenInputDesktop + SetThreadDesktop  切到当前输入桌面
  · 多种注入方式逐级降级
  · 必要时用 PostMessage 直发窗口消息（绕过输入队列）

本模块实现 5 级策略，逐级尝试并记录哪种生效。
"""

import ctypes
import ctypes.wintypes as wt
import threading
import time

u = ctypes.windll.user32
k32 = ctypes.windll.kernel32

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

# ---------------------------------------------------------------- 常量
INPUT_KEYBOARD = 1
INPUT_MOUSE = 0

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_EXTENDEDKEY = 0x0001

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A

VK = {
    "enter": 0x0D, "esc": 0x1B, "backspace": 0x08, "tab": 0x09,
    "space": 0x20, "delete": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "win": 0x5B, "winleft": 0x5B, "winright": 0x5C, "apps": 0x5D,
    "capslock": 0x14, "printscreen": 0x2C,
    "ctrl": 0x11, "alt": 0x12, "shift": 0x10,
    "volumeup": 0xAF, "volumedown": 0xAE, "volumemute": 0xAD,
    "playpause": 0xB3, "nexttrack": 0xB0, "prevtrack": 0xB1,
    # ---- 符号键（对标 RustDesk：物理键盘必须有完整符号映射，
    #      否则在远端打不出括号、斜杠等）
    "semicolon": 0xBA, "equals": 0xBB, "comma": 0xBC,
    "minus": 0xBD, "period": 0xBE, "slash": 0xBF,
    "backtick": 0xC0, "grave": 0xC0,
    "leftbracket": 0xDB, "backslash": 0xDC,
    "rightbracket": 0xDD, "quote": 0xDE,
    # ---- 右侧修饰键（区分左右，某些游戏/软件需要）
    "ctrlleft": 0xA2, "ctrlright": 0xA3,
    "shiftleft": 0xA0, "shiftright": 0xA1,
    "altleft": 0xA4, "altright": 0xA5,
    # ---- 多媒体键（对标 CrossDesk / PPDesk 的多媒体支持）
    "stop": 0xB2, "mediaselect": 0xB5,
    "launchmail": 0xB4, "launchapp1": 0xB6, "launchapp2": 0xB7,
    "browserback": 0xA6, "browserforward": 0xA7,
    "browserrefresh": 0xA8, "browserstop": 0xA9,
    "browserhome": 0xAC, "browsersearch": 0xAA,
    "browserfavorites": 0xAB,
    # ---- 输入法 / 系统键
    "ime": 0xE5, "ime_on": 0x16, "ime_off": 0x1A,
    "sleep": 0x5F, "pause": 0x13,
    "numlock": 0x90, "scrolllock": 0x91,
    "clear": 0x0C, "help": 0x2F, "select": 0x29, "execute": 0x2B,
    "numpad0": 0x60, "numpad1": 0x61, "numpad2": 0x62,
    "numpad3": 0x63, "numpad4": 0x64, "numpad5": 0x65,
    "numpad6": 0x66, "numpad7": 0x67, "numpad8": 0x68,
    "numpad9": 0x69,
    "numpadmultiply": 0x6A, "numpadadd": 0x6B,
    "numpadsubtract": 0x6D, "numpaddecimal": 0x6E,
    "numpaddivide": 0x6F,
}
for _i in range(1, 25):
    VK["f%d" % _i] = 0x6F + _i

# 需要扩展键标志（KEYEVENTF_EXTENDEDKEY）的键
# 这些键在扫描码模式下必须带扩展标志，否则会被识别成小键盘等价键
VK_EXTENDED = {
    0xAF, 0xAE, 0xAD,          # 音量
    0xB0, 0xB1, 0xB2, 0xB3,    # 播放控制
    0xA6, 0xA7, 0xA8, 0xA9, 0xAA, 0xAB, 0xAC,  # 浏览器
    0xB4, 0xB5, 0xB6, 0xB7,    # 邮件/应用启动
    0x5B, 0x5C, 0x5D,          # Win 键 / 菜单键
    0x2C,                      # PrintScreen
    0x90,                      # NumLock
    0x6F,                      # 小键盘除号
    0xA3, 0xA5,                # 右 Ctrl / 右 Alt
    0x26, 0x28, 0x25, 0x27,    # 方向键（部分键盘布局需要）
    0x24, 0x23, 0x21, 0x22,    # Home/End/PageUp/PageDown
    0x2D, 0x2E,                # Insert/Delete
}


# ---------------------------------------------------------------- 结构体
class KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', wt.WORD), ('wScan', wt.WORD), ('dwFlags', wt.DWORD),
                ('time', wt.DWORD), ('dwExtraInfo', ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', wt.LONG), ('dy', wt.LONG), ('mouseData', wt.DWORD),
                ('dwFlags', wt.DWORD), ('time', wt.DWORD), ('dwExtraInfo', ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [('uMsg', wt.DWORD), ('wParamL', wt.WORD), ('wParamH', wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [('ki', KEYBDINPUT), ('mi', MOUSEINPUT), ('hi', HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [('type', wt.DWORD), ('u', _INPUTUNION)]


def _mk_key(vk, up=False, scancode=False):
    """构造一个键盘 INPUT 结构。

    ★ 扩展键必须带 KEYEVENTF_EXTENDEDKEY
    ====================================
    音量键、媒体键、Win 键、方向键等「扩展键」在扫描码模式下
    如果不带这个标志，Windows 会把它们识别成**小键盘的等价键**：

      音量+  → 被当成 →（小键盘）
      Win    → 被当成 小键盘 0
      Home   → 被当成 小键盘 7

    这是对标 RustDesk / CrossDesk 时发现的真实差异：它们的
    keyboard 模块对扩展键做了区分，我们之前没有。
    """
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    ext = KEYEVENTF_EXTENDEDKEY if int(vk) in VK_EXTENDED else 0
    if scancode:
        inp.u.ki.wScan = u.MapVirtualKeyW(vk, 0)
        inp.u.ki.dwFlags = (KEYEVENTF_SCANCODE | ext
                            | (KEYEVENTF_KEYUP if up else 0))
    else:
        inp.u.ki.wVk = vk
        inp.u.ki.dwFlags = ext | (KEYEVENTF_KEYUP if up else 0)
    return inp


def _mk_unicode(ch, up=False):
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki.wVk = 0
    inp.u.ki.wScan = ord(ch)
    inp.u.ki.dwFlags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)
    return inp


# ---------------------------------------------------------------- 前台强制
_LAST_FG = {"hwnd": 0, "time": 0}


def force_foreground(hwnd=None):
    """强制把窗口提到前台。

    Windows 有前台锁定（Foreground Lock），普通进程 SetForegroundWindow
    常返回 0。常用破解办法：
      1. AttachThreadInput 附加到前台线程
      2. 发送 ALT 键解除锁定
      3. SetForegroundWindow
      4. 再 AttachThreadInput(False)
    """
    try:
        u_ = ctypes.windll.user32
        k_ = ctypes.windll.kernel32

        if hwnd is None:
            hwnd = u_.GetForegroundWindow()
        if not hwnd:
            # 找桌面
            hwnd = u_.GetShellWindow()
        if not hwnd:
            return False

        cur_fg = u_.GetForegroundWindow()
        if cur_fg == hwnd:
            _LAST_FG["hwnd"] = hwnd
            _LAST_FG["time"] = time.time()
            return True

        cur_tid = k_.GetCurrentThreadId()
        fg_tid = u_.GetWindowThreadProcessId(cur_fg, None) if cur_fg else 0

        attached = False
        try:
            if cur_fg and fg_tid and fg_tid != cur_tid:
                attached = bool(u_.AttachThreadInput(cur_tid, fg_tid, True))

            # ALT 技巧：按一下 ALT 解除前台锁定
            u_.keybd_event(0x12, 0, 0, 0)
            u_.keybd_event(0x12, 0, 2, 0)

            u_.BringWindowToTop(hwnd)
            u_.ShowWindow(hwnd, 5)      # SW_SHOW
            ok = bool(u_.SetForegroundWindow(hwnd))

            if not ok:
                # 再试：临时最小化再还原
                u_.ShowWindow(hwnd, 6)  # SW_MINIMIZE
                time.sleep(0.03)
                u_.ShowWindow(hwnd, 9)  # SW_RESTORE
                ok = bool(u_.SetForegroundWindow(hwnd))

            if ok:
                _LAST_FG["hwnd"] = hwnd
                _LAST_FG["time"] = time.time()
            return ok
        finally:
            if attached:
                u_.AttachThreadInput(cur_tid, fg_tid, False)
    except Exception:
        return False


def ensure_key_target():
    """确保有可接收按键的前台窗口。

    返回 (ok, hwnd, note)
    """
    try:
        u_ = ctypes.windll.user32
        fg = u_.GetForegroundWindow()

        # 前台是本进程的隐藏窗口 → 需要切换到真正的应用窗口
        if fg:
            pid = ctypes.wintypes.DWORD()
            u_.GetWindowThreadProcessId(fg, ctypes.byref(pid))
            if pid.value == ctypes.windll.kernel32.GetCurrentProcessId():
                # 是自己的窗口，找最近激活的别的窗口
                if _LAST_FG["hwnd"] and (time.time() - _LAST_FG["time"] < 300):
                    if force_foreground(_LAST_FG["hwnd"]):
                        return True, _LAST_FG["hwnd"], "restored-last"

        if fg:
            return True, fg, "has-foreground"

        # 没有前台 → 激活桌面
        shell = u_.GetShellWindow()
        if shell:
            force_foreground(shell)
            _LAST_FG["hwnd"] = shell
            _LAST_FG["time"] = time.time()
            return True, shell, "activated-shell"

        return False, 0, "no-foreground"
    except Exception as e:
        return False, 0, "err:" + str(e)


# ---------------------------------------------------------------- 桌面切换
_DESKTOP_OK = {"tried": False, "ok": False, "name": "", "err": ""}


def ensure_input_desktop():
    """切到当前「输入桌面」—— 这是 UU 远程等的关键一步。

    锁屏 / UAC 弹窗 / 切换用户时，进程桌面 ≠ 输入桌面，
    SendInput 会失败。必须先 OpenInputDesktop + SetThreadDesktop。
    """
    if _DESKTOP_OK["tried"] and _DESKTOP_OK["ok"]:
        return True

    _DESKTOP_OK["tried"] = True
    try:
        DESKTOP_READOBJECTS = 0x0001
        DESKTOP_WRITEOBJECTS = 0x0080
        DESKTOP_SWITCHDESKTOP = 0x0100
        DESKTOP_ENUMERATE = 0x0040
        access = (DESKTOP_READOBJECTS | DESKTOP_WRITEOBJECTS |
                  DESKTOP_SWITCHDESKTOP | DESKTOP_ENUMERATE)

        h = u.OpenInputDesktop(0, False, access)
        if not h:
            err = k32.GetLastError()
            _DESKTOP_OK["err"] = "OpenInputDesktop 失败 err=%d" % err
            return False

        # 读桌面名
        try:
            buf = ctypes.create_unicode_buffer(256)
            n = wt.DWORD()
            u.GetUserObjectInformationW(h, 2, buf, 512, ctypes.byref(n))
            _DESKTOP_OK["name"] = buf.value
        except Exception:
            pass

        ok = u.SetThreadDesktop(h)
        if not ok:
            err = k32.GetLastError()
            _DESKTOP_OK["err"] = "SetThreadDesktop 失败 err=%d（可能已有窗口）" % err
            u.CloseDesktop(h)
            return False

        _DESKTOP_OK["ok"] = True
        return True
    except Exception as e:
        _DESKTOP_OK["err"] = str(e)
        return False


def desktop_status():
    return dict(_DESKTOP_OK)


# ---------------------------------------------------------------- 策略 1: SendInput
def _send_input(seq):
    n = len(seq)
    arr = (INPUT * n)(*seq)
    r = u.SendInput(n, ctypes.byref(arr), ctypes.sizeof(INPUT))
    if r == n:
        return True, 0
    return False, k32.GetLastError()


def try_sendinput_key(vk):
    """策略 1：SendInput（切桌面后）"""
    ensure_input_desktop()
    return _send_input([_mk_key(vk, False), _mk_key(vk, True)])


def try_sendinput_unicode(ch):
    ensure_input_desktop()
    return _send_input([_mk_unicode(ch, False), _mk_unicode(ch, True)])


# ---------------------------------------------------------------- 策略 2: keybd_event
def try_keybd_event(vk):
    """策略 2：keybd_event（旧 API，不同内核路径）"""
    ensure_input_desktop()
    try:
        k32.SetLastError(0)
        u.keybd_event(vk, 0, 0, 0)
        time.sleep(0.01)
        u.keybd_event(vk, 0, 2, 0)
        err = k32.GetLastError()
        return (err == 0), err
    except Exception as e:
        return False, str(e)


def find_input_target(hwnd=None):
    """找到真正能接收输入的控件窗口。

    优先级：焦点控件 > 可编辑子控件 > 顶层窗口
    """
    try:
        if hwnd is None:
            hwnd = u.GetForegroundWindow()
        if not hwnd:
            return 0, "no-hwnd"

        # ---- 1. GetGUIThreadInfo 拿焦点
        try:
            tid = u.GetWindowThreadProcessId(hwnd, None)
            if tid:
                class GUITHREADINFO(ctypes.Structure):
                    _fields_ = [
                        ("cbSize", wt.DWORD),
                        ("flags", wt.DWORD),
                        ("hwndActive", wt.HWND),
                        ("hwndFocus", wt.HWND),
                        ("hwndCapture", wt.HWND),
                        ("hwndMenuOwner", wt.HWND),
                        ("hwndMoveSize", wt.HWND),
                        ("hwndCaret", wt.HWND),
                        ("rcCaret", wt.RECT),
                    ]
                gti = GUITHREADINFO()
                gti.cbSize = ctypes.sizeof(GUITHREADINFO)
                if u.GetGUIThreadInfo(tid, ctypes.byref(gti)):
                    if gti.hwndFocus:
                        return gti.hwndFocus, "focus"
        except Exception:
            pass

        # ---- 2. 枚举子控件找可编辑的
        EDIT_CLASSES = ("Edit", "RichEditD2DPT", "RichEdit20W",
                        "RichEdit50W", "RICHEDIT60W", "Scintilla",
                        "Chrome_RenderWidgetHostHWND", "MozillaWindowClass")

        found = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def enum_cb(child, lp):
            try:
                buf = ctypes.create_unicode_buffer(128)
                u.GetClassNameW(child, buf, 128)
                cls = buf.value
                if cls in EDIT_CLASSES:
                    found.append((0, child, cls))
                elif "edit" in cls.lower() or "rich" in cls.lower():
                    found.append((1, child, cls))
            except Exception:
                pass
            return True

        u.EnumChildWindows(hwnd, enum_cb, 0)
        if found:
            found.sort()
            return found[0][1], "child:" + found[0][2]

        return hwnd, "top"
    except Exception as e:
        return 0, "err:" + str(e)


def post_key_to_target(vk, key_down=True):
    """发按键到正确的目标控件。"""
    hwnd, how = find_input_target()
    if not hwnd:
        return False, how

    scan = u.MapVirtualKeyW(vk, 0)
    if key_down:
        msg = WM_KEYDOWN
        lp = 1 | (scan << 16)
    else:
        msg = WM_KEYUP
        lp = 1 | (scan << 16) | (1 << 30) | (1 << 31)

    r = u.PostMessageW(hwnd, msg, vk, lp)
    return (r != 0), "%s:hwnd=%d" % (how, hwnd)


def post_char_to_target(ch):
    """发字符到正确的目标控件（用于打字）。"""
    hwnd, how = find_input_target()
    if not hwnd:
        return False, how
    r = u.PostMessageW(hwnd, WM_CHAR, ord(ch), 1)
    return (r != 0), "%s:hwnd=%d" % (how, hwnd)


# ---------------------------------------------------------------- 策略 3: PostMessage
def _target_window():
    """找目标窗口：优先前台窗，其次光标下的窗口。"""
    hwnd = u.GetForegroundWindow()
    if hwnd:
        return hwnd
    pt = wt.POINT()
    u.GetCursorPos(ctypes.byref(pt))
    h = u.WindowFromPoint(pt)
    if h:
        u.GetAncestor(h, 2)   # GA_ROOT
        return u.GetAncestor(h, 2) or h
    return 0


def _focused_child(hwnd):
    """找窗口内的焦点控件（用于发 WM_CHAR）。"""
    GA_ROOT = 2
    try:
        gti = u.GetGUIThreadInfo
        # 用 GetFocus 拿当前线程的焦点（可能不是目标线程）
        tid = u.GetWindowThreadProcessId(hwnd, None)
        info = ctypes.create_string_buffer(64)
        if gti(tid, info):
            # GUITHREADINFO.hwndFocus 在偏移 16（64位）
            focus = ctypes.cast(info, ctypes.POINTER(ctypes.c_void_p))[2]
            if focus:
                return focus
    except Exception:
        pass
    return hwnd


def try_postmessage_key(vk):
    """策略 3：PostMessage 直发（发给焦点控件，不是顶层窗口）"""
    ok1, info1 = post_key_to_target(vk, True)
    time.sleep(0.012)
    ok2, info2 = post_key_to_target(vk, False)
    return (ok1 or ok2), info1


def try_postmessage_char(ch):
    """策略 3b：PostMessage WM_CHAR（发给焦点控件）"""
    return post_char_to_target(ch)


# ---------------------------------------------------------------- 策略 4: 剪贴板粘贴
def try_clipboard_paste(text, pyperclip=None):
    """策略 4：剪贴板 + Ctrl+V（最可靠，支持中文）"""
    if pyperclip is None:
        try:
            import pyperclip as _pc
            pyperclip = _pc
        except Exception:
            return False, "no pyperclip"
    try:
        old = None
        try:
            old = pyperclip.paste()
        except Exception:
            pass
        pyperclip.copy(text)
        time.sleep(0.08)

        ensure_input_desktop()
        # Ctrl+V via SendInput
        ok, err = _send_input([
            _mk_key(0x11, False), _mk_key(0x56, False),
            _mk_key(0x56, True), _mk_key(0x11, True),
        ])
        if not ok:
            # 退回 keybd_event
            u.keybd_event(0x11, 0, 0, 0)
            u.keybd_event(0x56, 0, 0, 0)
            u.keybd_event(0x56, 0, 2, 0)
            u.keybd_event(0x11, 0, 2, 0)

        time.sleep(0.12)
        if old is not None:
            try:
                pyperclip.copy(old)
            except Exception:
                pass
        return True, "paste(ok=%s,err=%s)" % (ok, err)
    except Exception as e:
        return False, str(e)


# ---------------------------------------------------------------- 策略 5: 鼠标
def try_sendinput_mouse(x, y, button="left", action="click", scroll=0):
    ensure_input_desktop()

    # 先移动
    sw = u.GetSystemMetrics(0)
    sh = u.GetSystemMetrics(1)
    ax = int(x * 65535 / max(1, sw - 1))
    ay = int(y * 65535 / max(1, sh - 1))

    def move_input():
        i = INPUT()
        i.type = INPUT_MOUSE
        i.u.mi.dx = ax
        i.u.mi.dy = ay
        i.u.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE
        return i

    seq = [move_input()]

    if action == "move":
        return _send_input(seq)

    if action == "scroll":
        i = INPUT()
        i.type = INPUT_MOUSE
        i.u.mi.mouseData = (scroll * 120) & 0xFFFFFFFF
        i.u.mi.dwFlags = MOUSEEVENTF_WHEEL
        seq2 = [i]
        ok, err = _send_input(seq2)
        return ok, err

    down_flag = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN,
                 "middle": MOUSEEVENTF_MIDDLEDOWN}.get(button, MOUSEEVENTF_LEFTDOWN)
    up_flag = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP,
               "middle": MOUSEEVENTF_MIDDLEUP}.get(button, MOUSEEVENTF_LEFTUP)

    def btn(flag):
        i = INPUT()
        i.type = INPUT_MOUSE
        i.u.mi.dwFlags = flag
        return i

    times = 2 if action == "dblclick" else 1
    for _ in range(times):
        seq.append(btn(down_flag))
        seq.append(btn(up_flag))
    return _send_input(seq)


def try_postmessage_mouse(x, y, button="left", action="click"):
    """PostMessage 鼠标（窗口坐标）。"""
    hwnd = _target_window()
    if not hwnd:
        return False, "no window"
    # 屏幕 → 客户区
    pt = wt.POINT(int(x), int(y))
    u.ScreenToClient(hwnd, ctypes.byref(pt))
    lp = (pt.y << 16) | (pt.x & 0xFFFF)
    dn = {"left": WM_LBUTTONDOWN, "right": WM_RBUTTONDOWN,
          "middle": WM_MBUTTONDOWN}.get(button, WM_LBUTTONDOWN)
    upm = {"left": WM_LBUTTONUP, "right": WM_RBUTTONUP,
           "middle": WM_MBUTTONUP}.get(button, WM_LBUTTONUP)
    u.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lp)
    time.sleep(0.005)
    u.PostMessageW(hwnd, dn, 1, lp)
    time.sleep(0.01)
    u.PostMessageW(hwnd, upm, 0, lp)
    return True, "pm hwnd=%d" % hwnd


# ---------------------------------------------------------------- 对外 API
STATS = {"sendinput": 0, "keybd": 0, "postmsg": 0, "paste": 0, "fail": 0,
         "last": "", "errors": []}


def press_key(key):
    """按单个键，5 级策略。返回 (ok, method)"""
    # 先确保有前台窗口接收按键（Win 键是系统热键，不需要）
    _k = (key or "").lower()
    if _k not in ("win", "winleft", "winright"):
        try:
            ok_fg, hwnd_fg, note_fg = ensure_key_target()
            if not ok_fg:
                pass    # 继续尝试，PostMessage 兜底
        except Exception:
            pass

    vk = VK.get((key or "").lower())
    if not vk and len(key or "") == 1:
        vk = u.VkKeyScanW(ord(key.upper())) & 0xFF
    if not vk:
        return False, "unknown key: " + str(key)

    # 1. SendInput
    ok, err = try_sendinput_key(vk)
    if ok:
        STATS["sendinput"] += 1
        STATS["last"] = "sendinput"
        return True, "sendinput"

    # 2. keybd_event
    ok2, err2 = try_keybd_event(vk)
    if ok2:
        STATS["keybd"] += 1
        STATS["last"] = "keybd_event"
        return True, "keybd_event"

    # 3. PostMessage
    ok3, info = try_postmessage_key(vk)
    if ok3:
        STATS["postmsg"] += 1
        STATS["last"] = "postmessage"
        return True, "postmessage(" + str(info) + ")"

    STATS["fail"] += 1
    STATS["last"] = "all_failed"
    msg = "sendinput_err=%s keybd_err=%s postmsg=%s" % (err, err2, info)
    STATS["errors"].append(msg)
    if len(STATS["errors"]) > 20:
        STATS["errors"].pop(0)
    return False, msg


def type_text(text, pyperclip=None):
    """输入文字，4 级策略。返回 (ok, method)"""
    if not text:
        return True, "empty"

    # 先确保有前台窗口
    try:
        ensure_key_target()
    except Exception:
        pass

    # 1. 剪贴板粘贴（最可靠，支持中文）
    ok, info = try_clipboard_paste(text, pyperclip)
    if ok:
        STATS["paste"] += 1
        STATS["last"] = "paste"
        return True, "paste"

    # 2. SendInput Unicode（逐字符）
    good = 0
    for ch in text:
        ok2, err = try_sendinput_unicode(ch)
        if ok2:
            good += 1
        time.sleep(0.008)
    if good == len(text):
        STATS["sendinput"] += 1
        STATS["last"] = "sendinput-unicode"
        return True, "sendinput-unicode"
    if good > 0:
        STATS["sendinput"] += 1
        STATS["last"] = "sendinput-unicode(partial)"
        return True, "sendinput-unicode(%d/%d)" % (good, len(text))

    # 3. pyautogui.write
    try:
        import pyautogui
        pyautogui.write(text, interval=0.02)
        STATS["keybd"] += 1
        STATS["last"] = "pyautogui"
        return True, "pyautogui"
    except Exception:
        pass

    # 4. PostMessage WM_CHAR
    good2 = 0
    for ch in text:
        ok3, _ = try_postmessage_char(ch)
        if ok3:
            good2 += 1
        time.sleep(0.01)
    if good2 > 0:
        STATS["postmsg"] += 1
        STATS["last"] = "postmessage-char"
        return True, "postmessage-char(%d/%d)" % (good2, len(text))

    STATS["fail"] += 1
    STATS["last"] = "all_failed"
    return False, "all text methods failed"


def mouse_action(x, y, button="left", action="click", dy=0):
    """鼠标操作，2 级策略。返回 (ok, method)"""
    if action == "scroll":
        ok, err = try_sendinput_mouse(x, y, button, "scroll", dy)
        if ok:
            return True, "sendinput-scroll"
        # 回退
        try:
            u.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, dy * 120, 0)
            return True, "mouse_event-scroll"
        except Exception:
            return False, "scroll failed: " + str(err)

    ok, err = try_sendinput_mouse(x, y, button, action)
    if ok:
        STATS["sendinput"] += 1
        STATS["last"] = "sendinput-mouse"
        return True, "sendinput-mouse"

    # 回退：SetCursorPos + mouse_event
    try:
        u.SetCursorPos(int(x), int(y))
        time.sleep(0.02)
        down = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN,
                "middle": MOUSEEVENTF_MIDDLEDOWN}.get(button, MOUSEEVENTF_LEFTDOWN)
        up = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP,
              "middle": MOUSEEVENTF_MIDDLEUP}.get(button, MOUSEEVENTF_LEFTUP)
        times = 2 if action == "dblclick" else 1
        for _ in range(times):
            u.mouse_event(down, 0, 0, 0, 0)
            time.sleep(0.01)
            u.mouse_event(up, 0, 0, 0, 0)
        STATS["keybd"] += 1
        STATS["last"] = "mouse_event"
        return True, "mouse_event"
    except Exception:
        pass

    # 最后：PostMessage
    ok3, info = try_postmessage_mouse(x, y, button, action)
    if ok3:
        STATS["postmsg"] += 1
        STATS["last"] = "postmessage-mouse"
        return True, "postmessage-mouse"

    STATS["fail"] += 1
    STATS["last"] = "all_failed"
    return False, "mouse all failed: %s" % err


def hotkey(keys, pyperclip=None):
    """组合键。"""
    codes = []
    for k in keys:
        vk = VK.get((k or "").lower())
        if not vk and len(k or "") == 1:
            vk = u.VkKeyScanW(ord(k.upper())) & 0xFF
        if vk:
            codes.append(vk)
    if not codes:
        return False, "no valid keys"

    ensure_input_desktop()

    # SendInput
    seq = [_mk_key(c, False) for c in codes] + [_mk_key(c, True) for c in reversed(codes)]
    ok, err = _send_input(seq)
    if ok:
        STATS["sendinput"] += 1
        return True, "sendinput"

    # keybd_event
    try:
        for c in codes:
            u.keybd_event(c, 0, 0, 0)
        time.sleep(0.02)
        for c in reversed(codes):
            u.keybd_event(c, 0, 2, 0)
        STATS["keybd"] += 1
        return True, "keybd_event"
    except Exception:
        pass

    # PostMessage 逐键
    try:
        hwnd = _target_window()
        for c in codes:
            u.PostMessageW(hwnd, WM_KEYDOWN, c, 1)
        for c in reversed(codes):
            u.PostMessageW(hwnd, WM_KEYUP, c, 1)
        STATS["postmsg"] += 1
        return True, "postmessage"
    except Exception:
        pass

    return False, "err=%s" % err


def status():
    """当前输入能力状态。"""
    ensure_input_desktop()
    ok_si, err_si = try_sendinput_key(0x41)
    return {
        "desktop": desktop_status(),
        "sendinput_ok": ok_si,
        "sendinput_err": err_si,
        "stats": dict(STATS),
    }

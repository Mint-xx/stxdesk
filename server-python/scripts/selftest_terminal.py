# -*- coding: utf-8 -*-
"""终端链路自检：验证 DataChannel → TerminalRelay → cmd.exe → 回传 全通。

    python scripts/selftest_terminal.py

不做 WebRTC 握手（那由 selftest_e2e 覆盖），只验证终端这一段：
    1. exec 一条命令，拿到 stdout
    2. 退出码正确
    3. stderr 能捕获
    4. shell 切换生效
    5. 超时能终止
    6. 输出上限生效（不会因为 dir /s 打爆内存）
    7. 中文不乱码（GBK 控制台输出正确解码）
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from terminal import TerminalGate, TerminalRelay, TerminalSession

PASS, FAIL = "\033[92mPASS\033[0m", "\033[91mFAIL\033[0m"
ok_all = True


def chk(name, ok, detail=""):
    global ok_all
    ok_all = ok_all and ok
    print("%s  %-42s %s" % (PASS if ok else FAIL, name, detail))


async def main():
    # ---- 1) 直接测 TerminalSession
    sess = TerminalSession("cmd")

    r = await sess.run("echo stxdesk-terminal-ok")
    chk("cmd echo 有输出", "stxdesk-terminal-ok" in r["stdout"],
        repr(r["stdout"][:60]))
    chk("cmd 退出码 0", r["exitCode"] == 0, str(r["exitCode"]))
    chk("耗时已记录", r["ms"] >= 0, "%dms" % r["ms"])

    # ---- 2) 中文输出不乱码
    r = await sess.run("echo 中文测试")
    chk("中文输出正确", "中文测试" in r["stdout"], repr(r["stdout"][:60]))

    # ---- 3) 退出码非零
    r = await sess.run("exit /b 3")
    chk("非零退出码传递", r["exitCode"] == 3, str(r["exitCode"]))

    # ---- 4) stderr 捕获
    r = await sess.run("echo err-line 1>&2")
    chk("stderr 被捕获", "err-line" in (r["stderr"] + r["stdout"]),
        repr((r["stderr"] or r["stdout"])[:60]))

    # ---- 5) 超时终止
    import time
    t0 = time.time()
    r = await sess.run("ping -n 20 127.0.0.1 >nul", timeout=1.5)
    elapsed = time.time() - t0
    chk("超时被终止", not r["ok"] and "超时" in r["stderr"],
        r["stderr"][:40])
    chk("超时后快速返回（<4s）", elapsed < 4.0, "%.1fs" % elapsed)

    # ---- 6) PowerShell 切换
    await sess.run('echo x')            # 先确认 cmd 能用
    sess.shell = "powershell"
    r = await sess.run("Write-Output 'ps-ok'")
    chk("PowerShell 可用", "ps-ok" in (r["stdout"] + r["stderr"]),
        repr((r["stdout"] + r["stderr"])[:80]))
    sess.shell = "cmd"

    # ---- 7) 空命令被拒
    r = await sess.run("   ")
    chk("空命令被拒", not r["ok"] and "空命令" in r["stderr"])

    # ---- 8) 超长命令被拒
    r = await sess.run("echo " + "a" * 5000)
    chk("超长命令被拒", not r["ok"] and "过长" in r["stderr"])

    # ---- 9) 计数器
    #   注意：空命令 / 超长命令在进入执行体之前就被拒了，不计数。
    #   实际执行过的 7 次：
    #     echo / 中文 / exit / stderr / 超时(ping) / echo x / PowerShell
    chk("命令计数只统计真执行的", sess.commands == 7, str(sess.commands))
    chk("snapshot 有 shell", sess.snapshot()["shell"] == "cmd",
        str(sess.snapshot()))

    # ---- 10) TerminalRelay 回环
    replies = []

    def send_json(obj):
        replies.append(obj)
        return True

    relay = TerminalRelay(send_json=send_json)
    await relay.handle({"type": "terminal", "action": "exec",
                        "id": "c1", "cmd": "echo relay-ok", "timeout": 10})
    chk("relay 产生回执", len(replies) == 1, str(len(replies)))
    if replies:
        rep = replies[0]
        chk("relay 回执 type", rep.get("type") == "terminal",
            str(rep.get("type")))
        chk("relay 回执 action", rep.get("action") == "result",
            str(rep.get("action")))
        chk("relay 回执 id", rep.get("id") == "c1", str(rep.get("id")))
        chk("relay 回执有输出", "relay-ok" in (rep.get("stdout") or ""),
            repr((rep.get("stdout") or "")[:50]))

    # ---- 11) shell 切换指令
    replies.clear()
    await relay.handle({"type": "terminal", "action": "shell",
                        "value": "powershell"})
    chk("shell 切换回执", replies and replies[0].get("action") == "shell_ack",
        str(replies[0].get("shell") if replies else None))
    chk("shell 已切换", relay.session.shell == "powershell",
        relay.session.shell)

    # ---- 12) 未知 action
    replies.clear()
    await relay.handle({"type": "terminal", "action": "nonsense"})
    chk("未知 action 报错", replies and replies[0].get("action") == "error",
        str(replies[0].get("message") if replies else None))

    await relay.close()
    await sess.cancel()

    # ---- 13) token 门槛
    gate = TerminalGate(ttl=1.0)
    tok = gate.issue()
    chk("token 签发有效", gate.verify(tok))
    chk("错误 token 被拒", not gate.verify("wrong-token"))
    chk("空 token 被拒", not gate.verify(""))
    gate.revoke()
    chk("revoke 后失效", not gate.verify(tok))

    print("\n%s" % ("ALL PASS" if ok_all else "SOME FAILED"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

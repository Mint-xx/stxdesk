# -*- coding: utf-8 -*-
"""给 install.cmd 模板加 SmartScreen 友好提示（首次运行显示一次）。"""
import ast
import io

P = r"D:\Desktop\sx\stxdesk\server-python\scripts\make_installer.py"
s = io.open(P, encoding="utf-8").read()

if "SmartScreen" in s or "已保护你的电脑" in s:
    print("已有提示，跳过")
    raise SystemExit(0)

OLD = "rem 检测是否有管理员权限"

NEW = r'''rem ==================================================================
rem 首次运行提示：未签名 exe 会被 SmartScreen 拦
rem
rem 这段提示放在最前面 —— 它比「是否管理员」更常见。
rem 用户看不到解释就会直接关掉窗口，然后以为程序坏了。
rem 用 .installed_once 标记文件，只提示一次。
rem ==================================================================
if not exist "%~dp0.installed_once" (
    echo.
    echo  ============================================================
    echo   stxdesk - 开源个人项目，无商业代码签名证书
    echo  ============================================================
    echo.
    echo   如果刚才 Windows 提示「已保护你的电脑」：
    echo     点「更多信息」然后点「仍要运行」即可。
    echo.
    echo   如果被杀毒软件拦截：
    echo     把安装目录加入白名单，或临时关闭实时防护。
    echo     （远控软件需要注入键鼠、抓屏、开机自启，
    echo       这三件事本来就容易被误判）
    echo.
    echo   详细说明见同目录「安装说明.txt」。
    echo.
    echo  ============================================================
    echo.
    echo done> "%~dp0.installed_once"
    timeout /t 4 >nul
)

rem 检测是否有管理员权限'''

if OLD not in s:
    print("FAIL: 找不到锚点 'rem 检测是否有管理员权限'")
    raise SystemExit(1)

s = s.replace(OLD, NEW, 1)
io.open(P, "w", encoding="utf-8", newline="").write(s)
ast.parse(s)
print("已加 SmartScreen 提示")
print("AST OK")

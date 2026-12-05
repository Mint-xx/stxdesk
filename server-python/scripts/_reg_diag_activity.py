# -*- coding: utf-8 -*-
"""把 DiagnosticsActivity 注册到 AndroidManifest。"""
import io
import os
import re

P = (r"D:\Desktop\sx\stxdesk\client-android\app\src\main"
     r"\AndroidManifest.xml")

s = io.open(P, encoding="utf-8").read()

if "DiagnosticsActivity" in s:
    print("已注册，跳过")
else:
    NODE = '''        <activity
            android:name=".ui.screen.DiagnosticsActivity"
            android:exported="false"
            android:label="自检与修复" />

'''
    # 插在 SettingsActivity 节点之前
    m = re.search(
        r'[ \t]*<activity\s*\n?\s*android:name="\.ui\.screen\.SettingsActivity"',
        s)
    if not m:
        print("FAIL: 找不到 SettingsActivity 节点")
        raise SystemExit(1)
    s = s[:m.start()] + NODE + s[m.start():]
    io.open(P, "w", encoding="utf-8", newline="").write(s)
    print("已注册 DiagnosticsActivity")

# 复查
s2 = io.open(P, encoding="utf-8").read()
acts = re.findall(r'android:name="\.[\w.]+Activity"', s2)
print()
print("已注册的 Activity：")
for a in acts:
    print("  " + a)

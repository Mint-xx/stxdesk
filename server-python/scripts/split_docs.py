# -*- coding: utf-8 -*-
"""把 stxdesk_项目全记录.md 拆分成 6 个便于阅读/审查的独立文件。

为什么需要拆
============
原文档 149.9 KB / 3788 行。直接喂给大模型会触发 token 截断
（只能看到 86%），而审计类任务最怕「看不清全貌就下结论」。

拆分原则
========
1. **按主题切，不按大小硬切**
   同一主题的章节必须在一起，否则读者要在多个文件间来回跳。
   比如「二、核心模块实现原理」内部四个模块互相引用，
   切开就断了逻辑链。

2. **单个文件不超过 30 KB**
   30 KB 中文约 1.5~2 万 token，留足上下文余量。
   超过的章节按 ### 二级小节再拆，并在文件头给出续篇链接。

3. **不丢内容**
   只做切片，不改写、不重排、不删注释。
   代码块、表格、链接原样保留。

4. **每份文件自带导航**
   顶部有「上一篇 / 下一篇 / 返回索引」，底部有「（完）」标记。

映射
====
    00_项目总览与索引.md     版本状态 + 零章 + 五章（决策）+ 完成度
    01_架构设计与核心原理.md  一章 + 二章
    02_潜在风险与妥协方案.md  三章
    03_开发日志与Bug修复记录.md  四章
    04_功能细节清单.md        六章
    05_打包部署与自检附录.md  七章 + 八章 + 附录 A~F
"""
import io
import os
import re
import sys

SRC = r"D:\Desktop\sx\stxdesk\stxdesk_项目全记录.md"

# 输出目录：桌面/资料/（用户要求把资料集中放到桌面）
# [Environment]::GetFolderPath('Desktop') 在这台机器上是 D:\Desktop
_DESKTOP_CANDIDATES = [r"D:\Desktop", r"C:\Users\11157\Desktop"]
OUT_DIR = None
for _d in _DESKTOP_CANDIDATES:
    if os.path.isdir(_d):
        OUT_DIR = os.path.join(_d, "资料", "stxdesk")
        break
if OUT_DIR is None:
    OUT_DIR = r"D:\Desktop\资料\stxdesk"

MAX_KB = 30.0
# 切片时用的上限要比 MAX_KB 小一点 ——
# 每块还要加上导航头（上一篇/下一篇约 0.3KB）和尾部标记，
# 而且 ### 小节的字节数是在切分前算的，加上头尾会再涨一点。
# 留 1.5KB 余量，避免「切完刚好超 0.2KB」这种尴尬。
SLICE_KB = MAX_KB - 1.5


# ---------------------------------------------------------------- 读取
def load():
    raw = open(SRC, "rb").read()
    # 去掉可能的 BOM
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return raw.decode("utf-8")


def split_by_h2(text: str):
    """按 '## ' 切成 {标题: 内容}。返回有序列表。"""
    lines = text.splitlines(keepends=True)
    marks = []
    for i, ln in enumerate(lines):
        if ln.startswith("## "):
            marks.append(i)
    sections = []
    for k, start in enumerate(marks):
        end = marks[k + 1] if k + 1 < len(marks) else len(lines)
        title = lines[start][3:].strip()
        body = "".join(lines[start:end])
        sections.append((title, body))
    return sections


def find_section(sections, keyword):
    """按标题里的关键词找章节。"""
    for title, body in sections:
        if keyword in title:
            return title, body
    return None, ""


def kb(s: str) -> float:
    return len(s.encode("utf-8")) / 1024


# ---------------------------------------------------------------- 导航头
NAV = """<!-- 由 split_docs.py 自动生成，请勿手改 -->

{prev}
{next}
{index}

---

"""


def nav_block(prev_link, next_link, index_link):
    def fmt(x):
        return x if x else "_（无）_"
    return NAV.format(
        prev="**上一篇**：" + fmt(prev_link),
        next="**下一篇**：" + fmt(next_link),
        index="**索引**：" + fmt(index_link),
    )


# ---------------------------------------------------------------- 拆长章节
def split_long(body: str, limit_kb: float = SLICE_KB) -> list:
    """把超长章节按 ### 切成若干块，每块尽量不超过 limit_kb。

    返回 [(小标题后缀, 内容)]；不需要拆时返回 [(None, body)]。
    """
    if kb(body) <= limit_kb:
        return [(None, body)]

    lines = body.splitlines(keepends=True)
    # 第一个 ## 是章标题，保留在第一块
    h3_marks = [i for i, ln in enumerate(lines) if ln.startswith("### ")]
    if len(h3_marks) < 2:
        return [(None, body)]           # 无法再拆

    head = "".join(lines[:h3_marks[0]])
    blocks = []
    cur = []
    cur_kb = kb(head)

    for i, start in enumerate(h3_marks):
        end = h3_marks[i + 1] if i + 1 < len(h3_marks) else len(lines)
        chunk = "".join(lines[start:end])
        ckb = kb(chunk)
        if cur and cur_kb + ckb > limit_kb:
            blocks.append((head if not blocks else "", "".join(cur)))
            cur = [chunk]
            cur_kb = ckb
        else:
            cur.append(chunk)
            cur_kb += ckb
    if cur:
        blocks.append((head if not blocks else "", "".join(cur)))

    # 给每块加续篇标记
    out = []
    n = len(blocks)
    for idx, (h, c) in enumerate(blocks):
        suffix = None if idx == 0 else "（续 %d/%d）" % (idx + 1, n)
        out.append((suffix, h + c))
    return out


# ---------------------------------------------------------------- 主流程
def main():
    text = load()
    if not text.strip():
        print("FAIL: 源文件为空")
        return 1

    secs = split_by_h2(text)
    print("源文件 %.1f KB，检测到 %d 个二级章节" % (kb(text), len(secs)))

    def get(*keywords):
        """按多个关键词依次取章节，返回拼接内容。"""
        parts = []
        for kw in keywords:
            t, b = find_section(secs, kw)
            if b:
                parts.append(b)
            else:
                print("  WARN: 未找到章节 '%s'" % kw)
        return "\n".join(parts)

    os.makedirs(OUT_DIR, exist_ok=True)

    # ---- 命名（顺序即阅读顺序）
    FILES = [
        ("00_项目总览与索引.md", "项目总览与索引",
         ["版本与状态", "零、项目概况", "五、对话与决策记录"]),
        ("01_架构设计与核心原理.md", "架构设计与核心原理",
         ["一、架构总览与设计思路", "二、核心模块实现原理"]),
        ("02_潜在风险与妥协方案.md", "潜在风险与妥协方案",
         ["三、潜在风险与妥协方案"]),
        ("03_开发日志与Bug修复记录.md", "开发日志与 Bug 修复记录",
         ["四、开发日志"]),
        ("04_功能细节清单.md", "功能细节清单",
         ["六、功能细节清单"]),
        ("05_打包部署与自检附录.md", "打包部署与自检附录",
         ["七、打包与部署指南", "八、自检清单",
          "附录 A", "附录 B", "附录 C", "附录 D", "附录 E",
          "附录 F", "附录 G"]),
    ]

    # 先算好实际会生成的文件名（考虑拆长章节产生的续篇），
    # 这样导航链接才能指对。
    plan = []          # [(fname, title, content)]
    for fname, title, kws in FILES:
        body = get(*kws)
        chunks = split_long(body)
        if len(chunks) == 1:
            plan.append((fname, title, chunks[0][1]))
        else:
            base = fname[:-3]
            for idx, (suffix, c) in enumerate(chunks):
                part = "" if idx == 0 else "_part%d" % (idx + 1)
                t = title if idx == 0 else title + (suffix or "")
                plan.append((base + part + ".md", t, c))

    # 生成文件
    total = 0
    results = []
    for i, (fname, title, body) in enumerate(plan):
        prev_link = None
        next_link = None
        if i > 0:
            p = plan[i - 1][0]
            prev_link = "[%s](%s)" % (plan[i - 1][1], p)
        if i + 1 < len(plan):
            n = plan[i + 1][0]
            next_link = "[%s](%s)" % (plan[i + 1][1], n)
        index_link = "[00_项目总览与索引.md](00_项目总览与索引.md)"

        header = "# %s\n\n" % title
        content = header + nav_block(prev_link, next_link, index_link) + body
        content = content.rstrip() + "\n\n---\n\n_（本文件完）_\n"

        p = os.path.join(OUT_DIR, fname)
        io.open(p, "w", encoding="utf-8", newline="").write(content)
        size = kb(content)
        total += size
        results.append((fname, len(content.splitlines()), size))

    # ---- 在 00 里追加索引表
    idx_path = os.path.join(OUT_DIR, "00_项目总览与索引.md")
    idx = io.open(idx_path, encoding="utf-8").read()
    table = ["\n## 文档索引\n",
             "本文档由 `stxdesk_项目全记录.md` 拆分而来，"
             "按主题分为 %d 个文件。\n" % len(plan),
             "| 文件 | 内容 | 行数 | 大小 |",
             "|---|---|---|---|"]
    desc = {
        "00": "版本状态、项目概况、完成度矩阵、决策记录",
        "01": "架构总览、通信流程、信令时序、技术栈选型、"
              "WebRTC 推流拉流、输入注入、保活、防窥黑屏",
        "02": "硬编码清单、线程安全、内存泄漏、弱网风险、妥协方案",
        "03": "DevLog、环境安装、Bug 1~31 的完整排查与修复",
        "04": "文件 + 函数级实现细节、DataChannel 协议规范",
        "05": "打包部署、自检脚本、发布流程、附录 A~F",
    }
    for fname, lines, size in results:
        key = fname[:2]
        d = desc.get(key, "")
        # 续篇加标注，避免索引里三行文字完全一样
        if "_part2" in fname:
            d = "（续）" + d
        elif "_part3" in fname:
            d = "（续完）" + d
        table.append("| [%s](%s) | %s | %d | %.1f KB |"
                     % (fname, fname, d, lines, size))

    table.append("")
    table.append("> 总计 %.1f KB / %d 行（原文档 %.1f KB）。"
                 % (total, sum(r[1] for r in results), kb(text)))
    table.append("> 每个文件均不超过 %.0f KB，可单独喂给大模型审查。"
                 % MAX_KB)

    # 插到 00 的「（本文件完）」之前
    marker = "\n---\n\n_（本文件完）_"
    if marker in idx:
        idx = idx.replace(marker, "\n" + "\n".join(table) + "\n\n" + marker, 1)
    else:
        idx += "\n" + "\n".join(table) + "\n"
    io.open(idx_path, "w", encoding="utf-8", newline="").write(idx)

    # ★ 索引表会让 00 变大，重算它的真实大小后再回填一次
    final_idx = io.open(idx_path, encoding="utf-8").read()
    real_size = kb(final_idx)
    real_lines = len(final_idx.splitlines())
    for i, (fname, lines, size) in enumerate(results):
        if fname == "00_项目总览与索引.md":
            results[i] = (fname, real_lines, real_size)
            # 表格里那一行也要改
            old = ("| [00_项目总览与索引.md](00_项目总览与索引.md) | %s | %d | %.1f KB |"
                   % (desc.get("00", ""), lines, size))
            new = ("| [00_项目总览与索引.md](00_项目总览与索引.md) | %s | %d | %.1f KB |"
                   % (desc.get("00", ""), real_lines, real_size))
            final_idx = final_idx.replace(old, new, 1)
            total = total - size + real_size
            # 总计行也更新
            final_idx = re.sub(
                r"> 总计 [\d.]+ KB / \d+ 行",
                "> 总计 %.1f KB / %d 行" % (total, sum(r[1] for r in results)),
                final_idx)
            io.open(idx_path, "w", encoding="utf-8", newline="").write(final_idx)
            break

    # ---- 报告
    print()
    print("=" * 72)
    print(" 拆分完成 → %s" % OUT_DIR)
    print("=" * 72)
    print("%-40s %6s %10s" % ("文件", "行数", "大小"))
    print("-" * 72)
    over = []
    for fname, lines, size in sorted(results):
        flag = "  <<< 超过 %.0f KB" % MAX_KB if size > MAX_KB else ""
        print("%-40s %6d %8.1f KB%s" % (fname, lines, size, flag))
        if size > MAX_KB:
            over.append(fname)
    print("-" * 72)
    print("%-40s %6d %8.1f KB" % ("合计", sum(r[1] for r in results), total))
    print()

    if over:
        print("WARN 以下文件仍超过 %.0f KB：%s" % (MAX_KB, ", ".join(over)))
        return 1
    print("OK 全部文件均 <= %.0f KB" % MAX_KB)
    return 0


if __name__ == "__main__":
    sys.exit(main())

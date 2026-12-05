package com.stxdesk.remote.ui.panel

import com.stxdesk.remote.data.Dc

/**
 * 把按钮数组排成行列矩阵。
 *
 * 返回 `List<List<Pair<LayoutButton, Int>>>` —— 每行是若干 (按钮, 横向跨度)。
 *
 * 算法
 * ----
 * 1. 先把显式指定 `row/col` 的按钮占位（这些是设计者刻意摆放的）；
 * 2. 其余按钮按数组顺序**流式**填剩余空位，遇边界换行；
 * 3. 行数由内容决定。
 *
 * 为什么不用 LazyVerticalGrid：LazyGrid 不支持单按钮跨行（spanY），
 * 而遥控器面板恰恰需要"确认键跨两行"这种布局。手排更直接。
 */
fun arrangeLayout(layout: LayoutModel): List<List<Pair<LayoutButton, Int>>> {
    val cols = layout.grid.columns.coerceIn(1, 8)
    val n = layout.buttons.size
    if (n == 0) return emptyList()

    // 预估行数：够用即可，后面按实际占位扩容
    var maxRow = 0
    layout.buttons.forEach { b ->
        if (b.row >= 0) maxRow = maxOf(maxRow, b.row + b.spanY.coerceAtLeast(1))
    }
    var rowCount = maxOf(maxRow + 1, (n + cols - 1) / cols + 2)
    var occupied = Array(rowCount) { BooleanArray(cols) }

    fun grow(need: Int) {
        if (need <= occupied.size) return
        val bigger = Array(need) { BooleanArray(cols) }
        occupied.forEachIndexed { i, row -> bigger[i] = row }
        occupied = bigger
        rowCount = need
    }

    data class Place(val row: Int, val col: Int, val span: Int)
    val placement = HashMap<Int, Place>()

    // ---- 1) 显式定位
    layout.buttons.forEachIndexed { i, b ->
        if (b.row < 0 || b.col < 0 || b.col >= cols) return@forEachIndexed
        val span = b.spanX.coerceIn(1, cols - b.col)
        val spanY = b.spanY.coerceAtLeast(1)
        grow(b.row + spanY)
        for (r in b.row until b.row + spanY) {
            for (c in b.col until b.col + span) {
                occupied[r][c] = true
            }
        }
        placement[i] = Place(b.row, b.col, span)
    }

    // ---- 2) 流式填充
    var cursorRow = 0
    var cursorCol = 0
    layout.buttons.forEachIndexed { i, b ->
        if (placement.containsKey(i)) return@forEachIndexed
        val span = b.spanX.coerceIn(1, cols)
        var guard = 0
        while (guard++ < 1000) {
            if (cursorCol + span > cols) {
                cursorRow++
                cursorCol = 0
                continue
            }
            grow(cursorRow + 1)
            var free = true
            for (c in cursorCol until cursorCol + span) {
                if (occupied[cursorRow][c]) {
                    free = false
                    break
                }
            }
            if (!free) {
                cursorCol++
                continue
            }
            for (c in cursorCol until cursorCol + span) {
                occupied[cursorRow][c] = true
            }
            placement[i] = Place(cursorRow, cursorCol, span)
            cursorCol += span
            break
        }
    }

    // ---- 3) 组装成行
    val lastRow = placement.values.maxOfOrNull { it.row } ?: return emptyList()
    val rows = MutableList(lastRow + 1) { mutableListOf<Pair<LayoutButton, Int>>() }
    placement.entries
        .sortedWith(compareBy({ it.value.row }, { it.value.col }))
        .forEach { (idx, p) ->
            rows[p.row].add(layout.buttons[idx] to p.span)
        }
    return rows
}

/** 默认布局（被控端没下发 layout 时的兜底，保证面板不是空的）。 */
fun defaultLayout(): LayoutModel = LayoutModel(
    buttons = listOf(
        LayoutButton("win_d", "显桌面", "desktop", "combo", "#2A3140",
            keys = listOf("win", "d")),
        LayoutButton("up", "↑", "arrow_up", "key", "#2A3140", key = "up"),
        LayoutButton("left", "←", "arrow_left", "key", "#2A3140", key = "left"),
        LayoutButton("right", "→", "arrow_right", "key", "#2A3140", key = "right"),
        LayoutButton("down", "↓", "arrow_down", "key", "#2A3140", key = "down"),
        LayoutButton("enter", "回车", "enter", "key", "#2A3140", key = "enter"),
        LayoutButton("esc", "Esc", "esc", "key", "#2A3140", key = "esc"),
        LayoutButton("alt_tab", "切窗口", "switch", "combo", "#2A3140",
            keys = listOf("alt", "tab")),
        LayoutButton("taskmgr", "任务", "taskmgr", "action", "#2A3140",
            action = Dc.ACT_TASKMGR),
    ),
)

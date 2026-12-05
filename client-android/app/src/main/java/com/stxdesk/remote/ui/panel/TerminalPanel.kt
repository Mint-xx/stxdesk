package com.stxdesk.remote.ui.panel

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.stxdesk.remote.ui.theme.Pal

/** 终端输出的一行。 */
data class TermLine(
    val text: String,
    val kind: Kind = Kind.OUTPUT,
    val ts: Long = System.currentTimeMillis(),
) {
    enum class Kind { INPUT, OUTPUT, ERROR, INFO }
}

/**
 * 极客终端面板（xterm.js 风格的黑框）。
 *
 * 为什么用 Compose 手写而不是 WebView + xterm.js
 * ==============================================
 * 需求明确写了"绝对禁止 WebView"。而且这里本来也不需要 xterm.js 的
 * 终端模拟能力 —— 我们不是跑 vim 或 tmux，只是"敲命令看输出"，
 * 等宽字体 + 自动滚底 + 颜色区分足够了。
 *
 * 输出如何滚动
 * ------------
 * LazyColumn + LazyListState。每次新行追加后 `animateScrollToItem`
 * 到末尾。注意要在 LaunchedEffect(lineCount) 里做，不能直接在
 * 组合期调（会触发重组循环）。
 */
@Composable
fun TerminalPanel(
    lines: List<TermLine>,
    busy: Boolean,
    shell: String,
    cwd: String,
    onExec: (String) -> Unit,
    onSwitchShell: (String) -> Unit,
    onClear: () -> Unit,
    onClose: () -> Unit,
) {
    var input by remember { mutableStateOf("") }
    val listState = rememberLazyListState()

    LaunchedEffect(lines.size) {
        if (lines.isNotEmpty()) {
            listState.animateScrollToItem(lines.size - 1)
        }
    }

    Column(
        Modifier.fillMaxSize()
            .background(Color(0xFA07090C))
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        // ---- 标题栏
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(
                Modifier.size(7.dp)
                    .background(
                        if (busy) Pal.Warn else Pal.Ok,
                        RoundedCornerShape(4.dp))
            )
            Spacer(Modifier.width(8.dp))
            Text(
                "极客终端",
                color = Pal.TextPrimary, fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold,
            )
            Spacer(Modifier.width(8.dp))
            Text(
                if (busy) "执行中…" else shell,
                color = Pal.TextSecondary, fontSize = 10.sp,
                fontFamily = FontFamily.Monospace,
            )
            Spacer(Modifier.weight(1f))
            Text(
                if (shell == "cmd") "切 PS" else "切 cmd",
                color = Pal.Accent, fontSize = 11.sp,
                modifier = Modifier
                    .clickable {
                        onSwitchShell(if (shell == "cmd") "powershell" else "cmd")
                    }
                    .padding(6.dp),
            )
            Text(
                "清屏", color = Pal.TextSecondary, fontSize = 11.sp,
                modifier = Modifier.clickable(onClick = onClear).padding(6.dp),
            )
            Text(
                "关闭", color = Pal.TextSecondary, fontSize = 11.sp,
                modifier = Modifier.clickable(onClick = onClose).padding(6.dp),
            )
        }

        // ---- 当前目录
        if (cwd.isNotBlank()) {
            Text(
                cwd,
                color = Color(0xFF4A5568), fontSize = 9.sp,
                fontFamily = FontFamily.Monospace,
                maxLines = 1,
            )
        }

        // ---- 输出区
        LazyColumn(
            state = listState,
            modifier = Modifier
                .fillMaxWidth()
                .weight(1f)
                .background(Color(0xFF0A0D11), RoundedCornerShape(10.dp))
                .padding(10.dp),
            verticalArrangement = Arrangement.spacedBy(1.dp),
        ) {
            if (lines.isEmpty()) {
                item {
                    Text(
                        "输入命令后回车执行。\n" +
                            "例：ipconfig / systeminfo / tasklist / " +
                            "Get-Process (PowerShell)\n\n" +
                            "命令在远端本机执行，输出实时回传。",
                        color = Color(0xFF5A6577), fontSize = 11.sp,
                        fontFamily = FontFamily.Monospace, lineHeight = 17.sp,
                    )
                }
            }
            items(lines) { line ->
                Text(
                    when (line.kind) {
                        TermLine.Kind.INPUT -> "❯ " + line.text
                        else -> line.text
                    },
                    color = when (line.kind) {
                        TermLine.Kind.INPUT -> Pal.Accent
                        TermLine.Kind.ERROR -> Pal.Err
                        TermLine.Kind.INFO -> Pal.TextSecondary
                        else -> Color(0xFFC9D4E3)
                    },
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace,
                    lineHeight = 16.sp,
                    fontWeight = if (line.kind == TermLine.Kind.INPUT)
                        FontWeight.SemiBold else FontWeight.Normal,
                )
            }
        }

        // ---- 输入框
        Row(
            Modifier.fillMaxWidth()
                .background(Color(0xFF12161C), RoundedCornerShape(10.dp))
                .padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                "❯",
                color = Pal.Accent, fontSize = 13.sp,
                fontFamily = FontFamily.Monospace,
            )
            Spacer(Modifier.width(8.dp))
            Box(Modifier.weight(1f)) {
                if (input.isEmpty()) {
                    Text(
                        if (busy) "等待上一条命令完成…" else "输入命令",
                        color = Color(0xFF4A5568), fontSize = 12.sp,
                        fontFamily = FontFamily.Monospace,
                    )
                }
                BasicTextField(
                    value = input,
                    onValueChange = { input = it },
                    enabled = !busy,
                    singleLine = true,
                    textStyle = TextStyle(
                        color = Pal.TextPrimary,
                        fontSize = 12.sp,
                        fontFamily = FontFamily.Monospace,
                    ),
                    cursorBrush = SolidColor(Pal.Accent),
                    keyboardOptions = KeyboardOptions(
                        imeAction = ImeAction.Send),
                    keyboardActions = androidx.compose.foundation.text
                        .KeyboardActions(
                            onSend = {
                                val c = input.trim()
                                if (c.isNotEmpty() && !busy) {
                                    onExec(c)
                                    input = ""
                                }
                            },
                        ),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            Spacer(Modifier.width(8.dp))
            Box(
                Modifier
                    .background(
                        if (busy || input.isBlank()) Color(0xFF232A35)
                        else Pal.Accent,
                        RoundedCornerShape(8.dp))
                    .clickable(enabled = !busy && input.isNotBlank()) {
                        val c = input.trim()
                        if (c.isNotEmpty()) {
                            onExec(c)
                            input = ""
                        }
                    }
                    .padding(horizontal = 14.dp, vertical = 7.dp),
            ) {
                Text(
                    if (busy) "…" else "执行",
                    color = if (busy || input.isBlank()) Pal.TextSecondary
                    else Color.White,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                )
            }
        }

        // ---- 快捷命令
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            listOf(
                "ipconfig" to "ipconfig",
                "systeminfo" to "systeminfo",
                "tasklist" to "tasklist",
                "whoami /all" to "whoami",
            ).forEach { (cmd, label) ->
                Box(
                    Modifier
                        .background(Color(0xFF1A1F27), RoundedCornerShape(7.dp))
                        .clickable(enabled = !busy) { onExec(cmd) }
                        .padding(horizontal = 10.dp, vertical = 6.dp),
                ) {
                    Text(
                        label, color = Color(0xFF8B98AC), fontSize = 9.sp,
                        fontFamily = FontFamily.Monospace,
                    )
                }
            }
        }
    }
}

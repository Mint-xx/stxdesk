package com.stxdesk.remote.ui.screen

import android.content.Intent
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.border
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
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Build
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Error
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.stxdesk.remote.diagnostics.DiagItem
import com.stxdesk.remote.diagnostics.DiagReport
import com.stxdesk.remote.diagnostics.Diagnostics
import com.stxdesk.remote.diagnostics.FixAction
import com.stxdesk.remote.ui.theme.Pal
import kotlinx.coroutines.launch
import androidx.compose.material.icons.automirrored.filled.ArrowBack

/**
 * APK 端自检与修复界面。
 *
 * 布局
 * ====
 *   ┌─ 顶部：进度环 + 通过数 + 一键修复按钮
 *   ├─ 列表：每项一行（图标 + 名称 + 详情 + 修复按钮）
 *   └─ 底部：环境信息（机型 / 系统 / 版本）
 *
 * 为什么每项单独给修复按钮
 * ========================
 * 有些项用户可能就是不想修（比如嫌通知权限烦）。
 * 一键修复是给"全都修"的快捷方式，但单项控制权必须在用户手上。
 */
@Composable
fun DiagnosticsScreen(
    onBack: () -> Unit,
    onReconnect: (() -> Unit)? = null,
) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()

    var report by remember { mutableStateOf<DiagReport?>(null) }
    var running by remember { mutableStateOf(true) }
    var fixing by remember { mutableStateOf(false) }
    var fixingKey by remember { mutableStateOf<String?>(null) }
    var lastFixMsg by remember { mutableStateOf("") }

    // 权限请求 launcher（给 FixAction.RequestPermission 用）
    var pendingFix by remember { mutableStateOf<FixAction?>(null) }
    val permLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        lastFixMsg = if (granted) "权限已授予，正在重新检测…" else "权限被拒绝"
        pendingFix = null
        // 重新自检
        scope.launch {
            running = true
            report = Diagnostics.runAll(ctx)
            running = false
        }
    }

    suspend fun rerun() {
        running = true
        report = Diagnostics.runAll(ctx)
        running = false
    }

    LaunchedEffect(Unit) { rerun() }

    fun runFix(action: FixAction) {
        when (action) {
            is FixAction.RequestPermission -> {
                pendingFix = action
                permLauncher.launch(action.permission)
            }
            is FixAction.OpenSettings -> {
                runCatching {
                    ctx.startActivity(action.intent)
                    lastFixMsg = "已跳转：${action.label}"
                }.onFailure {
                    lastFixMsg = "跳转失败：${it.message}"
                }
            }
            is FixAction.Callback -> {
                lastFixMsg = "已执行：${action.label}"
                action.run()
                scope.launch { rerun() }
            }
        }
    }

    Column(
        Modifier.fillMaxSize().background(Pal.Root)
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 18.dp, vertical = 22.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // ---- 标题栏
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                "←", color = Pal.TextPrimary, fontSize = 20.sp,
                modifier = Modifier.clickable(onClick = onBack).padding(8.dp),
            )
            Text(
                "自检与修复", color = Pal.TextPrimary, fontSize = 19.sp,
                fontWeight = FontWeight.Bold,
            )
            Spacer(Modifier.weight(1f))
            Box(
                Modifier
                    .size(38.dp)
                    .background(Color(0xFF232A35), CircleShape)
                    .clickable(enabled = !running) {
                        scope.launch { rerun() }
                    },
                contentAlignment = Alignment.Center,
            ) {
                if (running) {
                    CircularProgressIndicator(
                        Modifier.size(16.dp), strokeWidth = 2.dp,
                        color = Pal.Accent,
                    )
                } else {
                    Icon(Icons.Filled.Refresh, null,
                        tint = Pal.TextSecondary, modifier = Modifier.size(18.dp))
                }
            }
        }

        // ---- 总览卡
        SummaryCard(
            report = report,
            running = running,
            fixing = fixing,
            lastFixMsg = lastFixMsg,
            onFixAll = {
                fixing = true
                scope.launch {
                    // APK 端的"一键修复"= 依次触发所有可修项的 FixAction
                    val items = report?.items?.filter {
                        !it.ok && it.fix != null
                    } ?: emptyList()
                    if (items.isEmpty()) {
                        lastFixMsg = "没有可自动修复的项目"
                    } else {
                        // 只自动跑第一个需要权限/跳转的（系统限制不能连跳多个）
                        items.firstOrNull()?.let { it.fix?.let(::runFix) }
                        lastFixMsg = "已处理 ${items.size} 项，请按提示操作"
                    }
                    fixing = false
                }
            },
        )

        // ---- 检查项列表
        val items = report?.items ?: emptyList()
        if (items.isEmpty() && running) {
            Text("正在检测…", color = Pal.TextSecondary, fontSize = 12.sp)
        }
        items.forEach { item ->
            DiagRow(
                item = item,
                fixing = fixingKey == item.key,
                onFix = {
                    val f = item.fix ?: return@DiagRow
                    fixingKey = item.key
                    runFix(f)
                    fixingKey = null
                },
            )
        }

        // ---- 重连（如果从会话页进来）
        if (onReconnect != null) {
            Spacer(Modifier.height(4.dp))
            Box(
                Modifier.fillMaxWidth()
                    .height(44.dp)
                    .background(Color(0xFF232A35), RoundedCornerShape(11.dp))
                    .clickable { onReconnect() },
                contentAlignment = Alignment.Center,
            ) {
                Text("重置网络并重新握手", color = Pal.TextPrimary,
                    fontSize = 13.sp)
            }
        }

        // ---- 环境信息
        Spacer(Modifier.height(8.dp))
        Column(
            Modifier.fillMaxWidth()
                .background(Color(0xFF10141A), RoundedCornerShape(12.dp))
                .padding(13.dp),
            verticalArrangement = Arrangement.spacedBy(3.dp),
        ) {
            Text("设备信息", color = Pal.TextSecondary, fontSize = 10.sp,
                fontWeight = FontWeight.Medium)
            EnvLine("机型", "${Build.MANUFACTURER} ${Build.MODEL}")
            EnvLine("系统", "Android ${Build.VERSION.RELEASE} " +
                "(API ${Build.VERSION.SDK_INT})")
            EnvLine("ABI", Build.SUPPORTED_ABIS.firstOrNull() ?: "-")
            report?.let {
                EnvLine("耗时", "${it.elapsedMs} ms")
            }
        }

        Spacer(Modifier.height(16.dp))
    }
}

// ---------------------------------------------------------------- 总览卡
@Composable
private fun SummaryCard(
    report: DiagReport?,
    running: Boolean,
    fixing: Boolean,
    lastFixMsg: String,
    onFixAll: () -> Unit,
) {
    val (title, sub, color) = when {
        running -> Triple("正在检测…", "请稍候", Pal.TextSecondary)
        report == null -> Triple("尚未检测", "点右上角刷新", Pal.TextSecondary)
        report.hardFail.isEmpty() -> Triple(
            "全部通过", "${report.passed}/${report.total} 项正常", Pal.Ok)
        else -> Triple(
            "发现 ${report.hardFail.size} 个问题",
            "${report.passed}/${report.total} 项正常",
            Pal.Err,
        )
    }

    Column(
        Modifier.fillMaxWidth()
            .background(Pal.Card, RoundedCornerShape(16.dp))
            .border(1.dp, color.copy(alpha = 0.35f), RoundedCornerShape(16.dp))
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(
                Modifier.size(10.dp).background(color, CircleShape)
            )
            Spacer(Modifier.width(10.dp))
            Column(Modifier.weight(1f)) {
                Text(title, color = Pal.TextPrimary, fontSize = 15.sp,
                    fontWeight = FontWeight.SemiBold)
                Text(sub, color = Pal.TextSecondary, fontSize = 11.sp)
            }
        }

        // 软失败提示
        val soft = report?.softFail ?: emptyList()
        if (soft.isNotEmpty()) {
            Text(
                "另有 ${soft.size} 项建议优化（不影响核心功能）",
                color = Pal.Warn, fontSize = 10.sp,
            )
        }

        if (!running && report != null && report.hardFail.isNotEmpty()) {
            Box(
                Modifier.fillMaxWidth()
                    .height(42.dp)
                    .background(Pal.Accent, RoundedCornerShape(11.dp))
                    .clickable(enabled = !fixing, onClick = onFixAll),
                contentAlignment = Alignment.Center,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (fixing) {
                        CircularProgressIndicator(
                            Modifier.size(14.dp), strokeWidth = 2.dp,
                            color = Color.White,
                        )
                        Spacer(Modifier.width(8.dp))
                    } else {
                        Icon(Icons.Filled.Build, null, tint = Color.White,
                            modifier = Modifier.size(15.dp))
                        Spacer(Modifier.width(8.dp))
                    }
                    Text("一键修复", color = Color.White, fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold)
                }
            }
        }

        if (lastFixMsg.isNotBlank()) {
            Text(lastFixMsg, color = Color(0xFF5A6478), fontSize = 10.sp)
        }
    }
}

// ---------------------------------------------------------------- 单行
@Composable
private fun DiagRow(
    item: DiagItem,
    fixing: Boolean,
    onFix: () -> Unit,
) {
    Row(
        Modifier.fillMaxWidth()
            .background(Color(0xFF14181F), RoundedCornerShape(12.dp))
            .padding(horizontal = 13.dp, vertical = 11.dp),
        verticalAlignment = Alignment.Top,
    ) {
        // 图标
        val (icon, tint) = when {
            item.ok -> Icons.Filled.CheckCircle to Pal.Ok
            item.soft -> Icons.Filled.Warning to Pal.Warn
            else -> Icons.Filled.Error to Pal.Err
        }
        Icon(icon, null, tint = tint, modifier = Modifier.size(16.dp))
        Spacer(Modifier.width(10.dp))

        Column(Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    item.name, color = Pal.TextPrimary, fontSize = 13.sp,
                    fontWeight = FontWeight.Medium,
                )
                if (item.soft && !item.ok) {
                    Spacer(Modifier.width(6.dp))
                    Text(
                        "建议", color = Pal.Warn, fontSize = 9.sp,
                        modifier = Modifier
                            .background(Color(0x22D29922), RoundedCornerShape(6.dp))
                            .padding(horizontal = 5.dp, vertical = 1.dp),
                    )
                }
            }
            Text(
                item.detail, color = Pal.TextSecondary, fontSize = 11.sp,
                lineHeight = 15.sp,
            )
            if (item.hint.isNotBlank()) {
                Text(
                    item.hint, color = Color(0xFF4A5568), fontSize = 10.sp,
                    lineHeight = 14.sp,
                )
            }
        }

        // 修复按钮
        if (!item.ok && item.fix != null) {
            Spacer(Modifier.width(8.dp))
            Box(
                Modifier
                    .background(Color(0xFF232A35), RoundedCornerShape(8.dp))
                    .clickable(enabled = !fixing, onClick = onFix)
                    .padding(horizontal = 11.dp, vertical = 6.dp),
            ) {
                if (fixing) {
                    CircularProgressIndicator(
                        Modifier.size(12.dp), strokeWidth = 1.5.dp,
                        color = Pal.Accent,
                    )
                } else {
                    Text(
                        fixLabel(item.fix),
                        color = Pal.Accent, fontSize = 11.sp,
                    )
                }
            }
        }
    }
}

@Composable
private fun EnvLine(k: String, v: String) {
    Row {
        Text(k, color = Color(0xFF4A5568), fontSize = 10.sp,
            modifier = Modifier.width(46.dp))
        Text(v, color = Pal.TextSecondary, fontSize = 10.sp,
            fontFamily = FontFamily.Monospace)
    }
}

/** 取 FixAction 的按钮文案（sealed interface 不能直接访问 label）。 */
private fun fixLabel(a: FixAction?): String = when (a) {
    is FixAction.OpenSettings -> a.label
    is FixAction.RequestPermission -> a.label
    is FixAction.Callback -> a.label
    null -> "修复"
}

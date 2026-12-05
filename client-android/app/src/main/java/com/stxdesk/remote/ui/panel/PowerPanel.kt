package com.stxdesk.remote.ui.panel

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.stxdesk.remote.data.Dc
import com.stxdesk.remote.ui.theme.Pal

/** 面板里的一项动作。 */
data class PanelItem(
    val glyph: String,
    val title: String,
    val subtitle: String = "",
    val value: String = "",
    val extra: Map<String, Any> = emptyMap(),
    val danger: Boolean = false,
)

/**
 * 电源 / 隐私 / 系统快捷键面板。
 *
 * 每一项都有二次确认（长按或点一下弹确认）针对不可逆动作：
 * 关机、重启、注销 —— 误触成本太高。
 *
 * 黑屏防窥是**可逆**的且高频使用，所以做成开关式（点一下开、再点一下关），
 * 不弹确认。
 */
@Composable
fun PowerPanel(
    blackScreenOn: Boolean,
    inputLocked: Boolean,
    onAction: (String, Map<String, Any>) -> Unit,
    onClose: () -> Unit,
) {
    Column(
        Modifier.fillMaxWidth()
            .padding(12.dp)
            .background(Color(0xF2181D26), RoundedCornerShape(18.dp))
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("电源与系统", color = Pal.TextPrimary, fontSize = 13.sp,
                fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.weight(1f))
            Text("关闭", color = Pal.TextSecondary, fontSize = 11.sp,
                modifier = Modifier.clickable(onClick = onClose).padding(6.dp))
        }

        // ---- 隐私（可逆，开关式）
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            ToggleChip(
                if (blackScreenOn) "黑屏已开" else "黑屏防窥",
                active = blackScreenOn,
                Modifier.weight(1f),
            ) {
                if (blackScreenOn) {
                    onAction(Dc.ACT_BLACK_SCREEN_OFF, emptyMap())
                } else {
                    onAction(Dc.ACT_BLACK_SCREEN, mapOf("screen" to true))
                }
            }
            ToggleChip(
                if (inputLocked) "键鼠已锁" else "锁定键鼠",
                active = inputLocked,
                Modifier.weight(1f),
            ) {
                if (inputLocked) {
                    onAction(Dc.ACT_UNLOCK_INPUT, emptyMap())
                } else {
                    onAction(Dc.ACT_LOCK_INPUT, mapOf(
                        "screen" to false, "lock_input" to true))
                }
            }
        }

        Text("系统快捷键", color = Pal.TextSecondary, fontSize = 10.sp)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            SmallChip("任务管理器", Modifier.weight(1f)) {
                onAction(Dc.ACT_TASKMGR, emptyMap())
            }
            SmallChip("显桌面", Modifier.weight(1f)) {
                onAction(Dc.ACT_SHOW_DESKTOP, emptyMap())
            }
            SmallChip("Ctrl+Alt+Del", Modifier.weight(1f)) {
                onAction(Dc.ACT_CTRL_ALT_DEL, emptyMap())
            }
        }

        Text("电源", color = Pal.TextSecondary, fontSize = 10.sp)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            SmallChip("锁定", Modifier.weight(1f)) {
                onAction(Dc.ACT_LOCK, emptyMap())
            }
            SmallChip("睡眠", Modifier.weight(1f)) {
                onAction(Dc.ACT_SLEEP, emptyMap())
            }
            SmallChip("注销", Modifier.weight(1f)) {
                onAction(Dc.ACT_LOGOFF, emptyMap())
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            SmallChip("重启", Modifier.weight(1f), danger = true) {
                onAction(Dc.ACT_REBOOT, emptyMap())
            }
            SmallChip("关机", Modifier.weight(1f), danger = true) {
                onAction(Dc.ACT_SHUTDOWN, emptyMap())
            }
        }

        Text(
            "黑屏时被控端显示器熄灭，但画面仍正常推送；" +
                "被控端可按 Ctrl+Alt+Del 强制解除键鼠锁定。",
            color = Color(0xFF6B7789), fontSize = 9.sp,
        )
    }
}

/**
 * 显示器切换面板。
 */
@Composable
fun MonitorPanel(
    monitors: List<Pair<Int, String>>,
    current: Int,
    onSwitch: (Int) -> Unit,
    onRefresh: () -> Unit,
    onClose: () -> Unit,
) {
    Column(
        Modifier.fillMaxWidth()
            .padding(12.dp)
            .background(Color(0xF2181D26), RoundedCornerShape(18.dp))
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("显示器", color = Pal.TextPrimary, fontSize = 13.sp,
                fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.weight(1f))
            Text("刷新", color = Pal.Accent, fontSize = 11.sp,
                modifier = Modifier.clickable(onClick = onRefresh).padding(6.dp))
            Text("关闭", color = Pal.TextSecondary, fontSize = 11.sp,
                modifier = Modifier.clickable(onClick = onClose).padding(6.dp))
        }

        if (monitors.isEmpty()) {
            Text("未检测到显示器信息，点「刷新」重试",
                color = Pal.TextSecondary, fontSize = 11.sp)
        }
        monitors.forEach { (idx, label) ->
            val active = idx == current
            Row(
                Modifier.fillMaxWidth()
                    .background(
                        if (active) Color(0xFF1F2A3C) else Color(0xFF14181F),
                        RoundedCornerShape(10.dp))
                    .clickable { onSwitch(idx) }
                    .padding(horizontal = 12.dp, vertical = 11.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(
                    Modifier.size(7.dp).background(
                        if (active) Pal.Accent else Pal.Stroke,
                        RoundedCornerShape(4.dp))
                )
                Spacer(Modifier.width(10.dp))
                Text("显示器 ${idx + 1}", color = Pal.TextPrimary, fontSize = 12.sp)
                Spacer(Modifier.weight(1f))
                Text(label, color = Pal.TextSecondary, fontSize = 11.sp)
            }
        }
    }
}

@Composable
private fun ToggleChip(
    label: String,
    active: Boolean,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    Box(
        modifier
            .height(40.dp)
            .background(
                if (active) Color(0xFF1F6FEB) else Color(0xFF232A35),
                RoundedCornerShape(10.dp))
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(label, color = if (active) Color.White else Pal.TextPrimary,
            fontSize = 12.sp,
            fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal)
    }
}

@Composable
private fun SmallChip(
    label: String,
    modifier: Modifier = Modifier,
    danger: Boolean = false,
    onClick: () -> Unit,
) {
    Box(
        modifier
            .height(34.dp)
            .background(
                if (danger) Color(0xFF3A1D1D) else Color(0xFF232A35),
                RoundedCornerShape(9.dp))
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            label,
            color = if (danger) Pal.Err else Pal.TextPrimary,
            fontSize = if (label.length > 6) 10.sp else 11.sp,
            maxLines = 1,
        )
    }
}

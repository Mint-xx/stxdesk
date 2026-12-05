package com.stxdesk.remote.ui.panel

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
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
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CameraAlt
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Fullscreen
import androidx.compose.material.icons.filled.FullscreenExit
import androidx.compose.material.icons.filled.Hd
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.PhotoCamera
import androidx.compose.material.icons.filled.Videocam
import androidx.compose.material.icons.filled.VolumeOff
import androidx.compose.material.icons.filled.VolumeUp
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.stxdesk.remote.ui.theme.Pal

/**
 * 工具面板：截屏 / 录屏 / 静音 / 沉浸式 / 无损画质。
 *
 * 设计取舍
 * ========
 * 为什么不放进右侧那排 CircleBtn：
 *   那排已经有 5 个按钮（电源/显示器/文件/终端/折叠），再加 5 个就 10 个，
 *   竖屏高度不够，而且误触率会飙升。
 *
 *   这 5 个都是"低频但重要"的操作，收进一个面板，点开一次做一件事，
 *   做完自动关。比常驻按钮更清爽。
 */
@Composable
fun ToolPanel(
    recording: Boolean,
    muted: Boolean,
    immersive: Boolean,
    lossless: Boolean,
    onScreenshot: () -> Unit,
    onToggleRecord: () -> Unit,
    onToggleMute: () -> Unit,
    onToggleImmersive: () -> Unit,
    onToggleLossless: () -> Unit,
    onClose: () -> Unit,
) {
    Column(
        Modifier
            .width(240.dp)
            .background(Color(0xFF12161C), RoundedCornerShape(16.dp))
            .border(1.dp, Color(0xFF2A323E), RoundedCornerShape(16.dp))
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                "工具",
                color = Pal.TextPrimary, fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold,
            )
            Spacer(Modifier.weight(1f))
            Box(
                Modifier.size(26.dp).clickable(onClick = onClose),
                contentAlignment = Alignment.Center,
            ) {
                Icon(Icons.Filled.Close, null,
                    tint = Color(0xFF6B7789), modifier = Modifier.size(15.dp))
            }
        }

        // ---- 截屏 / 录屏
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            ActionTile(
                icon = Icons.Filled.PhotoCamera,
                label = "截屏",
                modifier = Modifier.weight(1f),
                onClick = onScreenshot,
            )
            ActionTile(
                icon = Icons.Filled.Videocam,
                label = if (recording) "停止" else "录屏",
                accent = if (recording) Color(0xFFE5484D) else null,
                pulse = recording,
                modifier = Modifier.weight(1f),
                onClick = onToggleRecord,
            )
        }

        // ---- 开关行
        ToggleRow(
            icon = if (muted) Icons.Filled.VolumeOff else Icons.Filled.VolumeUp,
            label = if (muted) "已静音" else "远端声音",
            on = !muted,
            onClick = onToggleMute,
        )
        ToggleRow(
            icon = if (immersive) Icons.Filled.FullscreenExit
            else Icons.Filled.Fullscreen,
            label = if (immersive) "沉浸式（开）" else "沉浸式（关）",
            on = immersive,
            onClick = onToggleImmersive,
        )
        ToggleRow(
            icon = Icons.Filled.Hd,
            label = if (lossless) "无损画质（开）" else "无损画质（关）",
            on = lossless,
            onClick = onToggleLossless,
        )

        if (lossless) {
            Text(
                "仅在 P2P 直连时生效。WiFi 局域网下码率拉至 32Mbps，不降采样。",
                color = Color(0xFF5A6478), fontSize = 9.5.sp, lineHeight = 13.sp,
            )
        }
    }
}

@Composable
private fun ActionTile(
    icon: ImageVector,
    label: String,
    modifier: Modifier = Modifier,
    accent: Color? = null,
    pulse: Boolean = false,
    onClick: () -> Unit,
) {
    val alpha by animateFloatAsState(
        targetValue = if (pulse) 0.55f else 1f,
        label = "pulse",
    )
    Column(
        modifier
            .height(58.dp)
            .background(
                (accent ?: Color(0xFF1B2129)).copy(alpha = if (pulse) alpha else 1f),
                RoundedCornerShape(11.dp),
            )
            .clickable(onClick = onClick),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Icon(
            icon, null,
            tint = if (accent != null) Color.White else Pal.TextSecondary,
            modifier = Modifier.size(20.dp),
        )
        Spacer(Modifier.height(4.dp))
        Text(
            label,
            color = if (accent != null) Color.White else Pal.TextSecondary,
            fontSize = 10.5.sp,
        )
    }
}

@Composable
private fun ToggleRow(
    icon: ImageVector,
    label: String,
    on: Boolean,
    onClick: () -> Unit,
) {
    Row(
        Modifier.fillMaxWidth()
            .height(40.dp)
            .background(Color(0xFF171C23), RoundedCornerShape(10.dp))
            .clickable(onClick = onClick)
            .padding(horizontal = 11.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(
            icon, null,
            tint = if (on) Pal.Accent else Color(0xFF5A6478),
            modifier = Modifier.size(16.dp),
        )
        Spacer(Modifier.width(9.dp))
        Text(
            label,
            color = if (on) Pal.TextPrimary else Pal.TextSecondary,
            fontSize = 11.5.sp,
            modifier = Modifier.weight(1f),
        )
        // 小圆点指示
        Box(
            Modifier.size(7.dp).background(
                if (on) Pal.Accent else Color(0xFF2A323E), CircleShape)
        )
    }
}

/**
 * 按住说话按钮（悬浮麦克风）。
 *
 * 交互
 * ====
 *   ACTION_DOWN → pressDown()（开始发送麦克风）
 *   ACTION_UP / CANCEL → release()
 *
 * ★ 为什么用 pointerInput + detectTapGestures 的 onPress 而不是 clickable：
 *   clickable 只有"点击完成"事件，拿不到按下与松开的中间态。
 *   对讲必须精确知道"按住多久"。
 */
@Composable
fun TalkButton(
    active: Boolean,
    level: Float,
    onPress: () -> Unit,
    onRelease: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val ringScale by animateFloatAsState(
        targetValue = 1f + level * 0.45f,
        label = "level",
    )
    Box(
        modifier
            .size(if (active) 62.dp else 54.dp)
            .pointerInput(Unit) {
                detectTapGestures(
                    onPress = {
                        onPress()
                        tryAwaitRelease()
                        onRelease()
                    },
                )
            },
        contentAlignment = Alignment.Center,
    ) {
        // 音量环
        if (active) {
            Box(
                Modifier
                    .size((54 * ringScale).dp)
                    .background(
                        Color(0xFF3B82F6).copy(alpha = 0.18f), CircleShape)
            )
        }
        Box(
            Modifier
                .size(if (active) 54.dp else 46.dp)
                .background(
                    if (active) Color(0xFF3B82F6) else Color(0xCC1B2129),
                    CircleShape,
                )
                .border(
                    1.dp,
                    if (active) Color(0xFF60A5FA) else Color(0xFF2A323E),
                    CircleShape,
                ),
            contentAlignment = Alignment.Center,
        ) {
            Icon(
                Icons.Filled.Mic, null,
                tint = if (active) Color.White else Pal.TextSecondary,
                modifier = Modifier.size(if (active) 24.dp else 21.dp),
            )
        }
    }
}

/** 录屏中的红点计时条（会话顶部显示）。 */
@Composable
fun RecordingBadge(elapsedSec: Long) {
    Row(
        Modifier
            .background(Color(0xCC1A0F10), RoundedCornerShape(20.dp))
            .padding(horizontal = 10.dp, vertical = 5.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(7.dp).background(Color(0xFFE5484D), CircleShape))
        Spacer(Modifier.width(6.dp))
        Text(
            "REC %02d:%02d".format(elapsedSec / 60, elapsedSec % 60),
            color = Color(0xFFFCA5A5), fontSize = 10.5.sp,
            fontWeight = FontWeight.Medium,
        )
    }
}

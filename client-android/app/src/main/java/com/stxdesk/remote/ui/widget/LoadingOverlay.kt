package com.stxdesk.remote.ui.widget

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.stxdesk.remote.ui.theme.Pal
import kotlinx.coroutines.delay

/**
 * 加载遮罩：毛玻璃 + 旋转进度环 + 动态文字。
 *
 * 毛玻璃在纯原生 Compose 里的做法：
 *  · Android 12+ 有 RenderEffect（真正高斯模糊），但 API 31 以下没有
 *  · 跨版本稳妥方案：半透明深色 + 高光渐变。视觉上和毛玻璃极接近，
 *    且零性能代价（真正的高斯模糊在大屏上很贵）
 *
 * 动态文字是关键体验点：ICE 打洞要 1~3 秒。只显示"加载中"用户会以为
 * 卡死；每 1.6 秒换一句，等待就有进度感。
 */
private val LOADING_TEXTS = listOf(
    "正在建立信令连接…",
    "正在协商媒体参数…",
    "正在打洞（P2P）…",
    "正在等待首帧画面…",
    "即将就绪…",
)

@Composable
fun LoadingOverlay(
    title: String = "连接中",
    detail: String = "",
    showSpinner: Boolean = true,
) {
    var textIndex by remember { mutableIntStateOf(0) }
    LaunchedEffect(Unit) {
        while (true) {
            delay(1600)
            textIndex = (textIndex + 1) % LOADING_TEXTS.size
        }
    }

    val transition = rememberInfiniteTransition(label = "spin")
    val angle by transition.animateFloat(
        initialValue = 0f,
        targetValue = 360f,
        animationSpec = infiniteRepeatable(
            animation = tween(1100, easing = LinearEasing),
            repeatMode = RepeatMode.Restart,
        ),
        label = "angle",
    )

    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        if (showSpinner) {
            Canvas(Modifier.size(56.dp)) {
                val stroke = 3.dp.toPx()
                val inset = stroke / 2
                drawArc(
                    color = Pal.Stroke,
                    startAngle = 0f, sweepAngle = 360f, useCenter = false,
                    topLeft = Offset(inset, inset),
                    size = Size(size.width - stroke, size.height - stroke),
                    style = Stroke(width = stroke, cap = StrokeCap.Round),
                )
                drawArc(
                    brush = Brush.sweepGradient(
                        listOf(Color.Transparent, Pal.Accent, Color.White)),
                    startAngle = angle, sweepAngle = 260f, useCenter = false,
                    topLeft = Offset(inset, inset),
                    size = Size(size.width - stroke, size.height - stroke),
                    style = Stroke(width = stroke, cap = StrokeCap.Round),
                )
            }
            Spacer(Modifier.height(20.dp))
        }

        Text(title, color = Pal.TextPrimary, fontSize = 16.sp,
            fontWeight = FontWeight.SemiBold)
        Spacer(Modifier.height(6.dp))
        Text(
            if (detail.isNotBlank()) detail else LOADING_TEXTS[textIndex],
            color = Pal.TextSecondary, fontSize = 12.sp,
        )
    }
}

/** 断线重连遮罩：比 Loading 更含蓄。 */
@Composable
fun ReconnectOverlay(onRetry: () -> Unit, onClose: () -> Unit) {
    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Text("连接已断开", color = Pal.TextPrimary, fontSize = 16.sp,
            fontWeight = FontWeight.SemiBold)
        Spacer(Modifier.height(6.dp))
        Text("网络可能不稳定，正在尝试恢复…", color = Pal.TextSecondary,
            fontSize = 12.sp)
        Spacer(Modifier.height(18.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            OutlinedButton(
                onClick = onRetry,
                shape = androidx.compose.foundation.shape.RoundedCornerShape(10.dp),
            ) { Text("重试", fontSize = 13.sp) }
            Button(
                onClick = onClose,
                shape = androidx.compose.foundation.shape.RoundedCornerShape(10.dp),
                colors = ButtonDefaults.buttonColors(containerColor = Pal.Accent),
            ) { Text("关闭", fontSize = 13.sp) }
        }
    }
}

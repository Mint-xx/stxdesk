package com.stxdesk.remote.ui.panel

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.stxdesk.remote.ui.theme.Pal

/**
 * 悬浮遥控器：完全由 `layout.json` 驱动。
 *
 * 支持：
 *  · 上下拖动折叠（拖拽条超过 60px 触发）
 *  · 单按钮跨列（spanX）
 *  · 自定义颜色、高度
 *  · 三种按钮类型：key / combo / action
 */
@Composable
fun FloatingRemotePanel(
    layout: LayoutModel,
    onButton: (LayoutButton) -> Unit,
    onCollapse: () -> Unit,
    modifier: Modifier = Modifier,
) {
    var collapsed by remember { mutableStateOf(false) }
    var dragOffset by remember { mutableFloatStateOf(0f) }
    val opacity by animateFloatAsState(
        targetValue = if (collapsed) 0.34f
        else layout.panel.opacity.coerceIn(0.45f, 1f),
        label = "panel-opacity",
    )
    val corner = RoundedCornerShape(layout.panel.radiusDp.dp)

    Box(
        modifier
            .fillMaxWidth()
            .padding(horizontal = 10.dp, vertical = 6.dp)
            .background(Color(0xFF12171F).copy(alpha = opacity), corner)
            .pointerInput(layout.panel.collapsible) {
                if (!layout.panel.collapsible) return@pointerInput
                detectVerticalDragGestures { _, dy ->
                    dragOffset += dy
                    if (dragOffset > 60f) {
                        collapsed = true
                        dragOffset = 0f
                    } else if (dragOffset < -60f) {
                        collapsed = false
                        dragOffset = 0f
                    }
                }
            }
            .padding(10.dp),
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(layout.grid.gapDp.dp)) {
            // ---- 拖拽条 / 折叠控制
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(
                    Modifier
                        .width(34.dp)
                        .height(4.dp)
                        .background(Pal.Stroke, RoundedCornerShape(2.dp))
                )
                Spacer(Modifier.width(10.dp))
                Text(
                    if (collapsed) "遥控器 · 点此展开" else "遥控器",
                    color = Pal.TextSecondary, fontSize = 10.sp,
                    modifier = Modifier
                        .clickable {
                            if (layout.panel.collapsible) collapsed = !collapsed
                        }
                        .weight(1f),
                )
                if (!collapsed && layout.panel.collapsible) {
                    Text(
                        "收起", color = Pal.TextSecondary, fontSize = 10.sp,
                        modifier = Modifier.clickable {
                            collapsed = true
                            onCollapse()
                        },
                    )
                }
            }

            AnimatedVisibility(
                visible = !collapsed,
                enter = slideInVertically { it / 2 },
                exit = slideOutVertically { it / 2 },
            ) {
                Column(
                    verticalArrangement = Arrangement.spacedBy(
                        layout.grid.gapDp.dp)
                ) {
                    arrangeLayout(layout).forEach { rowButtons ->
                        Row(
                            Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(
                                layout.grid.gapDp.dp),
                        ) {
                            var used = 0
                            rowButtons.forEach { (btn, span) ->
                                RemoteButton(
                                    btn = btn,
                                    modifier = Modifier.weight(span.toFloat()),
                                    onClick = { onButton(btn) },
                                )
                                used += span
                            }
                            val remain = layout.grid.columns - used
                            if (remain > 0) {
                                Spacer(Modifier.weight(remain.toFloat()))
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun RemoteButton(
    btn: LayoutButton,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    val h = if (btn.hDp > 0) btn.hDp.dp else 46.dp
    val bg = runCatching {
        Color(android.graphics.Color.parseColor(btn.color))
    }.getOrDefault(Pal.CardHi)
    val label = btn.label.ifBlank {
        btn.key.ifBlank {
            btn.action.ifBlank { btn.id }
        }
    }

    Box(
        modifier
            .height(h)
            .background(bg, RoundedCornerShape(11.dp))
            .clickable(onClick = onClick)
            .padding(horizontal = 6.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            label,
            color = Pal.TextPrimary,
            fontSize = if (label.length <= 2) 15.sp else 12.sp,
            fontWeight = FontWeight.Medium,
            maxLines = 1,
        )
    }
}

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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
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
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.stxdesk.remote.data.DeviceRecord
import com.stxdesk.remote.ui.theme.Pal
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Computer
import androidx.compose.material3.Icon

/**
 * 设备列表面板：备注编辑 + 持久密码 + 快速连接。
 *
 * 交互设计
 * ========
 * · 点整行 → 直接连接（最高频动作，不能藏）
 * · 点右侧「⋯」→ 展开操作（改备注 / 存密码 / 删除）
 * · 备注就地编辑，不弹对话框 —— 手机上一行输入框比弹窗好用得多
 */
@Composable
fun DeviceListPanel(
    devices: List<DeviceRecord>,
    onConnect: (DeviceRecord) -> Unit,
    onRemark: (String, String) -> Unit,
    onPin: (String, String) -> Unit,
    onDelete: (String) -> Unit,
    onClose: () -> Unit,
) {
    var editingId by remember { mutableStateOf<String?>(null) }
    var editingValue by remember { mutableStateOf("") }
    var editingPin by remember { mutableStateOf(false) }
    var expandedId by remember { mutableStateOf<String?>(null) }

    Column(
        Modifier.fillMaxWidth()
            .padding(12.dp)
            .background(Color(0xF2181D26), RoundedCornerShape(18.dp))
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                "我的设备（${devices.size}）",
                color = Pal.TextPrimary, fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold,
            )
            Spacer(Modifier.weight(1f))
            Text(
                "关闭", color = Pal.TextSecondary, fontSize = 11.sp,
                modifier = Modifier.clickable(onClick = onClose).padding(6.dp),
            )
        }

        if (devices.isEmpty()) {
            Text(
                "还没有连接过的设备。\n连接成功后会自动记录在这里，" +
                    "下次点一下就能直连。",
                color = Pal.TextSecondary, fontSize = 11.sp,
            )
            return@Column
        }

        LazyColumn(
            Modifier.fillMaxWidth().height(300.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            items(devices, key = { it.deviceId }) { d ->
                val isEditing = editingId == d.deviceId
                val isExpanded = expandedId == d.deviceId

                Column(
                    Modifier.fillMaxWidth()
                        .background(
                            if (isExpanded) Color(0xFF1E2530)
                            else Color(0xFF14181F),
                            RoundedCornerShape(12.dp))
                        .padding(horizontal = 12.dp, vertical = 10.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Row(
                        Modifier.fillMaxWidth()
                            .clickable {
                                if (!isEditing) onConnect(d)
                            },
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Box(
                            Modifier.size(30.dp)
                                .background(
                                    Color(0xFF232A35), RoundedCornerShape(9.dp)),
                            contentAlignment = Alignment.Center,
                        ) {
                            Icon(Icons.Filled.Computer, null,
                    tint = Pal.TextSecondary,
                    modifier = Modifier.size(14.dp))
                        }
                        Spacer(Modifier.width(10.dp))
                        Column(Modifier.weight(1f)) {
                            if (isEditing) {
                                BasicTextField(
                                    value = editingValue,
                                    onValueChange = { editingValue = it.take(24) },
                                    singleLine = true,
                                    textStyle = TextStyle(
                                        color = Pal.TextPrimary,
                                        fontSize = 13.sp,
                                        fontWeight = FontWeight.Medium,
                                    ),
                                    cursorBrush = SolidColor(Pal.Accent),
                                    keyboardOptions = KeyboardOptions(
                                        imeAction = ImeAction.Done),
                                    keyboardActions =
                                        androidx.compose.foundation.text
                                            .KeyboardActions(
                                                onDone = {
                                                    if (editingPin) {
                                                        onPin(d.deviceId,
                                                            editingValue.trim())
                                                    } else {
                                                        onRemark(d.deviceId,
                                                            editingValue.trim())
                                                    }
                                                    editingId = null
                                                    editingPin = false
                                                },
                                            ),
                                    modifier = Modifier.fillMaxWidth()
                                        .background(
                                            Color(0xFF0E1116),
                                            RoundedCornerShape(6.dp))
                                        .padding(horizontal = 6.dp, vertical = 4.dp),
                                )
                            } else {
                                Text(
                                    d.title,
                                    color = Pal.TextPrimary, fontSize = 13.sp,
                                    fontWeight = FontWeight.Medium,
                                    maxLines = 1, overflow = TextOverflow.Ellipsis,
                                )
                            }
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(
                                    d.subtitle,
                                    color = Pal.TextSecondary, fontSize = 10.sp,
                                    fontFamily = FontFamily.Monospace,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f),
                                )
                                if (d.pin.isNotBlank()) {
                                    Spacer(Modifier.width(6.dp))
                                    Text(
                                        "已存密码",
                                        color = Pal.Ok, fontSize = 9.sp,
                                    )
                                }
                            }
                        }
                        Text(
                            if (isExpanded) "▴" else "⋯",
                            color = Pal.TextSecondary, fontSize = 14.sp,
                            modifier = Modifier
                                .clickable {
                                    expandedId = if (isExpanded) null else d.deviceId
                                }
                                .padding(8.dp),
                        )
                    }

                    if (isExpanded) {
                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            SmallAction("改备注") {
                                editingId = d.deviceId
                                editingValue = d.remark
                                editingPin = false
                            }
                            SmallAction("存密码") {
                                editingId = d.deviceId
                                editingValue = d.pin
                                editingPin = true
                            }
                            SmallAction("删除", danger = true) {
                                onDelete(d.deviceId)
                                expandedId = null
                            }
                        }
                        if (d.connectCount > 0) {
                            Text(
                                "连接 ${d.connectCount} 次 · " +
                                    formatTime(d.lastAt),
                                color = Color(0xFF4A5568), fontSize = 9.sp,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun SmallAction(
    label: String,
    danger: Boolean = false,
    onClick: () -> Unit,
) {
    Box(
        Modifier
            .background(
                if (danger) Color(0xFF3A1D1D) else Color(0xFF232A35),
                RoundedCornerShape(7.dp))
            .clickable(onClick = onClick)
            .padding(horizontal = 10.dp, vertical = 6.dp),
    ) {
        Text(
            label,
            color = if (danger) Pal.Err else Pal.TextPrimary,
            fontSize = 10.sp,
        )
    }
}

private fun formatTime(ts: Long): String {
    if (ts <= 0) return ""
    val diff = System.currentTimeMillis() - ts
    return when {
        diff < 60_000 -> "刚刚"
        diff < 3_600_000 -> "${diff / 60_000} 分钟前"
        diff < 86_400_000 -> "${diff / 3_600_000} 小时前"
        else -> "${diff / 86_400_000} 天前"
    }
}

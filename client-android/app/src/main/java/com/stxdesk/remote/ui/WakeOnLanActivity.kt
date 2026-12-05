package com.stxdesk.remote.ui

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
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
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.stxdesk.remote.ui.theme.Pal
import com.stxdesk.remote.ui.theme.StxDeskTheme
import com.stxdesk.remote.util.WoL
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * 网络唤醒页。
 *
 * 关键认知：**WOL 只能在电脑关机时由同网段的设备发出**。
 * 所以这个页面完全跑在手机本地：
 *   1. 用户填 MAC（或从连接过的那台机器自动带出）
 *   2. App 向 255.255.255.255:9 发魔术包
 *   3. 只要手机和电脑在同一个二层网络，就能叫醒
 *
 * 跨网段（手机在 4G）时这条路走不通，需要路由器做静态 ARP + 端口映射，
 * 属于部署范畴，页面上明确说明。
 */
class WakeOnLanActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            StxDeskTheme {
                WoLScreen(onBack = { finish() })
            }
        }
    }
}

@Composable
fun WoLScreen(onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    var mac by remember { mutableStateOf("") }
    var target by remember { mutableStateOf("255.255.255.255") }
    var port by remember { mutableStateOf("9") }
    var log by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }

    Column(
        Modifier.fillMaxSize().background(Pal.Root)
            .verticalScroll(rememberScrollState())
            .padding(22.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            "网络唤醒",
            color = Pal.TextPrimary, fontSize = 20.sp,
            fontWeight = FontWeight.Bold,
        )
        Text(
            "电脑关机后仍可由网卡接收魔术包。需要：① 主板/网卡开启 Wake-on-LAN；" +
                "② 手机与电脑在同一局域网；③ 知道目标 MAC 地址。",
            color = Pal.TextSecondary, fontSize = 11.sp,
        )

        OutlinedTextField(
            value = mac,
            onValueChange = { mac = it.uppercase() },
            label = { Text("MAC 地址", fontSize = 11.sp) },
            placeholder = { Text("AA:BB:CC:DD:EE:FF", fontSize = 13.sp) },
            singleLine = true,
            textStyle = TextStyle(
                fontFamily = FontFamily.Monospace, fontSize = 15.sp,
                color = Pal.TextPrimary,
            ),
            shape = RoundedCornerShape(12.dp),
            colors = fieldColors(),
            modifier = Modifier.fillMaxWidth(),
        )

        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            OutlinedTextField(
                value = target,
                onValueChange = { target = it },
                label = { Text("广播地址", fontSize = 11.sp) },
                singleLine = true,
                shape = RoundedCornerShape(12.dp),
                colors = fieldColors(),
                textStyle = TextStyle(fontSize = 13.sp, color = Pal.TextPrimary),
                modifier = Modifier.weight(1f),
            )
            OutlinedTextField(
                value = port,
                onValueChange = { port = it.filter { c -> c.isDigit() }.take(5) },
                label = { Text("端口", fontSize = 11.sp) },
                singleLine = true,
                shape = RoundedCornerShape(12.dp),
                colors = fieldColors(),
                textStyle = TextStyle(fontSize = 13.sp, color = Pal.TextPrimary),
                modifier = Modifier.width(90.dp),
            )
        }

        Button(
            onClick = {
                busy = true
                log = ""
                scope.launch {
                    val r = withContext(Dispatchers.IO) {
                        WoL.send(mac, target, port.toIntOrNull() ?: 9)
                    }
                    log = r
                    busy = false
                }
            },
            enabled = !busy && mac.length >= 11,
            shape = RoundedCornerShape(14.dp),
            colors = ButtonDefaults.buttonColors(
                containerColor = Pal.Accent,
                disabledContainerColor = Pal.CardHi,
            ),
            modifier = Modifier.fillMaxWidth().height(50.dp),
        ) {
            Text(
                if (busy) "发送中…" else "发送开机指令",
                fontSize = 15.sp, fontWeight = FontWeight.SemiBold,
            )
        }

        if (log.isNotBlank()) {
            Box(
                Modifier.fillMaxWidth()
                    .background(Pal.Card, RoundedCornerShape(12.dp))
                    .padding(14.dp)
            ) {
                Text(log, color = Pal.TextSecondary, fontSize = 12.sp)
            }
        }

        Spacer(Modifier.height(8.dp))
        Text(
            "常见问题",
            color = Pal.TextPrimary, fontSize = 13.sp,
            fontWeight = FontWeight.Medium,
        )
        Text(
            "· 呼不醒：进 BIOS 打开 Wake on LAN / PCIe Power On，" +
                "并在网卡属性里勾选「唤醒魔术包」\n" +
                "· Windows 快速启动会关掉网卡待机供电，需在电源选项里关闭快速启动\n" +
                "· 广播地址填 255.255.255.255 或子网广播（如 192.168.1.255）\n" +
                "· 端口通常 9（也可用 7）",
            color = Pal.TextSecondary, fontSize = 11.sp,
        )

        Spacer(Modifier.height(6.dp))
        Text(
            "返回",
            color = Pal.Accent, fontSize = 13.sp,
            modifier = Modifier
                .padding(vertical = 8.dp)
                .clickable(onClick = onBack),
        )
    }
}

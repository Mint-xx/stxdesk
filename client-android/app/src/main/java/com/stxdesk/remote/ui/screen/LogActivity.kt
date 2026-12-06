package com.stxdesk.remote.ui.screen

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.stxdesk.remote.ui.theme.Pal
import com.stxdesk.remote.ui.theme.StxDeskTheme
import com.stxdesk.remote.util.AppLog
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * 运行日志查看页。
 *
 * 为什么需要它
 * ============
 * 用户报告问题时（"点连接闪退"），如果没有 adb 环境就完全拿不到线索。
 * App 内能看到日志后，用户直接截图发过来就行。
 *
 * 为什么用 LazyColumn 而不是 Text
 * ==============================
 * 日志可能有几千行，一个 Text 会撑爆布局测量。
 * LazyColumn 只渲染可见项。
 */
class LogActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            StxDeskTheme { LogScreen(onBack = { finish() }) }
        }
    }
}

@Composable
fun LogScreen(onBack: () -> Unit) {
    val ctx = LocalContext.current
    var lines by remember { mutableStateOf<List<String>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }

    suspend fun reload() {
        loading = true
        lines = withContext(Dispatchers.IO) {
            AppLog.readAll().split("\n")
        }
        loading = false
    }

    LaunchedEffect(Unit) { reload() }

    Column(Modifier.fillMaxSize().background(Color(0xFF0B0E13))) {

        // ---- 顶栏
        Row(
            Modifier.fillMaxWidth()
                .background(Pal.Card)
                .padding(horizontal = 14.dp, vertical = 11.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                "←", color = Pal.TextPrimary, fontSize = 19.sp,
                modifier = Modifier.clickable(onClick = onBack)
                    .padding(6.dp),
            )
            Spacer(Modifier.padding(2.dp))
            Text(
                "运行日志（${lines.size} 行）",
                color = Pal.TextPrimary, fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold,
            )
        }

        // ---- 操作栏
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 12.dp,
                                            vertical = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            TinyBtn("刷新") { }
            TinyBtn("复制全部") {
                val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE)
                    as ClipboardManager
                cm.setPrimaryClip(
                    ClipData.newPlainText("stxdesk-log",
                        AppLog.readAll()))
            }
            TinyBtn("清空") {
                AppLog.clear()
            }
        }

        // ---- 日志主体
        if (loading) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("读取中…", color = Pal.TextSecondary, fontSize = 12.sp)
            }
        } else {
            LazyColumn(
                Modifier.fillMaxSize()
                    .padding(horizontal = 10.dp)
                    .horizontalScroll(rememberScrollState()),
            ) {
                itemsIndexed(lines) { _, ln ->
                    val color = when {
                        ln.contains(" E/") -> Color(0xFFF85149)
                        ln.contains(" W/") -> Color(0xFFD29922)
                        ln.contains("D/") -> Color(0xFF6B7789)
                        else -> Color(0xFFB8C4D6)
                    }
                    Text(
                        ln,
                        color = color,
                        fontSize = 9.5.sp,
                        fontFamily = FontFamily.Monospace,
                        lineHeight = 13.sp,
                        modifier = Modifier.padding(vertical = 1.dp),
                    )
                }
                item { Spacer(Modifier.height(20.dp)) }
            }
        }
    }
}

@Composable
private fun TinyBtn(label: String, onClick: () -> Unit) {
    Box(
        Modifier
            .background(Color(0xFF232A35), RoundedCornerShape(8.dp))
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 7.dp),
    ) {
        Text(label, color = Pal.TextPrimary, fontSize = 11.sp)
    }
}

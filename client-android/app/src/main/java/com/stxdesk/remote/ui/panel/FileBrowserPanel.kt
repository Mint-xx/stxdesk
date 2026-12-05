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
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.stxdesk.remote.ui.theme.Pal
import com.stxdesk.remote.webrtc.FileEntry

/**
 * 文件浏览与传输面板。
 *
 * 只读浏览 + 下载 + 上传。**故意不做删除/改名** —— 远程删除是不可逆
 * 操作，误触代价太大，商业软件不该把这个能力开放给控制端。
 */
@Composable
fun FileBrowserPanel(
    path: String,
    entries: List<FileEntry>,
    roots: List<String>,
    transferName: String = "",
    transferProgress: Float = 0f,
    transferActive: Boolean = false,
    onOpenDir: (String) -> Unit,
    onUp: () -> Unit,
    onDownload: (FileEntry) -> Unit,
    onUpload: () -> Unit,
    onClose: () -> Unit,
) {
    Column(
        Modifier.fillMaxSize()
            .background(Color(0xFA0E1116))
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        // ---- 标题
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("文件传输", color = Pal.TextPrimary, fontSize = 15.sp,
                fontWeight = FontWeight.Bold)
            Spacer(Modifier.weight(1f))
            Text("上传", color = Pal.Accent, fontSize = 12.sp,
                modifier = Modifier.clickable(onClick = onUpload).padding(8.dp))
            Text("关闭", color = Pal.TextSecondary, fontSize = 12.sp,
                modifier = Modifier.clickable(onClick = onClose).padding(8.dp))
        }

        // ---- 路径
        Row(
            Modifier.fillMaxWidth()
                .background(Pal.Card, RoundedCornerShape(10.dp))
                .padding(horizontal = 12.dp, vertical = 9.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("↑", color = Pal.Accent, fontSize = 14.sp,
                modifier = Modifier.clickable(onClick = onUp).padding(end = 10.dp))
            Text(
                path.ifBlank { "此电脑" },
                color = Pal.TextSecondary, fontSize = 11.sp,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
        }

        // ---- 盘符
        if (roots.isNotEmpty()) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                roots.take(6).forEach { r ->
                    Box(
                        Modifier
                            .background(Color(0xFF232A35), RoundedCornerShape(8.dp))
                            .clickable { onOpenDir(r) }
                            .padding(horizontal = 12.dp, vertical = 7.dp)
                    ) {
                        Text(r, color = Pal.TextPrimary, fontSize = 11.sp)
                    }
                }
            }
        }

        // ---- 传输进度
        if (transferActive) {
            Column(
                Modifier.fillMaxWidth()
                    .background(Pal.Card, RoundedCornerShape(10.dp))
                    .padding(12.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text(transferName, color = Pal.TextPrimary, fontSize = 11.sp,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
                LinearProgressIndicator(
                    progress = transferProgress.coerceIn(0f, 1f),
                    modifier = Modifier.fillMaxWidth().height(3.dp),
                    color = Pal.Accent,
                    trackColor = Pal.Stroke,
                )
            }
        }

        // ---- 列表
        if (entries.isEmpty()) {
            Box(Modifier.fillMaxWidth().padding(vertical = 40.dp),
                contentAlignment = Alignment.Center) {
                Text("空目录", color = Pal.TextSecondary, fontSize = 12.sp)
            }
        } else {
            LazyColumn(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                items(entries) { e ->
                    Row(
                        Modifier.fillMaxWidth()
                            .clickable {
                                if (e.isDir) onOpenDir(joinPath(path, e.name))
                                else onDownload(e)
                            }
                            .padding(horizontal = 8.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            if (e.isDir) "📁" else fileGlyph(e.ext),
                            fontSize = 14.sp,
                        )
                        Spacer(Modifier.width(10.dp))
                        Column(Modifier.weight(1f)) {
                            Text(
                                e.name, color = Pal.TextPrimary, fontSize = 12.sp,
                                maxLines = 1, overflow = TextOverflow.Ellipsis,
                            )
                            if (!e.isDir) {
                                Text(
                                    humanSize(e.size),
                                    color = Pal.TextSecondary, fontSize = 10.sp,
                                )
                            }
                        }
                        if (!e.isDir) {
                            Text("↓", color = Pal.Accent, fontSize = 13.sp,
                                modifier = Modifier.padding(start = 8.dp))
                        }
                    }
                }
            }
        }
    }
}

private fun joinPath(base: String, name: String): String =
    if (base.endsWith("\\") || base.endsWith("/")) base + name
    else "$base\\$name"

private fun fileGlyph(ext: String): String = when (ext.lowercase()) {
    "exe", "msi" -> "⚙"
    "zip", "rar", "7z", "tar", "gz" -> "📦"
    "jpg", "jpeg", "png", "gif", "webp", "bmp" -> "🖼"
    "mp4", "mkv", "avi", "mov" -> "🎬"
    "mp3", "wav", "flac", "m4a" -> "🎵"
    "pdf" -> "📕"
    "doc", "docx" -> "📄"
    "xls", "xlsx", "csv" -> "📊"
    "txt", "md", "log" -> "📝"
    "py", "js", "kt", "java", "c", "cpp", "h", "ts" -> "⌨"
    else -> "📄"
}

fun humanSize(bytes: Long): String {
    if (bytes < 1024) return "$bytes B"
    val kb = bytes / 1024.0
    if (kb < 1024) return String.format("%.1f KB", kb)
    val mb = kb / 1024.0
    if (mb < 1024) return String.format("%.1f MB", mb)
    return String.format("%.2f GB", mb / 1024.0)
}

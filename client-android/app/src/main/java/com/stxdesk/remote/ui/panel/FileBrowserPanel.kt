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
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowUpward
import androidx.compose.material.icons.filled.Article
import androidx.compose.material.icons.filled.AudioFile
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.FileDownload
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.FolderZip
import androidx.compose.material.icons.filled.Image
import androidx.compose.material.icons.filled.InsertDriveFile
import androidx.compose.material.icons.filled.Movie
import androidx.compose.material.icons.filled.PictureAsPdf
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.TableChart
import androidx.compose.material3.Icon
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.material.icons.filled.Code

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
            Icon(
                Icons.Filled.ArrowUpward, null,
                tint = Pal.Accent,
                modifier = Modifier
                    .size(15.dp)
                    .clickable(onClick = onUp)
                    .padding(end = 10.dp),
            )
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
                        Icon(
                            if (e.isDir) Icons.Filled.Folder else fileGlyph(e.ext),
                            null,
                            tint = if (e.isDir) Pal.Accent else Pal.TextSecondary,
                            modifier = Modifier.size(15.dp),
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
                            Icon(
                                Icons.Filled.FileDownload, null,
                                tint = Pal.Accent,
                                modifier = Modifier
                                    .size(14.dp)
                                    .padding(start = 8.dp),
                            )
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

/**
 * 扩展名 → 图标。
 *
 * 返回 ImageVector 而不是 emoji 字符：
 *   · emoji 在不同 ROM 上字形差异极大（有的彩色有的黑白）
 *   · emoji 基线不齐，和文字并列时会往下掉
 *   · Material Icons 是矢量的，任何 DPI 都清晰
 */
private fun fileGlyph(ext: String): ImageVector = when (ext.lowercase()) {
    "exe", "msi" -> Icons.Filled.Settings
    "zip", "rar", "7z", "tar", "gz" -> Icons.Filled.FolderZip
    "jpg", "jpeg", "png", "gif", "webp", "bmp" -> Icons.Filled.Image
    "mp4", "mkv", "avi", "mov" -> Icons.Filled.Movie
    "mp3", "wav", "flac", "m4a" -> Icons.Filled.AudioFile
    "pdf" -> Icons.Filled.PictureAsPdf
    "doc", "docx" -> Icons.Filled.Description
    "xls", "xlsx", "csv" -> Icons.Filled.TableChart
    "txt", "md", "log" -> Icons.Filled.Article
    "py", "js", "kt", "java", "c", "cpp", "h", "ts" ->
        Icons.Filled.Code
    else -> Icons.Filled.InsertDriveFile
}

fun humanSize(bytes: Long): String {
    if (bytes < 1024) return "$bytes B"
    val kb = bytes / 1024.0
    if (kb < 1024) return String.format("%.1f KB", kb)
    val mb = kb / 1024.0
    if (mb < 1024) return String.format("%.1f MB", mb)
    return String.format("%.2f GB", mb / 1024.0)
}

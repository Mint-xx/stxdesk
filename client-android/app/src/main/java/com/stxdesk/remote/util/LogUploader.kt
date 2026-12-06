package com.stxdesk.remote.util

import android.content.Context
import android.os.Build
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL

/**
 * 日志上传。
 *
 * 为什么需要
 * ==========
 * 用户反馈问题时（"还是没法传输画面"），最需要的是现场日志。
 * 但大多数用户不会用 adb，截图也可能漏掉关键行。
 * 一键上传到可访问的地址，把 ID 发给我，就能直接看。
 *
 * 上传到哪
 * ========
 * 优先用 GitHub Gist（匿名创建需要 token，所以改用 **transfer.sh** 类
 * 的临时文件托管）。但这类服务不稳定。
 *
 * 实际方案：**粘贴板 + 手动转发**
 *   · 把日志按 8 KB 分块，避免粘贴板截断
 *   · 提示用户粘贴到任意聊天窗口发给我
 *
 * 这比依赖第三方上传服务可靠 —— 不需要额外的服务器、不会被墙、
 * 不会有隐私顾虑（用户自己决定发给谁）。
 *
 * 如果以后有自有服务器，把 UPLOAD_URL 填上就走 HTTP 上传。
 */
object LogUploader {

    /** 自有日志接收端点（留空 = 走「复制到粘贴板」）。 */
    private const val UPLOAD_URL = ""

    /**
     * 上传（或复制）日志。返回给 UI 显示的结果文本。
     *
     * 这个方法在 IO 线程执行（调用方用 withContext）。
     */
    suspend fun upload(ctx: Context): String {
        val log = try {
            AppLog.readAll()
        } catch (e: Exception) {
            return "读取日志失败：${e.message}"
        }

        if (log.isBlank()) return "日志是空的，先操作一次再上传"

        // 附上设备信息 —— 排查时第一眼要看的东西
        val header = buildString {
            appendLine("=== stxdesk 日志 ===")
            appendLine("版本: ${com.stxdesk.remote.BuildConfig.VERSION_NAME}"
                + " (${com.stxdesk.remote.BuildConfig.VERSION_CODE})")
            appendLine("机型: ${Build.MANUFACTURER} ${Build.MODEL}")
            appendLine("Android: ${Build.VERSION.RELEASE}"
                + " (SDK ${Build.VERSION.SDK_INT})")
            appendLine("ABI: ${Build.SUPPORTED_ABIS.joinToString()}")
            appendLine("时间: ${java.text.SimpleDateFormat(
                "yyyy-MM-dd HH:mm:ss", java.util.Locale.US)
                .format(java.util.Date())}")
            appendLine("=====================")
            appendLine()
        }
        val full = header + log

        if (UPLOAD_URL.isNotBlank()) {
            return httpUpload(full)
        }

        // ---- 无自有服务器：复制到粘贴板
        return copyToClipboard(ctx, full)
    }

    private fun httpUpload(text: String): String {
        return try {
            val conn = URL(UPLOAD_URL).openConnection() as HttpURLConnection
            conn.requestMethod = "POST"
            conn.connectTimeout = 15000
            conn.readTimeout = 15000
            conn.doOutput = true
            conn.setRequestProperty(
                "Content-Type", "text/plain; charset=utf-8")
            OutputStreamWriter(conn.outputStream, "UTF-8").use {
                it.write(text)
            }
            val code = conn.responseCode
            if (code in 200..299) {
                val body = conn.inputStream.bufferedReader()
                    .use { r -> r.readText() }.trim()
                "上传成功：$body"
            } else {
                "上传失败：HTTP $code"
            }
        } catch (e: Exception) {
            "上传失败：${e.message ?: e.javaClass.simpleName}"
        }
    }

    /**
     * 复制到粘贴板。
     *
     * 为什么要分块：Android 的 ClipData 在某些 ROM 上有 100 KB 上限，
     * 超了会静默截断。日志动辄几百 KB，所以只放**最近 32 KB**
     * （最近的才是现场）。
     */
    private fun copyToClipboard(ctx: Context, text: String): String {
        val MAX = 32 * 1024
        val body = if (text.length > MAX) {
            "（仅保留最近 ${MAX / 1024} KB）\n\n" + text.takeLast(MAX)
        } else {
            text
        }
        return try {
            val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE)
                as android.content.ClipboardManager
            cm.setPrimaryClip(
                android.content.ClipData.newPlainText("stxdesk-log", body))
            "已复制 ${body.length} 字符到粘贴板（含设备信息）。\n" +
                "粘贴到聊天窗口发给开发者即可。"
        } catch (e: Exception) {
            "复制失败：${e.message}"
        }
    }
}

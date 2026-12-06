package com.stxdesk.remote.util

import android.content.Context
import android.util.Log
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

/**
 * 应用内日志。
 *
 * 为什么自己写一套而不是只用 Logcat
 * ================================
 * 用户反馈"点连接闪退"时，如果没有 adb 环境，就完全拿不到线索。
 * 自己落一份文件，用户能在 App 里直接看到，把截图发过来就行。
 *
 * 设计
 * ====
 * · 双写：Logcat（开发时看）+ 文件（用户反馈时看）
 * · 文件放 `filesDir/logs/app.log`，App 卸载才清
 * · 单文件滚动：超过 512 KB 就截断保留后一半
 *   （不按天切 —— 远控会话可能几天不开一次，按天会产生一堆空文件）
 * · 加锁写：多线程（asyncio 回调、OkHttp 线程、UI 线程）同时写不冲突
 * · 永不抛异常：日志系统自己崩了会掩盖真正的错误
 */
object AppLog {

    private const val TAG = "stxdesk"
    private const val MAX_BYTES = 512 * 1024L
    private const val KEEP_LINES = 2000

    private val lock = ReentrantLock()
    private var file: File? = null
    private val fmt = SimpleDateFormat("MM-dd HH:mm:ss.SSS", Locale.US)

    /** 内存里保留最近 500 行，给 UI 秒开用（读文件较慢）。 */
    private val ring = ArrayDeque<String>(512)

    /** 必须在 Application.onCreate 里调用一次。 */
    fun init(ctx: Context) {
        try {
            val dir = File(ctx.filesDir, "logs")
            if (!dir.exists()) dir.mkdirs()
            file = File(dir, "app.log")
            i("APP", "=== app start, log=${file?.absolutePath} ===")
        } catch (e: Throwable) {
            Log.w(TAG, "AppLog.init failed: ${e.message}")
        }
    }

    fun d(tag: String, msg: String) = write("D", tag, msg)
    fun i(tag: String, msg: String) = write("I", tag, msg)
    fun w(tag: String, msg: String) = write("W", tag, msg)
    fun e(tag: String, msg: String) = write("E", tag, msg)

    private fun write(level: String, tag: String, msg: String) {
        val line = "${fmt.format(Date())} $level/$tag: $msg"

        // Logcat（开发时看）
        try {
            when (level) {
                "E" -> Log.e(TAG, "[$tag] $msg")
                "W" -> Log.w(TAG, "[$tag] $msg")
                "D" -> Log.d(TAG, "[$tag] $msg")
                else -> Log.i(TAG, "[$tag] $msg")
            }
        } catch (_: Throwable) {
        }

        // 内存环
        lock.withLock {
            try {
                ring.addLast(line)
                while (ring.size > 500) ring.removeFirst()
            } catch (_: Throwable) {
            }
        }

        // 文件
        lock.withLock {
            try {
                val f = file ?: return
                if (f.length() > MAX_BYTES) {
                    // 截断：保留后 KEEP_LINES 行
                    val keep = f.readLines().takeLast(KEEP_LINES)
                    f.writeText(keep.joinToString("\n") + "\n")
                }
                f.appendText(line + "\n")
            } catch (_: Throwable) {
            }
        }
    }

    /** 读全部日志（给 UI 用）。 */
    fun readAll(): String {
        lock.withLock {
            try {
                val f = file
                if (f != null && f.exists()) {
                    return f.readText()
                }
            } catch (_: Throwable) {
            }
            return ring.joinToString("\n")
        }
    }

    /** 清空日志。 */
    fun clear() {
        lock.withLock {
            try {
                ring.clear()
                file?.writeText("")
            } catch (_: Throwable) {
            }
        }
    }

    /** 日志文件路径（给"导出"用）。 */
    fun path(): String = file?.absolutePath ?: "（未初始化）"
}

package com.stxdesk.remote

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.os.Build

/**
 * Application：只做两件启动期必做的事。
 *
 * 1. 建通知渠道 —— Android 8+ 必须，否则前台服务的通知会被静默丢弃，
 *    系统随后判定服务非法并杀掉，表现为"切后台 30 秒必断"。
 * 2. 全局崩溃兜底 —— 崩溃时至少写一份可读的日志到 cache，
 *    方便用户导出反馈。
 */
class StxApp : Application() {

    override fun onCreate() {
        super.onCreate()
        // ★ 日志必须先初始化 —— 后面任何一步崩了都能留下线索
        com.stxdesk.remote.util.AppLog.init(this)
        createChannels()
        installCrashHandler()
    }

    private fun createChannels() {
        if (Build.VERSION.SDK_INT < 26) return
        val nm = getSystemService(NotificationManager::class.java) ?: return

        nm.createNotificationChannel(
            NotificationChannel(
                "stxdesk_session",
                "远程会话",
                NotificationManager.IMPORTANCE_LOW,
            ).apply {
                description = "远程控制会话进行中"
                setShowBadge(false)
                enableVibration(false)
                setSound(null, null)
            }
        )

        nm.createNotificationChannel(
            NotificationChannel(
                "stxdesk_alert",
                "重要提醒",
                NotificationManager.IMPORTANCE_DEFAULT,
            ).apply { description = "连接异常、更新提示" }
        )
    }

    private fun installCrashHandler() {
        val prev = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, throwable ->
            runCatching {
                val f = java.io.File(cacheDir, "crash-${System.currentTimeMillis()}.log")
                f.writeText(
                    buildString {
                        appendLine("time=${java.util.Date()}")
                        appendLine("thread=${thread.name}")
                        appendLine("device=${Build.MANUFACTURER} ${Build.MODEL}")
                        appendLine("android=${Build.VERSION.RELEASE} (api ${Build.VERSION.SDK_INT})")
                        appendLine("version=${BuildConfig.VERSION_NAME}")
                        appendLine()
                        appendLine(throwable.stackTraceToString())
                    }
                )
            }
            prev?.uncaughtException(thread, throwable)
        }
    }
}

package com.stxdesk.remote.webrtc

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import com.stxdesk.remote.R

private const val TAG = "KeepAlive"
private const val CHANNEL_ID = "stxdesk_session"
private const val NOTIF_ID = 0x5354

/**
 * 前台服务：会话期间常驻通知栏。
 *
 * 为什么必须有：
 *  Android 8+ 对后台进程有严格限制，纯 Activity 里跑 WebRTC，
 *  用户一按 Home 就可能被系统冻结，视频立刻断。
 *  前台服务带常驻通知，系统会保活（同时用户也看得见"正在被远控"，
 *  这是安全透明度的一部分）。
 *
 * 通知栏两个动作：
 *  「返回」 → 把 RemoteVideoActivity 拉回前台
 *  「断开」 → 发广播给 Activity，结束会话
 */
class ScreenKeepAliveService : Service() {

    companion object {
        const val ACTION_START = "com.stxdesk.remote.START_KEEPALIVE"
        const val ACTION_STOP = "com.stxdesk.remote.STOP_KEEPALIVE"
        const val ACTION_UPDATE = "com.stxdesk.remote.UPDATE_KEEPALIVE"
        const val ACTION_BACK_TO_APP = "com.stxdesk.remote.BACK_TO_APP"
        const val ACTION_DISCONNECT = "com.stxdesk.remote.DISCONNECT"
        const val EXTRA_TEXT = "text"

        fun start(ctx: Context, text: String = "远程会话进行中") {
            val i = Intent(ctx, ScreenKeepAliveService::class.java).apply {
                action = ACTION_START
                putExtra(EXTRA_TEXT, text)
            }
            if (Build.VERSION.SDK_INT >= 26) {
                ctx.startForegroundService(i)
            } else {
                ctx.startService(i)
            }
        }

        fun stop(ctx: Context) {
            ctx.startService(Intent(ctx, ScreenKeepAliveService::class.java).apply {
                action = ACTION_STOP
            })
        }

        fun update(ctx: Context, text: String) {
            ctx.startService(Intent(ctx, ScreenKeepAliveService::class.java).apply {
                action = ACTION_UPDATE
                putExtra(EXTRA_TEXT, text)
            })
        }
    }

    private var text: String = "远程会话进行中"

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopForeground(true)
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_UPDATE -> {
                text = intent.getStringExtra(EXTRA_TEXT) ?: text
                notify(buildNotification(text))
                return START_STICKY
            }
            else -> {
                text = intent?.getStringExtra(EXTRA_TEXT) ?: text
                startForeground(NOTIF_ID, buildNotification(text))
                Log.i(TAG, "foreground service started")
                return START_STICKY
            }
        }
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT < 26) return
        val nm = getSystemService(NotificationManager::class.java)
        val ch = NotificationChannel(
            CHANNEL_ID,
            "远程会话",
            NotificationManager.IMPORTANCE_LOW,     // LOW：不出声，但常驻
        ).apply {
            description = "远程控制会话进行中"
            setShowBadge(false)
            enableVibration(false)
            setSound(null, null)
        }
        nm.createNotificationChannel(ch)
    }

    private fun buildNotification(content: String): Notification {
        val openIntent = Intent(this, Class.forName(
            "com.stxdesk.remote.ui.screen.RemoteVideoActivity")).apply {
            addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or
                Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        val piOpen = PendingIntent.getActivity(
            this, 1, openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or
                (if (Build.VERSION.SDK_INT >= 23) PendingIntent.FLAG_IMMUTABLE else 0)
        )

        val piDisconnect = PendingIntent.getBroadcast(
            this, 2,
            Intent(ACTION_DISCONNECT).setPackage(packageName),
            PendingIntent.FLAG_UPDATE_CURRENT or
                (if (Build.VERSION.SDK_INT >= 23) PendingIntent.FLAG_IMMUTABLE else 0)
        )

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("stxdesk 远程会话")
            .setContentText(content)
            .setSmallIcon(android.R.drawable.stat_sys_upload_done)
            .setOngoing(true)
            .setSilent(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setContentIntent(piOpen)
            .addAction(0, "返回", piOpen)
            .addAction(0, "断开", piDisconnect)
            .build()
    }

    private fun notify(n: Notification) {
        val nm = getSystemService(NotificationManager::class.java)
        nm.notify(NOTIF_ID, n)
    }

    override fun onDestroy() {
        Log.i(TAG, "foreground service destroyed")
        super.onDestroy()
    }
}

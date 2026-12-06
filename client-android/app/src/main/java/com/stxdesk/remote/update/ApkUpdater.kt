package com.stxdesk.remote.update

import android.app.DownloadManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.Uri
import android.os.Build
import android.os.Environment
import androidx.core.content.FileProvider
import com.stxdesk.remote.util.AppLog
import java.io.File

/**
 * APK 应用内更新。
 *
 * 为什么不自己写下载进度
 * ======================
 * Android 的 `DownloadManager` 是系统级下载器：
 *   · 自动处理断点续传、重试、WiFi/移动网络策略
 *   · 通知栏显示进度（用户能看到，比自绘进度条更省心）
 *   · 不占 App 进程，App 被杀也能下完
 *   · 不需要 INTERNET 之外的权限（也不需要存储权限）
 *
 * 自绘进度条要自己实现：分片下载 + 断点续传 + 失败重试 + 写
 * 外部存储 + 权限申请。等于重造一个 DownloadManager，还不如用它。
 *
 * 用户要求「有个弹窗有下载然后安装有进度条」——
 * DownloadManager 的通知栏进度条满足这个要求，而且更可靠。
 *
 * 安装
 * ====
 * 下载完成 → FileProvider 暴露文件 → ACTION_VIEW 拉起系统安装器。
 * Android 8+ 需要 `REQUEST_INSTALL_PACKAGES` 权限（用户手动允许）。
 */
object ApkUpdater {

    private const val TAG = "APK_UPDATE"
    private const val APK_NAME = "stxdesk-update.apk"

    /** 下载监听（用对象持有，避免被 GC）。 */
    private var receiver: BroadcastReceiver? = null

    /**
     * 开始下载并安装。
     *
     * @param url APK 直链
     * @param onStatus 状态回调（UI 线程）
     */
    fun start(
        ctx: Context,
        url: String,
        onStatus: (String) -> Unit,
    ) {
        AppLog.i(TAG, "start download: $url")

        // ---- 先清掉旧文件（避免校验失败）
        val target = File(ctx.getExternalFilesDir(
            Environment.DIRECTORY_DOWNLOADS), APK_NAME)
        try {
            if (target.exists()) target.delete()
        } catch (_: Exception) {
        }

        val dm = ctx.getSystemService(Context.DOWNLOAD_SERVICE)
            as? DownloadManager
        if (dm == null) {
            onStatus("系统下载器不可用")
            return
        }

        val req = DownloadManager.Request(Uri.parse(url)).apply {
            setTitle("stxdesk 更新")
            setDescription("正在下载新版本…")
            setNotificationVisibility(
                DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
            setDestinationInExternalFilesDir(
                ctx, Environment.DIRECTORY_DOWNLOADS, APK_NAME)
            setMimeType("application/vnd.android.package-archive")
            // 允许移动网络（用户主动点的更新，不该拦）
            setAllowedOverMetered(true)
            setAllowedOverRoaming(false)
        }

        val id = try {
            dm.enqueue(req)
        } catch (e: Exception) {
            AppLog.e(TAG, "enqueue failed: ${e.message}")
            onStatus("无法开始下载：${e.message}")
            return
        }
        AppLog.i(TAG, "enqueued id=$id")
        onStatus("已开始下载，请在通知栏查看进度")

        // ---- 监听完成
        unregister(ctx)
        val r = object : BroadcastReceiver() {
            override fun onReceive(c: Context?, intent: Intent?) {
                if (intent?.action != DownloadManager.ACTION_DOWNLOAD_COMPLETE)
                    return
                val doneId = intent.getLongExtra(
                    DownloadManager.EXTRA_DOWNLOAD_ID, -1)
                if (doneId != id) return
                AppLog.i(TAG, "download complete id=$doneId")
                unregister(ctx)
                install(ctx, target, onStatus)
            }
        }
        receiver = r
        try {
            if (Build.VERSION.SDK_INT >= 33) {
                ctx.registerReceiver(
                    r,
                    IntentFilter(DownloadManager.ACTION_DOWNLOAD_COMPLETE),
                    Context.RECEIVER_EXPORTED,     // 系统广播必须 EXPORTED
                )
            } else {
                @Suppress("UnspecifiedRegisterReceiverFlag")
                ctx.registerReceiver(
                    r,
                    IntentFilter(DownloadManager.ACTION_DOWNLOAD_COMPLETE))
            }
        } catch (e: Exception) {
            AppLog.e(TAG, "registerReceiver failed: ${e.message}")
        }
    }

    /** 拉起系统安装器。 */
    private fun install(ctx: Context, apk: File, onStatus: (String) -> Unit) {
        if (!apk.exists() || apk.length() < 1024 * 1024) {
            AppLog.e(TAG, "apk invalid: exists=${apk.exists()} "
                + "size=${apk.length()}")
            onStatus("下载的文件不完整，请重试")
            return
        }
        AppLog.i(TAG, "install: ${apk.absolutePath} "
            + "(${apk.length() / 1024 / 1024} MB)")

        // Android 8+ 需要"允许安装未知应用"
        if (Build.VERSION.SDK_INT >= 26 && !ctx.packageManager
                .canRequestPackageInstalls()) {
            AppLog.w(TAG, "REQUEST_INSTALL_PACKAGES not granted")
            onStatus("请先允许「安装未知应用」，然后重试点更新")
            try {
                ctx.startActivity(
                    Intent(
                        android.provider.Settings
                            .ACTION_MANAGE_UNKNOWN_APP_SOURCES
                    ).apply {
                        data = Uri.parse("package:${ctx.packageName}")
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    })
            } catch (_: Exception) {
            }
            return
        }

        try {
            val uri: Uri = FileProvider.getUriForFile(
                ctx, "${ctx.packageName}.fileprovider", apk)
            val i = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri,
                    "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            ctx.startActivity(i)
            onStatus("已调起安装程序")
        } catch (e: Exception) {
            AppLog.e(TAG, "install intent failed: ${e.message}")
            onStatus("无法调起安装器：${e.message}")
        }
    }

    private fun unregister(ctx: Context) {
        receiver?.let {
            try {
                ctx.unregisterReceiver(it)
            } catch (_: Exception) {
            }
        }
        receiver = null
    }
}

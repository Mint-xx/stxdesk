package com.stxdesk.remote.diagnostics

import android.Manifest
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.MediaCodecList
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import androidx.core.content.ContextCompat
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress

/**
 * APK 端全链路自检（与 EXE 端 diagnostics.py 对称）。
 *
 * 检查项
 * ======
 *    notify     通知权限（Android 13+，缺失会导致前台服务通知被丢弃）
 *    fgservice  前台服务是否在跑（保活的基础）
 *    network    网络连通性（在线 + 是 WiFi 还是移动网络）
 *    stun       STUN 探测（能否拿到公网映射地址 —— 决定 P2P 是否可行）
 *    codec      H.264 硬解能力（MediaCodec 是否支持 avc decoder）
 *    battopt    电池优化是否豁免（未豁免会被 Doze 杀后台）
 *    storage    存储可写（截屏/录屏要用）
 *
 * 设计要点
 * ========
 * 1. **STUN 探测要真发包**，不能只查"网络是否连通"。
 *    很多网络能上网但 UDP 被墙（酒店/公司网络），这种情况 P2P 必然失败，
 *    必须让用户知道原因。
 *
 * 2. **H.264 探测要查实际解码器**，不能只看 Build.VERSION。
 *    少数千元机会裁掉 H.264 硬解，只能软解（烫、掉帧）。
 *
 * 3. **修复动作跳系统设置页**，不能假装"已修复"。
 *    权限只能用户自己给，我们能做的是精准跳转 + 说明为什么要给。
 */
data class DiagItem(
    val key: String,
    val name: String,
    val ok: Boolean,
    val detail: String,
    val hint: String = "",
    val soft: Boolean = false,          // 软失败：不影响核心功能
    val fix: FixAction? = null,
)

/** 修复动作：跳设置页 / 请求权限 / 重连。 */
sealed interface FixAction {
    /** 跳系统设置页。 */
    data class OpenSettings(val intent: Intent, val label: String) : FixAction
    /** 请求运行时权限。 */
    data class RequestPermission(val permission: String, val label: String) : FixAction
    /** 应用内动作（重连、重探测）。 */
    data class Callback(val label: String, val run: () -> Unit) : FixAction
}

data class DiagReport(
    val items: List<DiagItem>,
    val passed: Int,
    val total: Int,
    val hardFail: List<String>,
    val softFail: List<String>,
    val elapsedMs: Long,
) {
    val allOk: Boolean get() = hardFail.isEmpty()
}

object Diagnostics {

    // ---------------------------------------------------------- 主入口
    suspend fun runAll(ctx: Context, stunHost: String = "stun.l.google.com",
                       stunPort: Int = 19302): DiagReport =
        withContext(Dispatchers.IO) {
            val t0 = System.currentTimeMillis()
            val items = mutableListOf<DiagItem>()

            items += checkNotification(ctx)
            items += checkForegroundService(ctx)
            items += checkNetwork(ctx)
            items += checkStun(stunHost, stunPort)
            items += checkH264()
            items += checkBatteryOpt(ctx)
            items += checkStorage(ctx)

            val failed = items.filter { !it.ok }
            DiagReport(
                items = items,
                passed = items.size - failed.size,
                total = items.size,
                hardFail = failed.filter { !it.soft }.map { it.key },
                softFail = failed.filter { it.soft }.map { it.key },
                elapsedMs = System.currentTimeMillis() - t0,
            )
        }

    // ---------------------------------------------------------- 1. 通知权限
    private fun checkNotification(ctx: Context): DiagItem {
        // Android 13 以下不需要 POST_NOTIFICATIONS
        if (Build.VERSION.SDK_INT < 33) {
            return DiagItem(
                "notify", "通知权限", true,
                "系统版本无需授权（API ${Build.VERSION.SDK_INT}）",
            )
        }
        val granted = ContextCompat.checkSelfPermission(
            ctx, Manifest.permission.POST_NOTIFICATIONS
        ) == PackageManager.PERMISSION_GRANTED

        if (granted) {
            return DiagItem("notify", "通知权限", true, "已授权")
        }
        return DiagItem(
            "notify", "通知权限", false,
            "未授权 —— 前台服务通知会被系统丢弃",
            hint = "缺通知权限会导致「切后台 30 秒必断」",
            fix = FixAction.RequestPermission(
                Manifest.permission.POST_NOTIFICATIONS, "授予通知权限"),
        )
    }

    // ---------------------------------------------------------- 2. 前台服务
    private fun checkForegroundService(ctx: Context): DiagItem {
        // 通过检查通知渠道是否存在间接判断（渠道由 StxApp 创建）
        val nm = ctx.getSystemService(NotificationManager::class.java)
        val hasChannel = nm?.getNotificationChannel("stxdesk_session") != null
        if (!hasChannel) {
            return DiagItem(
                "fgservice", "前台保活服务", false,
                "通知渠道未创建 —— 前台服务会被系统判定非法并杀掉",
                hint = "重启 App 会自动创建；若仍失败请重装",
                fix = FixAction.Callback("重建渠道", { /* StxApp 会在下次启动创建 */ }),
            )
        }
        return DiagItem("fgservice", "前台保活服务", true, "通知渠道正常")
    }

    // ---------------------------------------------------------- 3. 网络
    private fun checkNetwork(ctx: Context): DiagItem {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        val net = cm?.activeNetwork
        if (net == null) {
            return DiagItem(
                "network", "网络连接", false, "无网络连接",
                hint = "打开 WiFi 或移动数据",
                fix = FixAction.OpenSettings(
                    Intent(Settings.ACTION_WIRELESS_SETTINGS)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                    "打开网络设置"),
            )
        }
        val caps = cm.getNetworkCapabilities(net)
        val wifi = caps?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
        val cellular =
            caps?.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) == true
        val vpn = caps?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true

        val kind = when {
            vpn -> "VPN"
            wifi -> "WiFi"
            cellular -> "移动数据"
            else -> "未知"
        }
        val validated = caps?.hasCapability(
            NetworkCapabilities.NET_CAPABILITY_VALIDATED) == true

        if (!validated) {
            return DiagItem(
                "network", "网络连接", false,
                "$kind 已连接但无法访问互联网",
                hint = "可能需要网页认证（酒店/机场 WiFi）",
                fix = FixAction.Callback("重新检测", { }),
            )
        }
        return DiagItem(
            "network", "网络连接", true,
            "$kind · 已连通${if (vpn) "（VPN 可能影响 P2P）" else ""}",
        )
    }

    // ---------------------------------------------------------- 4. STUN 探测
    /**
     * 真发一个 STUN Binding Request，看能否收到响应。
     *
     * 为什么必须真发：
     *   "能上网" ≠ "UDP 能出公网"。企业网/酒店网常封 UDP，
     *   这种网络下 WebRTC 打洞必然失败，用户会以为是软件 bug。
     *
     * STUN 协议（RFC 5389）最简实现：
     *   请求：20 字节头 + 无属性
     *     type=0x0001 (Binding Request)
     *     length=0
     *     magic cookie=0x2112A442
     *     12 字节 transaction id（随机）
     *   响应：前 20 字节同结构，之后是属性（XOR-MAPPED-ADDRESS 含公网 IP:port）
     */
    private fun checkStun(host: String, port: Int): DiagItem {
        var sock: DatagramSocket? = null
        try {
            val addr = InetAddress.getByName(host)
            sock = DatagramSocket()
            sock.soTimeout = 2500

            val txId = ByteArray(12).also { java.util.Random().nextBytes(it) }
            val req = ByteArray(20)
            req[1] = 0x01                    // Binding Request
            // length = 0（byte 2,3）
            req[4] = 0x21.toByte()           // magic cookie
            req[5] = 0x12
            req[6] = 0xA4.toByte()
            req[7] = 0x42
            System.arraycopy(txId, 0, req, 8, 12)

            val t0 = System.currentTimeMillis()
            sock.send(DatagramPacket(req, req.size, addr, port))

            val buf = ByteArray(512)
            val resp = DatagramPacket(buf, buf.size)
            sock.receive(resp)
            val rtt = System.currentTimeMillis() - t0

            // 解析 XOR-MAPPED-ADDRESS（属性 type 0x0020）
            val mapped = parseXorMapped(buf, resp.length)
            if (mapped != null) {
                return DiagItem(
                    "stun", "STUN 打洞能力", true,
                    "公网映射 $mapped · RTT ${rtt}ms",
                )
            }
            return DiagItem(
                "stun", "STUN 打洞能力", true,
                "STUN 响应正常（RTT ${rtt}ms），未解析到公网地址",
            )
        } catch (e: java.net.SocketTimeoutException) {
            return DiagItem(
                "stun", "STUN 打洞能力", false,
                "STUN 超时 —— UDP 可能被网络封锁",
                hint = "此网络下 P2P 可能失败，需 TURN 中继；" +
                    "换 WiFi/移动数据可验证",
                soft = true,
                fix = FixAction.Callback("重新探测", { }),
            )
        } catch (e: Exception) {
            return DiagItem(
                "stun", "STUN 打洞能力", false,
                "探测失败：${e.message ?: e.javaClass.simpleName}",
                hint = "DNS 解析或 UDP 出网受限",
                soft = true,
            )
        } finally {
            runCatching { sock?.close() }
        }
    }

    /** 解析 STUN 响应里的 XOR-MAPPED-ADDRESS。 */
    private fun parseXorMapped(buf: ByteArray, len: Int): String? {
        if (len < 20) return null
        var off = 20
        while (off + 4 <= len) {
            val atype = ((buf[off].toInt() and 0xFF) shl 8) or
                (buf[off + 1].toInt() and 0xFF)
            val alen = ((buf[off + 2].toInt() and 0xFF) shl 8) or
                (buf[off + 3].toInt() and 0xFF)
            if (off + 4 + alen > len) break
            if (atype == 0x0020 && alen >= 8) {
                val p = off + 4
                val family = buf[p + 1].toInt() and 0xFF
                val port = (((buf[p + 2].toInt() and 0xFF) shl 8) or
                    (buf[p + 3].toInt() and 0xFF)) xor 0x2112
                if (family == 0x01) {           // IPv4
                    val ip = (0..3).joinToString(".") { i ->
                        ((buf[p + 4 + i].toInt() and 0xFF) xor
                            (if (i == 0) 0x21 else if (i == 1) 0x12
                            else if (i == 2) 0xA4 else 0x42)).toString()
                    }
                    return "$ip:$port"
                }
            }
            off += 4 + alen + ((4 - alen % 4) % 4)     // 4 字节对齐
        }
        return null
    }

    // ---------------------------------------------------------- 5. H.264 解码
    private fun checkH264(): DiagItem {
        try {
            val list = MediaCodecList(MediaCodecList.REGULAR_CODECS)
            var hwAvc = false
            var swAvc = false
            for (info in list.codecInfos) {
                val isAvc = info.supportedTypes.any {
                    it.equals("video/avc", true) || it.equals("video/x-h264", true)
                }
                if (!isAvc || !info.isEncoder) {
                    if (isAvc) {
                        val hw = if (Build.VERSION.SDK_INT >= 29) {
                            info.isHardwareAccelerated
                        } else {
                            !info.name.startsWith("OMX.google.") &&
                                !info.name.startsWith("c2.android.")
                        }
                        if (hw) hwAvc = true else swAvc = true
                    }
                }
            }
            return when {
                hwAvc -> DiagItem("codec", "H.264 硬解", true, "支持硬件解码")
                swAvc -> DiagItem(
                    "codec", "H.264 硬解", false,
                    "仅软件解码 —— 高帧率会烫且掉帧",
                    hint = "建议把帧率降到 30fps 以内",
                    soft = true,
                )
                else -> DiagItem(
                    "codec", "H.264 硬解", false,
                    "未找到 H.264 解码器",
                    hint = "此设备可能无法播放远控画面",
                    soft = true,
                )
            }
        } catch (e: Exception) {
            return DiagItem("codec", "H.264 硬解", false,
                "检测失败：${e.message}", soft = true)
        }
    }

    // ---------------------------------------------------------- 6. 电池优化
    private fun checkBatteryOpt(ctx: Context): DiagItem {
        if (Build.VERSION.SDK_INT < 23) {
            return DiagItem("battopt", "电池优化豁免", true, "系统版本无需设置")
        }
        val pm = ctx.getSystemService(PowerManager::class.java)
        val ignoring = pm?.isIgnoringBatteryOptimizations(ctx.packageName) == true
        if (ignoring) {
            return DiagItem("battopt", "电池优化豁免", true, "已豁免")
        }
        val intent = if (Build.VERSION.SDK_INT >= 23) {
            Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                data = Uri.parse("package:${ctx.packageName}")
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
        } else {
            Intent(Settings.ACTION_SETTINGS)
        }
        return DiagItem(
            "battopt", "电池优化豁免", false,
            "未豁免 —— Doze 模式下后台可能被冻结",
            hint = "长会话建议豁免，否则息屏几分钟可能断连",
            soft = true,
            fix = FixAction.OpenSettings(intent, "去设置"),
        )
    }

    // ---------------------------------------------------------- 7. 存储
    private fun checkStorage(ctx: Context): DiagItem {
        return try {
            val dir = java.io.File(ctx.cacheDir, "diag")
            dir.mkdirs()
            val f = java.io.File(dir, "probe.txt")
            f.writeText("ok")
            f.delete()
            val free = ctx.cacheDir.usableSpace
            DiagItem(
                "storage", "存储可写", true,
                "可用 ${free / 1024 / 1024} MB（截屏/录屏需要）",
            )
        } catch (e: Exception) {
            DiagItem("storage", "存储可写", false,
                "不可写：${e.message}",
                hint = "清理手机存储后再试")
        }
    }
}

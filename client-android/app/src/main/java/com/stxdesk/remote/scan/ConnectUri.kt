package com.stxdesk.remote.scan

import com.stxdesk.remote.data.Target
import java.net.URLDecoder

/**
 * 解析被控端生成的连接串。
 *
 * 格式（Python 端 `connect_info.build_uri` 生成）：
 * ```
 * stxdesk://connect?d=080555765&p=676713&h=host&o=443&t=1&l=192.168.1.5&m=MAC&n=NAME
 * ```
 *
 * 同时也接受**裸连接**（用户从聊天软件里粘过来的）：
 * ```
 * 080555765 676713
 * 080555765:676713
 * ```
 * 后两种是用户手打/复制最常见的形式，必须支持。
 */
data class ConnectUri(
    val deviceId: String,
    val pin: String,
    val host: String,
    val port: Int,
    val tls: Boolean,
    val lanIp: String = "",
    val mac: String = "",
    val name: String = "",
) {
    fun toTarget(defaultHost: String = ""): Target = Target(
        host = host.ifBlank { defaultHost },
        port = port,
        tls = tls,
        deviceId = deviceId,
        pin = pin,
    )

    companion object {
        private const val SCHEME = "stxdesk"

        fun parse(raw: String): ConnectUri? {
            val s = raw.trim()
            if (s.isEmpty()) return null

            // ---- 标准连接串
            if (s.startsWith("$SCHEME://", ignoreCase = true)) {
                val query = s.substringAfter('?', "")
                if (query.isEmpty()) return null
                val q = query.split('&').mapNotNull { pair ->
                    val i = pair.indexOf('=')
                    if (i <= 0) return@mapNotNull null
                    val k = pair.substring(0, i)
                    val v = runCatching {
                        URLDecoder.decode(pair.substring(i + 1), "UTF-8")
                    }.getOrDefault(pair.substring(i + 1))
                    k to v
                }.toMap()

                val device = q["d"] ?: return null
                if (device.isBlank()) return null
                return ConnectUri(
                    deviceId = device.filter { it.isDigit() },
                    pin = q["p"] ?: "",
                    host = q["h"] ?: "",
                    port = q["o"]?.toIntOrNull() ?: 443,
                    tls = (q["t"] ?: "1") == "1",
                    lanIp = q["l"] ?: "",
                    mac = q["m"] ?: "",
                    name = q["n"] ?: "",
                )
            }

            // ---- 裸文本：9 位设备号 + 6 位密码
            val digits = s.filter { it.isDigit() }
            if (digits.length in 12..20) {
                return ConnectUri(
                    deviceId = digits.take(9),
                    pin = digits.drop(9).take(8),
                    host = "",
                    port = 443,
                    tls = true,
                )
            }
            // ---- 只有设备号（用户扫码后自己填密码）
            if (digits.length >= 6 && digits.length <= 10) {
                return ConnectUri(
                    deviceId = digits,
                    pin = "",
                    host = "",
                    port = 443,
                    tls = true,
                )
            }
            return null
        }
    }
}

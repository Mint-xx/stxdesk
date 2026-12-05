package com.stxdesk.remote.util

import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress

/**
 * Wake-on-LAN 魔术包发送。
 *
 * 包格式（固定 102 字节）：
 *     6 × 0xFF + 目标 MAC × 16
 *
 * 为什么重复发 3 次：
 *  UDP 无连接，UDP 广播在 WiFi 上偶尔丢包（尤其是省电模式的网卡）。
 *  行业惯例就是连发 3 个，成本几乎为零。
 */
object WoL {

    fun normalizeMac(mac: String): ByteArray? {
        val hex = mac.filter { it.isLetterOrDigit() }
        if (hex.length != 12) return null
        return try {
            ByteArray(6) { i ->
                hex.substring(i * 2, i * 2 + 2).toInt(16).toByte()
            }
        } catch (e: Exception) {
            null
        }
    }

    fun buildMagic(mac: String): ByteArray? {
        val m = normalizeMac(mac) ?: return null
        val out = ByteArray(6 + 16 * 6)
        for (i in 0 until 6) out[i] = 0xFF.toByte()
        for (r in 0 until 16) {
            System.arraycopy(m, 0, out, 6 + r * 6, 6)
        }
        return out
    }

    /** 发送。返回给用户看的结果文本。 */
    fun send(mac: String, broadcast: String, port: Int, repeat: Int = 3): String {
        val packet = buildMagic(mac)
            ?: return "MAC 地址格式不对，应为 AA:BB:CC:DD:EE:FF"
        val addr = broadcast.ifBlank { "255.255.255.255" }
        return try {
            DatagramSocket().use { sock ->
                sock.broadcast = true
                val inet = InetAddress.getByName(addr)
                var sent = 0
                repeat(repeat) {
                    runCatching {
                        sock.send(DatagramPacket(packet, packet.size, inet, port))
                        sent++
                    }
                }
                if (sent == 0) {
                    "发送失败：请检查网络"
                } else {
                    "已向 $addr:$port 发送 $sent 个魔术包\n" +
                        "目标 MAC：${mac.uppercase()}\n" +
                        "电脑通常 5~15 秒内开始启动，请耐心等待"
                }
            }
        } catch (e: Exception) {
            "发送失败：${e.message}"
        }
    }
}

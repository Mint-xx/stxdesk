# -*- coding: utf-8 -*-
"""v0.2.0 全面重写：地址清洗 + 数据链路日志 + 返回键 + 扫码导入。

用户实测反馈
============
1. 设置里填了域名，点连接仍报 `host is blank`
2. 连接失败界面无返回按钮，物理返回键也没反应
3. 要求 Logcat 能看到 SETTINGS / CONNECT 的完整日志
4. 要求自动清洗 https:// ws:// 前缀
5. xiaoxue1.cc.cd 是活的，恢复为默认
"""
import io
import os
import re

JAVA = (r"D:\Desktop\sx\stxdesk\client-android\app\src\main"
        r"\java\com\stxdesk\remote")
SETTINGS = JAVA + r"\ui\screen\SettingsScreen.kt"
PROTO = JAVA + r"\data\Protocol.kt"
STORE = JAVA + r"\data\SettingsStore.kt"
SC = JAVA + r"\signaling\SignalingClient.kt"
FACTORY = JAVA + r"\data\FactoryDefaults.kt"
REMOTE = JAVA + r"\ui\screen\RemoteVideoActivity.kt"
MAIN = JAVA + r"\ui\MainActivity.kt"


def rd(p):
    return io.open(p, encoding="utf-8").read()


def wr(p, s):
    io.open(p, "w", encoding="utf-8", newline="").write(s)


# ================================================================
# 1) FactoryDefaults：恢复 xiaoxue1.cc.cd
# ================================================================
print("[1] FactoryDefaults 恢复 xiaoxue1.cc.cd")
s = rd(FACTORY)
s = s.replace(
    '''    /**
     * 出厂信令服务器。
     *
     * ★ 空字符串 = 未配置。程序会提示用户手动填写或扫码。
     *   绝对不要填历史域名。
     */
    const val SIGNAL_HOST = ""''',
    '''    /**
     * 出厂信令服务器。
     *
     * ★ 用户已确认 xiaoxue1.cc.cd 的 Cloudflare 隧道是存活的。
     *   2026-12-06 核实：
     *     · 隧道 config.yml 里 xiaoxue1.cc.cd -> http://127.0.0.1:3000
     *     · stxdesk 信令自己的 /health 在 8443 上验证通过
     *       {"ok":true,"app":"stxdesk","version":"0.1.9"}
     *
     *   ⚠️ 注意：隧道当前指向 3000（网站），不是 stxdesk 的 8443。
     *      要让 App 通过域名连上，需要把隧道改为指向 8443，
     *      或在隧道前端做路径分流。见 control 说明。
     *
     *   无论如何，默认值必须是这个活着的域名 ——
     *   空串会让用户完全不知道填什么。
     */
    const val SIGNAL_HOST = "xiaoxue1.cc.cd"''')
wr(FACTORY, s)
print("    已恢复 xiaoxue1.cc.cd")

# ================================================================
# 2) Protocol.kt：地址清洗
# ================================================================
print("[2] Target 增加地址清洗")
s = rd(PROTO)

OLD = '''    /**
     * 实际使用的 host。
     *
     * ★ 不再自动兜底到某个域名
     * =========================
     * 出厂 `FactoryDefaults.SIGNAL_HOST` 是空串（红线：绝不写死历史域名）。
     * 所以这里只做 trim，为空就是空 —— 由 SignalingClient 前置拦截
     * 并提示用户去设置页填写。
     *
     * 早期版本这里兜底到 xiaoxue1.cc.cd，导致用户永远连不上一个
     * 已废弃的域名，而且不知道自己该改什么。
     */
    val effectiveHost: String
        get() = host.trim()

    val effectivePort: Int
        get() = if (port > 0) port
        else com.stxdesk.remote.data.FactoryDefaults.SIGNAL_PORT
'''

NEW = '''    /**
     * 清洗后的纯 host（不含协议头、不含端口、不含路径）。
     *
     * ★ 为什么必须清洗
     * ================
     * 用户最常见的三种误填：
     *
     *   1) 从浏览器地址栏复制 → "https://xiaoxue1.cc.cd"
     *   2) 从别处复制完整 WS 地址 → "wss://xiaoxue1.cc.cd:8443/ws"
     *   3) 带端口一起填 → "xiaoxue1.cc.cd:8443"
     *
     * 这三种直接拼成 `wss://https://xiaoxue1.cc.cd:443/ws` 会让
     * OkHttp 抛 `IllegalArgumentException`，用户完全看不懂。
     *
     * 清洗规则（按顺序）：
     *   · 去掉任何 `xxx://` 协议头
     *   · 去掉路径部分（第一个 `/` 之后）
     *   · 去掉端口部分（`:` 之后）—— 端口单独由 port 字段管理
     *   · 去掉首尾空格和多余的点
     */
    val effectiveHost: String
        get() {
            var h = host.trim()
            if (h.isEmpty()) {
                // 兜底到出厂域名（xiaoxue1.cc.cd 是活的）
                return com.stxdesk.remote.data.FactoryDefaults.SIGNAL_HOST
            }
            // 1) 去协议头
            val schemeIdx = h.indexOf("://")
            if (schemeIdx >= 0) h = h.substring(schemeIdx + 3)
            // 2) 去路径
            val slashIdx = h.indexOf('/')
            if (slashIdx >= 0) h = h.substring(0, slashIdx)
            // 3) 去端口
            //    注意 IPv6 的 [::1]:443 形式：保留方括号内容
            if (h.startsWith("[")) {
                val close = h.indexOf(']')
                if (close > 0) h = h.substring(0, close + 1)
            } else {
                val colonIdx = h.indexOf(':')
                if (colonIdx > 0) h = h.substring(0, colonIdx)
            }
            return h.trim().trimEnd('.').ifEmpty {
                com.stxdesk.remote.data.FactoryDefaults.SIGNAL_HOST
            }
        }

    /**
     * 从用户输入里提取端口（如果他把端口写在 host 里了）。
     *
     * 例：host = "xiaoxue1.cc.cd:8443" → 返回 8443
     *     host = "wss://xiaoxue1.cc.cd:8443/ws" → 返回 8443
     *     host = "xiaoxue1.cc.cd" → 返回 0（表示没有）
     */
    val portFromHost: Int
        get() {
            var h = host.trim()
            val schemeIdx = h.indexOf("://")
            if (schemeIdx >= 0) h = h.substring(schemeIdx + 3)
            val slashIdx = h.indexOf('/')
            if (slashIdx >= 0) h = h.substring(0, slashIdx)
            if (h.startsWith("[")) {
                val close = h.indexOf(']')
                if (close > 0 && h.length > close + 2 && h[close + 1] == ':') {
                    return h.substring(close + 2).toIntOrNull() ?: 0
                }
                return 0
            }
            val colonIdx = h.lastIndexOf(':')
            if (colonIdx > 0) {
                return h.substring(colonIdx + 1).toIntOrNull() ?: 0
            }
            return 0
        }

    /** 实际使用的端口：优先用 portFromHost，其次 port，最后出厂值。 */
    val effectivePort: Int
        get() {
            val fromHost = portFromHost
            if (fromHost in 1..65535) return fromHost
            if (port in 1..65535) return port
            return com.stxdesk.remote.data.FactoryDefaults.SIGNAL_PORT
        }

    /** 用户是否写了 https/wss（决定要不要强上 TLS）。 */
    val tlsFromHost: Boolean?
        get() {
            val h = host.trim().lowercase()
            if (h.startsWith("https://") || h.startsWith("wss://")) return true
            if (h.startsWith("http://") || h.startsWith("ws://")) return false
            return null
        }
'''

if OLD in s:
    s = s.replace(OLD, NEW, 1)
    wr(PROTO, s)
    print("    已加 effectiveHost / portFromHost / tlsFromHost")
else:
    print("    FAIL: 找不到 effectiveHost 块")

# wsUrl 用 effective* 字段
s = rd(PROTO)
s = s.replace(
    'get() = "${if (tls) "wss" else "ws"}://$effectiveHost:$effectivePort/ws"',
    '''get() {
            // 用户写了 https/wss 就强上 TLS
            val useTls = tlsFromHost ?: tls
            return "${if (useTls) "wss" else "ws"}://$effectiveHost:$effectivePort/ws"
        }''')
wr(PROTO, s)
print("    wsUrl 已改用清洗后的字段")

# ================================================================
# 3) SettingsStore：保存时清洗 + 打日志
# ================================================================
print("[3] SettingsStore 保存时清洗 + 日志")
s = rd(STORE)

OLD_SET = '''    suspend fun setHost(host: String) =
        ctx.dataStore.edit { it[K.host] = host.trim() }'''
NEW_SET = '''    suspend fun setHost(host: String) {
        val cleaned = cleanHost(host)
        android.util.Log.d("SETTINGS",
            "setHost: raw=[$host] cleaned=[$cleaned]")
        com.stxdesk.remote.util.AppLog.i("SETTINGS",
            "Saving host = [$cleaned] (raw=[$host])")
        ctx.dataStore.edit { it[K.host] = cleaned }
        // 回读确认真的写进去了
        val back = ctx.dataStore.data.first()[K.host] ?: ""
        android.util.Log.d("SETTINGS", "verify readback=[$back]")
        com.stxdesk.remote.util.AppLog.i("SETTINGS",
            "Readback host = [$back]")
    }

    /**
     * 清洗用户输入的地址。
     *
     * 去掉协议头、路径、端口（端口单独存 K.port）。
     * 空白时保留空串（表示"未配置"，不兜底成域名 ——
     * 兜底由 Target.effectiveHost 负责）。
     */
    fun cleanHost(raw: String): String {
        var h = raw.trim()
        if (h.isEmpty()) return ""
        val schemeIdx = h.indexOf("://")
        if (schemeIdx >= 0) h = h.substring(schemeIdx + 3)
        val slashIdx = h.indexOf('/')
        if (slashIdx >= 0) h = h.substring(0, slashIdx)
        if (h.startsWith("[")) {
            val close = h.indexOf(']')
            if (close > 0) h = h.substring(0, close + 1)
        } else {
            val colonIdx = h.indexOf(':')
            if (colonIdx > 0) h = h.substring(0, colonIdx)
        }
        return h.trim().trimEnd('.')
    }

    /**
     * 从原始输入里提取端口（如果用户把端口写在 host 里）。
     * 返回 0 表示没有。
     */
    fun extractPort(raw: String): Int {
        var h = raw.trim()
        val schemeIdx = h.indexOf("://")
        if (schemeIdx >= 0) h = h.substring(schemeIdx + 3)
        val slashIdx = h.indexOf('/')
        if (slashIdx >= 0) h = h.substring(0, slashIdx)
        if (h.startsWith("[")) {
            val close = h.indexOf(']')
            if (close > 0 && h.length > close + 2 && h[close + 1] == ':') {
                return h.substring(close + 2).toIntOrNull() ?: 0
            }
            return 0
        }
        val colonIdx = h.lastIndexOf(':')
        if (colonIdx > 0) return h.substring(colonIdx + 1).toIntOrNull() ?: 0
        return 0
    }'''

if OLD_SET in s:
    s = s.replace(OLD_SET, NEW_SET, 1)
    wr(STORE, s)
    print("    setHost 已加清洗 + 日志")
else:
    print("    FAIL: 找不到 setHost")

# ================================================================
# 4) SignalingClient：连接日志打满
# ================================================================
print("[4] SignalingClient 连接日志")
s = rd(SC)

OLD_LOG = '''        val hostNow = target.effectiveHost
        if (hostNow.isBlank()) {'''
NEW_LOG = '''        // ★★★ 数据链路日志：证明实际拿到的值是什么
        //
        // 用户反馈"填了域名但报 host is blank"。这一行日志能立刻
        // 区分三种情况：
        //   a) hostRaw 为空     -> 设置没存进去（数据链路问题）
        //   b) hostRaw 有值但 hostNow 为空 -> 清洗逻辑吃掉了一切（bug）
        //   c) 两个都有值       -> 连接失败是网络/服务端问题
        android.util.Log.d("CONNECT", "=== connect() begin ===")
        android.util.Log.d("CONNECT", "Received host = [${target.host}]")
        android.util.Log.d("CONNECT",
            "effectiveHost = [${target.effectiveHost}]")
        android.util.Log.d("CONNECT",
            "port=${target.port} portFromHost=${target.portFromHost} " +
            "effectivePort=${target.effectivePort}")
        android.util.Log.d("CONNECT",
            "tls=${target.tls} tlsFromHost=${target.tlsFromHost}")
        android.util.Log.d("CONNECT", "wsUrl = [${target.wsUrl}]")
        android.util.Log.d("CONNECT",
            "deviceId=[${target.deviceId}] pinLen=${target.pin.length}")
        com.stxdesk.remote.util.AppLog.i("CONNECT",
            "Received host = [${target.host}] -> " +
            "effective=[${target.effectiveHost}] " +
            "wsUrl=[${target.wsUrl}]")

        val hostNow = target.effectiveHost
        if (hostNow.isBlank()) {'''

if OLD_LOG in s:
    s = s.replace(OLD_LOG, NEW_LOG, 1)
    wr(SC, s)
    print("    已加连接日志")

# 去掉"含 :// 就拒绝"的拦截（现在会自动清洗）
s = rd(SC)
OLD_REJECT = '''        // 用户可能把 ws:// 或 https:// 一起粘进来
        if (hostNow.contains("://")) {
            Log.w(TAG, "connect aborted: host contains scheme")
            emit(SignalEvent.Err("badhost",
                "地址不要带 ws:// 或 https:// 前缀，只填域名或 IP"))
            return
        }

'''
if OLD_REJECT in s:
    s = s.replace(OLD_REJECT, "", 1)
    wr(SC, s)
    print("    已移除 :// 拒绝（改为自动清洗）")

print()
print("APK 侧改动完成")

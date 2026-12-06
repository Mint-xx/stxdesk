package com.stxdesk.remote.signaling

import android.util.Log
import com.stxdesk.remote.data.Hello
import com.stxdesk.remote.data.IceServer
import com.stxdesk.remote.data.Proto
import com.stxdesk.remote.data.ScreenSize
import com.stxdesk.remote.data.StatsData
import com.stxdesk.remote.data.Target
import com.stxdesk.remote.data.Welcome
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.util.concurrent.TimeUnit

private const val TAG = "Signaling"

/** 信令层对外暴露的事件。UI / WebRTC 层只消费这个，不碰原始 JSON。 */
sealed interface SignalEvent {
    data object Open : SignalEvent
    data class WelcomeEvent(val welcome: Welcome) : SignalEvent
    data class RemoteSdp(val sdpType: String, val sdp: String) : SignalEvent
    data class RemoteIce(
        val candidate: String,
        val sdpMid: String?,
        val sdpMLineIndex: Int,
    ) : SignalEvent
    data class Peer(val state: String, val role: String, val name: String) : SignalEvent
    data class PeerState(
        val state: String,
        val path: String = "",
        val pathLabel: String = "",
    ) : SignalEvent

    /**
     * 路径通知：P2P 直连还是 TURN 中继（直连偏好窗口的裁决结果）。
     *
     * 被控端在 ICE 连通后从 getStats 找出被 nominate 的候选对，
     * 判定 localType/remoteType 是否含 relay，然后把结论推过来。
     */
    data class Path(
        val path: String,
        val label: String,
        val localType: String = "",
        val remoteType: String = "",
        val elapsedMs: Float = 0f,
        val reason: String = "",
    ) : SignalEvent

    data class Stats(val data: StatsData) : SignalEvent
    data class Err(val code: String, val message: String) : SignalEvent
    data object Closed : SignalEvent
}

/**
 * 信令客户端：OkHttp WebSocket。
 *
 * 为什么不用 coroutine 的 callbackFlow 包一层：
 * OkHttp 的 listener 回调在它自己的线程池里，callbackFlow 需要 send()，
 * 而 send 是挂起函数，不能直接调。这里用 SharedFlow + tryEmit，
 * 容量给足（128），丢帧也只影响统计显示，不影响协商。
 */
class SignalingClient(private val scope: CoroutineScope) {

    private val _events = MutableSharedFlow<SignalEvent>(
        replay = 0,
        extraBufferCapacity = 128,
    )
    val events: SharedFlow<SignalEvent> = _events

    private var ws: WebSocket? = null
    private var heartbeat: Job? = null

    private val http by lazy {
        OkHttpClient.Builder()
            // 信令是长连接，读超时要关掉，否则空闲 10s 就被 OkHttp 打断
            .readTimeout(0, TimeUnit.MILLISECONDS)
            .connectTimeout(8, TimeUnit.SECONDS)
            .retryOnConnectionFailure(true)
            .build()
    }

    fun connect(target: Target, clientName: String) {
        close()

        // ★★ 前置拦截：绝不用空 host 发请求
        //
        // 空 host 会让 `Request.Builder().url()` 抛
        // `IllegalArgumentException: Invalid URL host: ""`。
        // 那个异常发生在 OkHttp 内部，栈很浅，用户看到的就是
        // 「点连接没反应 / 报一个看不懂的错」。
        //
        // 三道检查：
        //   1) host 空白
        //   2) host 里混进了协议前缀（用户从浏览器地址栏复制）
        //   3) 端口越界
        // ★★★ 数据链路日志：证明实际拿到的值是什么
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
        if (hostNow.isBlank()) {
            Log.w(TAG, "connect aborted: blank host")
            com.stxdesk.remote.util.AppLog.e("CONNECT",
                "aborted: host is blank")
            emit(SignalEvent.Err("nohost",
                "未配置服务器地址，请返回设置页填写，或扫码导入"))
            return
        }
        if (target.effectivePort !in 1..65535) {
            Log.w(TAG, "connect aborted: bad port ${target.effectivePort}")
            emit(SignalEvent.Err("noport",
                "端口不合法（${target.effectivePort}），请到设置页改成 1~65535"))
            return
        }
        val req = try {
            Request.Builder().url(target.wsUrl).build()
        } catch (e: Exception) {
            Log.e(TAG, "bad url: ${target.wsUrl}", e)
            com.stxdesk.remote.util.AppLog.e("CONNECT",
                "bad url ${target.wsUrl}: ${e.message}")
            emit(SignalEvent.Err("badurl",
                "地址格式不对：${e.message ?: target.wsUrl}"))
            return
        }
        ws = http.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                Log.i(TAG, "ws open -> ${target.wsUrl}")
                emit(SignalEvent.Open)
                // ★ 必须第一帧发 hello，服务端 8 秒内收不到就断。
                //   手写 JSON 而不是 kotlinx-serialization 的 encodeToString：
                //   少一个编译器插件依赖，字段名也一眼能对上 Python 端。
                val hello = buildJsonObject {
                    put("type", Proto.HELLO)
                    put("role", Proto.ROLE_CONTROLLER)
                    put("deviceId", target.deviceId)
                    put("pin", target.pin)
                    put("clientName", clientName)
                    put("proto", Proto.VERSION)
                }
                sendRaw(hello.toString())
                startHeartbeat(webSocket)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                handle(text)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.w(TAG, "ws failure: ${t.message} (http=${response?.code})")
                emit(SignalEvent.Err("ws_failure", t.message ?: "unknown"))
                emit(SignalEvent.Closed)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                Log.i(TAG, "ws closed $code $reason")
                emit(SignalEvent.Closed)
            }
        })
    }

    // ------------------------------------------------------------ 发送
    fun sendRaw(text: String): Boolean = ws?.send(text) ?: false

    fun sendOffer(sdp: String) = sendSignal("offer", sdp)

    fun sendSignal(sdpType: String, sdp: String): Boolean {
        val payload = buildJsonObject {
            put("type", sdpType)
            put("sdp", sdp)
        }
        val frame = buildJsonObject {
            put("type", Proto.SIGNAL)
            put("payload", payload)
        }
        return sendRaw(frame.toString())
    }

    fun sendIce(candidate: String, sdpMid: String?, mlineIndex: Int): Boolean {
        // 空串是"收集结束"标记，服务端收到会忽略，但没必要浪费流量
        if (candidate.isBlank()) return false
        val frame = buildJsonObject {
            put("type", Proto.ICE)
            put("payload", buildJsonObject {
                put("candidate", candidate)
                put("sdpMid", sdpMid ?: "0")
                put("sdpMLineIndex", mlineIndex)
            })
        }
        return sendRaw(frame.toString())
    }

    fun sendQuality(fps: Int, maxWidth: Int, bitrateKbps: Int): Boolean {
        val frame = buildJsonObject {
            put("type", Proto.QUALITY)
            put("fps", fps)
            put("maxWidth", maxWidth)
            put("bitrateKbps", bitrateKbps)
        }
        return sendRaw(frame.toString())
    }

    fun sendCmd(name: String): Boolean {
        val frame = buildJsonObject {
            put("type", Proto.CMD)
            put("name", name)
        }
        return sendRaw(frame.toString())
    }

    fun sendBye() {
        sendRaw(buildJsonObject { put("type", Proto.BYE) }.toString())
    }

    fun close() {
        heartbeat?.cancel()
        heartbeat = null
        ws?.let {
            runCatching { it.close(1000, "bye") }
            runCatching { it.cancel() }
        }
        ws = null
    }

    // ------------------------------------------------------------ 接收
    private fun handle(text: String) {
        val obj = runCatching { Json.parseToJsonElement(text) as JsonObject }
            .getOrNull() ?: return
        val type = obj.str("type") ?: return

        when (type) {
            Proto.WELCOME -> emit(SignalEvent.WelcomeEvent(parseWelcome(obj)))
            Proto.SIGNAL -> {
                val p = obj["payload"] as? JsonObject ?: return
                when (p.str("type")) {
                    "offer", "answer" ->
                        emit(SignalEvent.RemoteSdp(p.str("type")!!, p.str("sdp") ?: ""))
                    "candidate" -> emit(
                        SignalEvent.RemoteIce(
                            p.str("candidate") ?: "",
                            p.str("sdpMid"),
                            (p.str("sdpMLineIndex") ?: "0").toIntOrNull() ?: 0,
                        )
                    )
                }
            }
            Proto.ICE -> {
                val p = obj["payload"] as? JsonObject ?: return
                emit(
                    SignalEvent.RemoteIce(
                        p.str("candidate") ?: "",
                        p.str("sdpMid"),
                        (p.str("sdpMLineIndex") ?: "0").toIntOrNull() ?: 0,
                    )
                )
            }
            Proto.PEER -> emit(
                SignalEvent.Peer(
                    obj.str("state") ?: "",
                    obj.str("role") ?: "",
                    obj.str("name") ?: "",
                )
            )
            Proto.PEER_STATE -> emit(
                SignalEvent.PeerState(
                    state = obj.str("state") ?: "",
                    path = obj.str("path") ?: "",
                    pathLabel = obj.str("pathLabel") ?: "",
                )
            )
            "path" -> emit(
                SignalEvent.Path(
                    path = obj.str("path") ?: "",
                    label = obj.str("label") ?: "",
                    localType = obj.str("localType") ?: "",
                    remoteType = obj.str("remoteType") ?: "",
                    elapsedMs = obj.str("elapsedMs")?.toFloatOrNull() ?: 0f,
                    reason = obj.str("reason") ?: "",
                )
            )
            Proto.STATS -> emit(SignalEvent.Stats(parseStats(obj)))
            "cmd" -> if (obj.str("name") == "stats") emit(SignalEvent.Stats(parseStats(obj)))
            Proto.ERROR -> emit(
                SignalEvent.Err(obj.str("code") ?: "error", obj.str("message") ?: "")
            )
            Proto.PING -> sendRaw("""{"type":"pong","ts":0}""")
        }
    }

    private fun parseWelcome(obj: JsonObject): Welcome {
        val screenObj = obj["screen"] as? JsonObject
        val servers: List<IceServer> = (obj["iceServers"] as? JsonArray)
            ?.mapNotNull { IceServer.from(it) }
            ?: emptyList()
        return Welcome(
            sessionId = obj.str("sessionId") ?: "",
            deviceId = obj.str("deviceId") ?: "",
            deviceName = obj.str("deviceName") ?: "",
            role = obj.str("role") ?: "",
            screen = ScreenSize(
                w = screenObj?.str("w")?.toIntOrNull() ?: 1920,
                h = screenObj?.str("h")?.toIntOrNull() ?: 1080,
            ),
            iceServers = servers,
            relayPolicy = obj.str("relayPolicy") ?: "all",
            layoutRev = obj.str("layoutRev")?.toLongOrNull() ?: 0L,
            proto = obj.str("proto")?.toIntOrNull() ?: 1,
        )
    }

    private fun parseStats(obj: JsonObject): StatsData {
        val d = obj["data"] as? JsonObject ?: return StatsData()
        val res = (d["resolution"] as? JsonArray)
            ?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull?.toIntOrNull() }
            ?: listOf(0, 0)
        return StatsData(
            state = d.str("state") ?: "",
            iceState = d.str("iceState") ?: "",
            codec = d.str("codec") ?: "",
            bitrateKbps = d.str("bitrateKbps")?.toDoubleOrNull() ?: 0.0,
            fps = d.str("fps")?.toDoubleOrNull() ?: 0.0,
            rttMs = d.str("rttMs")?.toDoubleOrNull() ?: 0.0,
            jitterMs = d.str("jitterMs")?.toDoubleOrNull() ?: 0.0,
            packetsLost = d.str("packetsLost")?.toLongOrNull() ?: 0L,
            framesSent = d.str("framesSent")?.toLongOrNull() ?: 0L,
            resolution = res,
            grabberFps = d.str("grabberFps")?.toDoubleOrNull() ?: 0.0,
            path = d.str("path") ?: "p2p",
            hostName = d.str("hostName") ?: "",
        )
    }

    private fun startHeartbeat(socket: WebSocket) {
        heartbeat?.cancel()
        heartbeat = scope.launch {
            while (isActive) {
                delay(20_000)
                // Cloudflare Tunnel 对空闲 WS 有 100s 级回收，20s 一次最稳
                socket.send("""{"type":"ping","ts":${System.currentTimeMillis()}}""")
            }
        }
    }

    private fun emit(e: SignalEvent) {
        _events.tryEmit(e)
    }

    private fun JsonObject.str(key: String): String? =
        (this[key] as? JsonPrimitive)?.contentOrNull
}

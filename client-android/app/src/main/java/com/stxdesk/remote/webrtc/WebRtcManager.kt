package com.stxdesk.remote.webrtc

import android.content.Context
import android.util.Log
import com.stxdesk.remote.data.Dc
import com.stxdesk.remote.data.IceServer
import com.stxdesk.remote.data.StatsData
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import org.webrtc.AudioTrack
import org.webrtc.DataChannel
import org.webrtc.DefaultVideoDecoderFactory
import org.webrtc.DefaultVideoEncoderFactory
import org.webrtc.EglBase
import org.webrtc.IceCandidate
import org.webrtc.MediaConstraints
import org.webrtc.MediaStream
import org.webrtc.MediaStreamTrack
import org.webrtc.PeerConnection
import org.webrtc.PeerConnectionFactory
import org.webrtc.RendererCommon
import org.webrtc.RtpReceiver
import org.webrtc.RtpTransceiver
import org.webrtc.SdpObserver
import org.webrtc.SessionDescription
import org.webrtc.SurfaceViewRenderer
import org.webrtc.VideoTrack
import java.nio.ByteBuffer
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicBoolean

private const val TAG = "WebRtc"

// ---- 通道名（与 Python 端 PeerSession 一致）
const val DC_INPUT = "input"
const val DC_BULK = "bulk"
const val DC_CTRL = "ctrl"

enum class LinkState {
    IDLE, SIGNALING, OFFERING, CONNECTING, CONNECTED, RECONNECTING, FAILED, CLOSED
}

/** DataChannel 收到的消息，交给 UI 层消费。 */
sealed interface DcEvent {
    data class Hello(
        val screen: Pair<Int, Int>,
        val clipboard: Boolean,
        val monitors: List<MonitorInfo>,
    ) : DcEvent

    data class ActionAck(
        val value: String,
        val ok: Boolean,
        val message: String = "",
        val extra: Map<String, String> = emptyMap(),
    ) : DcEvent

    data class SettingAck(val key: String, val value: String) : DcEvent
    data class ClipboardText(val text: String) : DcEvent

    data class FileList(
        val path: String,
        val parent: String,
        val entries: List<FileEntry>,
        val roots: List<String>,
    ) : DcEvent

    data class FileBegin(val handle: Int, val name: String, val size: Long) : DcEvent
    data class FileChunk(val handle: Int, val data: ByteArray) : DcEvent
    data class FileEnd(val handle: Int, val ok: Boolean, val message: String) : DcEvent
    data class MonitorList(val monitors: List<MonitorInfo>, val current: Int) : DcEvent

    /** 路径切换通知（P2P 直连 / TURN 中继）。 */
    data class Path(
        val path: String,
        val label: String,
        val localType: String = "",
        val remoteType: String = "",
        val elapsedMs: Float = 0f,
        val reason: String = "",
    ) : DcEvent

    /** 终端命令结果。 */
    data class TerminalResult(
        val id: String,
        val ok: Boolean,
        val stdout: String,
        val stderr: String,
        val exitCode: Int,
        val ms: Int,
        val cwd: String = "",
        val shell: String = "",
    ) : DcEvent

    data class TerminalShellAck(val shell: String) : DcEvent

    data class Unknown(val raw: String) : DcEvent
}

/**
 * WebRTC 会话管理器（全功能版）。
 *
 * 分工：
 *  * 只管 PeerConnection、渲染挂载、三条 DataChannel、本地统计
 *  * 不碰 UI（通过 StateFlow / SharedFlow 通知）
 *  * 不碰信令 socket（通过回调把 SDP/ICE 交出去）
 *
 * 协商方向：**控制端发 offer**，被控端 aiortc 只回 answer。
 * 必须等 ICE 收集完成再发 —— 被控端是 vanilla ICE，没有 trickle。
 */
class WebRtcManager(
    private val context: Context,
    private val scope: CoroutineScope,
    private val onLocalSdp: (type: String, sdp: String) -> Unit,
    private val onLocalIce: (candidate: String, sdpMid: String?, mline: Int) -> Unit,
    private val onLog: (String) -> Unit = {},
) {

    private val _state = MutableStateFlow(LinkState.IDLE)
    val state: StateFlow<LinkState> = _state

    private val _stats = MutableStateFlow(StatsData())
    val stats: StateFlow<StatsData> = _stats

    private val _remoteSize = MutableStateFlow(0 to 0)
    val remoteSize: StateFlow<Pair<Int, Int>> = _remoteSize

    private val _dcEvents = MutableSharedFlow<DcEvent>(extraBufferCapacity = 128)
    val dcEvents: SharedFlow<DcEvent> = _dcEvents

    private var factory: PeerConnectionFactory? = null
    private var pc: PeerConnection? = null
    private var videoTrack: VideoTrack? = null
    private var audioTrack: AudioTrack? = null
    /** 按住说话的麦克风采集（延迟创建，只在需要时占麦克风）。 */
    var talkback: com.stxdesk.remote.audio.Talkback? = null
        private set
    private var renderer: SurfaceViewRenderer? = null
    private var rendererInited = false

    private val channels = ConcurrentHashMap<String, DataChannel>()
    private val pendingIce = mutableListOf<IceCandidate>()

    @Volatile
    private var remoteDescSet = false

    @Volatile
    private var offerSent = false

    private val eglBase: EglBase by lazy { EglBase.create() }
    val eglContext: EglBase.Context get() = eglBase.eglBaseContext

    // ---------------------------------------------------------- 工具功能访问器
    /** 远端视频轨（截屏/录屏用）。 */
    fun remoteVideoTrack(): VideoTrack? = videoTrack

    /** 远端画面分辨率（录制时定 MediaRecorder 尺寸）。 */
    fun remoteSize(): Pair<Int, Int>? {
        val s = lastInboundSize ?: return null
        return if (s.first > 0 && s.second > 0) s else null
    }

    /** 静音/恢复远端声音（不动接收轨，只是不播放）。 */
    fun setRemoteAudioEnabled(on: Boolean) {
        runCatching { audioTrack?.setEnabled(on) }
    }

    /** 按住说话控制帧（走 input 通道，不占视频带宽）。 */
    fun sendTalk(action: String): Boolean {
        val payload = org.json.JSONObject().apply {
            put("type", "talk")
            put("action", action)
        }.toString()
        return try {
            channels[DC_INPUT]?.send(DataChannel.Buffer(
                java.nio.ByteBuffer.wrap(payload.toByteArray()), false))
            true
        } catch (e: Exception) {
            log("sendTalk failed: ${e.message}")
            false
        }
    }

    /** 最近一帧的远端分辨率（attachRemoteVideo 里更新）。 */
    private var lastInboundSize: Pair<Int, Int>? = null

    private val statsRunning = AtomicBoolean(false)
    private var statsJob: Job? = null
    private var lastBytes = 0L
    private var lastTs = 0L

    private val queued = ArrayDeque<String>()
    private val queueLock = Any()

    private val fileSinks = ConcurrentHashMap<Int, FileSink>()
    /** 上传用的 handle 序号（下载用负数避开）。 */
    private val fileHandleSeq = java.util.concurrent.atomic.AtomicInteger(1)
    /** 文件分片帧的 magic（与后端 filetransfer.MAGIC_FILE 一致）。 */
    private val MAGIC_FILE: Byte = 0x01

    // ------------------------------------------------------------ 初始化
    private fun ensureFactory() {
        if (factory != null) return
        // ★ initialize 只允许调用一次，重复调用会抛 IllegalStateException。
        //   SDK 没有可靠的 public 标志位，自己记。
        synchronized(initLock) {
            if (!nativeInitialized) {
                PeerConnectionFactory.initialize(
                    PeerConnectionFactory.InitializationOptions
                        .builder(context.applicationContext)
                        .setEnableInternalTracer(false)
                        .createInitializationOptions()
                )
                nativeInitialized = true
            }
        }
        factory = PeerConnectionFactory.builder()
            .setOptions(PeerConnectionFactory.Options().apply {
                disableEncryption = false
                disableNetworkMonitor = false
            })
            .setVideoEncoderFactory(
                DefaultVideoEncoderFactory(eglContext, true, true))
            .setVideoDecoderFactory(DefaultVideoDecoderFactory(eglContext))
            .createPeerConnectionFactory()
    }

    private companion object {
        private val initLock = Any()

        @Volatile
        private var nativeInitialized = false
    }

    // ------------------------------------------------------------ 连接
    fun start(
        iceServers: List<IceServer>,
        relayPolicy: String = "all",
        wantAudio: Boolean = false,
    ) {
        ensureFactory()
        closePeer()

        val cfg = PeerConnection.RTCConfiguration(
            iceServers.map {
                PeerConnection.IceServer.builder(it.urls)
                    .apply {
                        it.username?.let { u -> setUsername(u) }
                        it.credential?.let { c -> setPassword(c) }
                    }
                    .createIceServer()
            }
        ).apply {
            sdpSemantics = PeerConnection.SdpSemantics.UNIFIED_PLAN
            bundlePolicy = PeerConnection.BundlePolicy.MAXBUNDLE
            rtcpMuxPolicy = PeerConnection.RtcpMuxPolicy.REQUIRE
            iceTransportsType = if (relayPolicy == "relay")
                PeerConnection.IceTransportsType.RELAY
            else PeerConnection.IceTransportsType.ALL
            continualGatheringPolicy =
                PeerConnection.ContinualGatheringPolicy.GATHER_CONTINUALLY
        }

        pc = factory!!.createPeerConnection(cfg, object : PeerConnection.Observer {
            override fun onSignalingChange(state: PeerConnection.SignalingState?) {
                log("signaling: $state")
            }

            override fun onIceConnectionChange(
                state: PeerConnection.IceConnectionState?,
            ) {
                log("ice: $state")
                com.stxdesk.remote.util.AppLog.i("ICE", "state=$state")
                when (state) {
                    PeerConnection.IceConnectionState.CONNECTED,
                    PeerConnection.IceConnectionState.COMPLETED ->
                        setState(LinkState.CONNECTED)

                    PeerConnection.IceConnectionState.DISCONNECTED ->
                        setState(LinkState.RECONNECTING)

                    PeerConnection.IceConnectionState.FAILED ->
                        setState(LinkState.FAILED)

                    else -> Unit
                }
            }

            override fun onIceConnectionReceivingChange(receiving: Boolean) {}

            override fun onIceGatheringChange(
                state: PeerConnection.IceGatheringState?,
            ) {
                log("gathering: $state")
                // ★ COMPLETE 才发 offer：被控端没有 trickle，
                //   SDP 里必须带候选，否则对称 NAT 直接打不通。
                if (state == PeerConnection.IceGatheringState.COMPLETE) {
                    sendLocalOffer()
                }
            }

            override fun onIceCandidate(candidate: IceCandidate?) {
                candidate ?: return
                onLocalIce(
                    candidate.sdp, candidate.sdpMid, candidate.sdpMLineIndex)
            }

            override fun onIceCandidatesRemoved(
                candidates: Array<out IceCandidate>?,
            ) {}

            override fun onAddStream(stream: MediaStream?) {
                stream?.videoTracks?.firstOrNull()?.let { attachRemote(it) }
                stream?.audioTracks?.firstOrNull()?.let { attachRemoteAudio(it) }
            }

            override fun onRemoveStream(stream: MediaStream?) {}

            override fun onDataChannel(channel: DataChannel?) {
                channel ?: return
                log("remote datachannel: ${channel.label()}")
                wireChannel(channel)
            }

            override fun onRenegotiationNeeded() {
                log("renegotiation needed")
            }

            override fun onAddTrack(
                receiver: RtpReceiver?,
                streams: Array<out MediaStream>?,
            ) {
                when (val track = receiver?.track()) {
                    is VideoTrack -> attachRemote(track)
                    is AudioTrack -> attachRemoteAudio(track)
                    else -> Unit
                }
            }
        })

        // 视频：只收
        pc?.addTransceiver(
            MediaStreamTrack.MediaType.MEDIA_TYPE_VIDEO,
            RtpTransceiver.RtpTransceiverInit(
                RtpTransceiver.RtpTransceiverDirection.RECV_ONLY)
        )
        // 音频：收 + 发（发用于按住说话）
        if (wantAudio) {
            pc?.addTransceiver(
                MediaStreamTrack.MediaType.MEDIA_TYPE_AUDIO,
                RtpTransceiver.RtpTransceiverInit(
                    RtpTransceiver.RtpTransceiverDirection.SEND_RECV)
            )
            // ---- 按住说话的发送轨
            //   ★ 必须用 SEND_RECV 而不是 RECV_ONLY，否则 offer 里
            //     没有 a=sendrecv，被控端不会为我们建立上行音频。
            try {
                val tb: com.stxdesk.remote.audio.Talkback =
                    talkback ?: com.stxdesk.remote.audio.Talkback(context)
                        .also { talkback = it }
                val f = factory
                if (f != null) {
                    val tr = tb.createTrack(f)
                    if (tr != null) {
                        pc?.addTrack(tr)
                        log("talkback track added")
                    }
                }
            } catch (e: Exception) {
                log("talkback track failed: ${e.message}")
            }
        }

        // 三条通道由控制端创建
        for (label in listOf(DC_INPUT, DC_BULK, DC_CTRL)) {
            val init = DataChannel.Init().apply {
                ordered = true
                if (label == DC_BULK) maxRetransmits = -1
            }
            pc?.createDataChannel(label, init)?.let { wireChannel(it) }
        }

        setState(LinkState.OFFERING)
        log("peer created, creating offer…")
        createOffer()
    }

    private fun createOffer() {
        val conn = pc ?: return

        // ★★★ 关键修复：Unified Plan 下不能用 MediaConstraints
        //
        // 我们已经用 addTransceiver 显式声明了视频（RECV_ONLY）和
        // 音频（SEND_RECV）。此时再加 OfferToReceiveVideo/Audio 约束，
        // libwebrtc 会走 Plan B 兼容路径，生成**缺少方向属性**的
        // m= 段。
        //
        // 实测后果（EXE 端日志）：
        //   offer video: []  |  H264 rtpmap: []
        //   aiortc setLocalDescription 抛：
        //     ValueError: None is not in list
        //     at and_direction -> sdp.DIRECTIONS.index(a)
        //   （a 是 None，因为 offer 里没有 a=sendrecv/recvonly）
        //
        // 正确做法：方向由 addTransceiver 决定，createOffer 传空约束。
        val constraints = MediaConstraints()

        conn.createOffer(object : SimpleSdpObserver() {
            override fun onCreateSuccess(desc: SessionDescription?) {
                    com.stxdesk.remote.util.AppLog.i("SDP",
                        "offer created, type=${desc?.type} "
                            + "len=${desc?.description?.length ?: 0}")
                    com.stxdesk.remote.util.AppLog.d("SDP",
                        "offer sdp head: "
                            + (desc?.description?.take(300) ?: "null"))
                desc ?: return
                conn.setLocalDescription(object : SimpleSdpObserver() {
                    override fun onSetSuccess() {
                        log("local offer set (${desc.description.length} chars)")
                        setState(LinkState.CONNECTING)
                        // 等 ICE 收集完成再发，见 onIceGatheringChange
                    }

                    override fun onSetFailure(error: String?) {
                        log("setLocalDescription failed: $error")
                        setState(LinkState.FAILED)
                    }
                }, desc)
            }

            override fun onCreateFailure(error: String?) {
                log("createOffer failed: $error")
                setState(LinkState.FAILED)
            }
        }, constraints)
    }

    private fun sendLocalOffer() {
        val conn = pc ?: return
        if (offerSent) return
        val local = conn.localDescription ?: return
        offerSent = true
        log("sending offer with candidates (${local.description.length} chars)")
        onLocalSdp("offer", local.description)
    }

    // ------------------------------------------------------------ 远端 SDP / ICE
    fun onRemoteSdp(type: String, sdp: String) {
        com.stxdesk.remote.util.AppLog.i("SDP",
            "onRemoteSdp type=$type len=${sdp.length}")
        val conn = pc ?: return
        if (type != "answer") {
            log("unexpected sdp type: $type")
            return
        }
        conn.setRemoteDescription(object : SimpleSdpObserver() {
            override fun onSetSuccess() {
                remoteDescSet = true
                log("remote answer set")
                flushPendingIce()
            }

            override fun onSetFailure(error: String?) {
                log("setRemoteDescription failed: $error")
                setState(LinkState.FAILED)
            }
        }, SessionDescription(SessionDescription.Type.ANSWER, sdp))
    }

    fun addRemoteIce(candidate: String, sdpMid: String?, mline: Int) {
        if (candidate.isBlank()) return
        val ice = IceCandidate(sdpMid ?: "0", mline, candidate)
        val conn = pc
        if (conn == null || !remoteDescSet) {
            pendingIce.add(ice)
            return
        }
        if (!conn.addIceCandidate(ice)) log("addIceCandidate rejected")
    }

    private fun flushPendingIce() {
        val conn = pc ?: return
        pendingIce.forEach {
            if (!conn.addIceCandidate(it)) log("pending ice rejected")
        }
        pendingIce.clear()
    }

    // ------------------------------------------------------------ 渲染
    fun attachRenderer(view: SurfaceViewRenderer) {
        // 幂等：同一个 view 重复 attach 直接返回。
        // Compose 的 update 块每次重组都会调这个，必须便宜且无副作用。
        if (renderer === view) {
            // 就算同一个 view，也要确保轨道还挂着
            // （closePeer 会 removeSink，但 renderer 字段不清）
            videoTrack?.let { t ->
                if (rendererInited) {
                    runCatching { t.addSink(view) }
                } else {
                    bindTrack(view, t)
                }
            }
            return
        }

        // 换了一个 view（Activity 重建）→ 老的先摘掉
        runCatching { videoTrack?.removeSink(renderer) }

        renderer = view
        view.setEnableHardwareScaler(true)
        view.setMirror(false)
        // SCALE_ASPECT_FIT：保持宽高比，触摸坐标按实际绘制矩形换算才对得上
        view.setScalingType(RendererCommon.ScalingType.SCALE_ASPECT_FIT)
        videoTrack?.let { bindTrack(view, it) }
    }

    fun detachRenderer() {
        runCatching { videoTrack?.removeSink(renderer) }
        runCatching { renderer?.release() }
        renderer = null
        rendererInited = false
    }

    private fun attachRemote(track: VideoTrack) {
        if (videoTrack === track) return
        videoTrack = track
        track.setEnabled(true)
        // 诊断：证明真的收到了远端视频轨
        com.stxdesk.remote.util.AppLog.i("VIDEO",
            "received remote video track: ${track.id()} "
                + "enabled=${track.enabled()} state=${track.state()}")
        com.stxdesk.remote.util.AppLog.i("VIDEO",
            "renderer attached=${renderer != null}")
        renderer?.let { bindTrack(it, track) }
        startStatsLoop()
    }

    private fun attachRemoteAudio(track: AudioTrack) {
        // WebRTC SDK 内部已经接到 AudioDeviceModule 上，不需要额外操作。
        audioTrack = track
        track.setEnabled(true)
        log("remote audio track attached")
    }

    private fun bindTrack(view: SurfaceViewRenderer, track: VideoTrack) {
        // ★ SurfaceViewRenderer 自己就是 VideoSink，直接把轨道挂上去。
        //   不要额外 addSink 一个转发器去拿分辨率：多个 sink 会对同一帧
        //   各自 release()，导致偶发 "Frame is not owned" 崩溃。
        //
        // ★★ 必须在主线程 init
        // ====================
        // `SurfaceViewRenderer.init()` 会创建 EGL context 并绑定
        // Surface。这些操作必须在有 Looper 的主线程做，否则：
        //   · EglBase 创建失败（某些机型直接抛）
        //   · 或创建成功但 SurfaceHolder 回调不在主线程，
        //     onFrame 永远不来
        //
        // 而 attachRemote 是从 WebRTC 的 signaling 线程回调的
        // （onAddTrack），不在主线程。
        //
        // 所以：init 投到主线程，addSink 也在主线程。
        // 用 post 而不是 runBlocking，避免死锁（主线程可能在等别的锁）。
        val doBind = Runnable {
            runCatching {
                if (!rendererInited) {
                    view.init(eglContext, null)
                    rendererInited = true
                    com.stxdesk.remote.util.AppLog.i("VIDEO",
                        "renderer init done (main thread)")
                }
                view.setScalingType(
                    RendererCommon.ScalingType.SCALE_ASPECT_FIT)
                track.addSink(view)
                com.stxdesk.remote.util.AppLog.i("VIDEO",
                    "addSink ok, view=${view.width}x${view.height} "
                        + "trackState=${track.state()}")
                log("renderer bound on main thread")
            }.onFailure {
                com.stxdesk.remote.util.AppLog.e("VIDEO",
                    "bind failed: ${it.javaClass.simpleName}: ${it.message}")
                log("renderer bind failed: ${it.message}")
            }
        }

        // 判断当前是否在主线程
        val onMain = android.os.Looper.myLooper() ==
            android.os.Looper.getMainLooper()
        if (onMain) {
            doBind.run()
        } else {
            view.post(doBind)
        }
    }

    // ------------------------------------------------------------ DataChannel
    private fun wireChannel(channel: DataChannel) {
        val label = channel.label()
        // ★ 同名通道只保留一条。双方都 createDataChannel 同名通道时会产生
        //   两条独立通道，ack 发到对端没监听的那条 → "点了没反应"。
        val existing = channels[label]
        if (existing != null &&
            existing.state() == DataChannel.State.OPEN &&
            channel.state() != DataChannel.State.OPEN
        ) {
            log("keep existing channel $label")
            return
        }
        channels[label] = channel
        log("channel registered: $label")

        channel.registerObserver(object : DataChannel.Observer {
            override fun onBufferedAmountChange(previousAmount: Long) {}

            override fun onStateChange() {
                log("dc $label -> ${channel.state()}")
                if (channel.state() == DataChannel.State.OPEN &&
                    label == DC_INPUT
                ) {
                    flushQueued()
                }
            }

            override fun onMessage(buffer: DataChannel.Buffer?) {
                buffer ?: return
                if (buffer.binary) {
                    if (label == DC_BULK) handleBinary(buffer)
                    return
                }
                val bytes = ByteArray(buffer.data.remaining())
                buffer.data.get(bytes)
                handleText(String(bytes, Charsets.UTF_8))
            }
        })
    }

    private fun handleText(text: String) {
        val obj = Dc.parse(text) ?: return
        when (obj.str("type")) {
            "hello" -> emit(parseHello(obj))
            "action_ack" -> emit(parseActionAck(obj))
            "setting_ack" -> emit(
                DcEvent.SettingAck(obj.str("key") ?: "", obj.str("value") ?: ""))
            "clipboard" -> emit(DcEvent.ClipboardText(obj.str("text") ?: ""))
            "file" -> handleFileJson(obj)
            "path" -> emit(
                DcEvent.Path(
                    path = obj.str("path") ?: "",
                    label = obj.str("label") ?: "",
                    localType = obj.str("localType") ?: "",
                    remoteType = obj.str("remoteType") ?: "",
                    elapsedMs = obj.str("elapsedMs")?.toFloatOrNull() ?: 0f,
                    reason = obj.str("reason") ?: "",
                ))
            "terminal" -> handleTerminalJson(obj)
            "quality_ack", "stats" -> Unit
            else -> emit(DcEvent.Unknown(text))
        }
    }

    private fun handleTerminalJson(obj: JsonObject) {
        when (obj.str("action")) {
            "result" -> emit(
                DcEvent.TerminalResult(
                    id = obj.str("id") ?: "",
                    ok = obj.bool("ok") ?: false,
                    stdout = obj.str("stdout") ?: "",
                    stderr = obj.str("stderr") ?: "",
                    exitCode = obj.str("exitCode")?.toIntOrNull() ?: -1,
                    ms = obj.str("ms")?.toIntOrNull() ?: 0,
                    cwd = obj.str("cwd") ?: "",
                    shell = obj.str("shell") ?: "",
                ))
            "shell_ack" -> emit(
                DcEvent.TerminalShellAck(obj.str("shell") ?: "cmd"))
            "error" -> emit(
                DcEvent.TerminalResult(
                    id = obj.str("id") ?: "",
                    ok = false,
                    stdout = "",
                    stderr = obj.str("message") ?: "error",
                    exitCode = -1,
                    ms = 0,
                ))
        }
    }

    private fun parseHello(obj: JsonObject): DcEvent.Hello {
        // Python 端发的是 "screen":[w,h] 与 "monitors":[{index,w,h,primary}]
        val scr = obj["screen"] as? JsonArray
        val sw = scr?.getOrNull(0)?.toString()?.toIntOrNull() ?: 0
        val sh = scr?.getOrNull(1)?.toString()?.toIntOrNull() ?: 0
        return DcEvent.Hello(
            screen = sw to sh,
            clipboard = obj.bool("clipboard") ?: true,
            monitors = parseMonitors(obj["monitors"]),
        )
    }

    private fun parseMonitors(el: kotlinx.serialization.json.JsonElement?)
            : List<MonitorInfo> {
        val arr = el as? JsonArray ?: return emptyList()
        return arr.mapNotNull { item ->
            val o = item as? JsonObject ?: return@mapNotNull null
            MonitorInfo(
                index = o.str("index")?.toIntOrNull() ?: 0,
                width = o.str("w")?.toIntOrNull()
                    ?: o.str("width")?.toIntOrNull() ?: 0,
                height = o.str("h")?.toIntOrNull()
                    ?: o.str("height")?.toIntOrNull() ?: 0,
                primary = o.bool("primary") ?: false,
            )
        }
    }

    private fun parseActionAck(obj: JsonObject): DcEvent.ActionAck {
        val extra = mutableMapOf<String, String>()
        obj["monitor"]?.let { extra["monitor"] = it.toString() }
        obj["monitors"]?.let { extra["monitors"] = it.toString() }
        obj["message"]?.let { extra["message"] = it.toString() }
        obj["mac"]?.let { extra["mac"] = it.toString() }
        return DcEvent.ActionAck(
            value = obj.str("value") ?: "",
            ok = obj.bool("ok") ?: false,
            message = obj.str("message") ?: "",
            extra = extra,
        )
    }

    private fun handleFileJson(obj: JsonObject) {
        when (obj.str("op")) {
            "list_result" -> emit(parseFileList(obj))
            "get_begin" -> {
                val h = obj.str("handle")?.toIntOrNull() ?: 0
                val nm = obj.str("name") ?: ""
                beginDownload(h, nm)
                emit(DcEvent.FileBegin(handle = h, name = nm,
                    size = obj.str("size")?.toLongOrNull() ?: 0L))
            }
            "put_ready" -> {
                // ★ 上传流程要拿到后端分配的 handle 才能发分片。
                //   先交给等待中的上传线程，再照常发事件（UI 可显示"开始"）。
                val h = obj.str("handle")?.toIntOrNull() ?: 0
                onUploadReady(h)
                emit(DcEvent.FileEnd(h, true, "ready"))
            }
            "get_end" -> {
                val h = obj.str("handle")?.toIntOrNull() ?: 0
                endDownload(h, true)
            }
            "put_done" -> emit(
                DcEvent.FileEnd(
                    obj.str("handle")?.toIntOrNull() ?: 0, true,
                    obj.str("path") ?: "done"))
            "error" -> emit(
                DcEvent.FileEnd(0, false, obj.str("error") ?: "error"))
            "cancelled" -> emit(
                DcEvent.FileEnd(
                    obj.str("handle")?.toIntOrNull() ?: 0, false, "cancelled"))
        }
    }

    private fun parseFileList(obj: JsonObject): DcEvent.FileList {
        val entries = mutableListOf<FileEntry>()
        (obj["entries"] as? JsonArray)?.forEach { item ->
            val o = item as? JsonObject ?: return@forEach
            entries.add(
                FileEntry(
                    name = o.str("name") ?: "",
                    isDir = o.bool("dir") ?: false,
                    size = o.str("size")?.toLongOrNull() ?: 0L,
                    mtime = o.str("mtime")?.toLongOrNull() ?: 0L,
                    ext = o.str("ext") ?: "",
                )
            )
        }
        val roots = mutableListOf<String>()
        (obj["roots"] as? JsonArray)?.forEach {
            roots.add(it.toString().trim('"'))
        }
        return DcEvent.FileList(
            path = obj.str("path") ?: "",
            parent = obj.str("parent") ?: "",
            entries = entries,
            roots = roots,
        )
    }

    private fun handleBinary(buffer: DataChannel.Buffer) {
        val bytes = ByteArray(buffer.data.remaining())
        buffer.data.get(bytes)
        if (bytes.size < 3 || bytes[0].toInt() != 0x01) return
        val handle = ((bytes[2].toInt() and 0xFF) shl 8) or
            (bytes[1].toInt() and 0xFF)
        val payload = bytes.copyOfRange(3, bytes.size)
        emit(DcEvent.FileChunk(handle, payload))
        fileSinks[handle]?.write(payload)
    }

    // ------------------------------------------------------------ 发送
    private fun emit(e: DcEvent) {
        _dcEvents.tryEmit(e)
    }

    private fun flushQueued() {
        val ch = channels[DC_INPUT] ?: return
        if (ch.state() != DataChannel.State.OPEN) return
        synchronized(queueLock) {
            while (queued.isNotEmpty()) {
                val msg = queued.removeFirst()
                if (!sendOn(ch, msg)) {
                    queued.addFirst(msg)
                    break
                }
            }
        }
    }

    private fun sendOn(ch: DataChannel, text: String): Boolean {
        val buf = DataChannel.Buffer(ByteBuffer.wrap(text.toByteArray()), false)
        return runCatching { ch.send(buf) }.getOrDefault(false)
    }

    /** 发一条到 input 通道。没开就排队，开了一次性刷出。 */
    fun sendInput(json: String): Boolean {
        val ch = channels[DC_INPUT]
        if (ch == null || ch.state() != DataChannel.State.OPEN) {
            synchronized(queueLock) {
                if (queued.size < 128) queued.addLast(json)
            }
            return false
        }
        return sendOn(ch, json)
    }

    fun sendBulk(json: String): Boolean {
        val ch = channels[DC_BULK] ?: return false
        if (ch.state() != DataChannel.State.OPEN) return false
        return sendOn(ch, json)
    }

    fun sendBulkBinary(data: ByteArray): Boolean {
        val ch = channels[DC_BULK] ?: return false
        if (ch.state() != DataChannel.State.OPEN) return false
        return runCatching {
            ch.send(DataChannel.Buffer(ByteBuffer.wrap(data), true))
        }.getOrDefault(false)
    }

    fun bulkBuffered(): Long =
        runCatching { channels[DC_BULK]?.bufferedAmount() ?: 0L }.getOrDefault(0L)

    fun sendCtrl(json: String): Boolean {
        val ch = channels[DC_CTRL] ?: return false
        if (ch.state() != DataChannel.State.OPEN) return false
        return sendOn(ch, json)
    }

    // ---- 便捷方法（全部走统一协议）
    fun sendMouse(
        x: Float, y: Float,
        action: String = Dc.A_MOVE,
        button: String = "left",
        coord: String = Dc.COORD_RATIO,
    ): Boolean = sendInput(Dc.mouse(x, y, action, button, coord))

    fun sendScroll(x: Float, y: Float, dy: Int): Boolean =
        sendInput(Dc.scroll(x, y, dy))

    fun sendKey(key: String): Boolean = sendInput(Dc.key(key))

    /**
     * 发送带按下/抬起状态的按键。
     *
     * ★ 为什么需要这个重载
     * ====================
     * 修饰键（Ctrl/Shift/Alt/Win）必须显式发 down 和 up，远端才能在
     * 按键期间维持修饰状态。早期只在组合键到来时整体发 `combo`，
     * 导致：
     *   · 用户按住 Ctrl 再滚动滚轮 → 远端不知道 Ctrl 是按下的
     *   · 按住 Shift 点选多个文件 → 变成普通点选
     *
     * 对标 RustDesk：它的 keyboard 模块对修饰键是独立的 down/up 事件。
     */
    fun sendKey(key: String, down: Boolean): Boolean =
        sendInput(Dc.key(key, if (down) Dc.A_DOWN else Dc.A_UP))

    fun sendCombo(vararg keys: String): Boolean =
        sendInput(Dc.combo(keys.toList()))

    fun sendText(text: String): Boolean = sendInput(Dc.text(text))

    fun sendSetting(key: String, value: Any): Boolean =
        sendInput(Dc.setting(key, value))

    fun sendAction(value: String, extra: Map<String, Any> = emptyMap()): Boolean =
        sendInput(Dc.action(value, extra))

    fun sendClipboard(text: String): Boolean = sendInput(Dc.clipboard(text))

    /**
     * 二进制鼠标帧（6 字节）。高频移动专用。
     *
     * 通道没开时**不排队** —— 排队 100 个过期的移动事件毫无意义，
     * 只会让连上瞬间爆发一堆陈旧坐标。直接丢弃。
     */
    fun sendMouseBinary(
        x: Float, y: Float,
        action: String = Dc.A_MOVE,
        button: String = "left",
        absolute: Boolean = false,
    ): Boolean {
        val ch = channels[DC_INPUT] ?: return false
        if (ch.state() != DataChannel.State.OPEN) return false
        val payload = Dc.mouseBinary(x, y, action, button, absolute)
        return runCatching {
            ch.send(DataChannel.Buffer(ByteBuffer.wrap(payload), true))
        }.getOrDefault(false)
    }

    fun sendTerminalExec(id: String, cmd: String, timeout: Int = 30): Boolean =
        sendInput(Dc.terminalExec(id, cmd, timeout))

    fun sendTerminalShell(value: String): Boolean =
        sendInput(Dc.terminalShell(value))

    fun sendQuality(fps: Int, maxWidth: Int, bitrateKbps: Int): Boolean =
        sendCtrl("""{"type":"quality","fps":$fps,"maxWidth":$maxWidth,"bitrateKbps":$bitrateKbps}""")


    // ------------------------------------------------------------ 文件上传
    /**
     * 上传文件到被控端。
     *
     * 协议（严格对齐 server-python/filetransfer.py）
     * ============================================
     *   控制帧（JSON → input 通道）：
     *     {"type":"file","op":"put_begin","path":"C:\\dir\\name","size":N}
     *        → 被控端回 {"op":"put_ready","handle":H}
     *     {"type":"file","op":"put_end","handle":H}
     *     {"type":"file","op":"cancel","handle":H}
     *
     *   数据分片（二进制 → bulk 通道）：
     *     [0]      MAGIC_FILE (0x01)
     *     [1..2]   handle (uint16 LE)
     *     [3..]    数据
     *
     * ★ handle 是 1+2 字节，不是 4 字节 int32 —— 这是读后端源码
     *   struct.unpack("<H", data[1:3]) 确认的。写错会被后端直接丢弃
     *   （handle 解析错 → sess is None → return），表现为"传完没反应"。
     *
     * ★ path 必须是**完整路径**（后端用 _safe_path 做越权校验），
     *   所以远端目录 + 文件名在这里拼好再发。
     *
     * 背压：bulk 的 bufferedAmount > 1MB 就等。
     * 不等待会撑爆 SCTP 发送缓冲，连带键鼠通道一起卡住。
     *
     * @return 是否成功（调用方在 IO 线程里跑）
     */
    fun uploadFile(
        input: java.io.InputStream,
        name: String,
        sizeHint: Long,
        remoteDir: String,
    ): Boolean {
        val ctrl = channels[DC_INPUT]
        val bulk = channels[DC_BULK]
        if (ctrl == null || bulk == null) {
            log("upload: channels not ready")
            return false
        }

        // ---- 拼完整路径（Windows 分隔符）
        val dir = remoteDir.trim().ifBlank {
            // 没指定目录 → 用被控端桌面
            System.getProperty("user.home") ?: "C:\\"
        }
        val sep = if (dir.endsWith("\\") || dir.endsWith("/")) "" else "\\"
        val fullPath = dir + sep + name

        // ---- 1) put_begin
        sendJson(DC_INPUT, org.json.JSONObject().apply {
            put("type", "file")
            put("op", "put_begin")
            put("path", fullPath)
            put("size", if (sizeHint > 0) sizeHint else 0)
        }.toString())

        // 等 put_ready 拿到后端分配的 handle（最多 5 秒）
        val handle = awaitUploadHandle(5_000)
        if (handle < 0) {
            log("upload: put_ready timeout for $fullPath")
            return false
        }
        log("upload: handle=$handle path=$fullPath")

        // ---- 2) 分片
        val CHUNK = 64 * 1024
        val buf = ByteArray(CHUNK)
        var total = 0L
        try {
            while (true) {
                val n = input.read(buf)
                if (n <= 0) break

                // 背压
                var waited = 0
                while (bulk.bufferedAmount() > 1024 * 1024L && waited < 500) {
                    Thread.sleep(10)
                    waited++
                }
                if (waited >= 500) {
                    log("upload: backpressure timeout at ${total}B")
                    cancelUpload(handle)
                    return false
                }

                // 3 字节头：magic + handle(uint16 LE)
                val frame = ByteArray(3 + n)
                frame[0] = MAGIC_FILE
                frame[1] = (handle and 0xFF).toByte()
                frame[2] = ((handle shr 8) and 0xFF).toByte()
                System.arraycopy(buf, 0, frame, 3, n)

                val ok = bulk.send(DataChannel.Buffer(
                    java.nio.ByteBuffer.wrap(frame), true))
                if (!ok) {
                    log("upload: send failed at ${total}B")
                    cancelUpload(handle)
                    return false
                }
                total += n
                uploadProgress = if (sizeHint > 0)
                    (total.toFloat() / sizeHint).coerceIn(0f, 1f) else 0f
            }
        } catch (e: Exception) {
            log("upload aborted: ${e.message}")
            cancelUpload(handle)
            return false
        } finally {
            runCatching { input.close() }
        }

        // ---- 3) put_end
        sendJson(DC_INPUT,
            """{"type":"file","op":"put_end","handle":$handle}""")
        uploadProgress = 0f
        log("upload done: $name ($total B)")
        return true
    }

    /** 等后端回 put_ready，拿到 handle。超时返回 -1。 */
    private fun awaitUploadHandle(timeoutMs: Long): Int {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            pendingUploadHandle?.let {
                pendingUploadHandle = null
                return it
            }
            Thread.sleep(20)
        }
        return -1
    }

    /** DcEvent.FileReady 里调用，把后端分配的 handle 交给上传线程。 */
    fun onUploadReady(handle: Int) {
        pendingUploadHandle = handle
    }

    @Volatile
    private var pendingUploadHandle: Int? = null

    private fun cancelUpload(handle: Int) {
        sendJson(DC_INPUT,
            """{"type":"file","op":"cancel","handle":$handle}""")
        uploadProgress = 0f
    }

    /** 上传进度 0~1（UI 轮询）。 */
    @Volatile
    var uploadProgress: Float = 0f
        private set

    /** 往指定通道发一段 JSON（binary=false）。 */
    private fun sendJson(label: String, json: String): Boolean {
        return try {
            channels[label]?.send(DataChannel.Buffer(
                java.nio.ByteBuffer.wrap(json.toByteArray()), false)) ?: false
        } catch (e: Exception) {
            log("sendJson($label) failed: ${e.message}")
            false
        }
    }



    // ---------------------------------------------------------- 文件下载
    /** 当前进行中的下载。 */
    private var downloadTarget: FileDownloadTarget? = null
    private var downloadSink: java.io.OutputStream? = null
    private var downloadHandle: Int = -1
    private var downloadName: String = ""

    /**
     * 请求下载远端文件。
     *
     * 协议（对齐 server-python/filetransfer.py）
     * ========================================
     *   {"type":"file","op":"get","path":"C:\\full\\path"}
     *     → {"op":"get_begin","handle":H,"name":..,"size":..}
     *     → 二进制分片（[magic 0x01][handle uint16][data]）走 bulk
     *     → {"op":"get_end","handle":H,...}
     */
    fun requestDownload(remotePath: String, target: FileDownloadTarget) {
        val ctrl = channels[DC_INPUT]
        if (ctrl == null) {
            log("download: input channel not ready")
            return
        }
        downloadTarget = target
        downloadName = target.name()
        sendJson(DC_INPUT, org.json.JSONObject().apply {
            put("type", "file")
            put("op", "get")
            put("path", remotePath)
        }.toString())
        log("download request: $remotePath")
    }

    /** get_begin 时由 handleFileJson 调用。 */
    private fun beginDownload(handle: Int, name: String) {
        downloadHandle = handle
        if (name.isNotBlank()) downloadName = name
        val out = downloadTarget?.open(downloadName)
        if (out == null) {
            log("download: cannot open output for $downloadName")
            sendJson(DC_INPUT,
                """{"type":"file","op":"cancel","handle":$handle}""")
            downloadTarget = null
            return
        }
        downloadSink = out
        log("download begin: $downloadName handle=$handle")
    }

    /** 分片写入（从 handleFileBinary 调用）。 */
    private fun writeDownloadChunk(handle: Int, data: ByteArray) {
        if (handle != downloadHandle) return
        try {
            downloadSink?.write(data)
            downloadSink?.flush()
        } catch (e: Exception) {
            log("download write failed: ${e.message}")
        }
    }

    /** get_end 时收尾。 */
    private fun endDownload(handle: Int, ok: Boolean) {
        if (handle != downloadHandle) return
        try {
            downloadSink?.close()
        } catch (_: Exception) {
        }
        downloadSink = null
        downloadHandle = -1
        downloadTarget = null
        if (ok) log("download done: $downloadName")
        else log("download aborted: $downloadName")
        emit(DcEvent.FileEnd(handle, ok,
            if (ok) downloadName else "download failed"))
    }

    val inputReady: Boolean
        get() = channels[DC_INPUT]?.state() == DataChannel.State.OPEN

    val bulkReady: Boolean
        get() = channels[DC_BULK]?.state() == DataChannel.State.OPEN

    // ------------------------------------------------------------ 文件落盘
    fun registerFileSink(handle: Int, path: java.io.File) {
        fileSinks.remove(handle)?.close()
        fileSinks[handle] = FileSink(path)
    }

    fun closeFileSink(handle: Int) {
        fileSinks.remove(handle)?.close()
    }

    class FileSink(private val path: java.io.File) {
        private val out = runCatching {
            path.parentFile?.mkdirs()
            java.io.BufferedOutputStream(
                java.io.FileOutputStream(path), 256 * 1024)
        }.getOrNull()

        var written = 0L
            private set

        fun write(data: ByteArray) {
            val o = out ?: return
            runCatching {
                o.write(data)
                written += data.size
            }
        }

        fun close() {
            runCatching {
                out?.flush()
                out?.close()
            }
        }
    }

    // ------------------------------------------------------------ 统计
    private fun startStatsLoop() {
        if (!statsRunning.compareAndSet(false, true)) return
        statsJob?.cancel()
        statsJob = scope.launch(Dispatchers.Default) {
            while (isActive && statsRunning.get()) {
                drainStats()
                delay(2000)
            }
        }
    }

    /**
     * 拉一次 getStats 并挑出 UI 需要的数字。
     *
     * 这是**控制端**视角：收到多少、丢多少、RTT 多少。
     * 被控端经信令推过来的是发送端视角（发了多少、编码多大），
     * 两边对得上说明链路正常，对不上就是有丢包或编码跟不上。
     */
    fun drainStats() {
        val conn = pc ?: return
        conn.getStats { report ->
            var bytes = 0L
            var fps = 0.0
            var lost = 0L
            var jitterMs = 0.0
            var w = 0
            var h = 0
            var framesDecoded = 0L
            var rttMs = -1.0

            report.statsMap.values.forEach { st ->
                when (st.members["type"]?.toString()) {
                    "inbound-rtp" -> {
                        val kind = st.members["kind"]?.toString()
                            ?: st.members["mediaType"]?.toString()
                        if (kind != "video") return@forEach
                        bytes = st.long("bytesReceived")
                        framesDecoded = st.long("framesDecoded")
                        fps = st.dbl("framesPerSecond")
                        lost = st.long("packetsLost")
                        jitterMs = st.dbl("jitter") * 1000.0
                        w = st.long("frameWidth").toInt()
                        h = st.long("frameHeight").toInt()
                    }

                    "candidate-pair" -> {
                        val state = st.members["state"]?.toString()
                        if (state == "SUCCEEDED" || state == "succeeded") {
                            val v = st.dbl("currentRoundTripTime")
                            if (v > 0) rttMs = v * 1000.0
                        }
                    }
                }
            }

            if (w > 0 && h > 0) _remoteSize.value = w to h

            val now = System.currentTimeMillis()
            val dt = if (lastTs > 0) (now - lastTs).coerceAtLeast(1) else 0
            val bitrateKbps = if (dt > 0 && lastBytes > 0 && bytes > lastBytes) {
                (bytes - lastBytes) * 8.0 / dt
            } else {
                0.0
            }
            lastBytes = bytes
            lastTs = now

            val cur = _stats.value
            _stats.value = cur.copy(
                state = runCatching { conn.connectionState().name }
                    .getOrDefault(cur.state),
                iceState = runCatching { conn.iceConnectionState().name }
                    .getOrDefault(cur.iceState),
                bitrateKbps = if (bitrateKbps > 0) bitrateKbps else cur.bitrateKbps,
                fps = fps,
                rttMs = if (rttMs >= 0) rttMs else cur.rttMs,
                jitterMs = jitterMs,
                packetsLost = lost,
                framesSent = framesDecoded,
                resolution = if (w > 0 && h > 0) listOf(w, h) else cur.resolution,
                path = if (rttMs >= 0) "p2p" else cur.path,
            )
        }
    }

    private fun org.webrtc.RTCStats.long(key: String): Long =
        when (val v = members[key]) {
            is Number -> v.toLong()
            is String -> v.toLongOrNull() ?: 0L
            else -> 0L
        }

    private fun org.webrtc.RTCStats.dbl(key: String): Double =
        when (val v = members[key]) {
            is Number -> v.toDouble()
            is String -> v.toDoubleOrNull() ?: 0.0
            else -> 0.0
        }

    // ------------------------------------------------------------ 收尾
    fun closePeer() {
        statsRunning.set(false)
        statsJob?.cancel()
        statsJob = null
        synchronized(queueLock) { queued.clear() }
        pendingIce.clear()
        remoteDescSet = false
        offerSent = false
        lastBytes = 0
        lastTs = 0
        fileSinks.values.forEach { it.close() }
        fileSinks.clear()
        channels.values.forEach { runCatching { it.close() } }
        channels.clear()

        // ★ 先把 sink 从轨道上摘掉，再 dispose
        //
        // 直接 dispose 轨道时 SurfaceViewRenderer 内部可能还在
        // 等一个未到达的帧，SDK 会打 "Sink not registered" 或崩。
        runCatching { videoTrack?.removeSink(renderer) }
        runCatching { videoTrack?.dispose() }
        videoTrack = null
        audioTrack = null

        // ★★ 关键：重置 rendererInited
        //
        // 这是黑屏的直接原因。
        //
        // closePeer 把 videoTrack 置 null，但 rendererInited 还是 true。
        // 下次重连时 bindTrack 看到 rendererInited==true 就跳过
        // view.init()，可 SurfaceViewRenderer 的 EGL 状态已经在
        // detachRenderer/角度变化/Activity 重建时被释放了。
        //
        // 结果：addSink 成功、onFrame 不来、画面全黑、无任何错误日志。
        //
        // 正确做法：每次 closePeer 都把 init 状态清掉，
        // 下次绑定时重新 init。
        rendererInited = false

        runCatching {
            pc?.close()
            pc?.dispose()
        }
        pc = null
        setState(LinkState.CLOSED)
    }

    fun release() {
        closePeer()
        runCatching { factory?.dispose() }
        factory = null
        runCatching { eglBase.release() }
    }

    // ------------------------------------------------------------ 内部
    private fun setState(s: LinkState) {
        if (_state.value != s) {
            _state.value = s
            log("state -> $s")
        }
    }

    private fun log(msg: String) {
        Log.i(TAG, msg)
        // 同时写进应用内日志 —— 用户反馈"点连接闪退"时，
        // 这段是唯一能还原现场的东西（没有 adb 也能截图发过来）
        com.stxdesk.remote.util.AppLog.i("RTC", msg)
        onLog(msg)
    }

    /** SdpObserver 的简化基类：只覆写关心的回调。 */
    open class SimpleSdpObserver : SdpObserver {
        override fun onCreateSuccess(desc: SessionDescription?) {}
        override fun onSetSuccess() {}
        override fun onCreateFailure(error: String?) {}
        override fun onSetFailure(error: String?) {}
    }
}

// ---- JsonObject 小扩展
private fun JsonObject.str(key: String): String? =
    (this[key] as? kotlinx.serialization.json.JsonPrimitive)?.contentOrNull

private fun JsonObject.bool(key: String): Boolean? =
    str(key)?.let { it == "true" || it == "1" }

/**
 * 下载目标抽象。
 *
 * 为什么用接口而不是直接传 File
 * ============================
 * Android 10+ 推荐写 MediaStore（用户能在下载目录看到，
 * 且不需要存储权限）；Android 9 及以下只能写文件系统。
 * 两者的句柄类型完全不同（Uri vs File）。
 * 用接口把"打开可写流"这件事交给 UI 层决定，WebRtcManager
 * 只管把分片写进去。
 */
interface FileDownloadTarget {
    /** 文件名（被控端给的名字）。 */
    fun name(): String

    /** 打开可写流。返回 null 表示无法创建（权限/空间问题）。 */
    fun open(name: String): java.io.OutputStream?
}

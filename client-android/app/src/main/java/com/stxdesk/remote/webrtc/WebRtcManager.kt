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
        val constraints = MediaConstraints().apply {
            mandatory.add(
                MediaConstraints.KeyValuePair("OfferToReceiveVideo", "true"))
            mandatory.add(
                MediaConstraints.KeyValuePair("OfferToReceiveAudio", "true"))
        }
        conn.createOffer(object : SimpleSdpObserver() {
            override fun onCreateSuccess(desc: SessionDescription?) {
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
        //   不要再额外 addSink 一个转发器去拿分辨率：多个 sink 会对同一帧
        //   各自 release()，导致偶发 "Frame is not owned" 崩溃。
        //   分辨率从 getStats 的 inbound-rtp frameWidth/frameHeight 取。
        runCatching {
            if (!rendererInited) {
                view.init(eglContext, null)
                rendererInited = true
            }
            view.setScalingType(RendererCommon.ScalingType.SCALE_ASPECT_FIT)
            track.addSink(view)
            log("renderer bound")
        }.onFailure { log("renderer bind failed: ${it.message}") }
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
            "get_begin" -> emit(
                DcEvent.FileBegin(
                    handle = obj.str("handle")?.toIntOrNull() ?: 0,
                    name = obj.str("name") ?: "",
                    size = obj.str("size")?.toLongOrNull() ?: 0L,
                ))
            "put_ready" -> emit(
                DcEvent.FileEnd(
                    obj.str("handle")?.toIntOrNull() ?: 0, true, "ready"))
            "get_end", "put_done" -> emit(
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
        runCatching { videoTrack?.dispose() }
        videoTrack = null
        audioTrack = null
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

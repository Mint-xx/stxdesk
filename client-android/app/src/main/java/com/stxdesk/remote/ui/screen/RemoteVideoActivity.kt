package com.stxdesk.remote.ui.screen

import android.annotation.SuppressLint
import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ActivityInfo
import android.graphics.Color as AColor
import android.os.Build
import android.os.Bundle
import android.util.Log
import android.view.MotionEvent
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import com.stxdesk.remote.data.Dc
import com.stxdesk.remote.audio.Talkback
import com.stxdesk.remote.audio.VoiceLevelMeter
import com.stxdesk.remote.capture.ScreenCapture
import com.stxdesk.remote.data.DeviceStore
import com.stxdesk.remote.data.IceServer
import com.stxdesk.remote.data.SettingsStore
import com.stxdesk.remote.data.StatsData
import com.stxdesk.remote.data.Target
import com.stxdesk.remote.input.EdgeGuard
import com.stxdesk.remote.input.GestureConfig
import com.stxdesk.remote.input.HardwareKeyMapper
import com.stxdesk.remote.input.VolumeKeys
import com.stxdesk.remote.signaling.SignalEvent
import com.stxdesk.remote.signaling.SignalingClient
import com.stxdesk.remote.ui.panel.DeviceListPanel
import com.stxdesk.remote.ui.panel.FileBrowserPanel
import com.stxdesk.remote.ui.panel.FloatingRemotePanel
import com.stxdesk.remote.ui.panel.ToolPanel
import com.stxdesk.remote.ui.panel.TalkButton
import com.stxdesk.remote.ui.panel.RecordingBadge
import com.stxdesk.remote.ui.panel.LayoutButton
import com.stxdesk.remote.ui.panel.LayoutModel
import com.stxdesk.remote.ui.panel.MonitorPanel
import com.stxdesk.remote.ui.panel.PowerPanel
import com.stxdesk.remote.ui.panel.TermLine
import com.stxdesk.remote.ui.panel.TerminalPanel
import com.stxdesk.remote.ui.panel.defaultLayout
import com.stxdesk.remote.ui.theme.Pal
import com.stxdesk.remote.ui.theme.StxDeskTheme
import com.stxdesk.remote.ui.widget.LoadingOverlay
import com.stxdesk.remote.ui.widget.ReconnectOverlay
import com.stxdesk.remote.webrtc.DcEvent
import com.stxdesk.remote.webrtc.FileEntry
import com.stxdesk.remote.webrtc.LinkState
import com.stxdesk.remote.webrtc.MonitorInfo
import com.stxdesk.remote.webrtc.ScreenKeepAliveService
import com.stxdesk.remote.webrtc.WebRtcManager
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject
import org.webrtc.SurfaceViewRenderer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Build
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.Monitor
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.PowerSettingsNew
import androidx.compose.material.icons.filled.Terminal
import androidx.compose.material3.Icon
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.material.icons.filled.PictureInPictureAlt
import android.net.Uri
import kotlinx.coroutines.withContext
import com.stxdesk.remote.ui.panel.humanSize
import com.stxdesk.remote.webrtc.FileDownloadTarget
import com.stxdesk.remote.util.AppLog

private const val TAG = "RemoteVideo"

/**
 * 全屏远控界面（全功能版）。
 *
 * 层次（从下到上）：
 *   1. SurfaceViewRenderer —— 硬件解码渲染视频 + 触摸接管
 *   2. 顶部状态条 —— P2P/中继 路径 / 码率 / 延迟 / 帧率（可收起）
 *   3. 底部悬浮遥控器 —— 由 layout.json 驱动
 *   4. 右侧浮标 —— 电源 / 显示器 / 文件 / 终端 / 遥控器开关
 *   5. 遮罩层 —— 连接中 / 断线重连
 *
 * 手势分工：
 *   · 单指点按         左键单击
 *   · 单指拖动         移动（33ms 节流 ≈ 30Hz）
 *   · 双指上下滑       滚轮（可在设置里关）
 *   · 三指轻触         呼出软键盘
 *   · 四指轻触         退出会话
 *   · 长按 520ms       右键
 *   · 音量键           远端音量（开音频传输时）
 *   · 边缘 10dp        防误触，不响应点击
 */
class RemoteVideoActivity : ComponentActivity() {

    companion object {
        private const val E_HOST = "host"
        private const val E_PORT = "port"
        private const val E_TLS = "tls"
        private const val E_DEVICE = "deviceId"
        private const val E_PIN = "pin"

        // 面板互斥编号
        private const val PanelPower = 1
        private const val PanelMonitor = 2
        private const val PanelTerminal = 3
        private const val PanelTools = 4

        fun intent(ctx: Context, target: Target): Intent =
            Intent(ctx, RemoteVideoActivity::class.java).apply {
                putExtra(E_HOST, target.host)
                putExtra(E_PORT, target.port)
                putExtra(E_TLS, target.tls)
                putExtra(E_DEVICE, target.deviceId)
                putExtra(E_PIN, target.pin)
            }
    }

    private lateinit var scope: CoroutineScope
    private lateinit var store: SettingsStore
    private lateinit var devices: DeviceStore
    private var signaling: SignalingClient? = null
    private var rtc: WebRtcManager? = null
    private var eventJob: Job? = null
    private var dcJob: Job? = null
    private var keyMapper: HardwareKeyMapper? = null

    // ---- UI 状态
    private var linkState by mutableStateOf(LinkState.IDLE)

    /** 主题模式与强调色 */
    private var themeMode by mutableStateOf("dark")
    private var accentColor by mutableStateOf(0)
    private var stats by mutableStateOf(StatsData())
    private var remoteSize by mutableStateOf(1920 to 1080)
    private var lastLog by mutableStateOf("")
    private var errorText by mutableStateOf("")
    private var layout by mutableStateOf<LayoutModel?>(null)
    private var isDirectLan by mutableStateOf(false)
    private var pathLabel by mutableStateOf("")
    private var showTopBar by mutableStateOf(true)
    private var showPanel by mutableStateOf(true)
    private var showPowerPanel by mutableStateOf(false)
    private var showMonitorPanel by mutableStateOf(false)
    private var showFilePanel by mutableStateOf(false)
    private var showTerminal by mutableStateOf(false)
    private var showDevices by mutableStateOf(false)
    private var blackScreenOn by mutableStateOf(false)
    private var inputLocked by mutableStateOf(false)
    private var monitors by mutableStateOf<List<Pair<Int, String>>>(emptyList())
    private var currentMonitor by mutableStateOf(0)
    private var remoteAudioOn by mutableStateOf(false)

    // ---- 工具面板（截屏/录屏/静音/沉浸式/无损）
    private var showToolPanel by mutableStateOf(false)
    private var isRecording by mutableStateOf(false)
    private var recElapsed by mutableStateOf(0L)
    private var mutedRemote by mutableStateOf(false)
    private var immersiveMode by mutableStateOf(true)
    private var lossless by mutableStateOf(false)
    private var toastText by mutableStateOf("")
    private var talkActive by mutableStateOf(false)
    private var talkLevel by mutableStateOf(0f)
    /** 相对模式下的鼠标位移倍率（1.0 = 1:1）。 */
    private var mouseSensitivity by mutableStateOf(1.0f)

    private var screenshot: ScreenCapture? = null

    // ---- 下载目标（等待 FileEnd 时用来收尾）
    private var lastDownloadUri: android.net.Uri? = null
    private var lastDownloadFile: java.io.File? = null
    private var recorder: ScreenCapture.Recorder? = null
    private var voiceMeter: VoiceLevelMeter? = null
    private var recTicker: Job? = null
    /** 是否在画中画模式（PiP 里不显示任何悬浮 UI）。 */
    private var inPip by mutableStateOf(false)

    /** 选文件上传（系统文件选择器，走 SAF，无需存储权限）。 */
    private val uploadLauncher = registerForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts
            .OpenDocument()
    ) { uri ->
        if (uri != null) startUpload(uri)
    }

    // ---- 文件面板
    private var filePath by mutableStateOf("")
    private var fileEntries by mutableStateOf<List<FileEntry>>(emptyList())
    private var fileRoots by mutableStateOf<List<String>>(emptyList())

    // ---- 终端
    private var termLines by mutableStateOf<List<TermLine>>(emptyList())
    private var termBusy by mutableStateOf(false)
    private var termShell by mutableStateOf("cmd")
    private var termCwd by mutableStateOf("")
    private var termSeq by mutableStateOf(0)

    // ---- 设备列表
    private var deviceList by mutableStateOf<List<com.stxdesk.remote.data.DeviceRecord>>(emptyList())

    private var renderer: SurfaceViewRenderer? = null
    private var videoAspect by mutableStateOf(16f / 9f)
    private var target: Target? = null

    private var pendingMouseMode: String = Dc.COORD_RATIO
    private var pendingVideoPref: String = "balance"

    // ---- 手势 / 防误触
    private var gesture by mutableStateOf(GestureConfig.DEFAULT)
    private val edgeGuard = EdgeGuard(
        edgeDp = GestureConfig.DEFAULT.edgeDp,
        density = 1f,
    )

    private val clipboard by lazy {
        getSystemService(Context.CLIPBOARD_SERVICE)
            as android.content.ClipboardManager
    }
    private var lastClipText: String = ""

    private val disconnectReceiver = object : BroadcastReceiver() {
        override fun onReceive(c: Context?, i: Intent?) {
            if (i?.action == ScreenKeepAliveService.ACTION_DISCONNECT) {
                finishSession()
            }
        }
    }

    // ------------------------------------------------------------ 生命周期
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // 全局崩溃兜底：任何初始化异常都记日志 + 友好提示，
        // 不要直接闪退（用户看不到任何信息，无法反馈）
        Thread.setDefaultUncaughtExceptionHandler { _, e ->
            try {
                AppLog.e("CRASH", "uncaught: ${e.javaClass.simpleName}: " +
                    "${e.message}\n${e.stackTraceToString().take(2000)}")
            } catch (_: Throwable) {
            }
        }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (Build.VERSION.SDK_INT >= 28) {
            window.attributes.layoutInDisplayCutoutMode =
                WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
        }

        scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
        store = SettingsStore(applicationContext)
        devices = DeviceStore.get(applicationContext)

        val t = Target(
            host = intent.getStringExtra(E_HOST) ?: "",
            port = intent.getIntExtra(E_PORT, 443),
            tls = intent.getBooleanExtra(E_TLS, true),
            deviceId = intent.getStringExtra(E_DEVICE) ?: "",
            pin = intent.getStringExtra(E_PIN) ?: "",
        )
        if (t.host.isBlank() && t.deviceId.isBlank()) {
            finish()
            return
        }
        target = t
        edgeGuard.enabled = gesture.edgeGuard

        signaling = SignalingClient(scope)
        rtc = WebRtcManager(
            context = applicationContext,
            scope = scope,
            onLocalSdp = { type, sdp -> signaling?.sendSignal(type, sdp) },
            onLocalIce = { c, mid, ml -> signaling?.sendIce(c, mid, ml) },
            onLog = { lastLog = it },
        )
        keyMapper = HardwareKeyMapper(rtc = { rtc }, onLog = { lastLog = it })

        observeFlows()
        loadSettings()
        connect()

        onBackPressedDispatcher.addCallback(
            this,
            object : OnBackPressedCallback(true) {
                override fun handleOnBackPressed() {
                    if (showPowerPanel || showMonitorPanel || showFilePanel ||
                        showTerminal || showDevices
                    ) {
                        showPowerPanel = false
                        showMonitorPanel = false
                        showFilePanel = false
                        showTerminal = false
                        showDevices = false
                    } else {
                        finishSession()
                    }
                }
            },
        )

        runCatching {
            registerReceiver(
                disconnectReceiver,
                IntentFilter(ScreenKeepAliveService.ACTION_DISCONNECT),
                if (Build.VERSION.SDK_INT >= 33) {
                    Context.RECEIVER_NOT_EXPORTED
                } else {
                    0
                },
            )
        }

        setContent {
            StxDeskTheme(mode = themeMode, accent = accentColor) { BuildUi() }
        }
    }

    private fun observeFlows() {
        rtc?.state?.let { f ->
            scope.launch { f.collect { linkState = it } }
        }
        rtc?.stats?.let { f ->
            scope.launch { f.collect { stats = it } }
        }
        rtc?.remoteSize?.let { f ->
            scope.launch {
                f.collect { pair ->
                    val w = pair.first
                    val h = pair.second
                    if (w > 0 && h > 0) {
                        remoteSize = w to h
                        videoAspect = w.toFloat() / h.toFloat()
                    }
                }
            }
        }
        dcJob = scope.launch {
            rtc?.dcEvents?.collect { ev -> handleDcEvent(ev) }
        }
        eventJob = scope.launch {
            signaling?.events?.collect { ev -> handleSignal(ev) }
        }
    }

    private fun loadSettings() {
        scope.launch {
            val s = runCatching { store.snapshot() }.getOrNull()
            if (s != null) {
                themeMode = s.theme
                accentColor = s.accentColor
                applyOrientation(s.orientation)
                pendingMouseMode = s.mouseMode
                pendingVideoPref = s.videoPref
                remoteAudioOn = s.audioOn
                // ---- 工具类设置
                mutedRemote = s.muteRemoteAudio
                lossless = s.lanLossless
                mouseSensitivity = s.mouseSensitivity
                // 沉浸式要在 setContent 之后才能调，post 一下
                window.decorView.post { applyImmersive(s.immersive) }
            }
            // DataStore 里的手势配置
            val g = runCatching { store.gestureConfig() }.getOrNull()
            if (g != null) {
                gesture = g
                edgeGuard.enabled = g.edgeGuard
            }
            edgeGuard.let {
                // density 要等 resources 就绪
                val d = resources.displayMetrics.density
                @Suppress("UNUSED_EXPRESSION")
                d
            }
        }
    }

    /**
     * 应用屏幕方向三态。
     *
     * auto      → SCREEN_ORIENTATION_FULL_SENSOR（横竖都跟随，含反向）
     * landscape → SENSOR_LANDSCAPE（锁横屏，但仍支持左右翻转）
     * portrait  → SENSOR_PORTRAIT（锁竖屏，支持上下翻转）
     *
     * ★ 不用 USER_LANDSCAPE / USER_PORTRAIT：
     *   那两个在部分 ROM 上不响应设备翻转，
     *   用户把手机转过来画面不跟着转，体验很差。
     */
    private fun applyOrientation(mode: String) {
        requestedOrientation = when (mode) {
            "landscape" -> ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
            "portrait" -> ActivityInfo.SCREEN_ORIENTATION_SENSOR_PORTRAIT
            else -> ActivityInfo.SCREEN_ORIENTATION_FULL_SENSOR
        }
    }

    private fun connect() {
        val t = target ?: return
        try {
            signaling?.connect(
                t,
                clientName = "${Build.MANUFACTURER} ${Build.MODEL}"
                    .trim(),
            )
        } catch (e: Exception) {
            // WiFi 未开、URI 非法、OkHttp 初始化失败等
            AppLog.e("CONNECT", "connect failed: ${e.message}")
            errorText = "无法连接：${e.message ?: e.javaClass.simpleName}"
            linkState = LinkState.FAILED
        }
    }

    // ------------------------------------------------------------ 信令
    private fun handleSignal(ev: SignalEvent) {
        when (ev) {
            is SignalEvent.WelcomeEvent -> {
                // ★ 整个分支包 try/catch
                //
                // 用户反馈"点连接后在连接中动画处闪退"。
                // 真因是 Manifest 缺 RECORD_AUDIO，Talkback 创建音频轨
                // 抛 SecurityException，而这里没有兜底 → 直接崩。
                //
                // 权限已补（见 AndroidManifest），但任何一步失败都不该
                // 让整个应用挂掉：音频挂了也要能看画面。
                try {
                val w = ev.welcome.screen
                if (w.w > 0 && w.h > 0) {
                    remoteSize = w.w to w.h
                    videoAspect = w.w.toFloat() / w.h.toFloat()
                }
                val servers = if (ev.welcome.iceServers.isEmpty()) {
                    listOf(
                        IceServer(
                            urls = listOf(
                                "stun:stun.l.google.com:19302",
                                "stun:stun.cloudflare.com:3478",
                            ),
                        ),
                    )
                } else {
                    ev.welcome.iceServers
                }
                isDirectLan = isPrivateIp(target?.host ?: "")
                rtc?.start(
                    iceServers = servers,
                    relayPolicy = ev.welcome.relayPolicy,
                    wantAudio = true,
                )
                val who = ev.welcome.deviceName.ifBlank { ev.welcome.deviceId }
                // 通知权限未授予时 startForegroundService 会抛
                // ForegroundServiceStartNotAllowedException / SecurityException，
                // 单个 try 包住，失败只是没有通知栏，不该崩
                try {
                    ScreenKeepAliveService.start(this, "正在连接 $who")
                } catch (e: Exception) {
                    Log.w(TAG, "keepalive start failed: ${e.message}")
                }
                } catch (e: Exception) {
                    // 整个 welcome 处理失败 → 回到失败态，给用户可读提示
                    Log.e(TAG, "welcome handling failed", e)
                    errorText = "连接初始化失败：${e.message ?: e.javaClass.simpleName}"
                    linkState = LinkState.FAILED
                }
            }

            is SignalEvent.RemoteSdp -> rtc?.onRemoteSdp(ev.sdpType, ev.sdp)

            is SignalEvent.RemoteIce ->
                rtc?.addRemoteIce(ev.candidate, ev.sdpMid, ev.sdpMLineIndex)

            is SignalEvent.Peer -> Log.i(TAG, "peer ${ev.state} ${ev.name}")

            is SignalEvent.PeerState -> {
                Log.i(TAG, "peer-state ${ev.state}")
                if (ev.pathLabel.isNotBlank()) pathLabel = ev.pathLabel
            }

            is SignalEvent.Stats -> Unit

            is SignalEvent.Path -> {
                pathLabel = ev.label
                Log.i(TAG, "path=${ev.path} (${ev.localType}/${ev.remoteType})")
            }

            is SignalEvent.Err -> {
                errorText = "${ev.code}：${ev.message}"
                Log.w(TAG, "signal error ${ev.code} ${ev.message}")
            }

            SignalEvent.Closed -> {
                if (linkState != LinkState.FAILED) {
                    linkState = LinkState.CLOSED
                }
            }

            SignalEvent.Open -> Unit
        }
    }

    private fun isPrivateIp(ip: String): Boolean {
        if (ip.isBlank()) return false
        val p = ip.split(".")
        if (p.size != 4) return false
        val a = p[0].toIntOrNull() ?: return false
        val b = p[1].toIntOrNull() ?: return false
        return a == 10 || (a == 172 && b in 16..31) || (a == 192 && b == 168)
    }

    // ------------------------------------------------------------ DataChannel
    private fun handleDcEvent(ev: DcEvent) {
        when (ev) {
            is DcEvent.Hello -> {
                if (ev.monitors.isNotEmpty()) applyMonitorList(ev.monitors)
                rtc?.sendSetting(Dc.S_MOUSE_MODE, pendingMouseMode)
                rtc?.sendSetting(Dc.S_VIDEO_PREF, pendingVideoPref)
                Dc.VIDEO_PREFS[pendingVideoPref]?.let { pref ->
                    rtc?.sendQuality(pref.first, pref.second, pref.third)
                }
                ScreenKeepAliveService.update(this, "远程会话已建立")
                // 记一次设备
                scope.launch {
                    val t = target ?: return@launch
                    if (t.deviceId.isNotBlank()) {
                        devices.touch(t.deviceId, t.host, t.port, t.tls)
                    }
                }
            }

            is DcEvent.ClipboardText -> {
                scope.launch {
                    val s = runCatching { store.snapshot() }.getOrNull()
                    if (s == null || s.clipboardSync) applyClipboard(ev.text)
                }
            }

            is DcEvent.MonitorList -> applyMonitorList(ev.monitors)

            is DcEvent.Path -> {
                // DataChannel 上也会推路径结论（信令断了但通道还在时用）
                if (ev.label.isNotBlank()) pathLabel = ev.label
            }

            is DcEvent.TerminalResult -> {
                termBusy = false
                termCwd = ev.cwd.ifBlank { termCwd }
                val out = mutableListOf<TermLine>()
                if (ev.stdout.isNotBlank()) {
                    ev.stdout.trimEnd().split("\n").take(400).forEach {
                        out.add(TermLine(it, TermLine.Kind.OUTPUT))
                    }
                }
                if (ev.stderr.isNotBlank()) {
                    ev.stderr.trimEnd().split("\n").take(200).forEach {
                        out.add(TermLine(it, TermLine.Kind.ERROR))
                    }
                }
                out.add(TermLine(
                    "→ 退出码 ${ev.exitCode} · ${ev.ms}ms",
                    TermLine.Kind.INFO))
                termLines = (termLines + out).takeLast(1200)
            }

            is DcEvent.TerminalShellAck -> {
                termShell = ev.shell
                termLines = (termLines + TermLine(
                    "已切换到 ${ev.shell}", TermLine.Kind.INFO)).takeLast(1200)
            }

            is DcEvent.ActionAck -> {
                val verdict = if (ev.ok) "成功" else ev.message
                lastLog = "${ev.value}：$verdict"
                when (ev.value) {
                    Dc.ACT_BLACK_SCREEN -> blackScreenOn = true
                    Dc.ACT_BLACK_SCREEN_OFF -> blackScreenOn = false
                    Dc.ACT_LOCK_INPUT -> inputLocked = true
                    Dc.ACT_UNLOCK_INPUT -> inputLocked = false
                    Dc.ACT_SWITCH_MONITOR -> {
                        val raw = ev.extra["monitor"] ?: ""
                        Regex("\"index\"\\s*:\\s*(\\d+)").find(raw)?.let { m ->
                            currentMonitor = m.groupValues[1].toIntOrNull() ?: 0
                        }
                    }
                }
            }

            is DcEvent.FileList -> {
                filePath = ev.path
                fileEntries = ev.entries
                fileRoots = ev.roots
                showFilePanel = true
            }

            is DcEvent.SettingAck,
            is DcEvent.FileChunk,
            -> Unit

            // 下载收尾：get_end 时把 MediaStore 的 IS_PENDING 归零，
            // 让文件管理器能看到
            is DcEvent.FileEnd -> {
                finishDownload(ev.ok, ev.message)
            }

            is DcEvent.FileBegin -> {
                lastLog = "开始接收 ${ev.name}"
            }

            is DcEvent.Unknown -> Log.d(TAG, "dc unknown: ${ev.raw.take(80)}")
        }
    }

    private fun applyMonitorList(list: List<MonitorInfo>) {
        monitors = list.map { m ->
            val tag = if (m.primary) " 主" else ""
            m.index to "${m.width}×${m.height}$tag"
        }
        list.firstOrNull { it.primary }?.let { currentMonitor = it.index }
    }

    // ------------------------------------------------------------ 终端
    private fun runTerminal(cmd: String) {
        val m = rtc ?: return
        if (!m.inputReady) {
            lastLog = "通道未就绪"
            return
        }
        termSeq += 1
        val id = "c$termSeq"
        termLines = (termLines + TermLine(cmd, TermLine.Kind.INPUT)).takeLast(1200)
        termBusy = true
        m.sendInput(
            JSONObject().apply {
                put("type", "terminal")
                put("action", "exec")
                put("id", id)
                put("cmd", cmd)
                put("timeout", 30)
            }.toString(),
        )
    }

    private fun switchShell(value: String) {
        rtc?.sendInput(
            JSONObject().apply {
                put("type", "terminal")
                put("action", "shell")
                put("value", value)
            }.toString(),
        )
    }

    // ------------------------------------------------------------ 剪贴板
    private fun applyClipboard(text: String) {
        if (text.isBlank() || text == lastClipText) return
        lastClipText = text
        runCatching {
            clipboard.setPrimaryClip(
                android.content.ClipData.newPlainText("stxdesk", text),
            )
            lastLog = "剪贴板已同步（${text.length} 字符）"
        }
    }

    private fun pushLocalClipboard() {
        val m = rtc ?: return
        if (!m.inputReady) return
        runCatching {
            val clip = clipboard.primaryClip ?: return
            val text = clip.getItemAt(0).coerceToText(this)?.toString() ?: return
            if (text.isBlank() || text == lastClipText) return
            lastClipText = text
            m.sendClipboard(text)
        }
    }

    // ------------------------------------------------------------ 按键
    override fun onKeyDown(keyCode: Int, event: android.view.KeyEvent?): Boolean {
        event ?: return super.onKeyDown(keyCode, event)

        // ★ 音量键 → 远端音量。
        //   只在"确实在传远端音频"时拦截，否则让手机调自己的音量
        //   （用户想调手机音量时音量键失灵会更困惑）。
        if (gesture.volumeKeyMapping && remoteAudioOn &&
            VolumeKeys.isVolumeKey(keyCode)
        ) {
            val mapped = VolumeKeys.map(keyCode)
            if (mapped != null) {
                rtc?.sendKey(mapped)
                lastLog = "远端音量：$mapped"
                return true
            }
        }

        if (keyMapper?.onKey(event) == true) return true
        return super.onKeyDown(keyCode, event)
    }

    override fun onKeyUp(keyCode: Int, event: android.view.KeyEvent?): Boolean {
        event ?: return super.onKeyUp(keyCode, event)
        // 音量键的 up 也要吞掉，否则系统仍会调本机音量
        if (gesture.volumeKeyMapping && remoteAudioOn &&
            VolumeKeys.isVolumeKey(keyCode)
        ) {
            return true
        }
        if (keyMapper?.onKey(event) == true) return true
        return super.onKeyUp(keyCode, event)
    }


    // ============================================================ 画中画
    /**
     * 用户按 Home 时尝试进入 PiP。
     *
     * 为什么在 onUserLeaveHint 而不是 onPause：
     *   onPause 在弹窗、切屏、息屏时都会触发，那些场景不该进 PiP。
     *   onUserLeaveHint 只在「用户主动离开应用」时触发，语义正好。
     */
    override fun onUserLeaveHint() {
        super.onUserLeaveHint()
        if (linkState == LinkState.CONNECTED) {
            enterPip()
        }
    }

    private fun enterPip() {
        if (Build.VERSION.SDK_INT < 26) return
        try {
            // 进 PiP 前收起所有面板，否则小窗里全是按钮
            showPowerPanel = false
            showMonitorPanel = false
            showFilePanel = false
            showTerminal = false
            showDevices = false
            showToolPanel = false
            showPanel = false
            showTopBar = false

            val (w, h) = rtc?.remoteSize() ?: (1920 to 1080)
            val ratio = android.util.Rational(w, h)

            val builder = android.app.PictureInPictureParams.Builder()
                .setAspectRatio(ratio)
            if (Build.VERSION.SDK_INT >= 31) {
                builder.setSeamlessResizeEnabled(true)
            }
            enterPictureInPictureMode(builder.build())
        } catch (e: Exception) {
            // 部分 ROM（MIUI/EMUI）会拒绝，静默降级为普通后台
            Log.w("stxdesk", "enterPip failed: ${e.message}")
        }
    }

    /** PiP 里点击小窗 → 系统会调 onPictureInPictureUiStateChanged / 展开。 */
    override fun onPictureInPictureModeChanged(
        isInPictureInPictureMode: Boolean,
        newConfig: android.content.res.Configuration,
    ) {
        super.onPictureInPictureModeChanged(isInPictureInPictureMode, newConfig)
        inPip = isInPictureInPictureMode
    }

    override fun onStop() {
        super.onStop()
        // 不在 PiP 且不在前台 → 用户真的走了，正常收尾（onDestroy 处理）
        if (!inPip && isFinishing) {
            // 保持原逻辑
        }
    }

    override fun onDestroy() {
        runCatching { unregisterReceiver(disconnectReceiver) }
        // ---- 工具资源清理
        recTicker?.cancel()
        runCatching { recorder?.stop() }
        recorder = null
        runCatching { voiceMeter?.stop() }
        voiceMeter = null
        runCatching { rtc?.talkback?.dispose() }

        signaling?.sendBye()
        signaling?.close()
        rtc?.detachRenderer()
        rtc?.release()
        scope.cancel()
        ScreenKeepAliveService.stop(this)
        super.onDestroy()
    }

    // ============================================================ 工具功能
    /**
     * 应用沉浸式全屏。
     *
     * 为什么用 WindowInsetsController 而不是旧的
     * SYSTEM_UI_FLAG_FULLSCREEN：
     *   旧 flag 在 Android 11+ 已被标记为 deprecated，且与
     *   WindowInsets 动画体系冲突，会出现"藏了状态栏但内容仍被
     *   刘海挡住"的情况。新 API 是一等公民。
     *
     * BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE：用户从边缘滑入时
     * 临时显示状态栏，几秒后自动隐藏 —— 这个是标准做法，
     * 不给用户"被困住"的感觉。
     */
    private fun applyImmersive(on: Boolean) {
        immersiveMode = on
        if (Build.VERSION.SDK_INT >= 30) {
            val ctl = window.insetsController ?: return
            if (on) {
                ctl.hide(WindowInsets.Type.statusBars() or
                    WindowInsets.Type.navigationBars())
                ctl.systemBarsBehavior =
                    WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            } else {
                ctl.show(WindowInsets.Type.statusBars() or
                    WindowInsets.Type.navigationBars())
            }
        } else {
            @Suppress("DEPRECATION")
            if (on) {
                window.decorView.systemUiVisibility = (
                    View.SYSTEM_UI_FLAG_FULLSCREEN
                        or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                        or View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                        or View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                        or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                        or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION)
            } else {
                window.decorView.systemUiVisibility =
                    View.SYSTEM_UI_FLAG_VISIBLE
            }
        }
        scope.launch { store?.setImmersive(on) }
    }

    /** 截屏：抓当前视频帧 → 存相册。 */
    private fun doScreenshot() {
        val cap = screenshot ?: ScreenCapture(applicationContext)
            .also { screenshot = it }
        val track = rtc?.remoteVideoTrack()
        if (track == null) {
            flash("画面尚未就绪")
            return
        }
        val egl = rtc?.eglContext
        if (egl == null) {
            flash("渲染上下文未就绪")
            return
        }
        flash("正在截屏…")
        cap.captureFrame(track, egl) { bmp ->
            runOnUiThread {
                if (bmp == null) {
                    flash("截屏失败（未取到画面）")
                    return@runOnUiThread
                }
                // 优先存相册，失败退回应用目录
                val uri = cap.saveToGallery(bmp)
                if (uri != null) {
                    cap.notifyMedia(uri)
                    flash("已保存到相册 Pictures/stxdesk")
                } else {
                    val f = cap.saveToAppDir(bmp)
                    flash(if (f != null) "已保存：${f.absolutePath}" else "保存失败")
                }
                bmp.recycle()
            }
        }
    }

    /** 录屏开关。 */
    private fun toggleRecording() {
        if (isRecording) {
            recTicker?.cancel()
            val f = recorder?.stop()
            recorder = null
            isRecording = false
            flash(if (f != null) "录像已保存：${f.name}" else "录像已停止")
            return
        }
        val track = rtc?.remoteVideoTrack()
        val egl = rtc?.eglContext
        if (track == null || egl == null) {
            flash("画面尚未就绪，无法录制")
            return
        }
        // 分辨率从视频轨拿；拿不到时用 1920x1080 兜底
        val (w, h) = rtc?.remoteSize() ?: (1920 to 1080)
        val r = ScreenCapture.Recorder(applicationContext, egl)
        val ok = r.start(track, w, h, fps = 30, bitrate = 8_000_000)
        if (!ok) {
            flash("启动录制失败")
            return
        }
        recorder = r
        isRecording = true
        recElapsed = 0L
        flash("开始录制 ${w}x${h}")
        recTicker = scope.launch {
            while (isRecording) {
                delay(1000)
                recElapsed += 1
            }
        }
    }

    /** 静音 / 恢复远端声音。 */
    private fun toggleMute() {
        mutedRemote = !mutedRemote
        rtc?.setRemoteAudioEnabled(!mutedRemote)
        scope.launch { store?.setMuteRemoteAudio(mutedRemote) }
        flash(if (mutedRemote) "远端声音已静音" else "远端声音已恢复")
    }

    /**
     * 局域网无损模式。
     *
     * 只在 P2P 直连时生效 —— 走 TURN 中继时拉 32Mbps 会拖垮中继
     * 且毫无收益（中继带宽通常就 2~5Mbps）。
     */
    private fun toggleLossless() {
        lossless = !lossless
        if (lossless && !isDirectLan) {
            flash("当前非 P2P 直连，无损模式将在直连后生效")
        } else {
            flash(if (lossless) "无损画质已开启（最高 32Mbps）"
            else "已恢复自适应码率")
        }
        rtc?.sendSetting(Dc.S_LAN_LOSSLESS, if (lossless) "on" else "off")
        scope.launch { store?.setLanLossless(lossless) }
    }

    /** 按住说话：按下。 */
    private fun talkDown() {
        val tb = rtc?.talkback
        if (tb == null) {
            flash("对讲不可用（需先开启音频）")
            return
        }
        if (!tb.hasPermission()) {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 0x91)
            return
        }
        if (!tb.pressDown()) return
        talkActive = true
        // 音量条
        val vm = voiceMeter ?: VoiceLevelMeter(applicationContext)
            .also { voiceMeter = it }
        vm.onLevel = { lv -> runOnUiThread { talkLevel = lv } }
        vm.start()
        rtc?.sendTalk(Dc.A_TALK_START)
    }

    /** 按住说话：松开。 */
    private fun talkUp() {
        if (!talkActive) return
        talkActive = false
        talkLevel = 0f
        rtc?.talkback?.release()
        voiceMeter?.stop()
        rtc?.sendTalk(Dc.A_TALK_STOP)
    }

    /** 轻提示（2 秒后自动消失）。 */
    private fun flash(msg: String) {
        toastText = msg
        scope.launch {
            delay(2200)
            if (toastText == msg) toastText = ""
        }
    }

    private fun finishSession() {
        signaling?.sendBye()
        finish()
    }

    private fun showKeyboard() {
        runCatching {
            val imm = getSystemService(Context.INPUT_METHOD_SERVICE)
                as android.view.inputmethod.InputMethodManager
            imm.toggleSoftInput(
                android.view.inputmethod.InputMethodManager.SHOW_FORCED, 0)
        }
    }

    // ------------------------------------------------------------ UI
    @Composable
    private fun BuildUi() {
        ClipPanelStates()

        // ★★ Compose 层 BackHandler（双保险）
        //
        // 已有 onBackPressedDispatcher.addCallback，但那是 Activity 层。
        // 如果某个 Compose 组件（如全屏 Box 或 Dialog）消费了返回事件，
        // Activity 的回调就拿不到 —— 用户表现为"物理返回键没反应"。
        //
        // Compose 的 BackHandler 优先级更高（注册在 Composition 里），
        // 这里再加一层，保证任何状态下都能退。
        androidx.activity.compose.BackHandler(enabled = true) {
            if (showPowerPanel || showMonitorPanel || showFilePanel ||
                showTerminal || showDevices
            ) {
                showPowerPanel = false
                showMonitorPanel = false
                showFilePanel = false
                showTerminal = false
                showDevices = false
            } else {
                finishSession()
            }
        }

        Box(Modifier.fillMaxSize().background(Color.Black)) {

            // ---- 视频层
            //
            // ★ 为什么需要 update 块
            // ======================
            // `factory` 只在**首次创建**时执行一次。如果那一刻
            // `rtc` 还是 null（Activity 重建、或 setContent 早于
            // WebRtcManager 构造），`rtc?.attachRenderer(this)` 会
            // 静默跳过，之后**永远**不会重试 —— 表现为画面全黑。
            //
            // `update` 块在每次重组时都会执行，这里补一次绑定，
            // 保证无论 factory 时机如何，最终都能挂上。
            AndroidView(
                factory = { ctx ->
                    SurfaceViewRenderer(ctx).apply {
                        setBackgroundColor(AColor.BLACK)
                        // ★ 不要在这里 retainFrame / setEnableHardwareScaler
                        //   init 由 WebRtcManager.bindTrack 在主线程做，
                        //   这里重复 init 会崩 "EglBase already initialized"
                        renderer = this
                        setOnTouchListener(TouchRelay())
                        rtc?.attachRenderer(this)
                    }
                },
                update = { view ->
                    // 每次重组兜底：如果 Manager 那边还没绑定，补一次。
                    // attachRenderer 内部是幂等的（videoTrack 相同时
                    // bindTrack 会因 `if (videoTrack === track) return`
                    // 走不到，但 attachRenderer 本身每次都重设
                    // scalingType，成本极低）。
                    renderer = view
                    rtc?.attachRenderer(view)
                },
                modifier = Modifier.fillMaxSize(),
            )

            if (!inPip) {
                if (showTopBar) TopBar() else TopBarCollapsed()
            }

            // ★★★ 全局保底退路
            //
            // 用户反馈"卡死无返回，只能大退"。
            //
            // 根因：连接处于 CONNECTING / OFFERING 等中间状态时，
            // `when (linkState)` 走到 `else -> Unit`，屏幕上
            // **既没有遮罩也没有任何按钮** —— 只剩视频层（黑屏）。
            // 虽然物理返回键能退，但用户不知道，感觉就是卡死。
            //
            // 这里放一个常驻的左上角小按钮：任何状态下都可点，
            // 非 CONNECTED 时显示（连上了就不挡视线，顶栏有返回）。
            if (!inPip && linkState != LinkState.CONNECTED) {
                Box(
                    Modifier
                        .align(Alignment.TopStart)
                        .padding(12.dp)
                        .background(
                            Color(0xB312161C),
                            RoundedCornerShape(20.dp))
                        .clickable { finishSession() }
                        .padding(horizontal = 14.dp, vertical = 8.dp),
                ) {
                    Text(
                        "← 返回",
                        color = Pal.TextPrimary,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Medium,
                    )
                }
            }

            if (!inPip && linkState == LinkState.CONNECTED &&
                showPanel && !isAnyPanelOpen()) {
                Box(Modifier.align(Alignment.BottomCenter).fillMaxWidth()) {
                    FloatingRemotePanel(
                        layout = layout ?: defaultLayout(),
                        onButton = { btn -> onRemoteButton(btn) },
                        onCollapse = { },
                    )
                }
            }

            if (!inPip && linkState == LinkState.CONNECTED &&
                !isAnyPanelOpen()) {
                Column(
                    Modifier.align(Alignment.CenterEnd).padding(end = 10.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    CircleBtn(Icons.Filled.PowerSettingsNew) { toggle(PanelPower) }
                    CircleBtn(Icons.Filled.Monitor) { toggle(PanelMonitor) }
                    CircleBtn(Icons.Filled.Folder) { requestFileList("") }
                    CircleBtn(Icons.Filled.Terminal) { toggle(PanelTerminal) }
                    CircleBtn(Icons.Filled.Build) { toggle(PanelTools) }
                    CircleBtn(Icons.Filled.PictureInPictureAlt) { enterPip() }
                    CircleBtn(Icons.Filled.MoreVert) { showPanel = !showPanel }
                }
            }

            // ---- 工具面板
            if (showToolPanel) {
                CenterPanel {
                    ToolPanel(
                        recording = isRecording,
                        muted = mutedRemote,
                        immersive = immersiveMode,
                        lossless = lossless,
                        onScreenshot = { doScreenshot() },
                        onToggleRecord = { toggleRecording() },
                        onToggleMute = { toggleMute() },
                        onToggleImmersive = { applyImmersive(!immersiveMode) },
                        onToggleLossless = { toggleLossless() },
                        onClose = { showToolPanel = false },
                    )
                }
            }

            // ---- 按住说话（右下角悬浮）
            if (linkState == LinkState.CONNECTED && !isAnyPanelOpen()) {
                Box(
                    Modifier
                        .align(Alignment.BottomEnd)
                        .padding(end = 16.dp, bottom = 108.dp),
                ) {
                    TalkButton(
                        active = talkActive,
                        level = talkLevel,
                        onPress = { talkDown() },
                        onRelease = { talkUp() },
                    )
                }
            }

            // ---- 录制红点
            if (isRecording && !inPip) {
                Box(
                    Modifier
                        .align(Alignment.TopCenter)
                        .padding(top = 54.dp),
                ) {
                    RecordingBadge(recElapsed)
                }
            }

            // ---- 轻提示
            if (toastText.isNotBlank()) {
                Box(
                    Modifier
                        .align(Alignment.BottomCenter)
                        .padding(bottom = 190.dp)
                        .background(Color(0xCC11161D), RoundedCornerShape(10.dp))
                        .padding(horizontal = 14.dp, vertical = 8.dp),
                ) {
                    Text(
                        toastText, color = Pal.TextPrimary, fontSize = 11.5.sp,
                    )
                }
            }

            if (showPowerPanel) {
                CenterPanel {
                    PowerPanel(
                        blackScreenOn = blackScreenOn,
                        inputLocked = inputLocked,
                        onAction = { value, extra -> rtc?.sendAction(value, extra) },
                        onClose = { showPowerPanel = false },
                    )
                }
            }

            if (showMonitorPanel) {
                CenterPanel {
                    MonitorPanel(
                        monitors = monitors,
                        current = currentMonitor,
                        onSwitch = { idx ->
                            rtc?.sendAction(
                                Dc.ACT_SWITCH_MONITOR, mapOf("index" to idx))
                            currentMonitor = idx
                        },
                        onRefresh = { rtc?.sendAction(Dc.ACT_LIST_MONITORS) },
                        onClose = { showMonitorPanel = false },
                    )
                }
            }

            if (showFilePanel) {
                FileBrowserPanel(
                    path = filePath,
                    entries = fileEntries,
                    roots = fileRoots,
                    onOpenDir = { p -> requestFileList(p) },
                    onUp = {
                        val idx = filePath.lastIndexOf('\\')
                        val parent =
                            if (idx > 2) filePath.substring(0, idx) else ""
                        requestFileList(parent)
                    },
                    onDownload = { e -> downloadFile(e) },
                    onUpload = { pickFileToUpload() },
                    onClose = { showFilePanel = false },
                )
            }

            if (showTerminal) {
                TerminalPanel(
                    lines = termLines,
                    busy = termBusy,
                    shell = termShell,
                    cwd = termCwd,
                    onExec = { runTerminal(it) },
                    onSwitchShell = { switchShell(it) },
                    onClear = { termLines = emptyList() },
                    onClose = { showTerminal = false },
                )
            }

            if (showDevices) {
                CenterPanel {
                    DeviceListPanel(
                        devices = deviceList,
                        onConnect = { d ->
                            showDevices = false
                            lastLog = "连接 ${d.title}"
                        },
                        onRemark = { id, remark ->
                            scope.launch { devices.setRemark(id, remark) }
                        },
                        onPin = { id, pin ->
                            scope.launch { devices.setPin(id, pin) }
                            lastLog = if (pin.isBlank()) "已清除密码"
                            else "密码已保存"
                        },
                        onDelete = { id ->
                            scope.launch {
                                devices.remove(id)
                                deviceList = devices.list()
                            }
                        },
                        onClose = { showDevices = false },
                    )
                }
            }

            OverlayLayer()
        }
    }

    /** 五个面板互斥（同一时刻只显示一个）。 */
    private var activePanel by mutableStateOf(0)

    private fun isAnyPanelOpen(): Boolean =
        showPowerPanel || showMonitorPanel || showFilePanel ||
            showTerminal || showDevices


    // ============================================================ 文件上传
    /**
     * 上传用户选中的文件。
     *
     * 流程
     * ====
     *   1. 从 content:// URI 读文件名与大小
     *   2. 问被控端"准备接收"（file_op begin_upload）
     *   3. 按 64KB 分块走 bulk 通道
     *   4. 发 finish_upload，被控端做 .part → 正式文件 的原子替换
     *
     * 为什么用 SAF（OpenDocument）而不是读外部存储：
     *   Android 10+ 分区存储后读别处文件要 MANAGE_EXTERNAL_STORAGE
     *   （敏感权限，上架会被拒）。SAF 是官方推荐，零权限。
     */
    private fun pickFileToUpload() {
        try {
            uploadLauncher.launch(arrayOf("*/*"))
        } catch (e: Exception) {
            flash("无法打开文件选择器：${e.message}")
        }
    }

    /**
     * 下载远端文件到本机。
     *
     * 流程
     * ====
     *   1. 问被控端要文件（file op=get）
     *   2. 被控端回 get_begin{handle, name, size}
     *   3. 我们用 MediaStore 建一个目标 URI，交给 WebRtcManager 写
     *   4. 分片从 bulk 通道来，WebRtcManager 写进 FileSink
     *   5. get_end 时关闭并通知相册
     *
     * 为什么落 MediaStore 而不是私有目录
     * ==================================
     * 私有目录（getExternalFilesDir）用户没法直接在文件管理器里看到，
     * 还得再"导出"一次。直接写 Downloads 用户下载完就能找到。
     * Android 10+ 写 MediaStore 不需要任何权限。
     */
    private fun downloadFile(e: FileEntry) {
        val full = joinRemotePath(filePath, e.name)
        flash("正在请求 ${e.name}…")

        val pending = object : FileDownloadTarget {
            override fun name(): String = e.name
            override fun open(name: String): java.io.OutputStream? =
                openDownloadStream(name)
        }
        rtc?.requestDownload(full, pending)
    }

    /** 在 Downloads 里建一个文件，返回可写流。 */
    private fun openDownloadStream(name: String): java.io.OutputStream? {
        return try {
            if (Build.VERSION.SDK_INT >= 29) {
                val values = android.content.ContentValues().apply {
                    put(android.provider.MediaStore.MediaColumns.DISPLAY_NAME,
                        name)
                    put(android.provider.MediaStore.MediaColumns.MIME_TYPE,
                        "application/octet-stream")
                    put(android.provider.MediaStore.MediaColumns
                        .RELATIVE_PATH,
                        android.os.Environment.DIRECTORY_DOWNLOADS)
                    put(android.provider.MediaStore.MediaColumns.IS_PENDING, 1)
                }
                val uri = contentResolver.insert(
                    android.provider.MediaStore.Downloads.EXTERNAL_CONTENT_URI,
                    values) ?: return null
                lastDownloadUri = uri
                contentResolver.openOutputStream(uri)
            } else {
                @Suppress("DEPRECATION")
                val dir = android.os.Environment
                    .getExternalStoragePublicDirectory(
                        android.os.Environment.DIRECTORY_DOWNLOADS)
                dir.mkdirs()
                val f = java.io.File(dir, name)
                lastDownloadFile = f
                java.io.FileOutputStream(f)
            }
        } catch (ex: Exception) {
            flash("无法创建下载文件：${ex.message}")
            null
        }
    }

    /** 下载完成时调用（由 FileEnd 事件触发）。 */
    private fun finishDownload(ok: Boolean, msg: String) {
        val uri = lastDownloadUri
        if (ok && uri != null && Build.VERSION.SDK_INT >= 29) {
            // IS_PENDING 置 0，通知相册/文件管理器
            try {
                val v = android.content.ContentValues().apply {
                    put(android.provider.MediaStore.MediaColumns.IS_PENDING, 0)
                }
                contentResolver.update(uri, v, null, null)
            } catch (_: Exception) {
            }
        }
        val path = uri?.toString() ?: lastDownloadFile?.absolutePath ?: ""
        flash(if (ok) "已保存到下载目录：${path.takeLast(48)}"
        else "下载失败：$msg")
        lastDownloadUri = null
        lastDownloadFile = null
    }

    private fun startUpload(uri: android.net.Uri) {
        val resolver = contentResolver
        var name = "upload.bin"
        var size = -1L
        try {
            resolver.query(uri, null, null, null, null)?.use { c ->
                val nameIdx = c.getColumnIndex(
                    android.provider.OpenableColumns.DISPLAY_NAME)
                val sizeIdx = c.getColumnIndex(
                    android.provider.OpenableColumns.SIZE)
                if (c.moveToFirst()) {
                    if (nameIdx >= 0) name = c.getString(nameIdx) ?: name
                    if (sizeIdx >= 0) size = c.getLong(sizeIdx)
                }
            }
        } catch (_: Exception) {
        }

        flash("准备上传 ${name}${if (size > 0) "（${humanSize(size)}）" else ""}")

        scope.launch(Dispatchers.IO) {
            try {
                val input = resolver.openInputStream(uri)
                if (input == null) {
                    withContext(Dispatchers.Main) { flash("无法读取文件") }
                    return@launch
                }
                // 远端目标目录：用户当前浏览的目录，否则用桌面
                val remoteDir = filePath.ifBlank { "" }
                val ok = rtc?.uploadFile(input, name, size, remoteDir) ?: false
                withContext(Dispatchers.Main) {
                    flash(
                        if (ok) "上传完成：$name"
                        else "上传失败：$name（可能被控端拒绝或磁盘满）"
                    )
                }
            } catch (e: Exception) {
                withContext(Dispatchers.Main) {
                    flash("上传出错：${e.message}")
                }
            }
        }
    }

    private fun toggle(panel: Int) {
        showPowerPanel = false
        showMonitorPanel = false
        showFilePanel = false
        showTerminal = false
        showDevices = false
        showToolPanel = false
        when (panel) {
            PanelPower -> showPowerPanel = true
            PanelMonitor -> showMonitorPanel = true
            PanelTerminal -> showTerminal = true
            PanelTools -> showToolPanel = true
            else -> Unit
        }
        activePanel = panel
    }

    @Composable
    private fun ClipPanelStates() {
        // 占位：把 activePanel 的变化纳入重组
        @Suppress("UNUSED_EXPRESSION")
        activePanel
    }

    /**
     * 居中面板容器。
     *
     * ★ 必须写成 `BoxScope.()` 扩展函数：`Modifier.align(Alignment.Center)`
     *   是 BoxScope 的成员扩展，不在 BoxScope 里调用会直接编译不过
     *   （Unresolved reference 'align'）。
     */
    @Composable
    private fun BoxScope.CenterPanel(content: @Composable () -> Unit) {
        Box(
            Modifier.align(Alignment.Center)
                .fillMaxWidth()
                .padding(horizontal = 8.dp),
        ) { content() }
    }

    @Composable
    private fun TopBar() {
        Row(
            Modifier
                .fillMaxWidth()
                .background(Color(0xE60E1116))
                .padding(horizontal = 12.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Box(
                Modifier.size(8.dp)
                    .background(stateColor(linkState), RoundedCornerShape(4.dp)),
            )
            Text(
                when {
                    pathLabel.isNotBlank() && linkState == LinkState.CONNECTED ->
                        pathLabel
                    isDirectLan && linkState == LinkState.CONNECTED -> "极速直连"
                    linkState == LinkState.CONNECTED -> "已连接"
                    else -> stateLabel(linkState)
                },
                color = Pal.TextPrimary,
                fontSize = 12.sp,
                fontWeight = FontWeight.Medium,
            )
            Spacer(Modifier.width(2.dp))
            MiniStat("码率", "${stats.bitrateKbps.toInt()}k")
            MiniStat("延迟", "${stats.rttMs.toInt()}ms")
            MiniStat("帧率", "${stats.fps.toInt()}fps")
            MiniStat("画面", "${stats.width}×${stats.height}")
            Spacer(Modifier.weight(1f))
            Text(
                "设备",
                color = Pal.TextSecondary, fontSize = 11.sp,
                modifier = Modifier
                    .clickable {
                        scope.launch { deviceList = devices.list() }
                        showDevices = true
                    }
                    .padding(4.dp),
            )
            Text(
                "收起",
                color = Pal.TextSecondary,
                fontSize = 11.sp,
                modifier = Modifier
                    .clickable { showTopBar = false }
                    .padding(4.dp),
            )
        }
    }

    @Composable
    private fun TopBarCollapsed() {
        Row(
            Modifier.fillMaxWidth().padding(top = 8.dp, end = 10.dp),
            horizontalArrangement = Arrangement.End,
        ) {
            Box(
                Modifier
                    .size(28.dp)
                    .background(Color(0x55181D26), RoundedCornerShape(14.dp))
                    .clickable { showTopBar = true },
            )
        }
    }

    @Composable
    private fun MiniStat(label: String, value: String) {
        Column {
            Text(label, color = Pal.TextSecondary, fontSize = 8.sp)
            Text(value, color = Pal.TextPrimary, fontSize = 10.sp)
        }
    }

    @Composable
    private fun CircleBtn(icon: ImageVector, onClick: () -> Unit) {
        Box(
            Modifier
                .size(40.dp)
                .background(Color(0xCC181D26), RoundedCornerShape(20.dp))
                .clickable(onClick = onClick),
            contentAlignment = Alignment.Center,
        ) {
            Icon(icon, null, tint = Pal.TextPrimary,
                modifier = Modifier.size(17.dp))
        }
    }

    @Composable
    private fun OverlayLayer() {
        when (linkState) {
            LinkState.IDLE,
            LinkState.SIGNALING,
            LinkState.OFFERING,
            LinkState.CONNECTING,
            -> {
                Box(
                    Modifier.fillMaxSize().background(Color(0xD90E1116)),
                    contentAlignment = Alignment.Center,
                ) {
                    LoadingOverlay(
                        title = "连接中",
                        detail = if (errorText.isNotBlank()) errorText else "",
                    )
                }
            }

            LinkState.RECONNECTING -> {
                Box(
                    Modifier.fillMaxSize().background(Color(0xD90E1116)),
                    contentAlignment = Alignment.Center,
                ) {
                    ReconnectOverlay(
                        onRetry = { connect() },
                        onClose = { finishSession() },
                    )
                }
            }

            LinkState.FAILED, LinkState.CLOSED -> {
                Box(
                    Modifier.fillMaxSize().background(Color(0xD90E1116)),
                    contentAlignment = Alignment.Center,
                ) {
                    Column(
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.Center,
                    ) {
                        Text(
                            "连接失败",
                            color = Pal.TextPrimary,
                            fontSize = 16.sp,
                            fontWeight = FontWeight.SemiBold,
                        )
                        Spacer(Modifier.height(8.dp))
                        Text(
                            errorText.ifBlank { "请检查设备号 / 密码 / 网络" },
                            color = Pal.TextSecondary,
                            fontSize = 12.sp,
                        )
                        Spacer(Modifier.height(18.dp))
                        // ★ 必须有退路
                        //
                        // 早期这里只有「重试」。如果错误是不可恢复的
                        // （没配服务器、PIN 错、被锁），用户只能反复点
                        // 重试或者杀进程 —— 体验极差。
                        //
                        // 现在并排两个按钮：
                        //   返回  → finish()，回首页可以改设置/扫码
                        //   重试  → 重新走连接流程
                        Row(
                            horizontalArrangement =
                                Arrangement.spacedBy(10.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Button(
                                onClick = { finishSession() },
                                shape = RoundedCornerShape(10.dp),
                                colors = ButtonDefaults.buttonColors(
                                    containerColor = Color(0xFF232A35)),
                            ) {
                                Text("返回", fontSize = 13.sp,
                                    color = Pal.TextPrimary)
                            }
                            Button(
                                onClick = { connect() },
                                shape = RoundedCornerShape(10.dp),
                                colors = ButtonDefaults.buttonColors(
                                    containerColor = Pal.Accent),
                            ) { Text("重试", fontSize = 13.sp) }
                        }

                        // 如果是"没配服务器"，额外给一个直接去设置的入口
                        if (errorText.contains("服务器地址") ||
                            errorText.contains("未配置")) {
                            Spacer(Modifier.height(10.dp))
                            Text(
                                "点「返回」后可到设置页填写服务器地址，或扫码导入",
                                color = Pal.TextSecondary,
                                fontSize = 11.sp,
                            )
                        }
                    }
                }
            }

            else -> Unit
        }
    }

    private fun onRemoteButton(btn: LayoutButton) {
        when (btn.type) {
            "key" -> rtc?.sendKey(btn.key)
            "combo" -> rtc?.sendCombo(*btn.keys.toTypedArray())
            "text" -> rtc?.sendText(btn.text)
            "action" -> rtc?.sendAction(btn.action)
            "mouse" -> rtc?.sendMouse(0.5f, 0.5f, Dc.A_CLICK)
        }
    }

    private fun requestFileList(path: String) {
        rtc?.sendBulk(Dc.fileOp("list", mapOf("path" to path)))
        lastLog = "正在读取 $path"
    }

    // ------------------------------------------------------------ 触摸
    /**
     * 触摸 → 远端鼠标。
     *
     * 三层防护：
     *   1. EdgeGuard  — 边缘 10dp 不响应（防全面屏手掌误触）
     *   2. 节流 33ms  — 60/120Hz 触摸降采样到 ~30Hz，避免 SCTP 队列堆积
     *   3. letterbox  — 只按视频实际绘制矩形换算坐标，忽略黑边
     */
    private inner class TouchRelay : View.OnTouchListener {
        private var downX = 0f
        private var downY = 0f
        private var moved = false
        private var lastMoveAt = 0L
        private var lastScrollY = 0f
        private var multiTouch = false
        private var longPressFired = false
        private var maxPointers = 1
        private var gestureStartAt = 0L
        /** 相对模式的上一帧坐标（算增量用）。 */
        private var lastRx = 0f
        private var lastRy = 0f

        private val moveIntervalMs = 33L
        private val tapSlopPx = 24f
        private val longPress =
            android.os.Handler(android.os.Looper.getMainLooper())
        private val longPressRunnable = Runnable {
            if (!moved && !multiTouch) {
                longPressFired = true
                val r = ratioOf(downX, downY)
                rtc?.sendMouse(r.first, r.second, Dc.A_CLICK, "right")
                vibrate()
            }
        }

        @SuppressLint("ClickableViewAccessibility")
        override fun onTouch(v: View, e: MotionEvent): Boolean {
            // ---- 1) 边缘防误触
            if (gesture.edgeGuard &&
                edgeGuard.shouldBlock(e, v.width, v.height)
            ) {
                if (e.actionMasked == MotionEvent.ACTION_UP ||
                    e.actionMasked == MotionEvent.ACTION_CANCEL
                ) {
                    edgeGuard.reset()
                }
                return true
            }

            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    longPressFired = false
                    moved = false
                    multiTouch = false
                    maxPointers = 1
                    downX = e.x
                    downY = e.y
                    gestureStartAt = System.currentTimeMillis()
                    lastMoveAt = 0L
                    longPress.postDelayed(longPressRunnable, 520)
                }

                MotionEvent.ACTION_POINTER_DOWN -> {
                    multiTouch = true
                    maxPointers = maxOf(maxPointers, e.pointerCount)
                    longPress.removeCallbacks(longPressRunnable)
                    lastScrollY = avgY(e)
                }

                MotionEvent.ACTION_POINTER_UP -> {
                    maxPointers = maxOf(maxPointers, e.pointerCount)
                }

                MotionEvent.ACTION_MOVE -> {
                    if (multiTouch) {
                        // ---- 2) 双指滚轮（可关）
                        if (!gesture.twoFingerScroll) return true
                        val y = avgY(e)
                        val dy = lastScrollY - y
                        val stepPx = gesture.scrollStepDp *
                            resources.displayMetrics.density
                        if (kotlin.math.abs(dy) > stepPx) {
                            val r = ratioOf(e.getX(0), e.getY(0))
                            val notches = (dy / stepPx).toInt().coerceIn(-5, 5)
                            if (notches != 0) {
                                rtc?.sendScroll(r.first, r.second, notches)
                                lastScrollY = y
                            }
                        }
                        return true
                    }

                    val dx = e.x - downX
                    val dy = e.y - downY
                    if (!moved &&
                        (kotlin.math.abs(dx) > tapSlopPx ||
                            kotlin.math.abs(dy) > tapSlopPx)
                    ) {
                        moved = true
                        longPress.removeCallbacks(longPressRunnable)
                    }
                    if (moved) {
                        val now = System.currentTimeMillis()
                        if (now - lastMoveAt >= moveIntervalMs) {
                            lastMoveAt = now
                            val r = ratioOf(e.x, e.y)

                            // ★ 相对模式要把灵敏度算进去：位移 × 倍率。
                            //   绝对模式不缩放 —— 手指指哪就是哪。
                            //
                            //   增量直接用两次 ratioOf 的差 —— 它已经处理了
                            //   letterbox 与缩放，不用再单独算一遍尺寸。
                            val isRel = pendingMouseMode == Dc.COORD_REL
                            if (isRel && mouseSensitivity != 1.0f) {
                                val ddx = r.first - lastRx
                                val ddy = r.second - lastRy
                                rtc?.sendMouseBinary(
                                    ddx * mouseSensitivity,
                                    ddy * mouseSensitivity,
                                    Dc.A_MOVE,
                                    absolute = false,
                                )
                            } else {
                                rtc?.sendMouseBinary(r.first, r.second, Dc.A_MOVE)
                            }
                            lastRx = r.first
                            lastRy = r.second
                        }
                    }
                }

                MotionEvent.ACTION_UP -> {
                    longPress.removeCallbacks(longPressRunnable)
                    val elapsed = System.currentTimeMillis() - gestureStartAt

                    if (gesture.fourFingerExit &&
                        maxPointers >= 4 && elapsed < 600
                    ) {
                        finishSession()
                        return true
                    }
                    if (gesture.threeFingerKeyboard &&
                        maxPointers == 3 && elapsed < 600
                    ) {
                        lastLog = "三指轻触：呼出键盘"
                        showKeyboard()
                        return true
                    }

                    if (!moved && !multiTouch && !longPressFired) {
                        val r = ratioOf(e.x, e.y)
                        rtc?.sendMouse(r.first, r.second, Dc.A_MOVE)
                        rtc?.sendMouse(r.first, r.second, Dc.A_CLICK)
                        vibrate(8)
                    }
                    pushLocalClipboard()
                    v.performClick()
                }

                MotionEvent.ACTION_CANCEL -> {
                    longPress.removeCallbacks(longPressRunnable)
                    edgeGuard.reset()
                }
            }
            return true
        }

        private fun avgY(e: MotionEvent): Float {
            var s = 0f
            for (i in 0 until e.pointerCount) s += e.getY(i)
            return s / e.pointerCount
        }

        /**
         * View 坐标 → 0~1 视频坐标。
         *
         * ★ 只取视频实际绘制的矩形，不算黑边。
         *   SCALE_ASPECT_FIT 下有 letterbox，按整 View 换算的话边缘
         *   20% 区域点下去会偏出屏幕，鼠标跑到最角上。
         */
        private fun ratioOf(x: Float, y: Float): Pair<Float, Float> {
            val v = renderer ?: return (x / 1080f) to (y / 1920f)
            val vw = v.width.toFloat().coerceAtLeast(1f)
            val vh = v.height.toFloat().coerceAtLeast(1f)
            val viewAspect = vw / vh
            val drawW: Float
            val drawH: Float
            if (viewAspect > videoAspect) {
                drawH = vh
                drawW = vh * videoAspect
            } else {
                drawW = vw
                drawH = vw / videoAspect
            }
            val left = (vw - drawW) / 2f
            val top = (vh - drawH) / 2f
            val rx = ((x - left) / drawW).coerceIn(0f, 1f)
            val ry = ((y - top) / drawH).coerceIn(0f, 1f)
            return rx to ry
        }

        private fun vibrate(ms: Long = 12) {
            runCatching {
                val v = getSystemService(Context.VIBRATOR_SERVICE)
                    as android.os.Vibrator
                if (Build.VERSION.SDK_INT >= 26) {
                    v.vibrate(
                        android.os.VibrationEffect.createOneShot(
                            ms,
                            android.os.VibrationEffect.DEFAULT_AMPLITUDE,
                        ),
                    )
                } else {
                    @Suppress("DEPRECATION")
                    v.vibrate(ms)
                }
            }
        }
    }
}

// ---------------------------------------------------------------- 状态映射
private fun stateColor(s: LinkState) = when (s) {
    LinkState.CONNECTED -> Pal.Ok
    LinkState.FAILED -> Pal.Err
    LinkState.CLOSED -> Pal.TextSecondary
    LinkState.IDLE -> Pal.TextSecondary
    else -> Pal.Warn
}

private fun stateLabel(s: LinkState) = when (s) {
    LinkState.IDLE -> "未连接"
    LinkState.SIGNALING -> "信令握手…"
    LinkState.OFFERING -> "协商中…"
    LinkState.CONNECTING -> "P2P 打洞中…"
    LinkState.CONNECTED -> "已连接"
    LinkState.RECONNECTING -> "重连中…"
    LinkState.FAILED -> "连接失败"
    LinkState.CLOSED -> "已断开"
}

/** 拼远端路径（Windows 分隔符）。 */
fun joinRemotePath(dir: String, name: String): String {
    if (dir.isBlank()) return name
    val sep = if (dir.endsWith("\\") || dir.endsWith("/")) "" else "\\"
    return dir + sep + name
}

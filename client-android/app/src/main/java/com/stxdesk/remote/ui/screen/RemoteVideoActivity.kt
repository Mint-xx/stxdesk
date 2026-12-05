package com.stxdesk.remote.ui.screen

import android.annotation.SuppressLint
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
import kotlinx.coroutines.launch
import org.json.JSONObject
import org.webrtc.SurfaceViewRenderer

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
            StxDeskTheme { BuildUi() }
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
                if (s.lockLandscape) {
                    requestedOrientation =
                        ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
                }
                pendingMouseMode = s.mouseMode
                pendingVideoPref = s.videoPref
                remoteAudioOn = s.audioOn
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

    private fun connect() {
        val t = target ?: return
        signaling?.connect(
            t,
            clientName = "${Build.MANUFACTURER} ${Build.MODEL}".trim(),
        )
    }

    // ------------------------------------------------------------ 信令
    private fun handleSignal(ev: SignalEvent) {
        when (ev) {
            is SignalEvent.WelcomeEvent -> {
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
                ScreenKeepAliveService.start(this, "正在连接 $who")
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
            is DcEvent.FileBegin,
            is DcEvent.FileChunk,
            is DcEvent.FileEnd,
            -> Unit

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

    override fun onDestroy() {
        runCatching { unregisterReceiver(disconnectReceiver) }
        signaling?.sendBye()
        signaling?.close()
        rtc?.detachRenderer()
        rtc?.release()
        scope.cancel()
        ScreenKeepAliveService.stop(this)
        super.onDestroy()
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

        Box(Modifier.fillMaxSize().background(Color.Black)) {

            // ---- 视频层
            AndroidView(
                factory = { ctx ->
                    SurfaceViewRenderer(ctx).apply {
                        setBackgroundColor(AColor.BLACK)
                        renderer = this
                        rtc?.attachRenderer(this)
                        setOnTouchListener(TouchRelay())
                    }
                },
                modifier = Modifier.fillMaxSize(),
            )

            if (showTopBar) TopBar() else TopBarCollapsed()

            if (linkState == LinkState.CONNECTED && showPanel && !isAnyPanelOpen()) {
                Box(Modifier.align(Alignment.BottomCenter).fillMaxWidth()) {
                    FloatingRemotePanel(
                        layout = layout ?: defaultLayout(),
                        onButton = { btn -> onRemoteButton(btn) },
                        onCollapse = { },
                    )
                }
            }

            if (linkState == LinkState.CONNECTED && !isAnyPanelOpen()) {
                Column(
                    Modifier.align(Alignment.CenterEnd).padding(end = 10.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    CircleBtn("⏻") { toggle(PanelPower) }
                    CircleBtn("🖥") { toggle(PanelMonitor) }
                    CircleBtn("📁") { requestFileList("") }
                    CircleBtn("⌨") { toggle(PanelTerminal) }
                    CircleBtn("—") { showPanel = !showPanel }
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
                    onDownload = { e -> lastLog = "下载 ${e.name}" },
                    onUpload = { lastLog = "上传需在系统文件选择器里挑选" },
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

    private fun toggle(panel: Int) {
        showPowerPanel = false
        showMonitorPanel = false
        showFilePanel = false
        showTerminal = false
        showDevices = false
        when (panel) {
            PanelPower -> showPowerPanel = true
            PanelMonitor -> showMonitorPanel = true
            PanelTerminal -> showTerminal = true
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
    private fun CircleBtn(glyph: String, onClick: () -> Unit) {
        Box(
            Modifier
                .size(40.dp)
                .background(Color(0xCC181D26), RoundedCornerShape(20.dp))
                .clickable(onClick = onClick),
            contentAlignment = Alignment.Center,
        ) {
            Text(glyph, color = Pal.TextPrimary, fontSize = 15.sp)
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
                        Button(
                            onClick = { connect() },
                            shape = RoundedCornerShape(10.dp),
                            colors = ButtonDefaults.buttonColors(
                                containerColor = Pal.Accent),
                        ) { Text("重试", fontSize = 13.sp) }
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
                            // ★ 二进制帧（6 字节），高频移动用
                            rtc?.sendMouseBinary(r.first, r.second, Dc.A_MOVE)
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

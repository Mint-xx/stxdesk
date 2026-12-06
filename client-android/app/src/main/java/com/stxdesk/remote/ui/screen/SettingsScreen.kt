package com.stxdesk.remote.ui.screen

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.stxdesk.remote.BuildConfig
import com.stxdesk.remote.data.Dc
import com.stxdesk.remote.data.Settings
import com.stxdesk.remote.data.SettingsStore
import com.stxdesk.remote.ui.fieldColors
import com.stxdesk.remote.ui.theme.Pal
import com.stxdesk.remote.ui.theme.StxDeskTheme
import kotlinx.coroutines.launch
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Icon
import androidx.compose.foundation.shape.CircleShape
import com.stxdesk.remote.ui.theme.ACCENT_CHOICES
import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import android.os.Build

class SettingsActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val store = SettingsStore(applicationContext)
        setContent {
            StxDeskTheme {
                SettingsScreen(store = store, onBack = { finish() })
            }
        }
    }
}

/**
 * 设置页。所有项写到 DataStore，会话中途改动通过 DataChannel 实时下发。
 *
 * 分组逻辑（和 ToDesk 一致）：
 *   鼠标控制 → 画面偏好 → 屏幕方向 → 音频 → 剪贴板 → 隐私与安全 → 关于
 */
@Composable
fun SettingsScreen(store: SettingsStore, onBack: () -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()

    // 权限请求：只用于「系统权限」区块。授权后通过 permTick 触发重组，
    // 让「已授权 / 未授权」的状态立刻更新（否则要退出重进才变）。
    var permTick by remember { mutableStateOf(0) }
    var checking by remember { mutableStateOf(false) }
    var updateMsg by remember { mutableStateOf("") }
    var uploadMsg by remember { mutableStateOf("") }
    val permLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { _ ->
        permTick++          // 强制重组，重新读权限状态
    }
    // 读一下，让编译器知道 permTick 被使用了
    @Suppress("UNUSED_EXPRESSION")
    permTick
    var s by remember { mutableStateOf(Settings()) }
    var loaded by remember { mutableStateOf(false) }

    // ---- 服务器配置状态
    //   hostDraft 是输入框的编辑态，只有点「保存」才写 DataStore。
    //   直接绑 s.host 会导致每敲一个字符就落盘一次（DataStore 写盘有开销）。
    var hostDraft by remember { mutableStateOf("") }
    var portDraft by remember { mutableStateOf("443") }
    var tlsDraft by remember { mutableStateOf(true) }
    var hostDirty by remember { mutableStateOf(false) }
    // 当前显示的是否为出厂默认地址（磁盘里没存过）
    var isDefaultHost by remember { mutableStateOf(true) }
    var showServerDialog by remember { mutableStateOf(false) }

    // 默认值来自 BuildConfig，不写死
    val defaultHost = BuildConfig.DEFAULT_SIGNAL_HOST
    val defaultPort = BuildConfig.DEFAULT_SIGNAL_PORT
    val defaultTls = BuildConfig.DEFAULT_SIGNAL_TLS

    LaunchedEffect(Unit) {
        s = store.snapshot()

        // ★★★ UI 必须显示实际生效的地址
        //
        // 用户反馈：「输入框是空的，以为配置丢了。大退重进还是空的。」
        //
        // 根因：磁盘里确实没存（首次安装、或点过恢复默认），
        // 但 `Target.effectiveHost` 会自动兜底到出厂域名 ——
        // 实际连接用的是 rtc.xiaoxue1.cc.cd，UI 却显示空白。
        // 这是"视觉欺骗"：用户以为没配置，其实能连。
        //
        // 正确做法：UI 显示的就是实际会用的值。
        //   s.host 有值  -> 显示 s.host
        //   s.host 为空  -> 显示出厂默认，并标记为"当前使用出厂默认地址"
        val shown = if (s.host.isBlank())
            com.stxdesk.remote.data.FactoryDefaults.SIGNAL_HOST
        else
            s.host
        hostDraft = shown
        portDraft = s.port.toString()
        tlsDraft = s.tls
        isDefaultHost = s.host.isBlank()
        loaded = true

        android.util.Log.d("SETTINGS",
            "loaded: stored=[${s.host}] shown=[$shown] " +
            "isDefault=$isDefaultHost port=${s.port}")
        com.stxdesk.remote.util.AppLog.i("SETTINGS",
            "Loaded host=[$shown] (stored=[${s.host}])")
    }

    Column(
        Modifier.fillMaxSize().background(Pal.Root)
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 18.dp, vertical = 22.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(Icons.AutoMirrored.Filled.ArrowBack, null,
                tint = Pal.TextPrimary,
                modifier = Modifier.clickable(onClick = onBack)
                    .padding(8.dp).size(20.dp))
            Text("设置", color = Pal.TextPrimary, fontSize = 19.sp,
                fontWeight = FontWeight.Bold)
        }

        if (!loaded) {
            Text("加载中…", color = Pal.TextSecondary, fontSize = 12.sp)
            return@Column
        }

        // ============ 信令服务器（自定义域名）
        Section("信令服务器") {
            Text(
                "默认使用内置地址。自建服务器或换了隧道域名时，在这里填写。" +
                    "留空恢复默认。",
                color = Pal.TextSecondary, fontSize = 11.sp,
            )
            Spacer(Modifier.height(8.dp))

            OutlinedTextField(
                value = hostDraft,
                onValueChange = {
                    hostDraft = it
                    hostDirty = true
                },
                label = { Text("域名 / IP", fontSize = 11.sp) },
                // ★ placeholder 给具体示例
                //
                // 出厂 SIGNAL_HOST 现在是 rtc.xiaoxue1.cc.cd（Cloudflare 隧道），
                // 这里给样例是防止用户改了之后忘了原本是什么。
                placeholder = {
                    Text(
                        "rtc.xiaoxue1.cc.cd 或 192.168.1.100",
                        fontSize = 12.sp,
                    )
                },
                // 磁盘里没存过时，明确告知"这是出厂默认"
                supportingText = if (isDefaultHost) {
                    {
                        Text(
                            "当前使用出厂默认地址",
                            fontSize = 10.sp,
                            color = Pal.TextSecondary,
                        )
                    }
                } else null,
                singleLine = true,
                textStyle = TextStyle(
                    color = Pal.TextPrimary, fontSize = 14.sp,
                    fontFamily = FontFamily.Monospace,
                ),
                shape = RoundedCornerShape(12.dp),
                keyboardOptions = KeyboardOptions(
                    keyboardType = KeyboardType.Uri,
                    imeAction = ImeAction.Done,
                ),
                colors = fieldColors(),
                modifier = Modifier.fillMaxWidth(),
            )

            Spacer(Modifier.height(8.dp))
            Row(
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                OutlinedTextField(
                    value = portDraft,
                    onValueChange = {
                        portDraft = it.filter { c -> c.isDigit() }.take(5)
                        hostDirty = true
                    },
                    label = { Text("端口", fontSize = 11.sp) },
                    singleLine = true,
                    textStyle = TextStyle(
                        color = Pal.TextPrimary, fontSize = 14.sp,
                        fontFamily = FontFamily.Monospace,
                    ),
                    shape = RoundedCornerShape(12.dp),
                    keyboardOptions = KeyboardOptions(
                        keyboardType = KeyboardType.Number),
                    colors = fieldColors(),
                    modifier = Modifier.width(110.dp),
                )
                Text("TLS", color = Pal.TextSecondary, fontSize = 13.sp)
                Switch(
                    checked = tlsDraft,
                    onCheckedChange = {
                        tlsDraft = it
                        hostDirty = true
                    },
                    colors = SwitchDefaults.colors(
                        checkedThumbColor = Color.White,
                        checkedTrackColor = Pal.Accent,
                        uncheckedThumbColor = Color(0xFF6B7789),
                        uncheckedTrackColor = Color(0xFF232A35),
                    ),
                )
            }

            Spacer(Modifier.height(10.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                ActionChip(
                    "保存",
                    primary = true,
                    enabled = hostDirty,
                    modifier = Modifier.weight(1f),
                ) {
                    // ★ 空格不再静默清空
                    //
                    // 早期：`hostDraft.trim().ifBlank { "" }` —— 用户
                    // 不小心删光再点保存，磁盘数据就被空串覆盖了，
                    // 之后连接报 `Invalid URL host: ""`。
                    //
                    // 现在：空输入直接拒绝保存并给出提示，
                    // 必须显式点「恢复默认」才会清空。
                    val finalHost = hostDraft.trim()
                    // ★★★ 数据链路日志（用户要求必须能在 Logcat 看到）
                    android.util.Log.d("SETTINGS",
                        "Saving host: [$finalHost] port=[$portDraft] " +
                        "tls=[$tlsDraft]")
                    com.stxdesk.remote.util.AppLog.i("SETTINGS",
                        "Saving host = [$finalHost]")
                    if (finalHost.isBlank()) {
                        updateMsg = "服务器地址不能为空。" +
                            "请填入域名或 IP；如果要清空请点「恢复默认」。"
                    } else {
                        // 用户可能把端口写进 host 了，这里提取一次
                        val portFromInput =
                            store.extractPort(finalHost)
                        val finalPort = if (portFromInput in 1..65535) {
                            portFromInput
                        } else {
                            portDraft.toIntOrNull() ?: defaultPort
                        }
                        val cleaned = store.cleanHost(finalHost)
                        android.util.Log.d("SETTINGS",
                            "cleaned=[$cleaned] portFromInput=$portFromInput " +
                            "finalPort=$finalPort")
                        scope.launch {
                            store.setHost(cleaned)
                            store.setPort(finalPort)
                            store.setTls(tlsDraft)
                            // 回读确认
                            val back = store.snapshot()
                            android.util.Log.d("SETTINGS",
                                "after save: host=[${back.host}] " +
                                "port=${back.port} tls=${back.tls}")
                            com.stxdesk.remote.util.AppLog.i("SETTINGS",
                                "Saved. Readback host=[${back.host}] " +
                                "port=${back.port}")
                        }
                        s = s.copy(
                            host = cleaned,
                            port = finalPort,
                            tls = tlsDraft,
                        )
                        hostDraft = cleaned
                        portDraft = finalPort.toString()
                        updateMsg = "已保存：$cleaned:$finalPort"
                        hostDirty = false
                    }
                }
                ActionChip("恢复默认", modifier = Modifier.weight(1f)) {
                    // ★ 恢复出厂值
                    //
                    // 注意：FactoryDefaults.SIGNAL_HOST 现在是**空字符串**。
                    // 不再写死任何历史域名（那是已废弃的旧主站，
                    // 硬编码会把用户锁死在一个连不上的服务器上）。
                    //
                    // 恢复后如果为空，必须明确提示用户去填，
                    // 不能静默失败。
                    val fh = com.stxdesk.remote.data.FactoryDefaults.SIGNAL_HOST
                    val fp = com.stxdesk.remote.data.FactoryDefaults.SIGNAL_PORT
                    val ft = com.stxdesk.remote.data.FactoryDefaults.SIGNAL_TLS

                    hostDraft = fh
                    portDraft = fp.toString()
                    tlsDraft = ft
                    hostDirty = true
                    scope.launch {
                        store.setHost(fh)
                        store.setPort(fp)
                        store.setTls(ft)
                    }
                    s = s.copy(host = fh, port = fp, tls = ft)

                    updateMsg = if (fh.isBlank()) {
                        "已清空服务器配置。请手动填写你的信令服务器域名，或扫码导入。"
                    } else {
                        "已恢复到出厂服务器配置"
                    }

                }
            }

            Spacer(Modifier.height(10.dp))
            ActionChip("查看服务器配置", modifier = Modifier.fillMaxWidth()) {
                showServerDialog = true
            }

            if (hostDirty) {
                Spacer(Modifier.height(6.dp))
                Text(
                    "有未保存的改动，点「保存」后下次连接生效",
                    color = Pal.Warn, fontSize = 10.sp,
                )
            }
        }

        // ============ 鼠标控制
        Section("鼠标控制") {
            Text(
                "绝对：手指位置直接对应屏幕位置，点击即到位。\n" +
                    "相对：手指滑动 = 鼠标位移，适合游戏和精细操作。",
                color = Pal.TextSecondary, fontSize = 11.sp,
            )
            Spacer(Modifier.height(6.dp))
            Segmented(
                options = listOf(
                    Dc.COORD_RATIO to "绝对",
                    Dc.COORD_REL to "相对",
                ),
                selected = s.mouseMode,
            ) { v ->
                s = s.copy(mouseMode = v)
                scope.launch { store.setMouseMode(v) }
            }

            // ---- 灵敏度（只对相对模式有意义）
            if (s.mouseMode == Dc.COORD_REL) {
                Spacer(Modifier.height(12.dp))
                Text(
                    "灵敏度  ${"%.1f".format(s.mouseSensitivity)}×",
                    color = Pal.TextPrimary, fontSize = 12.sp,
                )
                Text(
                    "小于 1 更精细（适合点小按钮），大于 1 更省力" +
                        "（适合跨屏移动）。",
                    color = Color(0xFF4A5568), fontSize = 10.sp,
                )
                Spacer(Modifier.height(6.dp))
                Slider(
                    value = s.mouseSensitivity,
                    onValueChange = { v ->
                        s = s.copy(mouseSensitivity = v)
                        scope.launch { store.setMouseSensitivity(v) }
                    },
                    valueRange = 0.3f..3.0f,
                    steps = 26,
                    colors = SliderDefaults.colors(
                        thumbColor = Pal.Accent,
                        activeTrackColor = Pal.Accent,
                        inactiveTrackColor = Color(0xFF232A35),
                    ),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }

        // ============ 画面偏好
        Section("画面偏好") {
            Text(
                "帧率优先：降分辨率保 60fps，适合看视频/操作动画。\n" +
                    "画质优先：保清晰度，适合看文档/写代码。",
                color = Pal.TextSecondary, fontSize = 11.sp,
            )
            Spacer(Modifier.height(6.dp))
            Segmented(
                options = listOf(
                    "fps" to "帧率",
                    "balance" to "平衡",
                    "quality" to "画质",
                ),
                selected = s.videoPref,
            ) { v ->
                s = s.copy(videoPref = v)
                scope.launch { store.setVideoPref(v) }
            }
            val pref = Dc.VIDEO_PREFS[s.videoPref]
            if (pref != null) {
                Spacer(Modifier.height(6.dp))
                Text(
                    "当前将协商 ${pref.first} fps · 最大宽度 ${pref.second}px · " +
                        "${pref.third / 1000}.0 Mbps",
                    color = Pal.TextSecondary, fontSize = 10.sp,
                )
            }
        }

        // ============ 外观主题
        Section("外观主题") {
            Text(
                "深色适合暗环境（长时间看不刺眼），\n" +
                    "浅色适合白天亮光下。自动跟随系统。",
                color = Pal.TextSecondary, fontSize = 11.sp,
            )
            Spacer(Modifier.height(6.dp))
            Segmented(
                options = listOf(
                    "dark" to "深色",
                    "light" to "浅色",
                    "auto" to "跟随系统",
                ),
                selected = s.theme,
            ) { v ->
                s = s.copy(theme = v)
                scope.launch { store.setTheme(v) }
            }

            Spacer(Modifier.height(12.dp))
            Text("强调色", color = Pal.TextPrimary, fontSize = 12.sp)
            Spacer(Modifier.height(7.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(9.dp)) {
                ACCENT_CHOICES.forEach { (name, argb) ->
                    val picked = (s.accentColor == argb)
                    Box(
                        Modifier
                            .size(30.dp)
                            .background(Color(argb), CircleShape)
                            .then(
                                if (picked) Modifier.border(
                                    2.dp, Pal.TextPrimary, CircleShape)
                                else Modifier
                            )
                            .clickable {
                                s = s.copy(accentColor = argb)
                                scope.launch { store.setAccentColor(argb) }
                            },
                    )
                }
            }
            if (s.accentColor != 0) {
                Spacer(Modifier.height(8.dp))
                Text(
                    "点「恢复默认」可回到主题自带色",
                    color = Color(0xFF4A5568), fontSize = 10.sp,
                )
                Spacer(Modifier.height(6.dp))
                ActionChip("恢复默认强调色", modifier = Modifier.fillMaxWidth()) {
                    s = s.copy(accentColor = 0)
                    scope.launch { store.setAccentColor(0) }
                }
            }
        }

        // ============ 屏幕方向与显示
        Section("屏幕方向与显示") {
            Text(
                "自动：跟随手机传感器。\n" +
                    "锁横屏：看宽屏桌面最舒服（推荐）。\n" +
                    "锁竖屏：单手握持时方便，但桌面会被缩小。",
                color = Pal.TextSecondary, fontSize = 11.sp,
            )
            Spacer(Modifier.height(6.dp))
            Segmented(
                options = listOf(
                    "auto" to "自动",
                    "landscape" to "锁横屏",
                    "portrait" to "锁竖屏",
                ),
                selected = s.orientation,
            ) { v ->
                s = s.copy(orientation = v, lockLandscape = (v == "landscape"))
                scope.launch { store.setOrientation(v) }
            }
            ToggleRow(
                title = "沉浸式全屏",
                subtitle = "隐藏状态栏与导航栏，画面边缘到边缘。\n" +
                    "从屏幕边缘滑入可临时呼出。",
                checked = s.immersive,
            ) { on ->
                s = s.copy(immersive = on)
                scope.launch { store.setImmersive(on) }
            }
            ToggleRow(
                title = "局域网无损画质",
                subtitle = "P2P 直连时码率拉到 32Mbps、不降采样。\n" +
                    "仅在同网段直连时生效，走中继时自动忽略。",
                checked = s.lanLossless,
            ) { on ->
                s = s.copy(lanLossless = on)
                scope.launch { store.setLanLossless(on) }
            }
            ToggleRow(
                title = "静音远端声音",
                subtitle = "保持音频轨道但不出声",
                checked = s.muteRemoteAudio,
            ) { on ->
                s = s.copy(muteRemoteAudio = on)
                scope.launch { store.setMuteRemoteAudio(on) }
            }
        }

        // ============ 音频
        Section("音频与麦克风") {
            ToggleRow(
                title = "传输电脑声音",
                subtitle = "把被控端的系统声音传过来",
                checked = s.audioOn,
            ) { on ->
                s = s.copy(audioOn = on)
                scope.launch { store.setAudio(on) }
            }
            ToggleRow(
                title = "麦克风对讲",
                subtitle = "把你的声音送到被控端（第三阶段支持）",
                checked = s.micOn,
            ) { on ->
                s = s.copy(micOn = on)
                scope.launch { store.setMic(on) }
            }
        }

        // ============ 剪贴板
        Section("剪贴板") {
            ToggleRow(
                title = "双向同步",
                subtitle = "手机复制自动同步到电脑，电脑复制自动同步到手机",
                checked = s.clipboardSync,
            ) { on ->
                s = s.copy(clipboardSync = on)
                scope.launch { store.setClipboard(on) }
            }
        }

        // ============ 手势与防误触
        Section("手势与防误触") {
            ToggleRow(
                title = "边缘防误触",
                subtitle = "屏幕最边缘 ${s.edgeDp.toInt()}dp 不响应点击，避免全面屏手掌误触",
                checked = s.edgeGuard,
            ) { on ->
                s = s.copy(edgeGuard = on)
                scope.launch { store.setEdgeGuard(on) }
            }
            ToggleRow(
                title = "双指上下滑 = 滚轮",
                subtitle = "双指滑动映射为鼠标滚轮",
                checked = s.twoFingerScroll,
            ) { on ->
                s = s.copy(twoFingerScroll = on)
                scope.launch { store.setTwoFingerScroll(on) }
            }
            ToggleRow(
                title = "三指轻触呼出键盘",
                subtitle = "三指同时轻点屏幕唤起软键盘",
                checked = s.threeFingerKeyboard,
            ) { on ->
                s = s.copy(threeFingerKeyboard = on)
                scope.launch { store.setThreeFingerKeyboard(on) }
            }
            ToggleRow(
                title = "四指轻触退出会话",
                subtitle = "四指同时轻点立即断开（防误触时建议保留）",
                checked = s.fourFingerExit,
            ) { on ->
                s = s.copy(fourFingerExit = on)
                scope.launch { store.setFourFingerExit(on) }
            }
            ToggleRow(
                title = "音量键控制远端音量",
                subtitle = "仅在开启音频传输时生效；关闭后音量键调本机",
                checked = s.volumeKeyMapping,
            ) { on ->
                s = s.copy(volumeKeyMapping = on)
                scope.launch { store.setVolumeKeyMapping(on) }
            }
        }

        // ============ 隐私
        Section("隐私与指纹") {
            Text(
                "P2P 公钥哈希",
                color = Pal.TextPrimary, fontSize = 13.sp,
            )
            Text(
                if (s.p2pKeyHash.isBlank()) "（连接建立后生成，可用于验证未遭中间人）"
                else s.p2pKeyHash,
                color = Pal.TextSecondary, fontSize = 11.sp,
                fontFamily = FontFamily.Monospace,
            )
            Spacer(Modifier.height(10.dp))
            ToggleRow(
                title = "保存画面预览",
                subtitle = "断开后保留最后一帧缩略图",
                checked = s.savePreview,
            ) { on ->
                s = s.copy(savePreview = on)
                scope.launch { store.setSavePreview(on) }
            }
            Spacer(Modifier.height(6.dp))
            BtnRow("清除所有预览图") {
                // 删掉 cache 目录下的预览
                val dir = java.io.File(ctx.cacheDir, "previews")
                dir.deleteRecursively()
            }
        }

        // ============ 系统权限
        Section("系统权限") {
            Text(
                "远控需要以下权限。缺任意一项都会导致「切后台就断」" +
                    "或「看不到画面」。",
                color = Pal.TextSecondary, fontSize = 11.sp,
            )
            Spacer(Modifier.height(8.dp))

            // ---- 通知权限（Android 13+）
            val notifyOk = if (Build.VERSION.SDK_INT < 33) true else
                ContextCompat.checkSelfPermission(
                    ctx, Manifest.permission.POST_NOTIFICATIONS
                ) == PackageManager.PERMISSION_GRANTED
            PermissionRow(
                title = "通知权限",
                ok = notifyOk,
                why = "前台服务通知被丢弃会导致切后台 30 秒必断",
                onFix = {
                    // ★ 不依赖 rememberLauncherForActivityResult
                    //
                    // 早期用 permLauncher.launch()，在 SettingsActivity
                    // 里点了没反应 —— launcher 需要宿主 Activity 实现
                    // ActivityResultRegistrar 并保证在 onCreate 之前
                    // 注册，Compose 里的 remember 在 Activity 重建后
                    // 可能拿到失效的注册句柄。
                    //
                    // 改成直接跳系统设置页：100% 有反应，用户手动开完
                    // 返回时 onResume 会重读状态。
                    openAppSettings(ctx)
                },
            )

            // ---- 麦克风（对讲）
            val micOk = ContextCompat.checkSelfPermission(
                ctx, Manifest.permission.RECORD_AUDIO
            ) == PackageManager.PERMISSION_GRANTED
            PermissionRow(
                title = "麦克风",
                ok = micOk,
                why = "按住说话（对讲）需要；不给不影响看画面",
                soft = true,
                onFix = { openAppSettings(ctx) },
            )

            // ---- 电池优化豁免（Doze 会冻结后台）
            val pm = ctx.getSystemService(android.content.Context.POWER_SERVICE)
                as android.os.PowerManager
            val battOk = pm.isIgnoringBatteryOptimizations(ctx.packageName)
            PermissionRow(
                title = "电池优化豁免",
                ok = battOk,
                why = "未豁免时 Doze 会冻结后台，几分钟后可能断连",
                soft = true,
                onFix = { openBatterySettings(ctx) },
            )

            Spacer(Modifier.height(10.dp))
            BtnRow("打开完整自检") {
                ctx.startActivity(
                    android.content.Intent(ctx, DiagnosticsActivity::class.java))
            }
        }

        // ============ 关于
        Section("关于") {
            KeyValue("版本", BuildConfig.VERSION_NAME)

            Spacer(Modifier.height(8.dp))
            ActionChip(
                if (checking) "检查中…" else "检查更新",
                primary = true,
                enabled = !checking,
                modifier = Modifier.fillMaxWidth(),
            ) {
                scope.launch {
                    checking = true
                    updateMsg = ""
                    updateMsg = checkForUpdate(ctx)
                    checking = false
                }
            }
            // ---- 立即更新（APK 自更新）
            //
            // 用系统 DownloadManager 下载（通知栏有进度），
            // 完成后 FileProvider 交给系统安装器。
            // 比自绘进度条可靠：断点续传、重试、App 被杀也能下完。
            //
            // 只在"检查出有新版"时显示，避免用户误以为随时能更新。
            if (updateMsg.startsWith("发现新版本")) {
                Spacer(Modifier.height(8.dp))
                ActionChip("立即更新", primary = true,
                    modifier = Modifier.fillMaxWidth()) {
                    com.stxdesk.remote.update.ApkUpdater.start(
                        ctx,
                        "https://github.com/Mint-xx/stxdesk/releases/" +
                            "latest/download/stxdesk.apk",
                    ) { msg -> updateMsg = msg }
                }
            }

            if (updateMsg.isNotBlank()) {
                Spacer(Modifier.height(6.dp))
                Text(
                    updateMsg,
                    color = if (updateMsg.startsWith("发现")) Pal.Ok
                    else Pal.TextSecondary,
                    fontSize = 11.sp, lineHeight = 15.sp,
                )
            }
            KeyValue("传输", "WebRTC P2P（画面不经服务器）")
            KeyValue("视频编码", "H.264（Android 硬解）")
            KeyValue("信令", "WSS over Cloudflare Tunnel")
            Spacer(Modifier.height(8.dp))
            BtnRow("查看运行日志") {
                ctx.startActivity(
                    android.content.Intent(ctx, LogActivity::class.java))
            }
            Spacer(Modifier.height(6.dp))
            BtnRow("上传日志给开发者") {
                scope.launch {
                    uploadMsg = "正在上传…"
                    uploadMsg = com.stxdesk.remote.util.LogUploader
                        .upload(ctx)
                }
            }
            if (uploadMsg.isNotBlank()) {
                Spacer(Modifier.height(4.dp))
                Text(uploadMsg, color = Pal.TextSecondary,
                    fontSize = 10.sp, lineHeight = 14.sp)
            }
            Spacer(Modifier.height(6.dp))
            BtnRow("清除访问码") {
                scope.launch { store.clearPin() }
                s = s.copy(pin = "")
            }
        }

        Spacer(Modifier.height(20.dp))
    }

    // ============ 服务器配置弹窗
    if (showServerDialog) {
        ServerConfigDialog(
            host = s.host.ifBlank { defaultHost },
            port = if (s.host.isBlank()) defaultPort else s.port,
            tls = if (s.host.isBlank()) defaultTls else s.tls,
            isCustom = s.host.isNotBlank(),
            onDismiss = { showServerDialog = false },
        )
    }
}

/**
 * 服务器配置清单弹窗。
 *
 * 展示三层信息：
 *   ① 信令（WS 地址）—— 从 DataStore / BuildConfig 拼出来
 *   ② STUN —— 硬编码的公共 STUN（与被控端 config.py 的 DEFAULTS 一致）
 *   ③ TURN —— 通常为空，需要用户在被控端自建
 *
 * 为什么 STUN/TURN 是写死的：
 *   它们在**被控端** config.json 里配置，APK 拿不到。
 *   信令 welcome 帧里会下发 iceServers，但设置页打开时可能还没连接。
 *   这里展示的是"默认值 + 提示"，真实生效值以 welcome 为准。
 */
@Composable
private fun ServerConfigDialog(
    host: String,
    port: Int,
    tls: Boolean,
    isCustom: Boolean,
    onDismiss: () -> Unit,
) {
    val scheme = if (tls) "wss" else "ws"
    val wsUrl = "$scheme://$host:$port/ws"

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Pal.Card,
        shape = RoundedCornerShape(18.dp),
        title = {
            Text(
                "服务器配置",
                color = Pal.TextPrimary,
                fontSize = 16.sp,
                fontWeight = FontWeight.SemiBold,
            )
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                // ---- 信令
                ConfigBlock(
                    label = "信令服务器（WebSocket）",
                    value = wsUrl,
                    note = if (isCustom) "自定义" else "内置默认",
                    highlight = true,
                )

                // ---- STUN
                ConfigBlock(
                    label = "STUN",
                    value = "stun:stun.l.google.com:19302\n" +
                        "stun:stun.cloudflare.com:3478",
                    note = "用于 NAT 打洞，公共服务器",
                )

                // ---- TURN
                ConfigBlock(
                    label = "TURN",
                    value = "（未配置）",
                    note = "对称型 NAT 需要中继兜底。\n" +
                        "在被控端 config.json 的 turn 字段填写，" +
                        "连接时自动下发。",
                    dim = true,
                )

                // ---- 说明
                Box(
                    Modifier.fillMaxWidth()
                        .background(Color(0xFF14181F), RoundedCornerShape(10.dp))
                        .padding(11.dp)
                ) {
                    Text(
                        "实际生效的 ICE 服务器由被控端在握手时下发。" +
                            "此页展示的是当前配置与默认值。",
                        color = Color(0xFF5A6478),
                        fontSize = 10.sp,
                        lineHeight = 15.sp,
                    )
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) {
                Text("关闭", color = Pal.Accent, fontSize = 13.sp)
            }
        },
    )
}

@Composable
private fun ConfigBlock(
    label: String,
    value: String,
    note: String = "",
    highlight: Boolean = false,
    dim: Boolean = false,
) {
    Column(
        Modifier.fillMaxWidth()
            .background(
                if (highlight) Color(0xFF1A2330) else Color(0xFF14181F),
                RoundedCornerShape(10.dp),
            )
            .border(
                1.dp,
                if (highlight) Color(0xFF2A3E5A) else Color.Transparent,
                RoundedCornerShape(10.dp),
            )
            .padding(11.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Text(
            label,
            color = if (dim) Color(0xFF5A6478) else Pal.TextSecondary,
            fontSize = 10.sp,
            fontWeight = FontWeight.Medium,
        )
        Text(
            value,
            color = if (dim) Color(0xFF6B7789) else Pal.TextPrimary,
            fontSize = 11.5.sp,
            fontFamily = FontFamily.Monospace,
            lineHeight = 16.sp,
        )
        if (note.isNotBlank()) {
            Text(
                note,
                color = Color(0xFF4A5568),
                fontSize = 9.5.sp,
                lineHeight = 14.sp,
            )
        }
    }
}

/** 通用动作按钮（带禁用态）。 */
@Composable
private fun ActionChip(
    label: String,
    primary: Boolean = false,
    enabled: Boolean = true,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    val bg = when {
        !enabled -> Color(0xFF1A1F27)
        primary -> Pal.Accent
        else -> Color(0xFF232A35)
    }
    Box(
        modifier
            .height(40.dp)
            .background(bg, RoundedCornerShape(10.dp))
            .clickable(enabled = enabled, onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            label,
            color = when {
                !enabled -> Color(0xFF4A5568)
                primary -> Color.White
                else -> Pal.TextPrimary
            },
            fontSize = 12.sp,
            fontWeight = if (primary) FontWeight.SemiBold else FontWeight.Normal,
        )
    }
}

// ---------------------------------------------------------------- 组件
@Composable
private fun Section(title: String, content: @Composable () -> Unit) {
    Column(
        Modifier.fillMaxWidth()
            .background(Pal.Card, RoundedCornerShape(14.dp))
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Text(title, color = Pal.TextPrimary, fontSize = 13.sp,
            fontWeight = FontWeight.SemiBold)
        Spacer(Modifier.height(2.dp))
        content()
    }
}

@Composable
private fun Segmented(
    options: List<Pair<String, String>>,
    selected: String,
    onSelect: (String) -> Unit,
) {
    Row(
        Modifier.fillMaxWidth()
            .background(Color(0xFF10141A), RoundedCornerShape(10.dp))
            .padding(3.dp),
        horizontalArrangement = Arrangement.spacedBy(3.dp),
    ) {
        options.forEach { (value, label) ->
            val active = value == selected
            Box(
                Modifier
                    .weight(1f)
                    .background(
                        if (active) Pal.Accent else Color.Transparent,
                        RoundedCornerShape(8.dp))
                    .clickable { onSelect(value) }
                    .padding(vertical = 9.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    label,
                    color = if (active) Color.White else Pal.TextSecondary,
                    fontSize = 12.sp,
                    fontWeight = if (active) FontWeight.SemiBold
                    else FontWeight.Normal,
                )
            }
        }
    }
}

@Composable
private fun ToggleRow(
    title: String,
    subtitle: String,
    checked: Boolean,
    onChange: (Boolean) -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(title, color = Pal.TextPrimary, fontSize = 13.sp)
            Text(subtitle, color = Pal.TextSecondary, fontSize = 10.sp)
        }
        Switch(
            checked = checked,
            onCheckedChange = onChange,
            colors = SwitchDefaults.colors(
                checkedThumbColor = Color.White,
                checkedTrackColor = Pal.Accent,
                uncheckedThumbColor = Color(0xFF6B7789),
                uncheckedTrackColor = Color(0xFF232A35),
            ),
        )
    }
}

@Composable
private fun KeyValue(k: String, v: String) {
    Row(Modifier.fillMaxWidth().padding(vertical = 3.dp)) {
        Text(k, color = Pal.TextSecondary, fontSize = 12.sp,
            modifier = Modifier.width(96.dp))
        Text(v, color = Pal.TextPrimary, fontSize = 12.sp)
    }
}

@Composable
private fun BtnRow(label: String, onClick: () -> Unit) {
    Box(
        Modifier.fillMaxWidth()
            .background(Color(0xFF232A35), RoundedCornerShape(10.dp))
            .clickable(onClick = onClick)
            .padding(vertical = 11.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(label, color = Pal.TextPrimary, fontSize = 12.sp)
    }
}

/**
 * 权限状态行。
 *
 * @param ok   已授权
 * @param soft true = 不影响核心功能（黄点 + 「建议」）
 */
@Composable
private fun PermissionRow(
    title: String,
    ok: Boolean,
    why: String,
    soft: Boolean = false,
    onFix: () -> Unit,
) {
    Row(
        Modifier.fillMaxWidth()
            .background(Color(0xFF14181F), RoundedCornerShape(11.dp))
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Box(
            Modifier
                .padding(top = 4.dp)
                .size(8.dp)
                .background(
                    if (ok) Pal.Ok else if (soft) Pal.Warn else Pal.Err,
                    CircleShape,
                )
        )
        Spacer(Modifier.width(10.dp))
        Column(Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    title, color = Pal.TextPrimary, fontSize = 12.5.sp,
                    fontWeight = FontWeight.Medium,
                )
                if (!ok && soft) {
                    Spacer(Modifier.width(6.dp))
                    Text(
                        "建议", color = Pal.Warn, fontSize = 9.sp,
                        modifier = Modifier
                            .background(Color(0x22D29922),
                                RoundedCornerShape(6.dp))
                            .padding(horizontal = 5.dp, vertical = 1.dp),
                    )
                }
            }
            Text(
                why, color = Color(0xFF4A5568), fontSize = 10.sp,
                lineHeight = 14.sp,
            )
        }
        if (!ok) {
            Spacer(Modifier.width(8.dp))
            Box(
                Modifier
                    .background(Pal.Accent, RoundedCornerShape(8.dp))
                    .clickable(onClick = onFix)
                    .padding(horizontal = 11.dp, vertical = 6.dp),
            ) {
                Text("去授权", color = Color.White, fontSize = 11.sp)
            }
        }
    }
}


/**
 * 检查更新。
 *
 * 为什么用 suspend + Dispatchers.IO
 * ================================
 * 网络请求必须离开主线程，否则界面卡住（用户会以为按钮没反应）。
 *
 * 更新源固定指向 GitHub Releases 的 version.json —— 与 EXE 端
 * updater.DEFAULT_MANIFEST 同一个地址，保证两端看到同一个版本。
 */
suspend fun checkForUpdate(ctx: android.content.Context): String =
    kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
        val url = "https://github.com/Mint-xx/stxdesk/releases/latest/" +
            "download/version.json"
        try {
            val conn = java.net.URL(url).openConnection()
                as java.net.HttpURLConnection
            conn.connectTimeout = 8000
            conn.readTimeout = 8000
            conn.setRequestProperty("User-Agent", "stxdesk-android")
            conn.instanceFollowRedirects = true
            if (conn.responseCode !in 200..299) {
                return@withContext "检查失败：HTTP ${conn.responseCode}"
            }
            val text = conn.inputStream.bufferedReader()
                .use { it.readText() }
            val json = org.json.JSONObject(text)
            val latest = json.optString("version", "")
            val cur = com.stxdesk.remote.BuildConfig.VERSION_NAME
            if (latest.isBlank()) {
                return@withContext "检查失败：清单格式异常"
            }
            if (cmpVer(latest, cur) > 0) {
                "发现新版本 $latest（当前 $cur）\n" +
                    "请到 GitHub Releases 下载，或点下方链接"
            } else {
                "已是最新版本（$cur）"
            }
        } catch (e: Exception) {
            val msg = e.message ?: e.javaClass.simpleName
            "检查失败：${
                if (msg.contains("timeout", true)) "连接超时（网络可能被拦截）"
                else msg.take(60)
            }"
        }
    }


/** 比较版本号：返回 1 / 0 / -1。 */
fun cmpVer(a: String, b: String): Int {
    fun parse(v: String): List<Int> =
        v.split(".").map { s ->
            s.takeWhile { it.isDigit() }.toIntOrNull() ?: 0
        }
    val x = parse(a)
    val y = parse(b)
    for (i in 0 until maxOf(x.size, y.size)) {
        val p = x.getOrElse(i) { 0 }
        val q = y.getOrElse(i) { 0 }
        if (p != q) return if (p > q) 1 else -1
    }
    return 0
}


/**
 * 跳到本应用的系统设置页。
 *
 * 为什么不用运行时权限弹窗
 * ========================
 * `requestPermissions()` 只有在用户**没永久拒绝**过时才弹窗。
 * 一旦用户选过「不再询问」，再调就什么都不发生（返回立即 DENIED），
 * 用户会以为按钮坏了。
 *
 * 跳设置页是唯一 100% 有反应的做法。用户开完返回时
 * Activity 的 onResume 会重新读权限状态，UI 自动更新。
 */
fun openAppSettings(ctx: android.content.Context) {
    try {
        val i = android.content.Intent(
            android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS
        ).apply {
            data = android.net.Uri.parse("package:${ctx.packageName}")
            addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        ctx.startActivity(i)
    } catch (e: Exception) {
        // 极少数 ROM 没有这个页面，退到应用列表
        try {
            ctx.startActivity(
                android.content.Intent(
                    android.provider.Settings.ACTION_SETTINGS
                ).addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)
            )
        } catch (_: Exception) {
        }
    }
}


/**
 * 打开电池优化设置。
 *
 * 为什么需要降级链
 * ================
 * `ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` 虽然能弹一个
 * "是否允许后台运行"的对话框，但它有严格限制：
 *   · 部分 ROM（MIUI / EMUI / ColorOS）直接 SecurityException
 *   · Google Play 上架政策不允许滥用这个 intent
 *   · 部分机型需要 MANAGE_EXTERNAL_STORAGE 同级权限才响应
 *
 * 所以三级降级：
 *   ① 直接请求豁免（体验最好，一次弹窗）
 *   ② 跳到"电池优化"列表页（用户自己找本应用）
 *   ③ 跳到应用详情页（一定有，兜底）
 */
fun openBatterySettings(ctx: android.content.Context) {
    // ① 请求豁免
    try {
        ctx.startActivity(
            android.content.Intent(
                android.provider.Settings
                    .ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS
            ).apply {
                data = android.net.Uri.parse("package:${ctx.packageName}")
                addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)
            })
        return
    } catch (_: Exception) {
    }

    // ② 电池优化列表
    try {
        ctx.startActivity(
            android.content.Intent(
                android.provider.Settings
                    .ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS
            ).addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK))
        return
    } catch (_: Exception) {
    }

    // ③ 应用详情页（openAppSettings 里还有一层兜底）
    openAppSettings(ctx)
}

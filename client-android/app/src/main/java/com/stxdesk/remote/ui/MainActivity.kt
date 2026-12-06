package com.stxdesk.remote.ui

import android.Manifest
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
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
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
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
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.stxdesk.remote.data.DeviceRecord
import com.stxdesk.remote.data.DeviceStore
import com.stxdesk.remote.data.SettingsStore
import com.stxdesk.remote.data.Target
import com.stxdesk.remote.scan.ConnectUri
import com.stxdesk.remote.scan.ScanActivity
import com.stxdesk.remote.ui.screen.RemoteVideoActivity
import com.stxdesk.remote.ui.screen.SettingsActivity
import com.stxdesk.remote.ui.theme.Pal
import com.stxdesk.remote.ui.theme.StxDeskTheme
import kotlinx.coroutines.launch
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Bolt
import androidx.compose.material.icons.filled.DesktopWindows
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.WifiTethering
import androidx.compose.material3.Icon
import androidx.compose.ui.graphics.vector.ImageVector
import android.content.pm.ActivityInfo
import androidx.lifecycle.lifecycleScope

/**
 * 首页：设备码输入 + 扫码 + 历史 + 快捷入口。
 *
 * CrossDesk 的观感来自三件事：
 *  1. 大号等宽数字输入框（一眼看出是"输码"而不是"登录"）
 *  2. 底部主功能网格（不是列表）
 *  3. 深色 + 圆角 + 极少的颜色（只有一个强调蓝）
 */
class MainActivity : ComponentActivity() {

    private lateinit var store: SettingsStore
    private val scanLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        if (result.resultCode == RESULT_OK) {
            scanned.value = result.data?.getStringExtra("scan_result")
        }
    }
    private val scanned = mutableStateOf<String?>(null)

    /** 设备列表版本号：删除一条后自增，触发 Compose 重组重新读列表。 */
    private val devicesRefresh = mutableStateOf(0)

    /** DeviceStore 只用一份实例（它内部持有 DataStore 单例）。 */
    private val deviceStore by lazy { DeviceStore.get(this) }

    // ---- 主题（从 DataStore 读，驱动全局配色）
    private var themeMode by mutableStateOf("dark")
    private var accentColor by mutableStateOf(0)

    /**
     * 从 DataStore 刷新主题。
     *
     * onCreate 与 onResume 都调用 —— 用户从设置页改完主题返回时必须
     * 立刻生效，否则要杀进程重开才看到变化。
     */
    private fun refreshTheme() {
        lifecycleScope.launch {
            val s = runCatching { store.snapshot() }.getOrNull() ?: return@launch
            themeMode = s.theme
            accentColor = s.accentColor
        }
    }

    override fun onResume() {
        super.onResume()
        refreshTheme()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        store = SettingsStore(applicationContext)
        // 首次进入就读主题（onResume 也会调，但那时可能已画了一帧深色）
        refreshTheme()

        // Android 13+ 需要显式申请通知权限，否则前台服务的通知不显示
        if (Build.VERSION.SDK_INT >= 33) {
            registerForActivityResult(ActivityResultContracts.RequestPermission()) {}
                .launch(Manifest.permission.POST_NOTIFICATIONS)
        }

        // 系统用 stxdesk:// 拉起时直接带参数
        runCatching {
            intent?.data?.toString()?.let { scanned.value = it }
        }

        setContent {
            // ★ 主题必须在 Activity 自己的 setContent 作用域里读。
            //   HomeScreen 是外部顶层 Composable，访问不到 Activity 的
            //   private 字段 —— 之前把读取写在 HomeScreen 里编译不过。
            //
            //   用 LaunchedEffect + DataStore 快照：首次组合时读一次，
            //   用户从设置页返回时 MainActivity.onResume 会重新读
            //   （见 refreshTheme）。
            StxDeskTheme(mode = themeMode, accent = accentColor) {
                HomeScreen(
                    store = store,
                    incomingUri = scanned.value,
                    onConsumeUri = { scanned.value = null },
                    onConnect = { target ->
                        startActivity(RemoteVideoActivity.intent(this, target))
                    },
                    onScan = {
                        scanLauncher.launch(Intent(this, ScanActivity::class.java))
                    },
                    onSettings = {
                        startActivity(Intent(this, SettingsActivity::class.java))
                    },
                    onWol = {
                        startActivity(Intent(this, WakeOnLanActivity::class.java))
                    },
                    refreshTick = devicesRefresh.value,
                    onDeleteDevice = { id ->
                        // 删除一条「我的设备」记录
                        lifecycleScope.launch {
                            deviceStore.remove(id)
                            devicesRefresh.value++
                        }
                    },
                )
            }
        }
    }
}

@Composable
fun HomeScreen(
    store: SettingsStore,
    incomingUri: String?,
    onConsumeUri: () -> Unit,
    onConnect: (Target) -> Unit,
    onScan: () -> Unit,
    onSettings: () -> Unit,
    onWol: () -> Unit,
    onDeleteDevice: (String) -> Unit = {},
    refreshTick: Int = 0,
) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()

    var deviceId by remember { mutableStateOf("") }
    var pin by remember { mutableStateOf("") }
    var host by remember { mutableStateOf("") }
    var port by remember { mutableStateOf("443") }
    var tls by remember { mutableStateOf(true) }
    var showAdvanced by remember { mutableStateOf(false) }
    // ★ 用 DeviceStore 而不是 SettingsStore.history：
    //   前者支持用户备注（"家里台式机"）和持久密码，后者只是裸 id 列表。
    var devices by remember { mutableStateOf<List<DeviceRecord>>(emptyList()) }

    val deviceStore = remember { DeviceStore.get(ctx.applicationContext) }

    // refreshTick 变化时也要重跑：删除设备后需要刷新列表。
    // 用 Unit 做 key 只在首次组合时跑一次，删除后列表不更新。
    LaunchedEffect(Unit, refreshTick) {
        val s = store.snapshot()
        host = s.host
        deviceId = s.deviceId
        pin = s.pin
        port = s.port.toString()
        tls = s.tls
        devices = deviceStore.list()
    }

    // 扫码 / 外部链接带入
    LaunchedEffect(incomingUri) {
        val raw = incomingUri ?: return@LaunchedEffect
        val c = ConnectUri.parse(raw)
        if (c != null) {
            deviceId = c.deviceId
            if (c.pin.isNotBlank()) pin = c.pin
            if (c.host.isNotBlank()) host = c.host
            port = c.port.toString()
            tls = c.tls

            // ★ 扫码得到的 host/port 必须落盘
            //
            // 早期只填进界面变量，用户扫完码如果没点连接就退出，
            // 下次打开设置页又变成空的（因为 DataStore 里没有）。
            // 用户会以为"扫码没生效"。
            //
            // 这里把二维码里的完整信息写进 DataStore：
            //   · host / port / tls  → 设置页和后续连接都用它
            //   · deviceId / pin     → 首页预填 + 「我的设备」记录
            if (c.host.isNotBlank()) {
                runCatching {
                    store.setHost(c.host)
                    store.setPort(c.port)
                    store.setTls(c.tls)
                }
                com.stxdesk.remote.util.AppLog.i("SCAN",
                    "imported host=${c.host}:${c.port} tls=${c.tls}")
            }
            // 顺便存一条设备记录（带 pin），下次点一下就能连
            runCatching {
                store.saveTarget(
                    Target(
                        host = c.host.ifBlank { host },
                        port = c.port,
                        tls = c.tls,
                        deviceId = c.deviceId,
                        pin = c.pin.ifBlank { pin },
                    )
                )
            }
        }
        onConsumeUri()
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(Pal.Root)
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 22.dp, vertical = 28.dp),
        verticalArrangement = Arrangement.spacedBy(13.dp),
    ) {
        // ---- 品牌行
        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier.fillMaxWidth(),
        ) {
            LogoMark()
            Spacer(Modifier.width(11.dp))
            Column(Modifier.weight(1f)) {
                Text("stxdesk", color = Pal.TextPrimary, fontSize = 21.sp,
                    fontWeight = FontWeight.Bold)
                Text("远程控制", color = Pal.TextSecondary, fontSize = 11.sp)
            }
            IconButton(onClick = onSettings) {
                Icon(Icons.Filled.Settings, null,
                tint = Pal.TextSecondary,
                modifier = Modifier.size(19.dp))
            }
        }

        Spacer(Modifier.height(6.dp))

        // ---- 设备码
        Text("设备号", color = Pal.TextSecondary, fontSize = 12.sp)
        OutlinedTextField(
            value = deviceId,
            onValueChange = { deviceId = it.filter { c -> c.isDigit() }.take(9) },
            placeholder = { Text("请输入 9 位设备号", color = Color(0xFF4A5568),
                fontSize = 15.sp) },
            singleLine = true,
            textStyle = TextStyle(
                fontSize = 22.sp, fontWeight = FontWeight.Bold,
                fontFamily = FontFamily.Monospace, letterSpacing = 4.sp,
                textAlign = TextAlign.Center, color = Pal.TextPrimary,
            ),
            shape = RoundedCornerShape(14.dp),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
            colors = fieldColors(),
            modifier = Modifier.fillMaxWidth(),
        )

        Text("访问码", color = Pal.TextSecondary, fontSize = 12.sp)
        OutlinedTextField(
            value = pin,
            onValueChange = { pin = it.filter { c -> c.isDigit() }.take(8) },
            placeholder = { Text("被控端显示的密码", color = Color(0xFF4A5568),
                fontSize = 15.sp) },
            singleLine = true,
            textStyle = TextStyle(
                fontSize = 20.sp, fontWeight = FontWeight.Bold,
                fontFamily = FontFamily.Monospace, letterSpacing = 6.sp,
                textAlign = TextAlign.Center, color = Pal.TextPrimary,
            ),
            shape = RoundedCornerShape(14.dp),
            keyboardOptions = KeyboardOptions(
                keyboardType = KeyboardType.NumberPassword),
            colors = fieldColors(),
            modifier = Modifier.fillMaxWidth(),
        )

        // ---- 高级（折叠）
        Row(
            modifier = Modifier.fillMaxWidth()
                .clickable { showAdvanced = !showAdvanced }
                .padding(vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                if (showAdvanced) "▾ 高级设置" else "▸ 高级设置",
                color = Pal.TextSecondary, fontSize = 12.sp,
            )
        }
        if (showAdvanced) {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                OutlinedTextField(
                    value = host,
                    onValueChange = { host = it },
                    label = { Text("信令主机", fontSize = 11.sp) },
                    placeholder = { Text("填你的信令服务器域名", fontSize = 13.sp) },
                    singleLine = true,
                    shape = RoundedCornerShape(12.dp),
                    colors = fieldColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
                Row(
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    OutlinedTextField(
                        value = port,
                        onValueChange = {
                            port = it.filter { c -> c.isDigit() }.take(5)
                        },
                        label = { Text("端口", fontSize = 11.sp) },
                        singleLine = true,
                        shape = RoundedCornerShape(12.dp),
                        colors = fieldColors(),
                        keyboardOptions = KeyboardOptions(
                            keyboardType = KeyboardType.Number),
                        modifier = Modifier.width(120.dp),
                    )
                    Text("TLS", color = Pal.TextSecondary, fontSize = 13.sp)
                    Switch(checked = tls, onCheckedChange = { tls = it })
                }
            }
        }

        Spacer(Modifier.height(2.dp))

        // ---- 主按钮
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Button(
                onClick = {
                    val t = Target(
                        host = host.ifBlank { "" },
                        port = port.toIntOrNull() ?: 443,
                        tls = tls,
                        deviceId = deviceId.trim(),
                        pin = pin.trim(),
                    )
                    scope.launch {
                        store.saveTarget(t)
                        deviceStore.touch(t.deviceId, t.host, t.port, t.tls)
                        devices = deviceStore.list()
                    }
                    onConnect(t)
                },
                enabled = deviceId.length >= 6 && pin.isNotBlank(),
                shape = RoundedCornerShape(14.dp),
                colors = ButtonDefaults.buttonColors(
                    containerColor = Pal.Accent,
                    disabledContainerColor = Pal.CardHi,
                ),
                modifier = Modifier.weight(1f).height(52.dp),
            ) {
                Text("连接", fontSize = 16.sp, fontWeight = FontWeight.SemiBold)
            }
            Button(
                onClick = onScan,
                shape = RoundedCornerShape(14.dp),
                colors = ButtonDefaults.buttonColors(containerColor = Pal.CardHi),
                modifier = Modifier.width(92.dp).height(52.dp),
            ) {
                Text("扫码", fontSize = 14.sp)
            }
        }

        // ---- 功能网格
        Spacer(Modifier.height(8.dp))
        Text("快捷功能", color = Pal.TextSecondary, fontSize = 12.sp)
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            QuickTile(Icons.Filled.WifiTethering, "极速直连", "同网段秒连", Modifier.weight(1f)) {
                devices.firstOrNull()?.let { d ->
                    onConnect(
                        Target(
                            host = d.host.ifBlank {
                                host.ifBlank { "" }
                            },
                            port = d.port,
                            tls = d.tls,
                            deviceId = d.deviceId,
                            pin = d.pin.ifBlank { pin },
                        )
                    )
                }
            }
            QuickTile(Icons.Filled.Bolt, "网络唤醒", "叫醒关机电脑", Modifier.weight(1f), onWol)
        }
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            QuickTile(Icons.Filled.Folder, "文件传输", "会话内可浏览", Modifier.weight(1f)) {
                // 文件面板在会话里打开
            }
            QuickTile(Icons.Filled.Settings, "设置", "鼠标 / 画质", Modifier.weight(1f), onSettings)
        }

        // ---- 最近连接的设备（带用户备注 + 持久密码）
        if (devices.isNotEmpty()) {
            Spacer(Modifier.height(8.dp))
            Text("我的设备", color = Pal.TextSecondary, fontSize = 12.sp)
            devices.take(5).forEach { d ->
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(Pal.Card, RoundedCornerShape(12.dp))
                        .clickable {
                            onConnect(
                                Target(
                                    host = d.host.ifBlank {
                                        host.ifBlank { "" }
                                    },
                                    port = d.port,
                                    tls = d.tls,
                                    deviceId = d.deviceId,
                                    pin = d.pin.ifBlank { pin },
                                )
                            )
                        }
                        .padding(horizontal = 14.dp, vertical = 12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Icon(Icons.Filled.DesktopWindows, null,
                tint = Color.White,
                modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(10.dp))
                    Column(Modifier.weight(1f)) {
                        Text(
                            d.title,
                            color = Pal.TextPrimary,
                            fontSize = 14.sp,
                            maxLines = 1,
                        )
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(
                                d.deviceId,
                                color = Pal.TextSecondary,
                                fontSize = 11.sp,
                                fontFamily = FontFamily.Monospace,
                            )
                            if (d.pin.isNotBlank()) {
                                Spacer(Modifier.width(6.dp))
                                Text("已存密码", color = Pal.Ok, fontSize = 9.sp)
                            }
                        }
                    }
                    Text("连接", color = Pal.Accent, fontSize = 12.sp)
                    // ---- 删除
                    //
                    // 直接放一个图标而不是长按菜单：
                    // 长按在 Compose 里要 combinedClickable + 弹窗，
                    // 用户还不一定发现得了。一个 × 更直观。
                    //
                    // 点击区域用 30dp（略大于图标视觉），
                    // 避免误触到整行的「连接」。
                    Spacer(Modifier.width(8.dp))
                    Box(
                        Modifier
                            .size(30.dp)
                            .clickable {
                                onDeleteDevice(d.deviceId)
                            },
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(
                            "×",
                            color = Color(0xFF6B7789),
                            fontSize = 17.sp,
                            fontWeight = FontWeight.Medium,
                        )
                    }
                }
            }
        }

        Spacer(Modifier.height(14.dp))
        Text(
            "画面走 WebRTC 点对点直连，不经服务器中转",
            color = Color(0xFF4A5568), fontSize = 10.sp,
            modifier = Modifier.fillMaxWidth(), textAlign = TextAlign.Center,
        )
    }
}

/** 黑底白减号 Logo（与 EXE 图标同一视觉）。 */
@Composable
private fun LogoMark(size: Int = 38) {
    Box(
        Modifier
            .size(size.dp)
            .background(Color.Black, RoundedCornerShape((size / 4).dp)),
        contentAlignment = Alignment.Center,
    ) {
        Box(
            Modifier
                .size(width = (size * 0.52f).dp, height = (size * 0.085f).dp)
                .background(Color.White, RoundedCornerShape(2.dp))
        )
    }
}

@Composable
private fun QuickTile(
    icon: ImageVector, title: String, subtitle: String,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    Column(
        modifier = modifier
            .background(Pal.Card, RoundedCornerShape(14.dp))
            .clickable(onClick = onClick)
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(3.dp),
    ) {
        Icon(icon, null, tint = Pal.Accent,
            modifier = Modifier.size(19.dp))
        Text(title, color = Pal.TextPrimary, fontSize = 13.sp,
            fontWeight = FontWeight.Medium)
        Text(subtitle, color = Pal.TextSecondary, fontSize = 10.sp)
    }
}

@Composable
fun fieldColors() = OutlinedTextFieldDefaults.colors(
    focusedTextColor = Pal.TextPrimary,
    unfocusedTextColor = Pal.TextPrimary,
    focusedBorderColor = Pal.Accent,
    unfocusedBorderColor = Pal.Stroke,
    focusedContainerColor = Color(0xFF161B23),
    unfocusedContainerColor = Color(0xFF161B23),
    focusedLabelColor = Pal.Accent,
    unfocusedLabelColor = Pal.TextSecondary,
    cursorColor = Pal.Accent,
)

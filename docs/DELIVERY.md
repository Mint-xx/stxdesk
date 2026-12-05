# stxdesk 交付总览

对标 ToDesk / CrossDesk 的开箱即用商业级远控系统。

- **被控端**：Windows EXE（Python + PyQt5 + aiortc），独立运行，无需 Python 环境
- **控制端**：Android APK（纯原生 Kotlin + Jetpack Compose），**零 WebView**
- **传输**：媒体全程 WebRTC P2P 直连 UDP，信令复用现有 Cloudflare Tunnel

---

## 一、当前状态

| 模块 | 状态 | 验证 |
|---|---|---|
| 信令服务 + 协议 | ✅ | 13/13 自检 |
| 视频推流（mss → aiortc → H.264） | ✅ | 真对端收 12 帧 @1920×1080 |
| 三条 DataChannel | ✅ | input / bulk / ctrl 全部 open |
| 输入注入（鼠标/键盘/组合键） | ✅ | 真实注入本机 |
| 电源控制（关机/重启/睡眠/休眠/注销/锁定） | ✅ | 已实现，端到端可调 |
| 黑屏防窥 + 键鼠锁定 | ✅ | `SC_MONITORPOWER` + `BlockInput` |
| 剪贴板双向同步 | ✅ | 实测写入成功 |
| 文件浏览与传输 | ✅ | 列目录返回 29 项、C:/D: 盘符 |
| 多屏枚举与切换 | ✅ | 枚举 + 坐标偏移换算 |
| 网络唤醒 WOL | ✅ | MAC 探测 + 102 字节魔术包 |
| 二维码直连 | ✅ | 连接串生成 + 解析闭环 |
| EXE 图形界面 + 托盘 | ✅ | 已截图验证 |
| 自检与一键修复 | ✅ | 6 项检查，4/5 通过（自启未设为预期） |
| 自动更新 | ✅ | sha256 校验 + 原子替换 + 回滚 |
| APK 全部界面 | ✅ | 编译通过，43.4 MB APK 产出 |
| 打包与安装器 | ✅ | build.spec + setup.iss + release.py |

**端到端自检 25/25 全部通过**（`scripts/selftest_e2e.py`）。

---

## 二、目录结构

```
stxdesk/
├── server-python/                    被控端
│   ├── app.py                        入口（GUI / tray / headless）
│   ├── config.py                     配置 + 运行态 + HOST_TOKEN
│   ├── dcproto.py                    ★ DataChannel 统一协议（权威定义）
│   ├── layout.py                     悬浮遥控器布局（热更新）
│   ├── connect_info.py               连接串编解码 + 局域网判定
│   ├── qr_render.py                  二维码渲染
│   ├── power.py                      电源控制
│   ├── privacy.py                    黑屏防窥 + 键鼠锁定
│   ├── clipboard_sync.py             剪贴板双向
│   ├── filetransfer.py               文件浏览与传输
│   ├── wol.py                        网络唤醒
│   ├── audio.py                      系统声音采集
│   ├── diagnostics.py                自检与修复
│   ├── updater.py                    自动更新
│   ├── ui_main.py                    PyQt5 主界面 + 托盘
│   ├── webrtc_server.py              WebRTC 总装
│   ├── build.spec                    PyInstaller
│   ├── setup.iss                     Inno Setup 安装器
│   ├── signaling/                    信令层
│   ├── webrtc/                       PeerConnection + H.264 补丁
│   ├── capture/                      抓屏 + 多屏
│   ├── input/                        ★ input_engine / input_worker（复用旧项目）
│   ├── assets/                       icon.ico / layout.json
│   └── scripts/
│       ├── make_icons.py             黑底白减号图标生成
│       ├── release.py                一键发布
│       ├── selftest_signaling.py
│       ├── selftest_h264.py
│       └── selftest_e2e.py           ★ 25 项端到端
├── client-android/                   控制端
│   └── app/src/main/java/com/stxdesk/remote/
│       ├── StxApp.kt                 通知渠道 + 崩溃兜底
│       ├── data/
│       │   ├── Protocol.kt           信令协议模型
│       │   ├── DcProtocol.kt         ★ DataChannel 协议（与 dcproto.py 逐字一致）
│       │   └── SettingsStore.kt      DataStore 设置持久化
│       ├── signaling/SignalingClient.kt
│       ├── webrtc/
│       │   ├── WebRtcManager.kt      PeerConnection + 3 通道 + getStats
│       │   ├── ScreenKeepAliveService.kt  前台保活通知
│       │   └── Models.kt
│       ├── input/HardwareKeyMapper.kt  蓝牙键盘映射
│       ├── scan/{ConnectUri,ScanActivity}.kt
│       ├── util/WoL.kt
│       └── ui/
│           ├── MainActivity.kt       首页
│           ├── WakeOnLanActivity.kt  WOL 页
│           ├── screen/{RemoteVideoActivity,SettingsScreen}.kt
│           ├── panel/{LayoutModel,LayoutArrange,FloatingRemotePanel,
│           │          PowerPanel,FileBrowserPanel}.kt
│           ├── widget/LoadingOverlay.kt
│           └── theme/{Color,Theme}.kt
├── site/download.html                下载页（深色毛玻璃）
└── docs/
    ├── ARCHITECTURE.md               架构与信令协议
    ├── TUNNEL.md                     Cloudflare 复用 + TURN 兜底
    ├── STAGE2-WEBRTC.md              阶段二实现说明
    └── DELIVERY.md                   ← 本文
```

---

## 三、DataChannel 统一协议

被控端 `dcproto.py` 是唯一真相，Kotlin 端 `DcProtocol.kt` 逐字镜像。

```json
{"type":"mouse","action":"move","x":0.5,"y":0.25}
{"type":"mouse","action":"click","x":0.5,"y":0.25,"button":"left"}
{"type":"key","action":"press","key":"enter"}
{"type":"key","action":"combo","keys":["win","d"]}
{"type":"key","action":"type","text":"你好"}
{"type":"setting","key":"mouse_mode","value":"relative"}
{"type":"setting","key":"video_pref","value":"quality"}
{"type":"action","value":"switch_monitor","index":1}
{"type":"action","value":"black_screen"}
{"type":"action","value":"shutdown"}
{"type":"clipboard","action":"set","text":"内容"}
```

**兼容性**：`normalize()` 会把早期短键（`t`/`act`/`k`）折叠成规范键，
老控制端仍可用。

### 三条通道分工

| 通道 | 用途 | 特性 |
|---|---|---|
| `input` | 鼠标、键盘、设置、动作、剪贴板 | 可靠有序，低延迟，未开时排队 |
| `bulk` | 文件传输（JSON 控制帧 + 64KB 二进制分片） | 可靠有序，带背压（1MB 阈值） |
| `ctrl` | 画质协商、统计采样 | 可靠有序，不挤占输入队列 |

---

## 四、六个必须知道的实现决定

### ① H.264 level 必须补丁，否则 Android 永久黑屏

aiortc 1.9.0 把编码器参数写死 `level="31"`。level 3.1 上限 3600 宏块 /
108000 宏块每秒，而 1080p@30 就是 8160 MB / 244800 MB/s —— 超两倍。

libx264 只打警告继续编码，**PC 上一切正常**；但 SDP 声明 `42e01f`，
Android MediaCodec 严格校验 level，多数机型直接拒绝初始化 → **黑屏 + 零日志**。

`webrtc/h264_patch.py` 按实际分辨率/帧率重算 level（1080p@30→4.0，@60→4.2），
替换编码器上下文 + 改写 SDP，并把码率上限从 3Mbps 放开到 20Mbps。
验证不看 `ctx.options`（PyAV 交给 ffmpeg 后回读永远是 `{}`），
而是从**码流 SPS 第 3 字节读 level_idc**。

### ② `peer-state` / `quality-ack` 不能包进 `signal`

控制端看到 `type=signal` 就 `setRemoteDescription`。一条状态通知混进去，
协商流程整个带偏，链路永远停在 `connecting` 且不报错。

### ③ 没有 trickle ICE

aiortc 无 `icecandidate` 事件。必须 `wait_for_complete()` 等候选收完再发 SDP；
Android 侧对应 `onIceGatheringChange(COMPLETE)` 才发 offer。

### ④ 同名 DataChannel 只能保留一条

双方都 `createDataChannel("input")` 会产生两条独立通道。`channels[name]`
被后到的覆盖，ack 发到对端没监听的那条 → **"点了没反应"且无报错**。
规则：谁先 open 用谁。

### ⑤ 单例回调必须能后挂

`get_dispatcher()` 是进程级单例。WebRtcHost 启动时先建一次（还没 PeerConnection），
等 PeerSession 建好再传回调时参数被忽略 → 剪贴板/文件完全没反应。
用 `bind()` 方法后挂回调解决。

### ⑥ 触摸坐标按"视频实际绘制矩形"换算

`SCALE_ASPECT_FIT` 有 letterbox。按整 View 换算的话边缘 20% 点击会跑到屏幕角上。

---

## 五、安全模型

| 门槛 | 实现 |
|---|---|
| 访问码 | 6 位 PIN，`hmac.compare_digest` 恒定时间比对 |
| 暴力破解 | 同 IP 5 次失败锁 60 秒 |
| 冒充被控端 | 进程内随机 `HOST_TOKEN`，永不经网络外泄 |
| 并发控制 | 一房一控，第二控制端直接 `busy` |
| 传输加密 | WebRTC 强制 DTLS-SRTP；信令走 Cloudflare TLS |
| 更新包 | 白名单域名 + sha256 校验，不匹配直接丢弃 |
| 文件操作 | 只允许列/读/写，**不提供删除/改名/执行** |
| 隐私恢复 | 会话关闭时强制 `privacy_off()`，绝不把用户锁在黑屏 |

---

## 六、怎么跑

### 开发模式

```powershell
cd server-python
pip install -r requirements.txt
python app.py                    # GUI + 托盘
python app.py --headless         # 无界面
python app.py --inspect          # 看配置
```

### 自检

```powershell
python scripts/selftest_h264.py        # 17 项：level / 码率 / SDP 补丁
python webrtc_server.py --selftest     # 8 项：SDP 交换 + 统计 + 画质
python scripts/selftest_e2e.py         # 25 项：真对端全功能端到端
python scripts/selftest_signaling.py   # 13 项：信令协议（需先起服务）
```

### 打包

```powershell
python scripts/make_icons.py           # 生成图标
python -m PyInstaller build.spec --noconfirm --clean
iscc setup.iss                         # 装 Inno Setup 6 后
```

或一键：

```powershell
python scripts/release.py
# → ../dist-release/  (exe + apk + Setup + version.json + site/)
```

### Android

```powershell
cd client-android
$env:ANDROID_HOME='D:\Projram\SDK'
gradle :app:assembleDebug
# → app/build/outputs/apk/debug/app-debug.apk
```

发布签名：在 `client-android/keystore.properties` 里写

```properties
storeFile=app/stxdesk-release.jks
storePassword=***
keyAlias=stxdesk
keyPassword=***
```

不存在该文件时自动跳过 release 签名，不影响 debug 构建。

---

## 七、图标

纯黑背景 + 居中白色加粗减号 + 柔边发光。`scripts/make_icons.py` 一次生成：

- `assets/icon.ico`（9 种尺寸，16~256）
- `assets/icon.png`（512，下载页 / 关于窗口）
- `assets/app.png`（256 圆角，快捷方式）
- `assets/tray_{16,20,24,32,48,64}.png`（托盘专用）
- Android `mipmap-*/ic_launcher.png` + `ic_launcher_round.png` + `drawable/ic_launcher_foreground.png`

EXE 托盘用 PyQt5 原生 `QSystemTrayIcon`（Qt 自己管理消息窗口，
不像 ctypes `Shell_NotifyIcon` 那样被 PyInstaller 拦），
并保留 PowerShell + WinForms 兜底。

---

## 八、部署

见 `docs/TUNNEL.md`。要点：

1. cloudflared ingress 加 `desk.xiaoxue1.cc.cd → http://127.0.0.1:8443`
2. `cloudflared tunnel route dns mytunnel desk.xiaoxue1.cc.cd`
3. Cloudflare 只转发 HTTP/WS，**不转发 UDP** —— 媒体全程 P2P，
   对称型 NAT 需自建 coturn 兜底（配置见 `config.json` 的 `turn` 字段）

---

## 九、已知限制

1. **音频采集**需要 `pyaudiowpatch`（WASAPI loopback）。未安装时自动降级为
   "无音频"，不影响视频和输入。安装：`pip install pyaudiowpatch`。
2. **Ctrl+Alt+Del** 属 SAS，Windows 有意禁止软件模拟。已有明确提示引导用户
   用 `Ctrl+Alt+End`（远控等效键）。
3. **麦克风对讲**（手机 → 电脑）后端接口已留（`audio.py` 的 `mic` 开关），
   实际采集在第三阶段后续补。
4. **文件上传** 的后端（`filetransfer.UploadSession`）已完整实现，
   APK 侧上传触发还需接系统文件选择器。
5. **WOL 跨网段** 需路由器静态 ARP + 端口映射，属部署范畴，页面上有说明。

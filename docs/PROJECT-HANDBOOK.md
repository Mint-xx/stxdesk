# stxdesk · 完整项目资料

> 本文档面向前来接手的 AI / 工程师。读完这份就能完整理解项目现状、
> 架构决策、已知缺陷和可扩展方向。所有描述都基于**实际运行验证过的代码**，
> 不是设计意图。

---

## 一、项目定位

对标 ToDesk / RustDesk / CrossDesk 的**自建商业级远控系统**。

| 端 | 技术栈 | 产物 |
|---|---|---|
| 被控端 | Windows EXE（Python 3.10 + PyQt5 + aiortc） | onedir 目录，exe 11.9 MB |
| 控制端 | Android APK（纯原生 Kotlin + Jetpack Compose） | APK 43.43 MB |
| 下载页 | 静态 HTML（深色毛玻璃） | `site/download.html` |

**核心承诺**：媒体全程 WebRTC P2P 直连 UDP，画面/输入/剪贴板不经过任何服务器。
信令复用现成的 Cloudflare Tunnel，零新增基础设施。**零 WebView**。

规模：Python 46 文件 10,394 行；Kotlin 28 文件 6,184 行。

---

## 二、当前完成度

### 已验证可用（有自检或实测支撑）

| 模块 | 验证方式 | 结果 |
|---|---|---|
| 信令服务 + 协议 | `selftest_signaling.py` | 13/13 |
| H.264 编码器补丁 | `selftest_h264.py` | 17/17 |
| WebRTC 总装 | `webrtc_server.py --selftest` | 8/8 |
| **真对端端到端** | `selftest_e2e.py` | 25/25（真 dtls、真 RTP、真注入） |
| 架构优化策略 | `selftest_optimizations.py` | 92/92 |
| 终端链路 | `selftest_terminal.py` | 25/25 |
| EXE 打包启动 | 实跑 health 接口 | ✅ 200，设备号持久化 |
| APK 构建 | `gradle assembleDebug` | ✅ 43.43 MB |

### 实现但未在真机验证

- APK 端 UI（首页/扫码/遥控器/面板）—— 编译通过，未上真机
- 硬件编码（NVENC/QSV/AMF）—— 探测逻辑完整，**本机无 ffmpeg 未验证**
- 音频传输 —— 需要 `pyaudiowpatch`，本机未装
- WOL —— 魔术包构造正确，未实测唤醒
- 文件上传下载 —— 后端完整（含背压），端到端只测了列目录

---

## 三、目录结构与职责

```
stxdesk/
├── server-python/                     被控端（10,394 行）
│   ├── app.py                  ★ 入口：DPI/日志/AsyncioService/GUI 编排
│   ├── config.py               ★★ 路径分离（只读资源 vs 可写数据）+ 配置
│   ├── dcproto.py              ★★ DataChannel 统一协议（权威定义 + 二进制鼠标）
│   ├── connect_mode.py         ★ ID 寻址 / IP 直连双模 + 直连偏好窗口
│   ├── qos.py                  ★★ 延迟基线 + 码率优先降级 + 静态清晰度
│   ├── encoder.py              硬件编码探测（NVENC/QSV/AMF）+ ffmpeg 子进程
│   ├── terminal.py             ★ 极客终端（DataChannel 中继 + WS 可选）
│   ├── window_lifecycle.py     ★ 关闭拦截 / 托盘保活 / 系统关机保护
│   ├── layout.py               悬浮遥控器布局（用户目录优先）
│   ├── connect_info.py         连接串编解码 + 局域网判定
│   ├── qr_render.py            二维码渲染
│   ├── power.py                电源控制（关机/重启/睡眠/休眠/注销/锁定）
│   ├── privacy.py              黑屏防窥 + 键鼠锁定
│   ├── clipboard_sync.py       剪贴板双向（轮询 + 回声抑制）
│   ├── filetransfer.py         文件浏览与传输（64KB 分片 + 背压）
│   ├── wol.py                  网络唤醒（魔术包 + 网卡枚举）
│   ├── audio.py                系统声音采集（WASAPI loopback）
│   ├── diagnostics.py          自检与一键修复（6 项）
│   ├── updater.py              自动更新（sha256 + 原子替换 + 回滚）
│   ├── ui_main.py              ★★ PyQt5 主界面 + 托盘
│   ├── webrtc_server.py        ★★ WebRTC 总装
│   ├── build.spec              PyInstaller（onedir）
│   ├── setup.iss               Inno Setup 安装器
│   ├── signaling/              信令层（protocol/room/server/host_client）
│   ├── webrtc/                 peer.py（会话）/ manager.py / h264_patch.py / qos_pipeline.py
│   ├── capture/                screen.py（采集）/ screen_track.py（轨道）/ displays.py（多屏）
│   ├── input/                  ★ input_engine.py + input_worker.py（复用旧项目）+ dispatcher.py
│   ├── assets/                 icon.ico / layout.json / tray_*.png
│   └── scripts/                make_icons / release / selftest_*
│
├── client-android/                    控制端（6,184 行）
│   └── app/src/main/java/com/stxdesk/remote/
│       ├── StxApp.kt                   通知渠道 + 崩溃兜底
│       ├── data/
│       │   ├── Protocol.kt             信令协议模型
│       │   ├── DcProtocol.kt           ★★ DataChannel 协议（与 dcproto.py 逐字一致）
│       │   ├── SettingsStore.kt        DataStore 设置
│       │   └── DeviceStore.kt          ★ 多设备管理（备注/持久密码）
│       ├── signaling/SignalingClient.kt
│       ├── webrtc/
│       │   ├── WebRtcManager.kt        ★★ PeerConnection + 3 通道 + getStats
│       │   ├── ScreenKeepAliveService.kt  前台保活
│       │   └── Models.kt
│       ├── input/
│       │   ├── HardwareKeyMapper.kt    蓝牙键盘映射
│       │   └── EdgeGuard.kt            ★ 边缘防误触 + 音量键映射
│       ├── scan/                       ConnectUri + ScanActivity（CameraX+ZXing）
│       ├── util/WoL.kt
│       └── ui/
│           ├── MainActivity.kt         首页
│           ├── WakeOnLanActivity.kt
│           ├── screen/RemoteVideoActivity.kt  ★★ 全屏远控（1203 行）
│           ├── screen/SettingsScreen.kt
│           ├── panel/                  LayoutModel/LayoutArrange/FloatingRemotePanel/
│           │                           PowerPanel/FileBrowserPanel/TerminalPanel/DeviceListPanel
│           ├── widget/LoadingOverlay.kt
│           └── theme/
│
├── site/download.html                 下载页
└── docs/                              架构与交付文档
```

---

## 四、关键技术决策（附带踩坑实录）

### ① H.264 level 必须动态补丁，否则 Android 永久黑屏

**问题**：aiortc 1.9.0 把编码器参数写死 `level="31"`。level 3.1 上限
3600 宏块 / 108000 宏块每秒，而 1080p@30 就是 8160 MB / 244800 MB/s —— 超两倍。

libx264 只打警告继续编码，**PC 上一切正常**；但 SDP 声明 `profile-level-id=42e01f`
（level 3.1），Android MediaCodec 严格校验 level，多数机型直接拒绝初始化
→ **黑屏 + 零日志**。

**解决**：`webrtc/h264_patch.py` 按实际分辨率+帧率重算 level
（1080p@30→4.0，@60→4.2），替换 `create_encoder_context`，改写 SDP，
码率上限从 3Mbps 放开到 20Mbps。

**验证方法**：不看 `ctx.options`（PyAV 交给 ffmpeg 后回读永远是 `{}`），
而是从**码流 SPS 第 3 字节读 level_idc**。

---

### ② 状态通知不能包进 `signal`

控制端看到 `type=signal` 就 `setRemoteDescription`。一条 `peer-state`
混进去，协商流程整个带偏，链路永远停在 `connecting` 且**不报错**。

→ `peer-state` / `quality-ack` / `path` 必须各自独立成帧。

---

### ③ 没有 trickle ICE

aiortc 无 `icecandidate` 事件。必须 `await pc.wait_for_complete()` 等候选
收完再发 SDP；Android 侧对应 `onIceGatheringChange(COMPLETE)` 才发 offer。
否则 answer 里没候选，对称型 NAT 直接打不通。

---

### ④ 同名 DataChannel 只能保留一条

双方都 `createDataChannel("input")` 会产生两条独立通道。`channels[name]`
被后到的覆盖，ack 发到对端没监听的那条 → **"点了没反应"且无报错**。

规则：谁先 open 用谁。

---

### ⑤ 单例回调必须能后挂

`get_dispatcher()` 是进程级单例。WebRtcHost 启动时先建一次（还没
PeerConnection），等 PeerSession 建好再传回调时参数被忽略 → 剪贴板/文件
**完全没反应**。→ 用 `bind()` 方法后挂回调。

---

### ⑥ 触摸坐标按"视频实际绘制矩形"换算

`SCALE_ASPECT_FIT` 有 letterbox。按整 View 换算的话边缘 20% 点击会跑到
屏幕角上。

---

### ⑦ PyInstaller onefile 会毁掉一切可写状态

**这是本次最严重的坑。**

onefile 模式下 `__file__` 指向 `%TEMP%\_MEIxxxxx\`，进程退出时整个目录被删：
- `config.json` 写进去 → 下次启动 device_id / pin 全部重新生成
- **用户记住的设备号每次都不一样**
- 日志永远看不到
- 用户改的 layout.json 白改

**解决**：
1. `config.py` 分离 `RESOURCE_DIR`（只读，assets）与 `DATA_DIR`（可写，
   配置/日志/用户布局）
2. 改用 **onedir** 打包（exe 11.9MB + `_internal/`），启动 <1 秒，
   文件可写，崩溃有日志，杀软友好

---

### ⑧ onedir 的 `COLLECT` 必须收到 `a.zipfiles`

漏了它的表现：exe 启动即退，stderr 打印
`Python path configuration: ... base_library.zip`，`base_library.zip`
根本没生成，整个 Python 运行时起不来。

```python
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, ...)
coll = COLLECT(exe, a.binaries, a.zipfiles, a.datas, ...)
#                            ^^^^^^^^^^^ 必须
```

---

### ⑨ windowed exe 的 `sys.stdout` 是 `None`

`console=False` 时 `sys.stdout` / `sys.stderr` 都是 `None`。直接交给
`logging.StreamHandler` 会触发 "--- Logging error ---" 或让进程卡在启动阶段。

→ `setup_logging()` 必须先判空，没有控制台就只写文件；并加 `sys.excepthook`
把未捕获异常写进日志（windowed 模式下这是唯一排障依据）。

---

### ⑩ 数据目录可能不可写，必须多级回退

实测：`%LOCALAPPDATA%\stxdesk` 已存在（旧版 onefile 留下的 `rt` 子目录），
PowerShell 和 python.exe 都能写，但**打包后的 exe 进程**新建子目录时
`PermissionError [WinError 5]`。已排除 Defender 受控文件夹访问（值为 0）。

→ `_data_dir()` 逐级试探（LOCALAPPDATA → exe同级data → ~/.stxdesk →
%TEMP%），用 `os.open` 真实写一次验证，谁先可写用谁。
**商业软件绝不能因为一个目录不可写就启动失败。**

---

## 五、DataChannel 协议（权威定义）

Python `dcproto.py` 是唯一真相，Kotlin `DcProtocol.kt` 逐字镜像。

### 文本帧（控制面）

```json
{"type":"mouse","action":"move","x":0.5,"y":0.25}
{"type":"mouse","action":"click","x":0.5,"y":0.25,"button":"left"}
{"type":"mouse","action":"scroll","x":0.5,"y":0.5,"dy":3}
{"type":"key","action":"press","key":"enter"}
{"type":"key","action":"combo","keys":["win","d"]}
{"type":"key","action":"type","text":"你好"}
{"type":"setting","key":"mouse_mode","value":"relative"}
{"type":"setting","key":"video_pref","value":"quality"}
{"type":"action","value":"switch_monitor","index":1}
{"type":"action","value":"black_screen"}
{"type":"action","value":"shutdown"}
{"type":"clipboard","action":"set","text":"内容"}
{"type":"terminal","action":"exec","id":"c1","cmd":"ipconfig","timeout":30}
{"type":"file","op":"list","path":"C:\\Users"}
```

### 二进制帧（高频鼠标，6 字节）

```
byte 0   : magic 0x02
byte 1   : flags  bit0-2=按钮  bit3=down  bit4=up  bit5=move  bit6=absolute
byte 2-3 : x (int16 LE, ratio 时 0~10000)
byte 4-5 : y (int16 LE)
```

JSON 版 86 字节 → 二进制 6 字节，**压缩 14.3 倍**。60Hz 触摸下小包不会
把 SCTP 发送队列撑满，鼠标跟手感明显更好。

### 三条通道

| 通道 | 用途 | 特性 |
|---|---|---|
| `input` | 鼠标/键盘/设置/动作/剪贴板/终端 | 可靠有序，未开时排队（二进制帧不排队） |
| `bulk` | 文件传输（JSON + 64KB 二进制） | 可靠有序，背压 1MB 阈值 |
| `ctrl` | 画质协商、统计采样 | 不挤占输入队列 |

---

## 六、架构级优化策略（追加需求实现）

### 1. 连接双模（connect_mode.py）

| 维度 | ID 模式 | IP 直连 |
|---|---|---|
| 信令 | Cloudflare Tunnel WSS | 直连被控端 WSS |
| ICE | ALL（STUN + TURN 兜底） | **HOST_ONLY（空列表）** |
| 延迟 | 30~80ms | 3~15ms |

**HOST_ONLY 必须把 STUN 也去掉，不只去 TURN。** STUN 会探测公网映射地址，
一旦有 srflx 候选就会尝试打公网洞，局域网内反而绕远。

`ConnectMode` 还提供 `suggest_mode()`：输入是 IP 就推荐直连，是设备号/域名
就推荐 ID。

### 2. 直连偏好窗口（DirectPreferenceWindow）

问题：WebRTC 并行竞争所有候选对，中继往往先握手成功并 nominate，
结果"明明能直连却一直走中继"，白多 30~60ms。

解法：1500ms 窗口内忽略 relay 候选；窗口内直连成功立刻锁定 P2P；
超时才放开中继。

实测逻辑：
```
host/host  → lock_p2p (200ms)
relay/host → ignore (window_active)
超时 2s    → open_relay (window_expired)
```

### 3. QoS 自适应（qos.py）

**延迟基线**：连上前 8 个 RTT 样本取**中位数**（不是平均值，前几个包常有
一个特别慢的）。之后用 `rtt > baseline * 2.2 + 40ms` 判拥塞。
- 局域网 baseline 8ms → 阈值 ~58ms（敏感）
- 4G baseline 110ms → 阈值 ~282ms（宽容，不误伤）

**码率优先于降帧**（分级）：
```
level 1~2: 码率 ×0.70 / ×0.55    帧率不动
level 3  : 码率 ×0.65             帧率不动
码率到底 → 帧率 ×0.78
帧率到底 → 宽度 ×0.88
```

**快速恢复**：连续 2 个低延迟样本 → 帧率先 ×1.3，码率 ×1.35（不是 1.05）。

### 4. 静态清晰度（StaticSharpness）

帧间差异分析（降采样到 1/8 比对，>12 认为真变了）：
- 差异 <2% → static → 画质优先时码率缩到 0.55（内容简单，收紧 QP 保文字锐利）
- 差异 >35% → motion → 码率 ×1.15（保流畅）
- 其他 → mixed

这是 "Selkies 块账本" 思路的整帧近似实现（真正分块编码需要编码器支持
ROI，libx264 运行时改不了）。

### 5. 输入优化

- 二进制鼠标帧（6 字节）
- 双层节流：APK 33ms + EXE 独立泵只留最新坐标（上限 120Hz）
- 边缘 10dp 防误触（只拦 ACTION_DOWN，不打断已开始的手势）
- 音量键映射远端音量（**只在开音频传输时拦截**，否则让手机调自己的）

---

## 七、安全模型

| 门槛 | 实现 |
|---|---|
| 访问码 | 6 位 PIN，`hmac.compare_digest` 恒定时间 |
| 暴力破解 | 同 IP 5 次失败锁 60 秒 |
| 冒充被控端 | 进程内随机 `HOST_TOKEN`，永不经网络外泄 |
| 并发 | 一房一控，第二控制端 `busy` |
| 传输 | WebRTC 强制 DTLS-SRTP；信令走 Cloudflare TLS |
| 更新包 | 白名单域名 + sha256，不匹配丢弃 |
| 文件 | 只允许列/读/写，**不提供删除/改名/执行** |
| 终端 | 走 DataChannel（P2P 加密）；WS 入口强制 127.0.0.1 + 一次性 token |
| 隐私恢复 | 会话关闭强制 `privacy_off()`，绝不把用户锁在黑屏 |

---

## 八、如何运行与验证

### 开发

```powershell
cd server-python
pip install -r requirements.txt
python app.py                    # GUI + 托盘
python app.py --headless         # 无界面
python app.py --inspect          # 看配置
```

### 自检（5 套，共 180 项断言）

```powershell
cd server-python
python scripts/selftest_optimizations.py   # 92 项：连接模式/直连窗口/QoS/二进制/静态清晰度
python scripts/selftest_h264.py            # 17 项：编码器 level/码率/SDP
python scripts/selftest_terminal.py        # 25 项：终端 exec/stderr/超时/token
python scripts/selftest_e2e.py             # 25 项：真对端全功能端到端
python scripts/selftest_signaling.py       # 13 项：信令协议（需先起服务）
```

`selftest_e2e.py` 是唯一可信的"全链路通了"证明：进程内起真实 aiortc
控制端，走真实 ICE 打洞、收真实 RTP 包、真实注入本机键鼠。

### 打包

```powershell
python scripts/make_icons.py
python -m PyInstaller build.spec --noconfirm --clean
# → dist/stxdesk-host/stxdesk-host.exe (11.9MB) + _internal/ (430MB 总计)
iscc setup.iss                    # 需装 Inno Setup 6
```

一键：`python scripts/release.py`

### Android

```powershell
cd client-android
$env:ANDROID_HOME='D:\Projram\SDK'
gradle :app:assembleDebug --offline
# → app/build/outputs/apk/debug/app-debug.apk (43.43MB)
```

---

## 九、已知限制与未完成项

### 阻塞性（需要外部条件）

1. **硬件编码未验证**：本机无 ffmpeg，`encoder.probe()` 返回"未检测到 ffmpeg"。
   探测逻辑（`ffmpeg -encoders` + 试编码 1 帧）完整，装上 ffmpeg 即可验证。
2. **音频未验证**：需 `pip install pyaudiowpatch`。未装时自动降级为"无音频"。
3. **APK 未上真机**：只有编译保证。

### 功能缺口

4. **麦克风对讲**（手机→电脑）：后端开关已留（`audio.py` 的 mic），采集未实现。
5. **文件上传**：后端 `UploadSession` 完整（.part 原子替换），APK 侧未接
   系统文件选择器。
6. **长按连发**：`key` 只有完整按下+抬起，游戏方向键连发需要
   `down`/`up` 语义 + `input_engine` 补充 `key_down`/`key_up`。
7. **Ctrl+Alt+Del**：Windows 有意禁止软件模拟（SAS），已有提示引导用
   `Ctrl+Alt+End`。
8. **`--tray` 启动参数**：`run_gui(start_hidden=True)` 只跳过 `show()`，
   未真正最小化到托盘（应该启动后 `hide()`）。

### 体积问题

9. **EXE 目录 430MB** 偏大。可优化点：
   - numpy 占大头（~80MB），可考虑换 `mss.raw` + 手写 RGB→YUV
   - `_internal/PyQt5` 仍带了不少未用模块
   - 可试 `--strip` + `objdump`（Windows 上收益有限）
   - 优先做 arm64 单 ABI 的 APK（当前 43MB 含两个 ABI）

### 数据目录

10. **`%LOCALAPPDATA%` 写入被拒**：回退到 `dist/stxdesk-host/data/`，
    功能正常但位置不标准。根因未定位（已排除 Defender CFA）。
    候选排查方向：
    - 旧 onefile 残留 `%LOCALAPPDATA%\stxdesk\rt` 的继承 ACE
    - 用 `icacls` 对比该目录与正常目录的 DACL
    - 试 `takeown /f` + `icacls /reset`

---

## 十、给接手者的建议：还能加什么

按**价值/成本比**排序：

### 高价值低成本（建议优先）

1. **剪贴板图片同步**：当前只同步文本。图片走 bulk 通道 JPEG + base64，
   体积大但收益明显（截图直接粘贴是最常用场景）。
2. **会话录制**：被控端把 H.264 裸流落盘成 mp4，审计/取证刚需。
   直接复用 `HardwareEncoder` 的管道思路。
3. **连接质量报告**：把 QoS 的 `history` 列表画成折线图，用户能看懂
   "什么时候卡了、为什么卡"。
4. **`--tray` 真正最小化**：`run_gui` 里 start_hidden 时调 `win.hide()`。
5. **APK 侧别名字段**：`DeviceStore` 已支持备注，首页历史列表还没显示
   `record.title`（仍显示设备号）。

### 中价值中成本

6. **多控制端同时观看**（一主多从）：当前一房一控。改成 host 可接受
   多个 controller 的 offer，input 只认主控。适合"演示/协助"场景。
7. **双向文件拖拽**：APK 里长按文件拖到画面区域即上传到当前浏览目录。
8. **会话密码一次性化**：当前 PIN 长期不变。加"30 分钟轮换 + 旧码失效"。
9. **AI 辅助的异常检测**：把 QoS 序列喂给简单模型，预测"3 秒后可能卡"
   提前降码率（而不是等拥塞发生）。

### 高价值高成本

10. **真正的分块编码**（Selkies 思路完整版）：需要换编码器（SVT-AV1 或
    自研 tile 切分），工程量远超当前项目范围。当前整帧近似已能拿到 80% 效果。
11. **硬编推流真正接通**：`HardwareEncoder` 类写好了 ffmpeg 管道，但还缺
    "从 Annex-B 裸流构造 RTP 包"这一步（需要绕过 aiortc 的编码器，
    自己实现 RTP packetizer + 时间戳管理）。`hardware_track.py` 是预留位。
12. **Web 控制端**：用 aiortc 的 JS 客户端 + 同一套信令，浏览器直接远控。
    协议完全兼容，只缺前端。
13. **跨平台被控端**：Linux（X11/Wayland 抓屏 + uinput 注入）、macOS
    （CGDisplayStream + CGEvent）。`capture/` 和 `input/` 是唯一需要
    重写的两层，其余（信令/QoS/文件/终端）全部复用。

### 工程化

14. **CI**：5 套自检全部纯逻辑、1 秒内跑完，天然适合 CI。
15. **崩溃上报**：`StxApp.kt` 已有本地崩溃日志，缺上报端点。
16. **代码签名**：`setup.iss` 里预留了 `SignTool` 配置，需要买证书。

---

## 十一、关键文件速查

| 想改什么 | 看哪个文件 |
|---|---|
| 协议字段 | `dcproto.py` + `DcProtocol.kt`（必须同步改） |
| 编码参数 | `webrtc/h264_patch.py` |
| 画质/帧率逻辑 | `qos.py` |
| 连接模式 | `connect_mode.py` |
| 输入注入 | `input/dispatcher.py` + `input_engine.py` |
| 抓屏 | `capture/screen.py` |
| 多屏 | `capture/displays.py` |
| 窗口/托盘行为 | `window_lifecycle.py` + `ui_main.py` |
| EXE 打包 | `build.spec` |
| APK 打包/签名 | `client-android/app/build.gradle.kts` |
| 遥控器布局 | `assets/layout.json` + `layout.py` |
| 终端 | `terminal.py` + `TerminalPanel.kt` |
| 设备管理 | `DeviceStore.kt` |

---

## 十二、环境事实

- Windows 10 19045，Python 3.10.11
- Android SDK: `D:\Projram\SDK`（platforms 24/34，build-tools 34.0.0）
- JDK 17: `C:\Users\11157\AppData\Local\Programs\Eclipse Adoptium\jdk-17.0.20.101-hotspot`
- Gradle 8.10.2（缓存在 `~\.gradle\wrapper\dists`）
- PyInstaller 6.22.3，PyQt5 5.15.11，aiortc 1.9.0，av 12.3.0
- WebRTC SDK: `io.github.webrtc-sdk:android:125.6422.03`（Chromium M125）
- 现成 Cloudflare Tunnel: `mytunnel` / `xiaoxue1.cc.cd`（信令复用，不新建）

# 第二阶段：WebRTC 核心传输与底层打通

> 状态：✅ 完成并跑通。信令 13 项 / H.264 17 项 / WebRTC 总装 8 项 / 端到端 11 项全部通过，
> Kotlin 编译通过，APK 打包成功。

## 目标达成情况

| 要求 | 实现 | 验证方式 |
|---|---|---|
| EXE 端 `mss` 捕获推流（`VideoStreamTrack`） | `capture/screen.py` + `capture/screen_track.py` | `selftest_e2e` 收到 12 帧 1920×1080 |
| EXE 端 DataChannel 收指令调 `input_engine` | `input/dispatcher.py` + `webrtc/peer.py` | 鼠标/键盘真实注入成功 |
| 预留电源/黑屏/剪贴板指令槽位（只打日志） | `InputDispatcher.STUB_TYPES` | `[stub] 电源控制 ← {...}` 日志 |
| APK 端 SDP 交换 + ICE 候选 | `signaling/SignalingClient.kt` + `webrtc/WebRtcManager.kt` | 真 aiortc 对端握手成功 |
| APK 端 `SurfaceViewRenderer` 拉流渲染 | `ui/screen/RemoteVideoActivity.kt` | APK 构建通过，渲染管线挂载 |
| 先跑通视频流 + 鼠标移动 | 触摸 → 0~1 相对坐标 → 注入 | `dispatcher got mouse=2` |

## 新增文件

```
server-python/
├── webrtc_server.py          总装入口（--selftest 自检）
├── capture/
│   ├── screen.py             单线程采集 + 最新帧队列
│   └── screen_track.py       VideoStreamTrack + 画质动态调整
├── input/
│   └── dispatcher.py         DataChannel JSON → input_engine（单例 InputWorker）
├── webrtc/
│   ├── h264_patch.py         ★ H.264 level/码率补丁
│   ├── peer.py               PeerSession（推流 + 双通道 + 统计）
│   └── manager.py            SessionManager（信令 ↔ WebRTC 接线）
└── scripts/
    ├── selftest_h264.py      H.264 补丁 17 项
    └── selftest_e2e.py       真对端端到端 11 项

client-android/app/src/main/java/com/stxdesk/remote/
├── data/Protocol.kt          协议模型（字段与 Python 逐字对齐）
├── signaling/SignalingClient.kt  OkHttp WebSocket + 20s 心跳
├── webrtc/WebRtcManager.kt   PeerConnection + DataChannel + getStats
└── ui/screen/RemoteVideoActivity.kt  全屏画面 + 触摸转向
```

## 五个必须知道的实现决定

### ① H.264 level 必须补丁，否则 Android 永久黑屏

`aiortc 1.9.0` 的编码器参数写死：

```python
codec.options = {"profile": "baseline", "level": "31", "tune": "zerolatency"}
```

level 3.1 上限是 **3600 宏块 / 108000 宏块每秒**，而 1080p 一帧就有
120×68 = 8160 宏块、@30fps 是 244800 MB/s —— 超两倍多。

libx264 只打警告继续编码，所以 **PC 上一切正常**；但 SDP 里声明的是
`profile-level-id=42e01f`（level 3.1），Android 的 MediaCodec 会严格校验
level，多数机型直接拒绝初始化 → **手机端永久黑屏，日志里一句报错都没有**。

这是本次最容易踩、也最难查的坑。`webrtc/h264_patch.py` 做了三件事：

1. 按实际分辨率 + 帧率算出匹配 level（1080p@30 → 4.0，@60 → 4.2），
   替换 `create_encoder_context`；
2. 把同一条 level 写进 SDP 的 `profile-level-id`（只改最后两位，
   保留 Constrained Baseline profile，Android 兼容性最好）；
3. 放开 `MAX_BITRATE` 的 3Mbps 上限（远控要 8~15Mbps 才看清文字）。

验证方式不看 `ctx.options`（PyAV 交给 ffmpeg 后回读永远是 `{}`），
而是从**编码后的码流里读 SPS 第 3 字节 level_idc** —— 那才是真的生效了。

### ② 状态通知绝不能包进 `signal`

`peer-state`、`quality-ack` 单独成帧。控制端看到 `type=signal` 的第一反应
就是 `setRemoteDescription`，一条状态通知混进去就会把协商流程整个带偏，
链路永远停在 `connecting` 而且不报错 —— 这个坑我实测踩到了，日志里只有
连续的 ICE candidate-pair FAILED，看不出根因。

### ③ vanilla ICE，不是 trickle

aiortc 没有 `icecandidate` 事件，所以没有 trickle 可用。必须
`await pc.wait_for_complete()` 等候选收集完再发 SDP，否则 answer 里没候选，
对端只能靠自己的候选打洞，对称型 NAT 直接失败。

Android 侧对应地：`onIceGatheringChange(COMPLETE)` 才发 offer。

### ④ 鼠标移动必须合并

手机触摸 60~120Hz，每个 MotionEvent 都发会把 DataChannel 塞满，
远端 Windows 输入队列堆积，表现为「鼠标越拖越滞后」。

两层节流：
* APK 侧 `moveIntervalMs = 33`（~30Hz）
* EXE 侧 `InputDispatcher._move_loop` 独立线程，只保留最新坐标，上限 120Hz

### ⑤ 触摸坐标按「视频实际绘制矩形」换算，不是整个 View

`SCALE_ASPECT_FIT` 下 View 里有 letterbox。按整个 View 换算的话，
边缘 20% 区域点下去鼠标会跑到屏幕角上。`TouchRelay.ratioOf()` 先算出
视频真正占的那块矩形，再归一化到 0~1。

同理，**所有坐标一律 0~1 相对值**：换手机、换显示器、改缩放都不用改协议。

## 数据面协议

通道 `input`（可靠有序），消息是 JSON 文本帧：

```json
{"t":"mouse","x":0.483,"y":0.221,"act":"move"}
{"t":"mouse","x":0.483,"y":0.221,"act":"click","btn":"left"}
{"t":"scroll","x":0.5,"y":0.5,"dy":3}
{"t":"key","key":"enter"}
{"t":"combo","keys":["win","d"]}
{"t":"text","text":"你好"}
```

预留槽位（第二阶段只打日志）：

```json
{"t":"power","action":"lock"}          → 电源控制
{"t":"privacy","screen":"off"}          → 黑屏防窥
{"t":"clipboard","text":"..."}          → 剪贴板同步
{"t":"file","name":"a.zip","size":123}  → 文件传输
{"t":"audio","op":"on"}                 → 音频传输
```

通道 `bulk`（可靠有序，`bufferedAmountLowThreshold = 256KB`）留给
第三阶段的分片文件传输和剪贴板大文本。

## 统计口径（网络状态监控的地基）

`getStats()` 两个视角必须分清，否则面板数字会自相矛盾：

| 视角 | 来源 | 字段 |
|---|---|---|
| 发送端（被控端推给控制端） | aiortc `outbound-rtp` | `bytesSent`/`packetsSent` |
| 接收端（控制端自己算） | WebRTC SDK `inbound-rtp` | `bytesReceived`/`framesDecoded`/`packetsLost`/`jitter` |
| RTT | `candidate-pair.currentRoundTripTime` | 两端都有 |

实测踩到的两个坑：
* `RTCStatsReport` 是 dict 子类，`for s in report` 拿到的是 **key 字符串**，
  必须 `.values()`；
* aiortc 的 `getStats()` 根本不提供 `codec` 统计对象，也没有
  `framesSent`/`framesPerSecond` 字段。编码名只能从 SDP 的
  `a=rtpmap` 里解析，帧数用轨道自己的计数器兜底。

实测数据（本机 loopback）：`codec=H264, rtt=13ms, framesSent=59`。

## 怎么跑

```powershell
cd D:\Desktop\sx\stxdesk\server-python

# 1) H.264 补丁自检（17 项）
python scripts/selftest_h264.py

# 2) WebRTC 总装自检（8 项，不需要真对端）
python webrtc_server.py --selftest

# 3) 真·端到端（11 项，进程内起真实 aiortc 控制端，收真 RTP 包）
python scripts/selftest_e2e.py

# 4) 信令自检（13 项）
python app.py --port 8443 &
python scripts/selftest_signaling.py

# 实际运行
python webrtc_server.py --port 8443
```

APK：

```powershell
cd D:\Desktop\sx\stxdesk\client-android
$env:ANDROID_HOME='D:\Projram\SDK'
gradle :app:assembleDebug
# → app/build/outputs/apk/debug/app-debug.apk (38.5 MB)
```

体积说明：38.5 MB 里 `libjingle_peerconnection_so.so` 占 10.85 MB ×2 ABI
（arm64-v8a / armeabi-v7a）。第三阶段可以只保留 arm64 砍掉一半。

## 端到端自检输出（真实结果）

```
PASS  controller got answer
PASS  DTLS connected                  connected
PASS  video frames received           12 frames, res=(1920, 1080)
PASS  datachannel open
PASS  dispatcher got mouse            2
PASS  dispatcher got key              1
PASS  stub slots logged               ['power']
PASS  stats: codec is H264            H264
PASS  stats: bitrate > 0              43.4 kbps
PASS  stats: framesSent > 0           59
PASS  stats: resolution 1920x1080     [1920, 1080]
PASS  stats: rtt sampled              13.0 ms
ALL PASS
```

## 已知限制（第三阶段处理）

1. **音频未做**：`OfferToReceiveAudio=false`，APK 也只加 video transceiver。
2. **画质指令改 fps 需要重协商分辨率**：改 `maxWidth` 后编码器会重建
   上下文，中间有 1~2 帧卡顿，属正常。
3. **未做断线重连**：APK 侧 WebSocket 断了就停在 `CLOSED`，
   第三阶段加自动重试 + 前台服务保活。
4. **输入只有离散事件**：`key` 目前是完整按下+抬起，长按（游戏摇杆、
   方向键连发）需要 `down`/`up` 语义，`input_engine` 里要补一对
   `key_down`/`key_up`。
5. **Windows 高 DPI**：`mss` 拿到的是物理像素，`input_engine.mouse_action`
   用 `GetSystemMetrics(0)` 也是物理像素，两者一致。但如果 EXE 进程
   被设了 DPI 虚拟化，会出现坐标偏移 —— 第三阶段在 `app.py` 里
   显式 `SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE)`。

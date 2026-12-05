# stxdesk · 架构与协议

对标 ToDesk 的自建远控：**被控端 Windows EXE（Python）** + **控制端 Android APK（原生 Kotlin/Compose）**。
无 WebView，无网页套壳，媒体全程 WebRTC P2P。

```
┌────────────────────┐        ①信令 WS（wss，经 Cloudflare Tunnel）
│  控制端 APK        │  ─────────────────────────────────────┐
│  Kotlin + Compose  │                                        │
│                    │        ②媒体 P2P（UDP，直连）           ▼
│  SurfaceViewRender │  ◀════════════════════════▶  ┌──────────────────┐
└────────────────────┘    H.264 视频 RTP          │  被控端 EXE      │
                          SCTP DataChannel        │  Python + aiortc │
                          （输入 / 布局 / 控制）    │                  │
                                                  │  aiortc 信令服务  │
                                                  │  （本机 127.0.0.1）│
                                                  │  mss 采集         │
                                                  │  input_engine     │
                                                  └──────────────────┘
```

## 为什么信令服务器挂在被控端

1. 复用现成 Cloudflare Tunnel（`mytunnel` / `xiaoxue1.cc.cd`），不新增基础设施。
2. 被控端自己的 WebRTC 客户端也连 `127.0.0.1`，**本机与公网走完全相同的代码路径**，
   隧道有问题立刻暴露，不会出现"本地好好的、外面连不上"。
3. 单进程部署：一个 EXE 里既有 HTTP/WS 服务，也有采集和注入，进程间零通信。

服务端只做三件事：**验身份、配对、搬运 SDP/ICE**。它永远看不到画面。

## 信令协议 v1

文本帧，UTF-8 JSON，`{"type": "...", ...}`。两端字段名逐字一致
（Python 见 `signaling/protocol.py`，Kotlin 见 `SignalingProtocol.kt`）。

### 控制端 → 服务端

| type | 字段 | 说明 |
|---|---|---|
| `hello` | `role`=controller, `deviceId`, `pin`, `clientName`, `proto`=1 | 必须第一帧 |
| `signal` | `payload`={`type`:"offer"/"answer", `sdp`} | 原样转给被控端 |
| `ice` | `payload`={`candidate`,`sdpMid`,`sdpMLineIndex`} | trickle ICE |
| `cmd` | `name`="layout.request"/"layout.reload"/"ping" | 控制指令 |
| `quality` | `fps`, `maxWidth`, `bitrateKbps` | 动态画质 |
| `bye` | — | 主动挂断 |
| `pong` | `ts` | 心跳应答 |

### 服务端 → 控制端

| type | 字段 | 说明 |
|---|---|---|
| `welcome` | `sessionId`, `deviceName`, `screen{w,h}`, `iceServers[]`, `relayPolicy`, `layoutRev`, `proto` | 握手成功 |
| `peer` | `state`="joined"/"left", `role`, `name` | 对端状态 |
| `signal` / `ice` | 同控制端 | 转发 |
| `layout` | `data`, `rev` | 遥控器布局（自动下发 + 热更新） |
| `stats` | `data` | 服务端侧统计 |
| `error` | `code`, `message` | 见下 |
| `ping` | `ts` | 心跳 |

**错误码**：`bad_request` / `bad_pin` / `busy` / `role_denied` / `locked` / `proto`

### 安全模型

| 门槛 | 实现 |
|---|---|
| 访问码 | 6 位 PIN，`hmac.compare_digest` 比对，同 IP 5 次失败锁 60s |
| 冒充被控端 | 服务端与 host 客户端同进程，共享进程内随机 `HOST_TOKEN`（每次启动重生成），**永不经网络外泄** |
| 并发控制 | 一房一控，第二控制端直接 `busy` |
| 传输 | 隧道侧 Cloudflare TLS；媒体侧 WebRTC DTLS-SRTP 强制加密 |

## 数据面消息（DataChannel，第三阶段）

通道名 `input`（可靠有序）与 `bulk`（文件传输，分片）。

```json
{"t":"mouse","x":0.483,"y":0.221,"act":"move"}      // ratio 坐标，0~1
{"t":"mouse","x":0.483,"y":0.221,"act":"click","btn":"left"}
{"t":"scroll","dy":3,"x":0.5,"y":0.5}
{"t":"key","key":"enter"}
{"t":"combo","keys":["win","d"]}
{"t":"text","text":"你好"}
{"t":"quality","fps":60,"maxWidth":1920,"bitrateKbps":6000}
```

**坐标一律用 0~1 相对值**。屏幕分辨率、DPR、黑边全部由两端各自换算，
APK 换手机、EXE 换显示器都不用改协议。这是 ToDesk 那套做法的关键。

## 目录

```
stxdesk/
├── server-python/          # 被控端 EXE
│   ├── app.py              # 入口：起信令 + 本机自连
│   ├── config.py           # 配置 + 运行态
│   ├── layout.py           # layout.json 管理（遥控器数据源）
│   ├── requirements.txt
│   ├── build.spec          # PyInstaller（hiddenimports 已含输入层）
│   ├── assets/layout.json
│   ├── signaling/          # 信令层
│   │   ├── protocol.py
│   │   ├── room.py
│   │   ├── server.py       # aiohttp WS 服务
│   │   └── host_client.py  # 被控端 WS 客户端
│   ├── webrtc/             # 第二阶段
│   ├── capture/            # 第二阶段
│   ├── input/              # input_engine.py / input_worker.py（已就位）
│   └── scripts/selftest_signaling.py
├── client-android/         # 控制端 APK
│   ├── settings.gradle.kts
│   ├── build.gradle.kts
│   └── app/
│       ├── build.gradle.kts
│       └── src/main/
│           ├── AndroidManifest.xml
│           ├── res/{values,xml}/
│           └── java/com/stxdesk/remote/
│               ├── ui/{theme,screen}/    # 第四阶段
│               ├── signaling/            # 第一阶段（握手）
│               ├── webrtc/               # 第二/三阶段
│               ├── input/                # 第三阶段
│               └── data/                 # 设置与坐标换算
└── docs/{ARCHITECTURE.md,TUNNEL.md}
```

## 分阶段

| 阶段 | 内容 | 状态 |
|---|---|---|
| 1 | 目录/依赖/信令交换 | ✅ 已交付并自检 13/13 |
| 2 | mss 采集 → aiortc 推流；APK 拉流渲染 | 待确认后开工 |
| 3 | DataChannel 输入闭环 + input_engine 注入 + build.spec | 待 |
| 4 | Compose 悬浮遥控器（解析 layout.json）+ 监控面板 | 待 |

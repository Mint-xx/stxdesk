# stxdesk

对标 ToDesk 的自建远控。被控端是 Windows EXE（Python + PyQt5 + aiortc），
控制端是纯原生 Android APK（Kotlin + Compose，零 WebView）。
媒体全程 WebRTC P2P 直连，信令复用 Cloudflare Tunnel。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/DELIVERY.md](docs/DELIVERY.md) | **交付总览**：功能清单、目录、协议、六个关键实现决定 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 架构与信令协议表 |
| [docs/TUNNEL.md](docs/TUNNEL.md) | Cloudflare 复用步骤 + coturn 兜底 |
| [docs/STAGE2-WEBRTC.md](docs/STAGE2-WEBRTC.md) | H.264 level 补丁等细节 |

## 快速开始

### 被控端

```powershell
cd server-python
pip install -r requirements.txt
python app.py
```

启动后主界面显示：9 位设备号、6 位访问码、二维码、实时状态、自检面板。
右键托盘图标可「显示主界面 / 查看接入码 / 退出程序」。

### 控制端

```powershell
cd client-android
$env:ANDROID_HOME='D:\Projram\SDK'
gradle :app:assembleDebug
# → app/build/outputs/apk/debug/app-debug.apk
```

安装后扫码或手输设备号即可连接。

## 自检

```powershell
cd server-python

python scripts/selftest_h264.py        # 17 项：编码器 level / 码率 / SDP
python webrtc_server.py --selftest     # 8 项：SDP 交换
python scripts/selftest_e2e.py         # 25 项：真对端全功能端到端
python scripts/selftest_signaling.py   # 13 项：信令协议（需先起服务）
```

## 打包发布

```powershell
cd server-python
python scripts/make_icons.py               # 黑底白减号图标
python -m PyInstaller build.spec --noconfirm --clean
iscc setup.iss                             # 需先装 Inno Setup 6

# 或一键全流程
python scripts/release.py
```

产物落在 `../dist-release/`：EXE、APK、Setup.exe、version.json、静态站。

## 下载页

`site/download.html` 是部署到静态站的下载页（深色毛玻璃 + 黑底减号 Logo）。
把 `dist-release/download/` 放到站点目录下即可。

## 关键约束（改动前必读）

1. `input_engine` / `input_worker` 必须进 `build.spec` 的 `hiddenimports`，
   否则打包后按键**静默失效**。
2. H.264 level 必须按实际分辨率重算（`webrtc/h264_patch.py`），
   否则 Android 硬解拒收 1080p，**永久黑屏且无日志**。
3. `peer-state` / `quality-ack` 必须独立成帧，**不能包进 `signal`**。
4. 被控端是 vanilla ICE，必须等候选收集完再发 SDP（无 trickle）。
5. `InputWorker` 进程级唯一，绝不在媒体协程里直接调 `SendInput`。
6. 坐标一律 0~1 相对值，注入前叠加显示器偏移。

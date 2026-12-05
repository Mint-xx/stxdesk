# 复用现有 Cloudflare Tunnel（不新建隧道，只在 ingress 里加一条）

现有隧道 `mytunnel` / 区域 `xiaoxue1.cc.cd`。给 stxdesk 分配一个子域，例如
`desk.xiaoxue1.cc.cd`，指向本机 8443。

## 1. 编辑 cloudflared 配置

`C:\Users\<user>\.cloudflared\config.yml`，在 `ingress:` 里追加（**必须放在最后那条
`http_status:404` 之前**）：

```yaml
ingress:
  # ... 现有规则保持不动 ...
  - hostname: desk.xiaoxue1.cc.cd
    service: http://127.0.0.1:8443
    originRequest:
      # WebRTC 信令是长连接 WS，必须关掉响应缓冲并给足超时
      noTLSVerify: true
      connectTimeout: 30s
      tcpKeepAlive: 30s
      keepAliveConnections: 32
  - service: http_status:404
```

## 2. 让 Cloudflare 认识这个主机名

```powershell
cloudflared tunnel route dns mytunnel desk.xiaoxue1.cc.cd
```

## 3. 重启隧道

```powershell
Get-Process cloudflared -ErrorAction SilentlyContinue | Stop-Process -Force
cloudflared tunnel --config $env:USERPROFILE\.cloudflared\config.yml run mytunnel
```

## 4. 验证

```powershell
curl.exe https://desk.xiaoxue1.cc.cd/health
# {"ok":true,"app":"stxdesk",...}
```

APK 里填 `desk.xiaoxue1.cc.cd`、端口 443、TLS 开，路径 `/ws`。

---

## 关于媒体流的重要事实（必须知道）

Cloudflare Tunnel **只转发 HTTP/WS**，不转发 UDP。所以：

| 流量 | 走哪 | 说明 |
|---|---|---|
| 信令 WS | Cloudflare Tunnel | `wss://desk.xiaoxue1.cc.cd/ws` |
| SDP / ICE 交换 | 同上（WS 文本帧） | 服务端只搬运 |
| 视频 RTP / DataChannel | **WebRTC P2P 直连 UDP** | 不经隧道，不经 Cloudflare |

也就是说隧道只承载"电话号码簿"，通话本身是两端直连 —— 延迟和带宽都不吃
Cloudflare。代价是：NAT 极严格（对称型 + 运营商级 NAT）时 P2P 打不通，需要
TURN 兜底，见下节。

## TURN 兜底

`config.json` 里 `turn` 字段填上即可，两端会自动拿到同一组 iceServers：

```json
"turn": ["turn:turn.example.com:3478?transport=udp",
         "stxdesk", "PASSWORD_HERE",
         "turn:turn.example.com:3478?transport=tcp"]
```

自建 coturn 最小配置（Docker）：

```bash
docker run -d --network host --name coturn \
  -e DETECT_EXTERNAL_IP=yes \
  coturn/coturn -n \
  --realm=turn.example.com \
  --user=stxdesk:PASSWORD_HERE \
  --lt-cred-mech \
  --no-cli \
  --fingerprint \
  --min-port=49160 --max-port=49200
```

需要放通 UDP 3478 与 49160-49200。`force_relay: true` 可强制走 TURN 用于
排查「到底是不是 P2P 没打通」。

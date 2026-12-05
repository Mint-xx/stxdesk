package com.stxdesk.remote.audio

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.util.Log
import androidx.core.content.ContextCompat
import org.webrtc.AudioSource
import org.webrtc.AudioTrack
import org.webrtc.MediaConstraints
import org.webrtc.PeerConnectionFactory
import java.util.concurrent.atomic.AtomicBoolean

private const val TAG = "Talkback"

/**
 * 按住说话（对讲）：手机麦克风 → 被控端扬声器。
 *
 * 为什么走 WebRTC 音频轨，不走 DataChannel
 * ========================================
 * DataChannel 是可靠有序的 SCTP 通道，用它传 PCM 会：
 *   · 抢占视频带宽（SCTP 与 RTP 共享同一 UDP 通道的拥塞窗口）
 *   · 没有抖动缓冲，弱网下声音断续
 *   · 没有回声消除（AEC），被控端外放会啸叫
 *
 * WebRTC 音频轨有 OPUS 编码 + 抖动缓冲 + FEC + AEC + NS + AGC，
 * 是唯一正确的做法。DataChannel 只传"开始/停止"两个瞬间事件。
 *
 * 实现方式
 * ========
 * WebRTC SDK 自带 `AudioDeviceModule`，麦克风采集由它内部完成。
 * 我们只需要：
 *   1. `factory.createAudioSource(constraints)` 拿音源
 *   2. `factory.createAudioTrack("talk", source)` 建轨道
 *   3. `pc.addTrack(track)` 加入连接
 *   4. 按住时 `track.setEnabled(true)`，松开 `false`
 *
 * 这样零额外采集代码，且自动获得 AEC/NS/AGC。
 */
class Talkback(private val ctx: Context) {

    private var factory: PeerConnectionFactory? = null
    private var source: AudioSource? = null
    private var track: AudioTrack? = null

    private val _active = AtomicBoolean(false)
    val isActive: Boolean get() = _active.get()

    var onError: ((String) -> Unit)? = null

    // ---------------------------------------------------------- 权限
    fun hasPermission(): Boolean =
        ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED

    // ---------------------------------------------------------- 初始化
    /**
     * 创建音频轨。需要在 PeerConnection 建立时调用一次。
     *
     * @return 成功返回 AudioTrack，失败返回 null（并回调 onError）
     */
    fun createTrack(factory: PeerConnectionFactory): AudioTrack? {
        if (track != null) return track
        this.factory = factory
        return try {
            val constraints = MediaConstraints().apply {
                mandatory.add(MediaConstraints.KeyValuePair(
                    "googEchoCancellation", "true"))
                mandatory.add(MediaConstraints.KeyValuePair(
                    "googNoiseSuppression", "true"))
                mandatory.add(MediaConstraints.KeyValuePair(
                    "googAutoGainControl", "true"))
                mandatory.add(MediaConstraints.KeyValuePair(
                    "googHighpassFilter", "true"))
            }
            val src = factory.createAudioSource(constraints)
            val tr = factory.createAudioTrack("stxdesk-talk", src)
            // 默认静音，按住才开
            tr.setEnabled(false)
            source = src
            track = tr
            Log.i(TAG, "talkback track created (disabled)")
            tr
        } catch (e: Exception) {
            Log.w(TAG, "createTrack failed", e)
            onError?.invoke("创建音频轨失败：${e.message}")
            null
        }
    }

    // ---------------------------------------------------------- 按住
    /** 按下：开始发送麦克风音频。 */
    fun pressDown(): Boolean {
        if (!hasPermission()) {
            onError?.invoke("需要麦克风权限")
            return false
        }
        val t = track
        if (t == null) {
            onError?.invoke("音频轨未就绪（可能被控端未启用音频）")
            return false
        }
        t.setEnabled(true)
        _active.set(true)
        Log.i(TAG, "talkback ON")
        return true
    }

    /** 松开：停止发送。 */
    fun release() {
        track?.setEnabled(false)
        _active.set(false)
        Log.i(TAG, "talkback OFF")
    }

    /** 释放资源（Activity 销毁时）。 */
    fun dispose() {
        release()
        runCatching { track?.dispose() }
        runCatching { source?.dispose() }
        track = null
        source = null
    }
}

/**
 * 简易音量指示（给按住说话的按钮做动画）。
 *
 * 用 AudioRecord 单独起一路采集只为算 RMS —— 听起来浪费，
 * 但 WebRTC 的 AudioSource 不暴露音量。这一路可以在
 * `startVoiceLevel()` 时才开，按住期间才跑。
 */
class VoiceLevelMeter(private val ctx: Context) {

    private var record: AudioRecord? = null
    private var thread: Thread? = null
    private val running = AtomicBoolean(false)

    var onLevel: ((Float) -> Unit)? = null       // 0.0 ~ 1.0

    fun start(): Boolean {
        if (running.get()) return true
        if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO)
            != PackageManager.PERMISSION_GRANTED
        ) return false

        val rate = 16000
        val minBuf = AudioRecord.getMinBufferSize(
            rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        if (minBuf <= 0) return false

        val r = try {
            if (android.os.Build.VERSION.SDK_INT >= 23) {
                AudioRecord.Builder()
                    .setAudioSource(MediaRecorder.AudioSource.VOICE_COMMUNICATION)
                    .setAudioFormat(
                        AudioFormat.Builder()
                            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                            .setSampleRate(rate)
                            .setChannelMask(AudioFormat.CHANNEL_IN_MONO)
                            .build())
                    .setBufferSizeInBytes(minBuf * 2)
                    .build()
            } else {
                @Suppress("DEPRECATION")
                AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION,
                    rate, AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT, minBuf * 2)
            }
        } catch (e: Exception) {
            Log.w(TAG, "AudioRecord create failed", e)
            return false
        }
        if (r.state != AudioRecord.STATE_INITIALIZED) {
            r.release()
            return false
        }

        record = r
        running.set(true)
        try {
            r.startRecording()
        } catch (e: Exception) {
            Log.w(TAG, "startRecording failed", e)
            running.set(false)
            r.release()
            return false
        }

        thread = Thread({
            val buf = ShortArray(1024)
            while (running.get()) {
                val n = try {
                    r.read(buf, 0, buf.size)
                } catch (e: Exception) {
                    break
                }
                if (n <= 0) continue
                var sum = 0.0
                for (i in 0 until n) {
                    val v = buf[i].toDouble() / 32768.0
                    sum += v * v
                }
                val rms = kotlin.math.sqrt(sum / n)
                // 对数映射更符合人耳感知
                val level = (kotlin.math.log10(rms.coerceAtLeast(0.0001)) + 4) / 4
                onLevel?.invoke(level.toFloat().coerceIn(0f, 1f))
            }
        }, "VoiceLevel").apply { isDaemon = true; start() }
        return true
    }

    fun stop() {
        running.set(false)
        thread?.join(500)
        thread = null
        try {
            record?.stop()
        } catch (_: Exception) {
        }
        runCatching { record?.release() }
        record = null
        onLevel?.invoke(0f)
    }
}

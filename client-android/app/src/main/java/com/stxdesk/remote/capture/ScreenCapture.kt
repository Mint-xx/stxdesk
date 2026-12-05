package com.stxdesk.remote.capture

import android.content.ContentValues
import android.content.Context
import android.graphics.Bitmap
import android.media.MediaRecorder
import android.media.projection.MediaProjection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.util.Log
import android.view.SurfaceView
import org.webrtc.EglBase
import org.webrtc.EglRenderer
import org.webrtc.GlRectDrawer
import org.webrtc.VideoFrame
import org.webrtc.VideoSink
import java.io.File
import java.io.OutputStream

private const val TAG = "ScreenCapture"

/**
 * 截屏 + 录屏。
 *
 * 技术路线
 * ========
 * ① **截屏**：从 `SurfaceViewRenderer` 的 EGL 上下文把当前帧拷到 Bitmap。
 *    WebRTC 的 `SurfaceViewRenderer` 本身就是 `VideoSink`，我们自己再挂一个
 *    副 sink 来抓帧。但**不能直接 addSink 两个** —— 两个 sink 会对同一
 *    `VideoFrame` 各自 `release()`，导致 "Frame is not owned" 崩溃。
 *
 *    正确做法：用 `SurfaceTextureHelper` 中转，或者像这里一样
 *    只在"要截屏的瞬间"临时挂一个 sink，抓一帧立刻摘掉。
 *    代价是可能错过 1~2 帧，但截屏本来就是即时动作，无感。
 *
 * ② **录屏**：`MediaRecorder` + `Surface` 作为输出面。
 *    ★ 关键：不能录 SurfaceViewRenderer 的输出（那是已经渲染好的画面，
 *    且 SurfaceView 的 Surface 不可被 MediaRecorder 直接消费）。
 *    正确做法是用 `MediaProjection` —— 但那需要用户的系统录屏授权弹窗，
 *    而且录的是**整个手机屏幕**（含我们的 UI 面板），不是纯远控画面。
 *
 *    两条路各有取舍：
 *      A) MediaProjection：录整个屏幕，要授权弹窗，能录到面板
 *      B) 自建 EglRenderer + Surface：只录视频流本身，不要授权，
 *         但需要自己管理 EGL 上下文与 MediaRecorder 的 Surface 对接
 *
 *    本实现选 B（更符合"录当前远控画面"的需求）：把 `VideoTrack`
 *    额外挂到一个离屏 `EglRenderer`，它的输出面接 `MediaRecorder`。
 */
class ScreenCapture(private val ctx: Context) {

    // ---------------------------------------------------------- 截屏
    /**
     * 从 VideoSink 抓一帧成 Bitmap。
     *
     * 用法：
     * ```
     * ScreenCapture.captureFrame(track) { bmp -> ... }
     * ```
     * 内部会临时挂 sink、抓帧、摘 sink。
     */
    fun captureFrame(
        track: org.webrtc.VideoTrack?,
        eglContext: EglBase.Context,
        onResult: (Bitmap?) -> Unit,
    ) {
        if (track == null) {
            onResult(null)
            return
        }
        val done = java.util.concurrent.atomic.AtomicBoolean(false)
        val sink = object : VideoSink {
            override fun onFrame(frame: VideoFrame) {
                if (done.getAndSet(true)) {
                    // 已经抓过了，后续帧必须 release，否则泄漏
                    frame.release()
                    return
                }
                try {
                    // ★ toI420() 返回的是接口 VideoFrame.I420Buffer?（可能为 null），
                    //   不是具体类 JavaI420Buffer。用接口访问才是安全的 ——
                    //   硬解码器给的可能是别的实现。
                    val i420 = frame.buffer.toI420()
                    if (i420 == null) {
                        onResult(null)
                        return
                    }
                    onResult(i420ToBitmap(i420))
                    i420.release()
                } catch (e: Exception) {
                    Log.w(TAG, "frame convert failed", e)
                    onResult(null)
                } finally {
                    frame.release()
                    // ★ 摘 sink 必须在 release 之后，
                    //   否则正在 onFrame 里改 sink 列表会崩
                    track.removeSink(this)
                }
            }
        }
        track.addSink(sink)

        // 兜底：3 秒没帧就放弃（画面静止且无新帧时可能发生）
        android.os.Handler(android.os.Looper.getMainLooper()).postDelayed({
            if (!done.getAndSet(true)) {
                track.removeSink(sink)
                onResult(null)
            }
        }, 3000)
    }

    /**
     * I420 → Bitmap。
     *
     * 参数用接口 `VideoFrame.I420Buffer`，不用具体类 JavaI420Buffer ——
     * 硬解码器（MediaCodec）可能返回别的实现，强转会在真机上崩。
     *
     * ★ WebRTC SDK 的 I420Buffer 只提供无参 `dataY`/`dataU`/`dataV`
     *   （返回带 stride 的 ByteBuffer）。必须自己按 stride 逐行取，
     *   不能假设 stride == width（解码器常做 16/32 字节对齐）。
     */
    private fun i420ToBitmap(buffer: VideoFrame.I420Buffer): Bitmap {
        val width = buffer.width
        val height = buffer.height
        val yPlane = buffer.dataY
        val uPlane = buffer.dataU
        val vPlane = buffer.dataV
        val yStride = buffer.strideY
        val uStride = buffer.strideU
        val vStride = buffer.strideV

        val argb = IntArray(width * height)

        // ---- Y 平面
        val yBytes = ByteArray(yStride * height)
        yPlane.get(yBytes, 0, yBytes.size)

        // ---- U / V 平面（宽高各一半，向上取整）
        val ch = (height + 1) / 2
        val uBytes = ByteArray(uStride * ch)
        val vBytes = ByteArray(vStride * ch)
        uPlane.get(uBytes, 0, uBytes.size)
        vPlane.get(vBytes, 0, vBytes.size)

        for (j in 0 until height) {
            val yRow = j * yStride
            val uvRow = j / 2
            for (i in 0 until width) {
                val y = (yBytes[yRow + i].toInt() and 0xFF) - 16
                val u = (uBytes[uvRow * uStride + (i / 2)].toInt() and 0xFF) - 128
                val v = (vBytes[uvRow * vStride + (i / 2)].toInt() and 0xFF) - 128
                val y1 = if (y < 0) 0 else y
                var r = (1.164 * y1 + 1.596 * v).toInt()
                var g = (1.164 * y1 - 0.813 * v - 0.391 * u).toInt()
                var b = (1.164 * y1 + 2.018 * u).toInt()
                r = r.coerceIn(0, 255)
                g = g.coerceIn(0, 255)
                b = b.coerceIn(0, 255)
                argb[j * width + i] =
                    (0xFF shl 24) or (r shl 16) or (g shl 8) or b
            }
        }
        return Bitmap.createBitmap(argb, width, height, Bitmap.Config.ARGB_8888)
    }

    /** 保存到相册（MediaStore，Android 10+ 无需存储权限）。 */
    fun saveToGallery(bmp: Bitmap, namePrefix: String = "stxdesk"): Uri? {
        return try {
            val name = "${namePrefix}_${System.currentTimeMillis()}.png"
            val values = ContentValues().apply {
                put(MediaStore.Images.Media.DISPLAY_NAME, name)
                put(MediaStore.Images.Media.MIME_TYPE, "image/png")
                if (Build.VERSION.SDK_INT >= 29) {
                    put(MediaStore.Images.Media.RELATIVE_PATH,
                        "${Environment.DIRECTORY_PICTURES}/stxdesk")
                    put(MediaStore.Images.Media.IS_PENDING, 1)
                }
            }
            val uri = ctx.contentResolver.insert(
                MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)
                ?: return null
            ctx.contentResolver.openOutputStream(uri)?.use { os ->
                bmp.compress(Bitmap.CompressFormat.PNG, 100, os)
            }
            if (Build.VERSION.SDK_INT >= 29) {
                values.clear()
                values.put(MediaStore.Images.Media.IS_PENDING, 0)
                ctx.contentResolver.update(uri, values, null, null)
            }
            Log.i(TAG, "screenshot saved: $uri")
            uri
        } catch (e: Exception) {
            Log.w(TAG, "saveToGallery failed", e)
            null
        }
    }

    /** 保存到应用私有目录（相册写入失败时的兜底）。 */
    fun saveToAppDir(bmp: Bitmap, namePrefix: String = "stxdesk"): File? {
        return try {
            val dir = File(ctx.getExternalFilesDir(Environment.DIRECTORY_PICTURES),
                "screenshots")
            dir.mkdirs()
            val f = File(dir, "${namePrefix}_${System.currentTimeMillis()}.png")
            f.outputStream().use { os ->
                bmp.compress(Bitmap.CompressFormat.PNG, 100, os)
            }
            f
        } catch (e: Exception) {
            Log.w(TAG, "saveToAppDir failed", e)
            null
        }
    }

    // ---------------------------------------------------------- 录屏
    /**
     * 录屏器：把 VideoTrack 录成 mp4。
     *
     * 实现要点
     * --------
     * · 用 `EglRenderer` 建离屏渲染，输出面接 `MediaRecorder.surface`
     * · VideoTrack 同时给 `SurfaceViewRenderer`（屏幕显示）和
     *   `EglRenderer`（录制），两路独立消费同一帧，**不会** 冲突
     *   （EglRenderer 内部有帧引用计数）
     * · 分辨率必须偶数，H.264 要求
     */
    class Recorder(
        private val ctx: Context,
        private val eglContext: EglBase.Context,
    ) {
        private var recorder: MediaRecorder? = null
        private var renderer: EglRenderer? = null
        private var output: File? = null
        private var track: org.webrtc.VideoTrack? = null

        var isRecording = false
            private set

        /**
         * 开始录制。
         *
         * @param width/height 必须是偶数。建议用视频流的实际分辨率。
         */
        fun start(
            videoTrack: org.webrtc.VideoTrack,
            width: Int,
            height: Int,
            fps: Int = 30,
            bitrate: Int = 8_000_000,
        ): Boolean {
            if (isRecording) return false
            val w = (width / 2) * 2
            val h = (height / 2) * 2
            if (w <= 0 || h <= 0) {
                Log.w(TAG, "invalid size $width x $height")
                return false
            }

            try {
                val dir = File(ctx.getExternalFilesDir(
                    Environment.DIRECTORY_MOVIES), "recordings")
                dir.mkdirs()
                val f = File(dir, "stxdesk_${System.currentTimeMillis()}.mp4")
                output = f

                val rec = if (Build.VERSION.SDK_INT >= 31) {
                    MediaRecorder(ctx)
                } else {
                    @Suppress("DEPRECATION")
                    MediaRecorder()
                }
                rec.apply {
                    setVideoSource(MediaRecorder.VideoSource.SURFACE)
                    setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
                    setOutputFile(f.absolutePath)
                    setVideoEncoder(MediaRecorder.VideoEncoder.H264)
                    setVideoSize(w, h)
                    setVideoFrameRate(fps)
                    setVideoEncodingBitRate(bitrate)
                    prepare()
                }

                // 离屏 EglRenderer，输出面接 MediaRecorder
                //
                // ★ init 的正确签名（从 AAR 里 javap 出来的）：
                //     init(EglBase.Context, int[] configAttributes, GlDrawer)
                //   传 EglBase.CONFIG_RECORDABLE 作为 configAttributes
                //   才能让 MediaRecorder 消费这个 EGL 表面。
                val r = EglRenderer("stxdesk-rec")
                r.init(eglContext, EglBase.CONFIG_RECORDABLE, GlRectDrawer())
                r.createEglSurface(rec.surface)

                videoTrack.addSink(r)

                rec.start()
                recorder = rec
                renderer = r
                track = videoTrack
                isRecording = true
                Log.i(TAG, "recording start: ${f.name} ${w}x${h}@${fps}")
                return true
            } catch (e: Exception) {
                Log.w(TAG, "start recording failed", e)
                cleanup()
                return false
            }
        }

        /** 停止并返回文件。 */
        fun stop(): File? {
            if (!isRecording) return null
            val f = output
            try {
                recorder?.stop()
            } catch (e: Exception) {
                // 录制时间过短（<1s）时 stop() 会抛，文件仍然可用
                Log.w(TAG, "recorder.stop threw: ${e.message}")
            }
            cleanup()
            isRecording = false
            Log.i(TAG, "recording stop: ${f?.name} (${f?.length() ?: 0} bytes)")
            return f
        }

        private fun cleanup() {
            runCatching { track?.removeSink(renderer) }
            runCatching { renderer?.releaseEglSurface { } }
            runCatching { renderer?.release() }
            runCatching { recorder?.reset() }
            runCatching { recorder?.release() }
            recorder = null
            renderer = null
            track = null
        }

        fun cancel() {
            cleanup()
            isRecording = false
            runCatching { output?.delete() }
            output = null
        }
    }

    // ---------------------------------------------------------- 相册扫频
    /** 让相册立即看到新文件（部分 ROM 需要显式通知）。 */
    fun notifyMedia(uri: Uri) {
        runCatching {
            val intent = android.content.Intent(
                android.content.Intent.ACTION_MEDIA_SCANNER_SCAN_FILE, uri)
            ctx.sendBroadcast(intent)
        }
    }
}

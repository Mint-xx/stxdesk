package com.stxdesk.remote.input

import android.view.MotionEvent

/**
 * 边缘防误触 + 手势映射。
 *
 * 为什么需要
 * ==========
 * 全面屏手机的侧边框极窄，手掌肉/手指侧面在横屏握持时会碰到屏幕边缘。
 * 远控场景下这会造成：
 *   · 鼠标突然跳到屏幕最左/最右
 *   · 意外点击关闭了远端的窗口
 * 用户会以为"远控有 bug"，实际是误触。
 *
 * 做法
 * ----
 * 在 View 的触摸回调入口先过一层 `EdgeGuard`：
 *   · 距离任一边 < `edgeDp` 且是 ACTION_DOWN → 直接吞掉整个手势
 *   · 已经在滑动中（move 阶段）则不打断 —— 用户可能是从边缘开始拖动的
 *
 * 为什么只拦 DOWN
 * ---------------
 * 如果 MOVE 阶段也拦，用户从屏幕中间滑到边缘时手势会"断掉"，体验更差。
 * 只拦"从边缘开始"的手势，正好命中手掌误触的特征。
 */
class EdgeGuard(
    private val edgeDp: Float = 10f,
    private val density: Float = 1f,
) {
    /** 边缘宽度（像素）。 */
    private val edgePx: Float get() = edgeDp * density

    private var blockedGesture = false

    var enabled: Boolean = true

    /**
     * 是否应该吞掉这个事件。
     *
     * @param viewWidth / viewHeight SurfaceView 的实际尺寸
     */
    fun shouldBlock(e: MotionEvent, viewWidth: Int, viewHeight: Int): Boolean {
        if (!enabled || edgePx <= 0f) return false
        if (viewWidth <= 0 || viewHeight <= 0) return false

        when (e.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                val x = e.x
                val y = e.y
                blockedGesture = x < edgePx || x > viewWidth - edgePx ||
                    y < edgePx || y > viewHeight - edgePx
                return blockedGesture
            }

            MotionEvent.ACTION_POINTER_DOWN -> {
                // 多指时任一手指在边缘就算误触
                for (i in 0 until e.pointerCount) {
                    val x = e.getX(i)
                    val y = e.getY(i)
                    if (x < edgePx || x > viewWidth - edgePx ||
                        y < edgePx || y > viewHeight - edgePx
                    ) {
                        blockedGesture = true
                        return true
                    }
                }
                return blockedGesture
            }

            MotionEvent.ACTION_MOVE, MotionEvent.ACTION_UP,
            MotionEvent.ACTION_CANCEL, MotionEvent.ACTION_POINTER_UP,
            -> return blockedGesture

            else -> return blockedGesture
        }
    }

    fun reset() {
        blockedGesture = false
    }
}

/**
 * 手势映射配置（来自设置）。
 */
data class GestureConfig(
    /** 双指上下滑 → 滚轮 */
    val twoFingerScroll: Boolean = true,
    /** 双指滚轮灵敏度的倒数：每滑过多少 dp 发一格 */
    val scrollStepDp: Float = 55f,
    /** 三指轻触 → 呼出键盘 */
    val threeFingerKeyboard: Boolean = true,
    /** 四指轻触 → 退出会话 */
    val fourFingerExit: Boolean = true,
    /** 音量键映射为远端音量 */
    val volumeKeyMapping: Boolean = true,
    /** 边缘防误触开关 */
    val edgeGuard: Boolean = true,
    /** 边缘宽度 dp */
    val edgeDp: Float = 10f,
) {
    companion object {
        val DEFAULT = GestureConfig()
    }
}

/**
 * 音量键 → 远端音量指令。
 *
 * 为什么要有这个
 * ==============
 * 用户在远控时按音量键，直觉是"调远端的声音"（尤其是开着音频传输时），
 * 但实际上调的是手机自己的媒体音量 —— 完全没用。
 *
 * 映射规则
 * --------
 *   · 音量+ → 远端 VK_VOLUME_UP
 *   · 音量- → 远端 VK_VOLUME_DOWN
 *
 * 保留本机响应的例外
 * ------------------
 * 如果本机没在播放任何媒体（没有音频轨），那就让它照常调本机音量 ——
 * 否则用户想调手机音量时会以为音量键坏了。
 * 这个判断由调用方通过 `hasRemoteAudio` 传入。
 */
object VolumeKeys {
    const val KEY_VOLUME_UP = "volumeup"
    const val KEY_VOLUME_DOWN = "volumedown"
    const val KEY_VOLUME_MUTE = "volumemute"

    fun map(keyCode: Int): String? = when (keyCode) {
        android.view.KeyEvent.KEYCODE_VOLUME_UP -> KEY_VOLUME_UP
        android.view.KeyEvent.KEYCODE_VOLUME_DOWN -> KEY_VOLUME_DOWN
        android.view.KeyEvent.KEYCODE_VOLUME_MUTE -> KEY_VOLUME_MUTE
        else -> null
    }

    /** 这个 keyCode 是不是音量键。 */
    fun isVolumeKey(keyCode: Int): Boolean = map(keyCode) != null
}

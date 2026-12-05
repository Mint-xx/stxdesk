package com.stxdesk.remote.input

import android.content.Context
import android.hardware.input.InputManager
import android.os.Build
import android.view.KeyEvent
import android.view.MotionEvent
import com.stxdesk.remote.webrtc.WebRtcManager

/**
 * 物理键盘 / 蓝牙鼠标映射。
 *
 * 为什么需要单独一层：
 *  Compose 的 `onKeyEvent` 只能拿到 KeyEvent，而 Android 的 KeyEvent
 *  用的是 **Android keycode**（KEYCODE_A = 29），远端 input_engine 用的
 *  是 **Windows VK**（VK_A = 0x41）。两套编码完全无关，必须查表。
 *
 *  更麻烦的是修饰键：Android 把 Ctrl 状态放在 KeyEvent.metaState 里，
 *  单独发一个 KEYCODE_CTRL_LEFT 是收不到的。所以这里维护一个修饰键
 *  状态机，组合键到来时才发 combo。
 */
class HardwareKeyMapper(
    private val rtc: () -> WebRtcManager?,
    private val onLog: (String) -> Unit = {},
) {

    // Android keycode → Windows VK
    private val map: Map<Int, String> = buildMap {
        // ---- 字母
        for (i in 0 until 26) {
            put(KeyEvent.KEYCODE_A + i, ('a' + i).toString())
        }
        // ---- 数字
        for (i in 0..9) {
            put(KeyEvent.KEYCODE_0 + i, i.toString())
        }
        // ---- 功能键
        put(KeyEvent.KEYCODE_F1, "f1"); put(KeyEvent.KEYCODE_F2, "f2")
        put(KeyEvent.KEYCODE_F3, "f3"); put(KeyEvent.KEYCODE_F4, "f4")
        put(KeyEvent.KEYCODE_F5, "f5"); put(KeyEvent.KEYCODE_F6, "f6")
        put(KeyEvent.KEYCODE_F7, "f7"); put(KeyEvent.KEYCODE_F8, "f8")
        put(KeyEvent.KEYCODE_F9, "f9"); put(KeyEvent.KEYCODE_F10, "f10")
        put(KeyEvent.KEYCODE_F11, "f11"); put(KeyEvent.KEYCODE_F12, "f12")

        // ---- 编辑与导航
        put(KeyEvent.KEYCODE_ENTER, "enter")
        put(KeyEvent.KEYCODE_DEL, "backspace")
        put(KeyEvent.KEYCODE_FORWARD_DEL, "delete")
        put(KeyEvent.KEYCODE_TAB, "tab")
        put(KeyEvent.KEYCODE_ESCAPE, "esc")
        put(KeyEvent.KEYCODE_SPACE, "space")
        put(KeyEvent.KEYCODE_DPAD_UP, "up")
        put(KeyEvent.KEYCODE_DPAD_DOWN, "down")
        put(KeyEvent.KEYCODE_DPAD_LEFT, "left")
        put(KeyEvent.KEYCODE_DPAD_RIGHT, "right")
        put(KeyEvent.KEYCODE_MOVE_HOME, "home")
        put(KeyEvent.KEYCODE_MOVE_END, "end")
        put(KeyEvent.KEYCODE_PAGE_UP, "pageup")
        put(KeyEvent.KEYCODE_PAGE_DOWN, "pagedown")
        put(KeyEvent.KEYCODE_INSERT, "insert")
        put(KeyEvent.KEYCODE_CAPS_LOCK, "capslock")
        put(KeyEvent.KEYCODE_SYSRQ, "printscreen")

        // ---- 标点（按 US 布局，中文输入法下也走 type_text）
        put(KeyEvent.KEYCODE_COMMA, ",")
        put(KeyEvent.KEYCODE_PERIOD, ".")
        put(KeyEvent.KEYCODE_SLASH, "/")
        put(KeyEvent.KEYCODE_SEMICOLON, ";")
        put(KeyEvent.KEYCODE_APOSTROPHE, "'")
        put(KeyEvent.KEYCODE_LEFT_BRACKET, "[")
        put(KeyEvent.KEYCODE_RIGHT_BRACKET, "]")
        put(KeyEvent.KEYCODE_BACKSLASH, "\\")
        put(KeyEvent.KEYCODE_MINUS, "-")
        put(KeyEvent.KEYCODE_EQUALS, "=")
        put(KeyEvent.KEYCODE_GRAVE, "`")

        // ---- 修饰键
        put(KeyEvent.KEYCODE_CTRL_LEFT, "ctrl")
        put(KeyEvent.KEYCODE_CTRL_RIGHT, "ctrl")
        put(KeyEvent.KEYCODE_ALT_LEFT, "alt")
        put(KeyEvent.KEYCODE_ALT_RIGHT, "alt")
        put(KeyEvent.KEYCODE_SHIFT_LEFT, "shift")
        put(KeyEvent.KEYCODE_SHIFT_RIGHT, "shift")
        put(KeyEvent.KEYCODE_META_LEFT, "win")
        put(KeyEvent.KEYCODE_META_RIGHT, "win")
    }

    // 当前按下的修饰键（用于组合键）
    private val held = linkedSetOf<String>()

    /** 处理一个 KeyEvent。返回 true 表示已消费。 */
    fun onKey(event: KeyEvent): Boolean {
        val m = rtc() ?: return false
        val vk = map[event.keyCode]

        // ---- 修饰键：只更新状态，不发事件
        if (event.keyCode in MODIFIERS) {
            val name = map[event.keyCode] ?: return false
            if (event.action == KeyEvent.ACTION_DOWN) held.add(name)
            else held.remove(name)
            onLog("modifier $name ${if (event.action == KeyEvent.ACTION_DOWN) "down" else "up"}")
            return true
        }

        if (event.action != KeyEvent.ACTION_DOWN) return true
        if (event.repeatCount > 0) return true      // 长按重复交给远端自己处理

        if (vk == null) {
            // 查不到映射：尝试当成字符走 type_text
            val ch = event.unicodeChar.toChar()
            if (!ch.isISOControl()) {
                m.sendText(ch.toString())
                return true
            }
            onLog("unmapped keycode ${event.keyCode}")
            return false
        }

        // ---- 有修饰键 → 组合键
        if (held.isNotEmpty()) {
            val keys = held.toMutableList().apply { add(vk) }
            m.sendCombo(*keys.toTypedArray())
            onLog("combo ${keys.joinToString("+")}")
        } else {
            m.sendKey(vk)
            onLog("key $vk")
        }
        return true
    }

    /** 文本输入（软键盘 IME）→ 一次性 type_text，比逐字符可靠。 */
    fun onText(text: String) {
        if (text.isBlank()) return
        rtc()?.sendText(text)
        onLog("text ${text.length} chars")
    }

    fun reset() {
        held.clear()
    }

    private companion object {
        val MODIFIERS = setOf(
            KeyEvent.KEYCODE_CTRL_LEFT, KeyEvent.KEYCODE_CTRL_RIGHT,
            KeyEvent.KEYCODE_ALT_LEFT, KeyEvent.KEYCODE_ALT_RIGHT,
            KeyEvent.KEYCODE_SHIFT_LEFT, KeyEvent.KEYCODE_SHIFT_RIGHT,
            KeyEvent.KEYCODE_META_LEFT, KeyEvent.KEYCODE_META_RIGHT,
        )
    }
}

/**
 * 物理/蓝牙鼠标映射（右键、滚轮）。
 *
 * Android 对鼠标右键的 action 是 ACTION_POINTER_SECONDARY_BUTTON 或
 * ACTION_BUTTON_PRESS + BUTTON_SECONDARY。部分 ROM 只给其中一个。
 */
object MouseButtons {
    fun isRightClick(event: MotionEvent): Boolean {
        if (Build.VERSION.SDK_INT >= 23) {
            if (event.actionMasked == MotionEvent.ACTION_BUTTON_PRESS) {
                return event.buttonState and MotionEvent.BUTTON_SECONDARY != 0
            }
        }
        return event.actionMasked == MotionEvent.ACTION_POINTER_DOWN &&
            event.pointerCount == 2
    }

    fun isMiddleClick(event: MotionEvent): Boolean {
        if (Build.VERSION.SDK_INT >= 23) {
            if (event.actionMasked == MotionEvent.ACTION_BUTTON_PRESS) {
                return event.buttonState and MotionEvent.BUTTON_TERTIARY != 0
            }
        }
        return false
    }
}

package com.stxdesk.remote.ui.theme

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.Color

/**
 * 全局配色。
 *
 * ★ 为什么是 object 而不是 CompositionLocal
 * ==========================================
 * 现有代码有 200+ 处 `Pal.Root` / `Pal.TextPrimary` 这种直接引用。
 * 改成 CompositionLocal 要动全部调用点（`LocalPal.current.Root`），
 * 风险大、易错。
 *
 * 这里用「可变单例 + Compose 状态」：
 *   · 每个颜色是 private backing + public getter
 *   · setTheme() 时整体替换 backing 值
 *   · backing 用 mutableStateOf，任何读取它的 Composable
 *     都会自动重组（因为 getter 读了 State）
 *
 * 代价：全局只有一套主题（不能同屏两套配色）。对本 App 完全够用。
 */
object Pal {
    // ---- 内部可变状态（改这个会触发重组）
    private var cur by mutableStateOf(DarkPalette)

    // ---- 语义色（对外 API，调用点不用改）
    val Root: Color get() = cur.root
    val Card: Color get() = cur.card
    val CardHi: Color get() = cur.cardHi
    val Stroke: Color get() = cur.stroke
    val Accent: Color get() = cur.accent
    val AccentDim: Color get() = cur.accentDim
    val TextPrimary: Color get() = cur.textPrimary
    val TextSecondary: Color get() = cur.textSecondary
    val Ok: Color get() = cur.ok
    val Warn: Color get() = cur.warn
    val Err: Color get() = cur.err

    // ---- 当前主题标识
    val themeName: String get() = cur.name
    val isDark: Boolean get() = cur.isDark

    /** 切换主题。`mode` 取 dark / light / auto。 */
    fun apply(mode: String, systemDark: Boolean = true) {
        cur = when (mode) {
            "light" -> LightPalette
            "auto" -> if (systemDark) DarkPalette else LightPalette
            else -> DarkPalette
        }
    }

    /** 自定义强调色（主题色可换，深浅底不变）。 */
    fun applyAccent(argb: Int) {
        cur = cur.copy(
            name = cur.name + "+custom",
            accent = Color(argb),
            accentDim = Color(darken(argb, 0.82f)),
        )
    }

    /** 恢复默认强调色。 */
    fun resetAccent(base: String) {
        cur = when (base) {
            "light" -> LightPalette
            "auto" -> cur            // auto 下保持当前明暗
            else -> DarkPalette
        }
    }

    private fun darken(argb: Int, factor: Float): Int {
        val a = (argb ushr 24) and 0xFF
        val r = ((argb shr 16) and 0xFF) * factor
        val g = ((argb shr 8) and 0xFF) * factor
        val b = (argb and 0xFF) * factor
        return (a shl 24) or
            (r.toInt().coerceIn(0, 255) shl 16) or
            (g.toInt().coerceIn(0, 255) shl 8) or
            b.toInt().coerceIn(0, 255)
    }
}

/** 一套完整配色。 */
data class Palette(
    val name: String,
    val isDark: Boolean,
    val root: Color,
    val card: Color,
    val cardHi: Color,
    val stroke: Color,
    val accent: Color,
    val accentDim: Color,
    val textPrimary: Color,
    val textSecondary: Color,
    val ok: Color,
    val warn: Color,
    val err: Color,
)

/**
 * 深色（默认）。
 *
 * 取 ToDesk / CrossDesk 的中性灰蓝底 —— 不是纯黑。
 * 纯黑（#000）在 OLED 上对比度过高，长时间看文字容易疲劳；
 * 0E1116 这种略偏蓝的近黑更耐看，也方便叠加半透明卡片。
 */
val DarkPalette = Palette(
    name = "dark", isDark = true,
    root = Color(0xFF0E1116),
    card = Color(0xFF181D26),
    cardHi = Color(0xFF222A36),
    stroke = Color(0xFF2A3140),
    accent = Color(0xFF2F81F7),
    accentDim = Color(0xFF1F6FEB),
    textPrimary = Color(0xFFE6EDF7),
    textSecondary = Color(0xFF8B98AC),
    ok = Color(0xFF3FB950),
    warn = Color(0xFFD29922),
    err = Color(0xFFF85149),
)

/**
 * 浅色。
 *
 * 不是简单反色：浅色下的「卡片」要比底色**更亮**（白），
 * 边框要更淡（否则整屏都是线）；文字用深灰而非纯黑。
 * 强调色压深一档（#0969DA），因为 #2F81F7 在白底上偏亮、对比不足。
 */
val LightPalette = Palette(
    name = "light", isDark = false,
    root = Color(0xFFF4F6F9),
    card = Color(0xFFFFFFFF),
    cardHi = Color(0xFFEDF1F7),
    stroke = Color(0xFFDDE3EC),
    accent = Color(0xFF0969DA),
    accentDim = Color(0xFF0550AE),
    textPrimary = Color(0xFF1A1D23),
    textSecondary = Color(0xFF5A6478),
    ok = Color(0xFF1A7F37),
    warn = Color(0xFF9A6700),
    err = Color(0xFFCF222E),
)

/** 可选强调色（设置页给用户挑）。 */
val ACCENT_CHOICES: List<Pair<String, Int>> = listOf(
    "默认蓝" to 0xFF2F81F7.toInt(),
    "青" to 0xFF06B6D4.toInt(),
    "绿" to 0xFF22C55E.toInt(),
    "紫" to 0xFF8B5CF6.toInt(),
    "橙" to 0xFFF59E0B.toInt(),
    "粉" to 0xFFEC4899.toInt(),
    "红" to 0xFFEF4444.toInt(),
)

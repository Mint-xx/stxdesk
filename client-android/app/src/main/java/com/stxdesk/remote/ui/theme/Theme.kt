package com.stxdesk.remote.ui.theme

import android.app.Activity
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalView
import androidx.core.view.WindowCompat

/**
 * 主题入口。
 *
 * @param mode dark / light / auto（来自 DataStore）
 * @param accent 自定义强调色 ARGB，0 表示用主题默认
 *
 * ★ auto 模式要在 Composable 里读 isSystemInDarkTheme()，
 *   不能在 Pal.apply() 里读 —— 那是普通函数，不是 Composable 上下文。
 */
@Composable
fun StxDeskTheme(
    mode: String = "dark",
    accent: Int = 0,
    content: @Composable () -> Unit,
) {
    val systemDark = isSystemInDarkTheme()
    val dark = when (mode) {
        "light" -> false
        "auto" -> systemDark
        else -> true
    }

    // 主题变化时更新全局单例（读取 Pal.* 的地方会自动重组）
    LaunchedEffect(mode, dark, accent) {
        Pal.apply(mode, systemDark)
        if (accent != 0) Pal.applyAccent(accent)
    }

    val scheme = if (dark) darkColorScheme(
        primary = Pal.Accent,
        onPrimary = if (dark) Pal.TextPrimary else androidx.compose.ui.graphics.Color.White,
        primaryContainer = Pal.AccentDim,
        secondary = Pal.AccentDim,
        background = Pal.Root,
        onBackground = Pal.TextPrimary,
        surface = Pal.Card,
        onSurface = Pal.TextPrimary,
        surfaceVariant = Pal.CardHi,
        onSurfaceVariant = Pal.TextSecondary,
        outline = Pal.Stroke,
        error = Pal.Err,
    ) else lightColorScheme(
        primary = Pal.Accent,
        onPrimary = androidx.compose.ui.graphics.Color.White,
        primaryContainer = Pal.AccentDim,
        secondary = Pal.AccentDim,
        background = Pal.Root,
        onBackground = Pal.TextPrimary,
        surface = Pal.Card,
        onSurface = Pal.TextPrimary,
        surfaceVariant = Pal.CardHi,
        onSurfaceVariant = Pal.TextSecondary,
        outline = Pal.Stroke,
        error = Pal.Err,
    )

    val view = LocalView.current
    if (!view.isInEditMode) {
        SideEffect {
            val window = (view.context as Activity).window
            window.statusBarColor = Pal.Root.toArgb()
            window.navigationBarColor = Pal.Root.toArgb()
            // 浅色主题下状态栏图标要变深（否则白字白底看不见）
            WindowCompat.getInsetsController(window, view).apply {
                isAppearanceLightStatusBars = !dark
                isAppearanceLightNavigationBars = !dark
            }
        }
    }
    MaterialTheme(colorScheme = scheme, content = content)
}

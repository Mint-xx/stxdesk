package com.stxdesk.remote.ui.theme

import android.app.Activity
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalView
import androidx.core.view.WindowCompat

/**
 * 强制深色。
 *
 * 远控画面本身可能是亮的，但外框必须深色 —— 浅色外框会在暗环境里晃眼，
 * 而且和 ToDesk 的观感差得远。所以这里忽略系统设置。
 */
private val DarkScheme = darkColorScheme(
    primary = Pal.Accent,
    onPrimary = Pal.TextPrimary,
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

@Composable
fun StxDeskTheme(
    @Suppress("UNUSED_PARAMETER") darkTheme: Boolean = isSystemInDarkTheme(),
    content: @Composable () -> Unit,
) {
    val view = LocalView.current
    if (!view.isInEditMode) {
        SideEffect {
            val window = (view.context as Activity).window
            window.statusBarColor = Pal.Root.toArgb()
            window.navigationBarColor = Pal.Root.toArgb()
            WindowCompat.getInsetsController(window, view).apply {
                isAppearanceLightStatusBars = false
                isAppearanceLightNavigationBars = false
            }
        }
    }
    MaterialTheme(colorScheme = DarkScheme, content = content)
}

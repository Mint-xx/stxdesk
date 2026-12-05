package com.stxdesk.remote.ui.screen

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import com.stxdesk.remote.ui.theme.StxDeskTheme

/**
 * 自检页的 Activity 外壳。
 *
 * 为什么要单独一个 Activity 而不是 Composable 路由：
 *   自检里要请求运行时权限（通知、麦克风），
 *   `rememberLauncherForActivityResult` 需要一个 Activity 作为宿主。
 *   如果放在 SettingsScreen 里，权限结果会回到设置页，
 *   自检页的状态不会刷新。
 *
 * 另外自检要跳系统设置页（电池优化豁免），从独立 Activity 跳转
 * 返回时也只影响自己，不会把设置页一起重建。
 */
class DiagnosticsActivity : ComponentActivity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            StxDeskTheme {
                DiagnosticsScreen(
                    onBack = { finish() },
                    onReconnect = null,
                )
            }
        }
    }
}

package com.stxdesk.remote.ui.panel

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull

/**
 * 被控端下发的 `layout.json` 模型 —— 悬浮遥控器的唯一数据源。
 *
 * 字段与 Python 端 `layout.py` 的 `_DEFAULT` 和 `_normalize_buttons`
 * 逐字对应。改 EXE 的 layout.json 后重连即可看到新面板，不用重装 APK。
 */
data class LayoutModel(
    val version: Int = 1,
    val name: String = "default",
    val coord: String = "ratio",
    val panel: PanelConfig = PanelConfig(),
    val grid: GridConfig = GridConfig(),
    val buttons: List<LayoutButton> = emptyList(),
) {
    companion object {
        private val json = Json { ignoreUnknownKeys = true; isLenient = true }

        fun parse(text: String): LayoutModel? = runCatching {
            val root = json.parseToJsonElement(text) as? JsonObject ?: return null
            fromJson(root)
        }.getOrNull()

        fun fromJson(root: JsonObject): LayoutModel {
            val panelObj = root["panel"] as? JsonObject
            val gridObj = root["grid"] as? JsonObject
            val btns = (root["buttons"] as? JsonArray)?.mapNotNull {
                (it as? JsonObject)?.let { o -> fromButton(o) }
            } ?: emptyList()

            return LayoutModel(
                version = root["version"]?.int() ?: 1,
                name = root["name"]?.str() ?: "default",
                coord = root["coord"]?.str() ?: "ratio",
                panel = PanelConfig(
                    anchor = panelObj?.get("anchor")?.str() ?: "bottom",
                    widthPct = panelObj?.get("widthPct")?.int() ?: 100,
                    heightPct = panelObj?.get("heightPct")?.int() ?: 26,
                    opacity = (panelObj?.get("opacity")?.str()?.toFloatOrNull()
                        ?: 0.92f),
                    radiusDp = panelObj?.get("radiusDp")?.int() ?: 20,
                    collapsible = panelObj?.get("collapsible")?.bool() ?: true,
                    dragHandle = panelObj?.get("dragHandle")?.bool() ?: true,
                ),
                grid = GridConfig(
                    columns = gridObj?.get("columns")?.int() ?: 3,
                    rowHeightPct = gridObj?.get("rowHeightPct")?.int() ?: 25,
                    gapDp = gridObj?.get("gapDp")?.int() ?: 8,
                ),
                buttons = btns,
            )
        }

        private fun fromButton(o: JsonObject): LayoutButton {
            val keys = (o["keys"] as? JsonArray)?.mapNotNull {
                (it as? JsonPrimitive)?.contentOrNull
            } ?: emptyList()
            return LayoutButton(
                id = o["id"]?.str() ?: "",
                label = o["label"]?.str() ?: "",
                icon = o["icon"]?.str() ?: "",
                type = o["type"]?.str() ?: "key",
                color = o["color"]?.str() ?: "#2A3140",
                key = o["key"]?.str() ?: "",
                keys = keys,
                text = o["text"]?.str() ?: "",
                action = o["action"]?.str() ?: "",
                row = o["row"]?.int() ?: -1,
                col = o["col"]?.int() ?: -1,
                spanX = o["spanX"]?.int() ?: 1,
                spanY = o["spanY"]?.int() ?: 1,
                wDp = o["wDp"]?.int() ?: 0,
                hDp = o["hDp"]?.int() ?: 0,
            )
        }

        private fun JsonObject.str(key: String): String? =
            (this[key] as? JsonPrimitive)?.contentOrNull
    }
}

data class PanelConfig(
    val anchor: String = "bottom",
    val widthPct: Int = 100,
    val heightPct: Int = 26,
    val opacity: Float = 0.92f,
    val radiusDp: Int = 20,
    val collapsible: Boolean = true,
    val dragHandle: Boolean = true,
)

data class GridConfig(
    val columns: Int = 3,
    val rowHeightPct: Int = 25,
    val gapDp: Int = 8,
)

data class LayoutButton(
    val id: String,
    val label: String,
    val icon: String,
    val type: String,         // key / combo / text / mouse / action
    val color: String,
    val key: String = "",
    val keys: List<String> = emptyList(),
    val text: String = "",
    val action: String = "",
    val row: Int = -1,
    val col: Int = -1,
    val spanX: Int = 1,
    val spanY: Int = 1,
    val wDp: Int = 0,
    val hDp: Int = 0,
)

// ---- JsonElement 小扩展
private fun kotlinx.serialization.json.JsonElement.str(): String? =
    (this as? JsonPrimitive)?.contentOrNull

private fun kotlinx.serialization.json.JsonElement.int(): Int? =
    (this as? JsonPrimitive)?.intOrNull

private fun kotlinx.serialization.json.JsonElement.bool(): Boolean? =
    (this as? JsonPrimitive)?.booleanOrNull

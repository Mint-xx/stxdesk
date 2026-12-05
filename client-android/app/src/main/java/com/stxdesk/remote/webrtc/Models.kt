package com.stxdesk.remote.webrtc

/** 文件条目（与 Python filetransfer.list_dir 的字段对应）。 */
data class FileEntry(
    val name: String,
    val isDir: Boolean,
    val size: Long,
    val mtime: Long,
    val ext: String,
)

/** 显示器信息。 */
data class MonitorInfo(
    val index: Int,
    val width: Int,
    val height: Int,
    val primary: Boolean,
)

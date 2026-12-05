package com.stxdesk.remote.scan

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer
import com.stxdesk.remote.ui.theme.Pal
import com.stxdesk.remote.ui.theme.StxDeskTheme
import java.util.concurrent.Executors

/**
 * 扫码页。
 *
 * 用 CameraX + ZXing core（不是 zxing-android-embedded 的 Activity，
 * 因为那个带旧式 UI，且不能定制深色外观）。
 *
 * 解码跑在独立单线程 executor 上：CameraX 的分析线程如果被阻塞，
 * 预览会掉帧甚至卡死。STRATEGY_KEEP_ONLY_LATEST 保证队列里永远只有
 * 最新一帧，不会因为解码慢而积压。
 */
class ScanActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            StxDeskTheme {
                ScanScreen(
                    onResult = { raw ->
                        setResult(RESULT_OK, Intent().putExtra("scan_result", raw))
                        finish()
                    },
                    onCancel = { finish() },
                )
            }
        }
    }
}

@Composable
fun ScanScreen(onResult: (String) -> Unit, onCancel: () -> Unit) {
    val ctx = LocalContext.current
    var hasPerm by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.CAMERA)
                == PackageManager.PERMISSION_GRANTED
        )
    }
    val permLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted -> hasPerm = granted }

    LaunchedEffect(Unit) {
        if (!hasPerm) permLauncher.launch(Manifest.permission.CAMERA)
    }

    Box(Modifier.fillMaxSize().background(Color.Black)) {
        if (hasPerm) {
            CameraPreview(onResult)
        } else {
            Column(
                Modifier.fillMaxSize().padding(32.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.Center,
            ) {
                Text("需要相机权限才能扫码", color = Pal.TextPrimary, fontSize = 15.sp)
                Button(
                    onClick = { permLauncher.launch(Manifest.permission.CAMERA) },
                    modifier = Modifier.padding(top = 16.dp),
                ) { Text("授予权限") }
            }
        }

        // ---- 取景框（四角）
        Box(
            Modifier.fillMaxWidth().padding(top = 90.dp).align(Alignment.TopCenter),
            contentAlignment = Alignment.Center,
        ) {
            Canvas(Modifier.size(232.dp)) {
                val stroke = 3.dp.toPx()
                val len = 30.dp.toPx()
                val c = Pal.Accent
                val w = size.width
                val h = size.height
                // 左上
                drawLine(c, Offset(0f, 0f), Offset(len, 0f), stroke)
                drawLine(c, Offset(0f, 0f), Offset(0f, len), stroke)
                // 右上
                drawLine(c, Offset(w, 0f), Offset(w - len, 0f), stroke)
                drawLine(c, Offset(w, 0f), Offset(w, len), stroke)
                // 左下
                drawLine(c, Offset(0f, h), Offset(len, h), stroke)
                drawLine(c, Offset(0f, h), Offset(0f, h - len), stroke)
                // 右下
                drawLine(c, Offset(w, h), Offset(w - len, h), stroke)
                drawLine(c, Offset(w, h), Offset(w, h - len), stroke)
            }
        }

        Text(
            "对准被控端屏幕上的二维码",
            color = Pal.TextPrimary,
            fontSize = 13.sp,
            fontWeight = FontWeight.Medium,
            modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 72.dp),
        )
        Text(
            "取消",
            color = Pal.TextSecondary,
            fontSize = 14.sp,
            modifier = Modifier
                .align(Alignment.BottomCenter)
                .padding(bottom = 28.dp)
                .clickable(onClick = onCancel),
        )
    }
}

@Composable
private fun CameraPreview(onResult: (String) -> Unit) {
    val ctx = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current
    val executor = remember { Executors.newSingleThreadExecutor() }
    var handled by remember { mutableStateOf(false) }

    AndroidView(
        factory = { c ->
            val view = PreviewView(c).apply {
                scaleType = PreviewView.ScaleType.FILL_CENTER
                implementationMode = PreviewView.ImplementationMode.COMPATIBLE
            }
            val providerFuture = ProcessCameraProvider.getInstance(c)
            providerFuture.addListener({
                runCatching {
                    val provider = providerFuture.get()
                    val preview = Preview.Builder().build().also {
                        it.setSurfaceProvider(view.surfaceProvider)
                    }
                    val analysis = ImageAnalysis.Builder()
                        .setBackpressureStrategy(
                            ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                        .build()
                    analysis.setAnalyzer(executor) { proxy ->
                        if (handled) {
                            proxy.close()
                            return@setAnalyzer
                        }
                        val text = decodeQr(proxy)
                        proxy.close()
                        if (text != null && !handled) {
                            handled = true
                            view.post { onResult(text) }
                        }
                    }
                    provider.unbindAll()
                    provider.bindToLifecycle(
                        lifecycle,
                        CameraSelector.DEFAULT_BACK_CAMERA,
                        preview, analysis,
                    )
                }
            }, ContextCompat.getMainExecutor(c))
            view
        },
        modifier = Modifier.fillMaxSize(),
    )
}

private val qrReader = MultiFormatReader().apply {
    setHints(
        mapOf(
            DecodeHintType.POSSIBLE_FORMATS to listOf(
                BarcodeFormat.QR_CODE, BarcodeFormat.CODE_128,
                BarcodeFormat.DATA_MATRIX),
            DecodeHintType.TRY_HARDER to true,
        )
    )
}

/** YUV 平面直接喂 ZXing（灰度），省掉转 Bitmap 的一次拷贝。 */
private fun decodeQr(proxy: ImageProxy): String? = runCatching {
    val plane = proxy.planes.firstOrNull() ?: return null
    val buf = plane.buffer
    val data = ByteArray(buf.remaining())
    buf.get(data)
    val source = PlanarYUVLuminanceSource(
        data, proxy.width, proxy.height, 0, 0, proxy.width, proxy.height, false)
    val bitmap = BinaryBitmap(HybridBinarizer(source))
    qrReader.decodeWithState(bitmap).text
}.getOrNull()

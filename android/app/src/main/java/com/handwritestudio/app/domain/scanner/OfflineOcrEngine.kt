package com.handwritestudio.app.domain.scanner

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.pdf.PdfRenderer
import android.os.ParcelFileDescriptor
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.latin.TextRecognizerOptions
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import java.io.File
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/**
 * Bundled offline on-device OCR powered by Google ML Kit Text Recognition (Latin v16.0.1).
 * The Latin model is bundled directly inside the APK — works immediately offline with
 * zero network calls and zero model downloads.
 */
object OfflineOcrEngine {

    private val recognizer by lazy {
        TextRecognition.getClient(TextRecognizerOptions.DEFAULT_OPTIONS)
    }

    suspend fun recognizeBitmap(bitmap: Bitmap, pageIndex: Int): OcrPageResult =
        suspendCancellableCoroutine { cont ->
            val image = InputImage.fromBitmap(bitmap, 0)
            recognizer.process(image)
                .addOnSuccessListener { visionText ->
                    val sb = StringBuilder()
                    val blocks = visionText.textBlocks
                    val confValues = mutableListOf<Float>()
                    for (b in blocks) {
                        for (line in b.lines) {
                            line.confidence?.let { if (it in 0f..1f) confValues.add(it) }
                        }
                        if (sb.isNotEmpty()) sb.append("\n\n")
                        sb.append(b.text.trim())
                    }
                    val avgConf = if (confValues.isNotEmpty()) confValues.average().toFloat() else null
                    cont.resume(
                        OcrPageResult(
                            pageIndex = pageIndex,
                            text = sb.toString().trim(),
                            blockCount = blocks.size,
                            averageConfidence = avgConf,
                        )
                    )
                }
                .addOnFailureListener { err ->
                    cont.resumeWithException(err)
                }
        }

    suspend fun recognizePageFile(file: File, pageIndex: Int): OcrPageResult =
        withContext(Dispatchers.Default) {
            runCatching {
                val bmp = ImageProcessor.decodeSampledWithExif(file, maxDim = 2000)
                try {
                    recognizeBitmap(bmp, pageIndex)
                } finally {
                    bmp.recycle()
                }
            }.getOrElse { err ->
                OcrPageResult(
                    pageIndex = pageIndex,
                    text = "",
                    blockCount = 0,
                    averageConfidence = null,
                    error = err.message ?: "OCR failed on page ${pageIndex + 1}.",
                )
            }
        }

    /**
     * Renders scanned/image-only PDF pages locally via Android `PdfRenderer` and runs
     * bundled offline ML Kit OCR on each page in order.
     */
    suspend fun recognizePdfFile(
        pdfFile: File,
        maxPages: Int = 50,
        onProgress: ((Int, Int) -> Unit)? = null,
    ): Result<String> = withContext(Dispatchers.IO) {
        runCatching {
            ParcelFileDescriptor.open(pdfFile, ParcelFileDescriptor.MODE_READ_ONLY).use { pfd ->
                PdfRenderer(pfd).use { renderer ->
                    val count = renderer.pageCount.coerceAtMost(maxPages)
                    require(count > 0) { "PDF has no renderable pages." }
                    val out = StringBuilder()
                    for (i in 0 until count) {
                        currentCoroutineContext().ensureActive()
                        onProgress?.invoke(i + 1, count)
                        renderer.openPage(i).use { page ->
                            val scale = 2.0f.coerceAtMost(2000f / maxOf(page.width, page.height).coerceAtLeast(1))
                            val w = (page.width * scale).toInt().coerceAtLeast(100)
                            val h = (page.height * scale).toInt().coerceAtLeast(100)
                            val bmp = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
                            try {
                                Canvas(bmp).drawColor(Color.WHITE)
                                page.render(bmp, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                                val res = recognizeBitmap(bmp, i)
                                if (res.text.isNotBlank()) {
                                    if (out.isNotEmpty()) out.append("\n\u000C\n")
                                    out.append(res.text)
                                }
                            } finally {
                                bmp.recycle()
                            }
                        }
                    }
                    val combined = out.toString().trim()
                    require(combined.isNotBlank()) { "Offline OCR did not detect any readable text in this PDF." }
                    combined
                }
            }
        }
    }
}

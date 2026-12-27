package com.handwritestudio.app.domain.scanner

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.RectF
import android.graphics.pdf.PdfDocument
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.OutputStream
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Dedicated photo-to-PDF generator (distinct from handwritten `VectorPdfExporter`).
 * Processes pages incrementally, preserving aspect ratio and physical dimensions.
 */
object ScannedPdfGenerator {
    private const val MM_TO_PT = 72.0 / 25.4

    fun generate(
        pages: List<ScanPageData>,
        pageSize: ScannedPdfPageSize,
        quality: ScannedPdfQuality,
        marginMm: Double,
        outputStream: OutputStream,
        onProgress: ((Int, Int) -> Unit)? = null,
    ) {
        require(pages.isNotEmpty()) { "No scanned pages to save." }
        val pdf = PdfDocument()
        try {
            for ((idx, page) in pages.withIndex()) {
                onProgress?.invoke(idx + 1, pages.size)
                val file = File(page.processedPath).takeIf { it.exists() } ?: File(page.originalPath)
                if (!file.exists()) continue

                val rawBmp = ImageProcessor.decodeSampledWithExif(file, maxDim = quality.maxDimPx)
                val compressedBmp = recompressForPdf(rawBmp, quality.jpegQuality)
                if (compressedBmp !== rawBmp) rawBmp.recycle()

                try {
                    val (pageWpt, pageHpt) = if (pageSize == ScannedPdfPageSize.ORIGINAL) {
                        val baseW = 595.0 // A4 width reference
                        val ratio = compressedBmp.height.toDouble() / compressedBmp.width.toDouble().coerceAtLeast(1.0)
                        baseW.roundToInt() to (baseW * ratio).roundToInt().coerceAtLeast(72)
                    } else {
                        val isLandscape = compressedBmp.width > compressedBmp.height
                        val wMm = if (isLandscape) pageSize.heightMm else pageSize.widthMm
                        val hMm = if (isLandscape) pageSize.widthMm else pageSize.heightMm
                        (wMm * MM_TO_PT).roundToInt() to (hMm * MM_TO_PT).roundToInt()
                    }

                    val info = PdfDocument.PageInfo.Builder(pageWpt, pageHpt, idx + 1).create()
                    val pdfPage = pdf.startPage(info)
                    val canvas = pdfPage.canvas
                    canvas.drawColor(Color.WHITE)

                    val mPt = (marginMm.coerceIn(0.0, 30.0) * MM_TO_PT).toFloat()
                    val availW = (pageWpt - 2f * mPt).coerceAtLeast(10f)
                    val availH = (pageHpt - 2f * mPt).coerceAtLeast(10f)
                    val scale = min(availW / compressedBmp.width.toFloat(), availH / compressedBmp.height.toFloat())
                    val drawW = compressedBmp.width * scale
                    val drawH = compressedBmp.height * scale
                    val left = (pageWpt - drawW) * 0.5f
                    val top = (pageHpt - drawH) * 0.5f
                    canvas.drawBitmap(compressedBmp, null, RectF(left, top, left + drawW, top + drawH), null)
                    pdf.finishPage(pdfPage)
                } finally {
                    compressedBmp.recycle()
                }
            }
            pdf.writeTo(outputStream)
        } finally {
            pdf.close()
        }
    }

    private fun recompressForPdf(src: Bitmap, jpegQuality: Int): Bitmap {
        return runCatching {
            val baos = ByteArrayOutputStream()
            src.compress(Bitmap.CompressFormat.JPEG, jpegQuality.coerceIn(40, 95), baos)
            val bytes = baos.toByteArray()
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: src
        }.getOrDefault(src)
    }

    fun estimatePdfSizeBytes(pages: List<ScanPageData>, quality: ScannedPdfQuality): Long {
        val factor = when (quality) {
            ScannedPdfQuality.HIGH -> 0.95
            ScannedPdfQuality.BALANCED -> 0.60
            ScannedPdfQuality.SMALL -> 0.35
        }
        return pages.sumOf { pg ->
            val f = File(pg.processedPath).takeIf { it.exists() } ?: File(pg.originalPath)
            (f.length() * factor).toLong().coerceAtLeast(25_000L)
        }
    }
}

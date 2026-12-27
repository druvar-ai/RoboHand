package com.handwritestudio.app.domain.scanner

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorMatrix
import android.graphics.ColorMatrixColorFilter
import android.graphics.Matrix
import android.graphics.Paint
import androidx.exifinterface.media.ExifInterface
import java.io.File
import java.io.FileOutputStream
import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Offline native Android image processor for document scanning.
 * Provides:
 * - Safe sampled decoding with decompression-bomb protection.
 * - EXIF orientation correction.
 * - Local document edge detection (luminance energy profile with full-image fallback).
 * - Perspective homography correction via `Matrix.setPolyToPoly`.
 * - Non-destructive enhancement filters (Original, Enhanced Color, Grayscale, B&W, High Contrast).
 */
object ImageProcessor {

    const val MAX_DECODE_DIM = 2480
    const val THUMB_MAX_DIM = 360

    fun decodeSampledWithExif(file: File, maxDim: Int = MAX_DECODE_DIM): Bitmap {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(file.absolutePath, bounds)
        require(bounds.outWidth > 0 && bounds.outHeight > 0) { "Invalid or corrupt image file." }

        var sample = 1
        while (bounds.outWidth / sample > maxDim * 2 || bounds.outHeight / sample > maxDim * 2) {
            sample *= 2
        }
        val opts = BitmapFactory.Options().apply {
            inSampleSize = sample
            inPreferredConfig = Bitmap.Config.ARGB_8888
        }
        val decoded = BitmapFactory.decodeFile(file.absolutePath, opts)
            ?: error("Failed to decode image bitmap.")

        val orientation = runCatching {
            ExifInterface(file.absolutePath).getAttributeInt(
                ExifInterface.TAG_ORIENTATION,
                ExifInterface.ORIENTATION_NORMAL,
            )
        }.getOrDefault(ExifInterface.ORIENTATION_NORMAL)

        val deg = when (orientation) {
            ExifInterface.ORIENTATION_ROTATE_90 -> 90f
            ExifInterface.ORIENTATION_ROTATE_180 -> 180f
            ExifInterface.ORIENTATION_ROTATE_270 -> 270f
            else -> 0f
        }
        return if (deg != 0f) {
            val rotated = rotateBitmap(decoded, deg)
            if (rotated !== decoded) decoded.recycle()
            rotated
        } else {
            decoded
        }
    }

    fun rotateBitmap(src: Bitmap, degrees: Float): Bitmap {
        if (degrees % 360f == 0f) return src
        val m = Matrix().apply { postRotate(degrees) }
        return Bitmap.createBitmap(src, 0, 0, src.width, src.height, m, true)
    }

    /**
     * Local automatic document edge detection directly on an in-memory bitmap (used by both
     * CameraX live ImageAnalysis and post-capture processing).
     * Always returns a valid convex quadrilateral; returns FULL if no clear boundary exists.
     */
    fun detectDocumentBoundsFromBitmap(bmp: Bitmap): Pair<ScanCropQuad, Boolean> {
        return runCatching {
            val w = bmp.width
            val h = bmp.height
            if (w < 32 || h < 32) return ScanCropQuad.FULL to false
            val pixels = IntArray(w * h)
            bmp.getPixels(pixels, 0, w, 0, 0, w, h)

            val lum = IntArray(w * h) { i ->
                val p = pixels[i]
                (Color.red(p) * 30 + Color.green(p) * 59 + Color.blue(p) * 11) / 100
            }
            val avgLum = lum.average()
            val threshold = (avgLum * 0.92).coerceIn(80.0, 210.0)

            val rowHits = IntArray(h)
            val colHits = IntArray(w)
            for (y in 0 until h) {
                val rowOff = y * w
                for (x in 0 until w) {
                    if (lum[rowOff + x] >= threshold) {
                        rowHits[y]++
                        colHits[x]++
                    }
                }
            }
            val minRowCount = (w * 0.35).toInt()
            val minColCount = (h * 0.35).toInt()
            val top = rowHits.indexOfFirst { it >= minRowCount }.takeIf { it >= 0 } ?: return ScanCropQuad.FULL to false
            val bottom = rowHits.indexOfLast { it >= minRowCount }.takeIf { it >= 0 } ?: return ScanCropQuad.FULL to false
            val left = colHits.indexOfFirst { it >= minColCount }.takeIf { it >= 0 } ?: return ScanCropQuad.FULL to false
            val right = colHits.indexOfLast { it >= minColCount }.takeIf { it >= 0 } ?: return ScanCropQuad.FULL to false

            val padX = (w * 0.01f)
            val padY = (h * 0.01f)
            val quad = ScanCropQuad(
                tl = NormalizedPoint(((left - padX) / w).coerceIn(0f, 1f), ((top - padY) / h).coerceIn(0f, 1f)),
                tr = NormalizedPoint(((right + padX) / w).coerceIn(0f, 1f), ((top - padY) / h).coerceIn(0f, 1f)),
                br = NormalizedPoint(((right + padX) / w).coerceIn(0f, 1f), ((bottom + padY) / h).coerceIn(0f, 1f)),
                bl = NormalizedPoint(((left - padX) / w).coerceIn(0f, 1f), ((bottom + padY) / h).coerceIn(0f, 1f)),
            ).clamped()
            if (quad.isValidConvex() && !quad.isFullImage()) quad to true else ScanCropQuad.FULL to false
        }.getOrDefault(ScanCropQuad.FULL to false)
    }

    /**
     * Local automatic document edge detection using downsampled luminance contrast bands.
     * Always returns a valid convex quadrilateral; falls back cleanly to FULL image if no
     * clear document boundary is detected.
     */
    fun detectDocumentBounds(file: File): ScanCropQuad {
        return detectDocumentBoundsWithStatus(file).first
    }

    fun detectDocumentBoundsWithStatus(file: File): Pair<ScanCropQuad, Boolean> {
        return runCatching {
            val bmp = decodeSampledWithExif(file, maxDim = 256)
            try {
                detectDocumentBoundsFromBitmap(bmp)
            } finally {
                bmp.recycle()
            }
        }.getOrDefault(ScanCropQuad.FULL to false)
    }

    /**
     * Applies homography perspective correction using the 4 normalized corner points.
     */
    fun applyPerspectiveCrop(src: Bitmap, quad: ScanCropQuad): Bitmap {
        if (quad.isFullImage() || !quad.isValidConvex()) return src
        val w = src.width.toFloat()
        val h = src.height.toFloat()
        val srcPts = floatArrayOf(
            quad.tl.x * w, quad.tl.y * h,
            quad.tr.x * w, quad.tr.y * h,
            quad.br.x * w, quad.br.y * h,
            quad.bl.x * w, quad.bl.y * h,
        )
        val topW = hypot((srcPts[2] - srcPts[0]).toDouble(), (srcPts[3] - srcPts[1]).toDouble())
        val botW = hypot((srcPts[4] - srcPts[6]).toDouble(), (srcPts[5] - srcPts[7]).toDouble())
        val leftH = hypot((srcPts[6] - srcPts[0]).toDouble(), (srcPts[7] - srcPts[1]).toDouble())
        val rightH = hypot((srcPts[4] - srcPts[2]).toDouble(), (srcPts[5] - srcPts[3]).toDouble())
        val outW = max(64, max(topW, botW).roundToInt()).coerceAtMost(MAX_DECODE_DIM)
        val outH = max(64, max(leftH, rightH).roundToInt()).coerceAtMost(MAX_DECODE_DIM)

        val dstPts = floatArrayOf(
            0f, 0f,
            outW.toFloat(), 0f,
            outW.toFloat(), outH.toFloat(),
            0f, outH.toFloat(),
        )
        val m = Matrix()
        val ok = m.setPolyToPoly(srcPts, 0, dstPts, 0, 4)
        if (!ok) return src

        val out = Bitmap.createBitmap(outW, outH, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(out)
        canvas.drawColor(Color.WHITE)
        canvas.drawBitmap(src, m, Paint(Paint.ANTI_ALIAS_FLAG or Paint.FILTER_BITMAP_FLAG))
        return out
    }

    fun applyEnhancement(src: Bitmap, params: ScanEnhancementParams): Bitmap {
        val out = Bitmap.createBitmap(src.width, src.height, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(out)
        val b = params.brightness.coerceIn(-100f, 100f)
        val c = params.contrast.coerceIn(0.5f, 2.0f)

        when (params.filter) {
            ScanFilter.OCR_DOCUMENT -> {
                // Local illumination normalization + gentle shadow reduction + background whitening.
                // Uses an integral image (summed-area table) so it runs in O(W*H) time regardless of window radius
                // and preserves thin strokes, punctuation, math symbols, and table lines.
                val w = src.width
                val h = src.height
                val pixels = IntArray(w * h)
                src.getPixels(pixels, 0, w, 0, 0, w, h)
                val lum = IntArray(w * h)
                val integral = LongArray((w + 1) * (h + 1))
                val iw = w + 1
                for (y in 0 until h) {
                    var rowSum = 0L
                    val rowOff = y * w
                    val iRow = (y + 1) * iw
                    val iPrev = y * iw
                    for (x in 0 until w) {
                        val p = pixels[rowOff + x]
                        val l = (Color.red(p) * 30 + Color.green(p) * 59 + Color.blue(p) * 11) / 100
                        lum[rowOff + x] = l
                        rowSum += l
                        integral[iRow + x + 1] = integral[iPrev + x + 1] + rowSum
                    }
                }
                val r = (min(w, h) / 22).coerceIn(10, 44)
                val outPixels = IntArray(w * h)
                val bias = b.toInt()
                for (y in 0 until h) {
                    val y0 = max(0, y - r)
                    val y1 = min(h - 1, y + r)
                    val rowOff = y * w
                    for (x in 0 until w) {
                        val x0 = max(0, x - r)
                        val x1 = min(w - 1, x + r)
                        val area = ((y1 - y0 + 1) * (x1 - x0 + 1)).toLong()
                        val sum = integral[(y1 + 1) * iw + (x1 + 1)] -
                            integral[y0 * iw + (x1 + 1)] -
                            integral[(y1 + 1) * iw + x0] +
                            integral[y0 * iw + x0]
                        val localMean = (sum / area).toFloat().coerceAtLeast(35f)
                        val px = lum[rowOff + x] + bias
                        // Normalize by local background illumination so shadows whiten smoothly
                        val norm = (px.toFloat() / localMean) * 245f
                        // Soft S-curve around dark text to keep gray anti-aliasing crisp for OCR
                        val stretched = when {
                            norm >= 220f -> 255
                            norm <= 135f -> (norm * 0.45f).toInt().coerceIn(0, 80)
                            else -> (((norm - 135f) / 85f) * 255f).toInt().coerceIn(0, 255)
                        }
                        outPixels[rowOff + x] = Color.rgb(stretched, stretched, stretched)
                    }
                }
                out.setPixels(outPixels, 0, w, 0, 0, w, h)
            }
            ScanFilter.ORIGINAL -> {
                canvas.drawBitmap(src, 0f, 0f, null)
            }
            ScanFilter.ENHANCED_COLOR -> {
                val cm = ColorMatrix().apply {
                    val ec = (c * 1.18f).coerceIn(0.5f, 2.2f)
                    val t = (-(ec - 1f) * 128f) + b + 8f
                    set(floatArrayOf(
                        ec, 0f, 0f, 0f, t,
                        0f, ec, 0f, 0f, t,
                        0f, 0f, ec, 0f, t,
                        0f, 0f, 0f, 1f, 0f,
                    ))
                }
                canvas.drawBitmap(src, 0f, 0f, Paint().apply { colorFilter = ColorMatrixColorFilter(cm) })
            }
            ScanFilter.GRAYSCALE -> {
                val cm = ColorMatrix().apply { setSaturation(0f) }
                val adj = ColorMatrix().apply {
                    val t = (-(c - 1f) * 128f) + b
                    set(floatArrayOf(
                        c, 0f, 0f, 0f, t,
                        0f, c, 0f, 0f, t,
                        0f, 0f, c, 0f, t,
                        0f, 0f, 0f, 1f, 0f,
                    ))
                }
                cm.postConcat(adj)
                canvas.drawBitmap(src, 0f, 0f, Paint().apply { colorFilter = ColorMatrixColorFilter(cm) })
            }
            ScanFilter.HIGH_CONTRAST -> {
                val cm = ColorMatrix().apply { setSaturation(0f) }
                val hc = (c * 1.65f).coerceIn(0.8f, 3.0f)
                val t = (-(hc - 1f) * 128f) + b + 16f
                cm.postConcat(ColorMatrix(floatArrayOf(
                    hc, 0f, 0f, 0f, t,
                    0f, hc, 0f, 0f, t,
                    0f, 0f, hc, 0f, t,
                    0f, 0f, 0f, 1f, 0f,
                )))
                canvas.drawBitmap(src, 0f, 0f, Paint().apply { colorFilter = ColorMatrixColorFilter(cm) })
            }
            ScanFilter.BLACK_AND_WHITE -> {
                val w = src.width
                val h = src.height
                val pixels = IntArray(w * h)
                src.getPixels(pixels, 0, w, 0, 0, w, h)
                val thr = params.threshold.coerceIn(60, 220)
                for (i in pixels.indices) {
                    val p = pixels[i]
                    val lum = ((Color.red(p) * 30 + Color.green(p) * 59 + Color.blue(p) * 11) / 100 + b).toInt()
                    pixels[i] = if (lum >= thr) Color.WHITE else Color.BLACK
                }
                out.setPixels(pixels, 0, w, 0, 0, w, h)
            }
        }
        return out
    }

    /**
     * Full non-destructive render pipeline: decode original -> EXIF -> user rotation -> perspective crop -> enhance -> write processed & thumbnail.
     */
    fun processAndSave(
        originalFile: File,
        processedFile: File,
        thumbnailFile: File,
        rotationDeg: Int,
        cropQuad: ScanCropQuad,
        enhancement: ScanEnhancementParams,
        maxDim: Int = MAX_DECODE_DIM,
    ) {
        val base = decodeSampledWithExif(originalFile, maxDim = maxDim)
        val rotated = if (rotationDeg % 360 != 0) rotateBitmap(base, rotationDeg.toFloat()) else base
        if (rotated !== base) base.recycle()

        val cropped = applyPerspectiveCrop(rotated, cropQuad)
        if (cropped !== rotated) rotated.recycle()

        val enhanced = applyEnhancement(cropped, enhancement)
        if (enhanced !== cropped) cropped.recycle()

        try {
            saveJpegAtomic(processedFile, enhanced, quality = 88)
            val scale = min(1f, THUMB_MAX_DIM.toFloat() / max(enhanced.width, enhanced.height).toFloat())
            val tw = max(1, (enhanced.width * scale).roundToInt())
            val th = max(1, (enhanced.height * scale).roundToInt())
            val thumb = Bitmap.createScaledBitmap(enhanced, tw, th, true)
            try {
                saveJpegAtomic(thumbnailFile, thumb, quality = 75)
            } finally {
                if (thumb !== enhanced) thumb.recycle()
            }
        } finally {
            enhanced.recycle()
        }
    }

    private fun saveJpegAtomic(target: File, bitmap: Bitmap, quality: Int) {
        target.parentFile?.mkdirs()
        val tmp = File(target.parentFile, "${target.name}.tmp")
        FileOutputStream(tmp).use { out ->
            bitmap.compress(Bitmap.CompressFormat.JPEG, quality.coerceIn(40, 100), out)
        }
        if (target.exists()) target.delete()
        tmp.renameTo(target)
    }
}

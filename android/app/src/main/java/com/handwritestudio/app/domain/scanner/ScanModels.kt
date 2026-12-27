package com.handwritestudio.app.domain.scanner

import kotlin.math.abs

enum class ScanFilter(val displayName: String) {
    OCR_DOCUMENT("OCR / Document"),
    ORIGINAL("Original"),
    ENHANCED_COLOR("Enhanced"),
    GRAYSCALE("Grayscale"),
    BLACK_AND_WHITE("B&W Doc"),
    HIGH_CONTRAST("High Contrast"),
}

data class ScannerDefaults(
    val autoDetectCorners: Boolean = true,
    val autoCrop: Boolean = true,
    val autoPerspective: Boolean = true,
    val autoEnhance: Boolean = true,
    val defaultFilter: ScanFilter = ScanFilter.OCR_DOCUMENT,
)

enum class ScannedPdfPageSize(val displayName: String, val widthMm: Double, val heightMm: Double) {
    A4("A4", 210.0, 297.0),
    A5("A5", 148.0, 210.0),
    LETTER("Letter", 215.9, 279.4),
    ORIGINAL("Original Ratio", 0.0, 0.0),
}

enum class ScannedPdfQuality(val displayName: String, val jpegQuality: Int, val maxDimPx: Int) {
    HIGH("High Quality", 92, 2480),
    BALANCED("Balanced", 78, 1800),
    SMALL("Small File", 58, 1280),
}

data class NormalizedPoint(val x: Float, val y: Float)

/**
 * Four normalized [0..1] crop corners in clockwise order: TL, TR, BR, BL.
 */
data class ScanCropQuad(
    val tl: NormalizedPoint = NormalizedPoint(0f, 0f),
    val tr: NormalizedPoint = NormalizedPoint(1f, 0f),
    val br: NormalizedPoint = NormalizedPoint(1f, 1f),
    val bl: NormalizedPoint = NormalizedPoint(0f, 1f),
) {
    fun clamped(): ScanCropQuad = ScanCropQuad(
        tl = NormalizedPoint(tl.x.coerceIn(0f, 1f), tl.y.coerceIn(0f, 1f)),
        tr = NormalizedPoint(tr.x.coerceIn(0f, 1f), tr.y.coerceIn(0f, 1f)),
        br = NormalizedPoint(br.x.coerceIn(0f, 1f), br.y.coerceIn(0f, 1f)),
        bl = NormalizedPoint(bl.x.coerceIn(0f, 1f), bl.y.coerceIn(0f, 1f)),
    )

    fun isFullImage(): Boolean =
        abs(tl.x) < 0.005f && abs(tl.y) < 0.005f &&
            abs(tr.x - 1f) < 0.005f && abs(tr.y) < 0.005f &&
            abs(br.x - 1f) < 0.005f && abs(br.y - 1f) < 0.005f &&
            abs(bl.x) < 0.005f && abs(bl.y - 1f) < 0.005f

    /**
     * Checks that the quadrilateral is strictly non-degenerate, positive-area, and convex
     * (all cross products of consecutive edges share the same sign).
     */
    fun isValidConvex(): Boolean {
        val pts = listOf(tl, tr, br, bl)
        var sign = 0
        for (i in 0 until 4) {
            val a = pts[i]
            val b = pts[(i + 1) % 4]
            val c = pts[(i + 2) % 4]
            val cross = (b.x - a.x) * (c.y - b.y) - (b.y - a.y) * (c.x - b.x)
            if (abs(cross) < 1e-4f) return false
            val cur = if (cross > 0f) 1 else -1
            if (sign == 0) sign = cur
            else if (sign != cur) return false
        }
        val area = 0.5f * abs(
            (tl.x * tr.y - tr.x * tl.y) +
                (tr.x * br.y - br.x * tr.y) +
                (br.x * bl.y - bl.x * br.y) +
                (bl.x * tl.y - tl.x * bl.y)
        )
        return area >= 0.01f
    }

    fun toJsonCompact(): String = "${tl.x},${tl.y};${tr.x},${tr.y};${br.x},${br.y};${bl.x},${bl.y}"

    companion object {
        val FULL = ScanCropQuad()

        /**
         * Exponential moving average stabilizer for live camera corner overlays.
         * Rejects invalid/non-convex candidate quads so flickering never breaks the overlay.
         */
        fun smoothQuad(previous: ScanCropQuad?, candidate: ScanCropQuad, alpha: Float = 0.35f): ScanCropQuad? {
            if (!candidate.isValidConvex()) return previous
            if (previous == null || !previous.isValidConvex()) return candidate.clamped()
            val a = alpha.coerceIn(0.05f, 1.0f)
            fun lerp(p: NormalizedPoint, c: NormalizedPoint) = NormalizedPoint(
                x = p.x + (c.x - p.x) * a,
                y = p.y + (c.y - p.y) * a,
            )
            val blended = ScanCropQuad(
                tl = lerp(previous.tl, candidate.tl),
                tr = lerp(previous.tr, candidate.tr),
                br = lerp(previous.br, candidate.br),
                bl = lerp(previous.bl, candidate.bl),
            ).clamped()
            return if (blended.isValidConvex()) blended else previous
        }

        fun fromCompact(s: String): ScanCropQuad {
            return runCatching {
                val parts = s.split(';').map { pair ->
                    val xy = pair.split(',')
                    NormalizedPoint(xy[0].toFloat(), xy[1].toFloat())
                }
                if (parts.size == 4) ScanCropQuad(parts[0], parts[1], parts[2], parts[3]).clamped()
                else FULL
            }.getOrDefault(FULL)
        }
    }
}

data class ScanEnhancementParams(
    val filter: ScanFilter = ScanFilter.OCR_DOCUMENT,
    val brightness: Float = 0f, // -100..+100
    val contrast: Float = 1.0f, // 0.5..2.0
    val threshold: Int = 155,   // 60..220 for B&W
)

data class ScanPageData(
    val id: Long = 0,
    val sessionId: String,
    val orderIndex: Int,
    val originalPath: String,
    val processedPath: String,
    val thumbnailPath: String,
    val rotationDeg: Int = 0,
    val cropQuad: ScanCropQuad = ScanCropQuad.FULL,
    val enhancement: ScanEnhancementParams = ScanEnhancementParams(),
    val ocrText: String = "",
    val ocrStatus: String = "pending", // pending, done, failed
    val ocrError: String? = null,
    val autoDetectSucceeded: Boolean = true,
)

data class OcrPageResult(
    val pageIndex: Int,
    val text: String,
    val blockCount: Int,
    val averageConfidence: Float? = null,
    val error: String? = null,
)

object OcrMetrics {
    fun levenshtein(a: String, b: String): Int {
        if (a == b) return 0
        if (a.isEmpty()) return b.length
        if (b.isEmpty()) return a.length
        var prev = IntArray(b.length + 1) { it }
        var cur = IntArray(b.length + 1)
        for (i in 1..a.length) {
            cur[0] = i
            for (j in 1..b.length) {
                val cost = if (a[i - 1] == b[j - 1]) 0 else 1
                cur[j] = minOf(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost)
            }
            val tmp = prev; prev = cur; cur = tmp
        }
        return prev[b.length]
    }

    fun characterErrorRate(reference: String, hypothesis: String): Double {
        if (reference.isEmpty()) return if (hypothesis.isEmpty()) 0.0 else 1.0
        return levenshtein(reference, hypothesis).toDouble() / reference.length.toDouble()
    }

    fun wordErrorRate(reference: String, hypothesis: String): Double {
        val refWords = reference.trim().split(Regex("\\s+")).filter { it.isNotEmpty() }
        val hypWords = hypothesis.trim().split(Regex("\\s+")).filter { it.isNotEmpty() }
        if (refWords.isEmpty()) return if (hypWords.isEmpty()) 0.0 else 1.0
        val m = refWords.size
        val n = hypWords.size
        var prev = IntArray(n + 1) { it }
        var cur = IntArray(n + 1)
        for (i in 1..m) {
            cur[0] = i
            for (j in 1..n) {
                val cost = if (refWords[i - 1] == hypWords[j - 1]) 0 else 1
                cur[j] = minOf(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost)
            }
            val tmp = prev; prev = cur; cur = tmp
        }
        return prev[n].toDouble() / m.toDouble()
    }

    fun findUnsupportedHandwritingChars(text: String, supportedChars: Set<Char>): List<Char> {
        return text.filter { !it.isWhitespace() && it !in supportedChars && it.lowercaseChar() !in supportedChars }
            .toSet()
            .sorted()
    }
}

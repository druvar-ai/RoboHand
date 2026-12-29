package com.handwritestudio.app.domain.profile

import com.handwritestudio.app.domain.engine.GlyphTemplate
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.gcode.VectorStroke
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min

/**
 * Pure Kotlin binary ink grid (row-major). Decoupled from Android Bitmap so the entire
 * extraction, Zhang-Suen thinning, stroke tracing, and style estimation pipeline is
 * directly testable on the JVM with deterministic sample images.
 */
class BinaryGrid(
    val width: Int,
    val height: Int,
    val ink: BooleanArray,
) {
    fun get(x: Int, y: Int): Boolean =
        if (x in 0 until width && y in 0 until height) ink[y * width + x] else false

    fun set(x: Int, y: Int, v: Boolean) {
        if (x in 0 until width && y in 0 until height) ink[y * width + x] = v
    }

    fun crop(x0: Int, y0: Int, x1: Int, y1: Int): BinaryGrid {
        val w = (x1 - x0 + 1).coerceAtLeast(1)
        val h = (y1 - y0 + 1).coerceAtLeast(1)
        val out = BooleanArray(w * h)
        for (y in 0 until h) {
            for (x in 0 until w) {
                out[y * w + x] = get(x0 + x, y0 + y)
            }
        }
        return BinaryGrid(w, h, out)
    }

    fun inkCount(): Int {
        var c = 0
        for (b in ink) if (b) c++
        return c
    }

    fun copy(): BinaryGrid = BinaryGrid(width, height, ink.copyOf())
}

data class CharBox(val x0: Int, val y0: Int, val x1: Int, val y1: Int, val wordIndex: Int) {
    val width: Int get() = (x1 - x0 + 1).coerceAtLeast(1)
    val height: Int get() = (y1 - y0 + 1).coerceAtLeast(1)
}

data class TextLineBand(val y0: Int, val y1: Int, val chars: List<CharBox>)

data class ExtractedCharacterSample(
    val label: Char?,
    val lineIndex: Int,
    val wordIndex: Int,
    val box: CharBox,
    val template: GlyphTemplate,
    val slantDeg: Double,
    val accepted: Boolean = true,
)

data class SampleExtractionResult(
    val lineCount: Int,
    val characters: List<ExtractedCharacterSample>,
    val styleFeatures: PersonalStyleFeatures,
    val ruledLinesRemoved: Int,
)

/**
 * Real offline photograph-to-vector centerline handwriting extractor.
 * Pipeline:
 *   1. Local background normalization + adaptive blue/black ink segmentation.
 *   2. Optional horizontal ruled-line suppression (preserves crossing handwriting strokes).
 *   3. Horizontal projection text-line segmentation.
 *   4. Vertical projection word & character segmentation.
 *   5. Zhang-Suen iterative thinning -> 1-pixel centerline skeleton.
 *   6. 8-neighbor stroke graph tracing + Ramer-Douglas-Peucker simplification.
 *   7. Canonical desktop glyph normalization (baseline y=0.0, top y=-1.0, left x=0.05).
 *   8. Robust median-aggregated personal style extraction (slant, spacing, baseline var).
 */
object HandwritingSampleExtractor {

    /**
     * Converts raw ARGB pixels to an adaptive binary ink mask supporting both blue and black ink
     * under uneven lighting/shadows. Optionally suppresses long horizontal notebook ruled lines.
     */
    fun segmentInkFromArgb(
        argb: IntArray,
        width: Int,
        height: Int,
        removeRuledLines: Boolean = true,
        sensitivity: Float = 0.84f,
    ): Pair<BinaryGrid, Int> {
        val lum = IntArray(width * height)
        val blueBoost = BooleanArray(width * height)
        val integral = LongArray((width + 1) * (height + 1))
        val iw = width + 1

        for (y in 0 until height) {
            var rowSum = 0L
            val rOff = y * width
            val iRow = (y + 1) * iw
            val iPrev = y * iw
            for (x in 0 until width) {
                val p = argb[rOff + x]
                val r = (p shr 16) and 0xFF
                val g = (p shr 8) and 0xFF
                val b = p and 0xFF
                // Luminance weighted slightly lower on blue so blue pen ink stands out clearly
                val l = (r * 35 + g * 55 + b * 10) / 100
                lum[rOff + x] = l
                // Strong blue chroma relative to red/green also marks blue ballpoint/gel ink
                blueBoost[rOff + x] = (b - r) > 38 && (b - g) > 16 && b < 220
                rowSum += l
                integral[iRow + x + 1] = integral[iPrev + x + 1] + rowSum
            }
        }

        val radius = (min(width, height) / 18).coerceIn(8, 32)
        val ink = BooleanArray(width * height)
        val sens = sensitivity.coerceIn(0.65f, 0.96f)
        for (y in 0 until height) {
            val y0 = max(0, y - radius)
            val y1 = min(height - 1, y + radius)
            val rOff = y * width
            for (x in 0 until width) {
                val x0 = max(0, x - radius)
                val x1 = min(width - 1, x + radius)
                val area = ((y1 - y0 + 1) * (x1 - x0 + 1)).toLong()
                val sum = integral[(y1 + 1) * iw + (x1 + 1)] -
                    integral[y0 * iw + (x1 + 1)] -
                    integral[(y1 + 1) * iw + x0] +
                    integral[y0 * iw + x0]
                val localMean = (sum / area).toFloat()
                val px = lum[rOff + x].toFloat()
                if ((localMean - px > 18f && px < localMean * sens) || blueBoost[rOff + x]) {
                    ink[rOff + x] = true
                }
            }
        }

        var removed = 0
        if (removeRuledLines) {
            val minLineRun = (width * 0.58).toInt().coerceAtLeast(20)
            for (y in 0 until height) {
                var count = 0
                val rOff = y * width
                for (x in 0 until width) if (ink[rOff + x]) count++
                if (count >= minLineRun) {
                    removed++
                    // Only erase pixels that do NOT have thick vertical handwriting crossing both above and below
                    for (x in 0 until width) {
                        if (!ink[rOff + x]) continue
                        val above = y >= 2 && (ink[(y - 2) * width + x] || ink[(y - 1) * width + x])
                        val below = y + 2 < height && (ink[(y + 2) * width + x] || ink[(y + 1) * width + x])
                        if (!(above && below)) {
                            ink[rOff + x] = false
                        }
                    }
                }
            }
        }

        return BinaryGrid(width, height, ink) to removed
    }

    /**
     * Full extraction pipeline on a prepared BinaryGrid with optional guided reference text
     * (whitespace-stripped characters mapped in reading order).
     */
    fun extractFromBinaryGrid(
        grid: BinaryGrid,
        guidedReferenceText: String? = null,
        ruledLinesRemoved: Int = 0,
    ): SampleExtractionResult {
        val lines = segmentLines(grid)
        val labels = guidedReferenceText
            ?.filter { !it.isWhitespace() }
            ?.toList()
            ?: emptyList()
        var labelCursor = 0

        val extracted = mutableListOf<ExtractedCharacterSample>()
        val charHeights = mutableListOf<Double>()
        val charWidths = mutableListOf<Double>()
        val slants = mutableListOf<Double>()
        val baselineDeltas = mutableListOf<Double>()
        val charGaps = mutableListOf<Double>()
        val wordGaps = mutableListOf<Double>()

        for ((lIdx, line) in lines.withIndex()) {
            val lineBottoms = line.chars.map { it.y1.toDouble() }
            val medianBottom = median(lineBottoms)
            var prev: CharBox? = null

            for (chBox in line.chars) {
                val sub = grid.crop(chBox.x0, chBox.y0, chBox.x1, chBox.y1)
                if (sub.inkCount() < 4) continue

                val skeleton = zhangSuenThin(sub)
                val rawStrokes = traceSkeletonStrokes(skeleton)
                    .map { pts -> rdpSimplify(pts, epsilon = 0.85) }
                    .filter { it.size >= 2 }
                if (rawStrokes.isEmpty()) continue

                val tpl = normalizeCharacterStrokes(rawStrokes, chBox.width, chBox.height) ?: continue
                val slant = estimateSlantDeg(sub)
                val assigned = if (labelCursor < labels.size) labels[labelCursor++] else null

                extracted.add(
                    ExtractedCharacterSample(
                        label = assigned,
                        lineIndex = lIdx,
                        wordIndex = chBox.wordIndex,
                        box = chBox,
                        template = tpl,
                        slantDeg = slant,
                    )
                )

                charHeights.add(chBox.height.toDouble())
                charWidths.add(chBox.width.toDouble())
                slants.add(slant)
                baselineDeltas.add(abs(chBox.y1 - medianBottom))

                prev?.let { p ->
                    val gap = (chBox.x0 - p.x1).toDouble()
                    if (gap > 0) {
                        if (chBox.wordIndex == p.wordIndex) charGaps.add(gap)
                        else wordGaps.add(gap)
                    }
                }
                prev = chBox
            }
        }

        val medH = median(charHeights).coerceAtLeast(10.0)
        val medW = median(charWidths).coerceAtLeast(4.0)
        val medSlant = median(slants).coerceIn(-18.0, 18.0)
        val medCharGap = if (charGaps.isNotEmpty()) median(charGaps) else medW * 0.25
        val medWordGap = if (wordGaps.isNotEmpty()) median(wordGaps) else medW * 1.1
        val charSpacingFactor = (1.0 + ((medCharGap / medW) - 0.25) * 0.6).coerceIn(0.7, 1.5)
        val wordSpacingFactor = (1.0 + ((medWordGap / medW) - 1.1) * 0.45).coerceIn(0.6, 2.0)
        val baselineVarMm = ((median(baselineDeltas) / medH) * 2.2).coerceIn(0.05, 1.2)

        return SampleExtractionResult(
            lineCount = lines.size,
            characters = extracted,
            styleFeatures = PersonalStyleFeatures(
                slantDeg = medSlant,
                charSpacingFactor = charSpacingFactor,
                wordSpacingFactor = wordSpacingFactor,
                baselineVariationMm = baselineVarMm,
                strokeVariationMm = 0.05,
                humanization = 0.22,
            ),
            ruledLinesRemoved = ruledLinesRemoved,
        )
    }

    fun segmentLines(grid: BinaryGrid): List<TextLineBand> {
        val rowCounts = IntArray(grid.height)
        for (y in 0 until grid.height) {
            var c = 0
            for (x in 0 until grid.width) if (grid.get(x, y)) c++
            rowCounts[y] = c
        }
        val minRowInk = max(2, grid.width / 220)
        val rawBands = mutableListOf<Pair<Int, Int>>()
        var inBand = false
        var startY = 0
        for (y in 0 until grid.height) {
            if (!inBand && rowCounts[y] >= minRowInk) {
                inBand = true; startY = y
            } else if (inBand && rowCounts[y] < minRowInk) {
                if (y - startY >= 5) rawBands.add(startY to (y - 1))
                inBand = false
            }
        }
        if (inBand && grid.height - startY >= 5) rawBands.add(startY to (grid.height - 1))

        val out = mutableListOf<TextLineBand>()
        for ((y0, y1) in rawBands) {
            val chars = segmentCharsInLine(grid, y0, y1)
            if (chars.isNotEmpty()) out.add(TextLineBand(y0, y1, chars))
        }
        return out
    }

    private fun segmentCharsInLine(grid: BinaryGrid, y0: Int, y1: Int): List<CharBox> {
        val colCounts = IntArray(grid.width)
        for (x in 0 until grid.width) {
            var c = 0
            for (y in y0..y1) if (grid.get(x, y)) c++
            colCounts[x] = c
        }
        val rawSpans = mutableListOf<Pair<Int, Int>>()
        var inChar = false
        var sx = 0
        for (x in 0 until grid.width) {
            if (!inChar && colCounts[x] > 0) {
                inChar = true; sx = x
            } else if (inChar && colCounts[x] == 0) {
                if (x - sx >= 2) rawSpans.add(sx to (x - 1))
                inChar = false
            }
        }
        if (inChar && grid.width - sx >= 2) rawSpans.add(sx to (grid.width - 1))
        if (rawSpans.isEmpty()) return emptyList()

        val gaps = rawSpans.zipWithNext { a, b -> (b.first - a.second).toDouble() }.filter { it > 0 }
        val medWidth = median(rawSpans.map { (it.second - it.first + 1).toDouble() }).coerceAtLeast(4.0)
        val wordGapThreshold = max(medWidth * 0.85, if (gaps.isNotEmpty()) median(gaps) * 2.2 else medWidth * 0.85)

        val boxes = mutableListOf<CharBox>()
        var wordIdx = 0
        var prevEnd = -1
        for ((cx0, cx1) in rawSpans) {
            if (prevEnd >= 0 && (cx0 - prevEnd) > wordGapThreshold) wordIdx++
            prevEnd = cx1
            var top = y1; var bot = y0
            for (y in y0..y1) {
                for (x in cx0..cx1) {
                    if (grid.get(x, y)) {
                        if (y < top) top = y
                        if (y > bot) bot = y
                    }
                }
            }
            if (bot >= top) boxes.add(CharBox(cx0, top, cx1, bot, wordIdx))
        }
        return boxes
    }

    /**
     * Zhang-Suen iterative thinning algorithm producing a 1-pixel centerline skeleton.
     */
    fun zhangSuenThin(src: BinaryGrid, maxIterations: Int = 40): BinaryGrid {
        val g = src.copy()
        val w = g.width
        val h = g.height
        val toDelete = BooleanArray(w * h)
        var iter = 0
        var changed = true

        while (changed && iter < maxIterations) {
            changed = false
            iter++
            for (step in 0..1) {
                toDelete.fill(false)
                for (y in 1 until h - 1) {
                    for (x in 1 until w - 1) {
                        if (!g.get(x, y)) continue
                        val p2 = if (g.get(x, y - 1)) 1 else 0
                        val p3 = if (g.get(x + 1, y - 1)) 1 else 0
                        val p4 = if (g.get(x + 1, y)) 1 else 0
                        val p5 = if (g.get(x + 1, y + 1)) 1 else 0
                        val p6 = if (g.get(x, y + 1)) 1 else 0
                        val p7 = if (g.get(x - 1, y + 1)) 1 else 0
                        val p8 = if (g.get(x - 1, y)) 1 else 0
                        val p9 = if (g.get(x - 1, y - 1)) 1 else 0
                        val b = p2 + p3 + p4 + p5 + p6 + p7 + p8 + p9
                        if (b !in 2..6) continue
                        val ring = intArrayOf(p2, p3, p4, p5, p6, p7, p8, p9, p2)
                        var a = 0
                        for (i in 0 until 8) if (ring[i] == 0 && ring[i + 1] == 1) a++
                        if (a != 1) continue
                        val cond = if (step == 0) {
                            (p2 * p4 * p6 == 0) && (p4 * p6 * p8 == 0)
                        } else {
                            (p2 * p4 * p8 == 0) && (p2 * p6 * p8 == 0)
                        }
                        if (cond) toDelete[y * w + x] = true
                    }
                }
                for (i in toDelete.indices) {
                    if (toDelete[i]) {
                        g.ink[i] = false
                        changed = true
                    }
                }
            }
        }
        return g
    }

    /**
     * Traces 8-connected centerline polylines from a skeletonized BinaryGrid.
     * Prioritizes endpoints (degree == 1) so open strokes stay continuous; then traces remaining loops.
     */
    fun traceSkeletonStrokes(skel: BinaryGrid): List<List<Point2D>> {
        val w = skel.width
        val h = skel.height
        val visited = BooleanArray(w * h)
        val dirs = arrayOf(
            -1 to -1, 0 to -1, 1 to -1,
            -1 to 0,           1 to 0,
            -1 to 1,  0 to 1,  1 to 1,
        )

        fun degree(x: Int, y: Int): Int {
            var d = 0
            for ((dx, dy) in dirs) if (skel.get(x + dx, y + dy)) d++
            return d
        }

        fun traceFrom(startX: Int, startY: Int): List<Point2D> {
            val pts = mutableListOf<Point2D>()
            var cx = startX
            var cy = startY
            while (true) {
                visited[cy * w + cx] = true
                pts.add(Point2D(cx.toDouble(), cy.toDouble()))
                var nextX = -1
                var nextY = -1
                for ((dx, dy) in dirs) {
                    val nx = cx + dx
                    val ny = cy + dy
                    if (skel.get(nx, ny) && !visited[ny * w + nx]) {
                        nextX = nx; nextY = ny
                        break
                    }
                }
                if (nextX < 0) break
                cx = nextX; cy = nextY
            }
            return pts
        }

        val strokes = mutableListOf<List<Point2D>>()
        // Pass 1: endpoints first
        for (y in 0 until h) {
            for (x in 0 until w) {
                if (skel.get(x, y) && !visited[y * w + x] && degree(x, y) <= 1) {
                    val s = traceFrom(x, y)
                    if (s.size >= 2) strokes.add(s)
                }
            }
        }
        // Pass 2: remaining closed loops / junctions
        for (y in 0 until h) {
            for (x in 0 until w) {
                if (skel.get(x, y) && !visited[y * w + x]) {
                    val s = traceFrom(x, y)
                    if (s.size >= 2) strokes.add(s)
                }
            }
        }
        return strokes
    }

    /**
     * Ramer-Douglas-Peucker polyline simplification for clean, smooth pen-plotter trajectories.
     */
    fun rdpSimplify(pts: List<Point2D>, epsilon: Double = 0.85): List<Point2D> {
        if (pts.size <= 2) return pts
        val first = pts.first()
        val last = pts.last()
        var maxDist = 0.0
        var maxIdx = 0
        for (i in 1 until pts.lastIndex) {
            val d = pointToSegmentDist(pts[i], first, last)
            if (d > maxDist) {
                maxDist = d; maxIdx = i
            }
        }
        return if (maxDist > epsilon) {
            val left = rdpSimplify(pts.subList(0, maxIdx + 1), epsilon)
            val right = rdpSimplify(pts.subList(maxIdx, pts.size), epsilon)
            left.dropLast(1) + right
        } else {
            listOf(first, last)
        }
    }

    private fun pointToSegmentDist(p: Point2D, a: Point2D, b: Point2D): Double {
        val dx = b.x - a.x
        val dy = b.y - a.y
        val lenSq = dx * dx + dy * dy
        if (lenSq < 1e-9) return hypot(p.x - a.x, p.y - a.y)
        val t = (((p.x - a.x) * dx + (p.y - a.y) * dy) / lenSq).coerceIn(0.0, 1.0)
        return hypot(p.x - (a.x + t * dx), p.y - (a.y + t * dy))
    }

    private fun normalizeCharacterStrokes(
        rawStrokes: List<List<Point2D>>,
        boxW: Int,
        boxH: Int,
    ): GlyphTemplate? {
        val h = boxH.toDouble().coerceAtLeast(1.0)
        val normW = (boxW.toDouble() / h).coerceIn(0.18, 1.4)
        val strokes = rawStrokes.mapNotNull { pts ->
            if (pts.size < 2) null
            else VectorStroke(
                points = pts.map { p ->
                    Point2D(
                        x = 0.05 + (p.x / h),
                        y = (p.y - h) / h, // baseline = 0.0, top = -1.0
                    )
                },
                isPenDown = true,
            )
        }
        if (strokes.isEmpty()) return null
        return GlyphTemplate(
            widthNorm = normW,
            advanceWidth = normW + 0.12,
            strokes = strokes,
        )
    }

    private fun estimateSlantDeg(sub: BinaryGrid): Double {
        val midY = sub.height / 2
        if (midY < 2) return 0.0
        var topXSum = 0.0; var topN = 0
        var botXSum = 0.0; var botN = 0
        for (y in 0 until sub.height) {
            for (x in 0 until sub.width) {
                if (!sub.get(x, y)) continue
                if (y < midY) { topXSum += x; topN++ }
                else { botXSum += x; botN++ }
            }
        }
        if (topN < 2 || botN < 2) return 0.0
        val dx = (topXSum / topN) - (botXSum / botN)
        val dy = sub.height * 0.5
        return (atan2(dx, dy) * 180.0 / Math.PI).coerceIn(-20.0, 20.0)
    }

    private fun median(values: List<Double>): Double {
        if (values.isEmpty()) return 0.0
        val sorted = values.sorted()
        val m = sorted.size / 2
        return if (sorted.size % 2 == 1) sorted[m] else (sorted[m - 1] + sorted[m]) * 0.5
    }
}

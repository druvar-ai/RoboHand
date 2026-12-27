package com.handwritestudio.app.domain.engine

import com.handwritestudio.app.domain.gcode.CoordinateTransforms
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.gcode.VectorStroke
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import org.json.JSONObject
import kotlin.math.PI
import kotlin.math.max
import kotlin.math.tan
import kotlin.random.Random

data class GlyphTemplate(
    val widthNorm: Double,
    val advanceWidth: Double,
    val strokes: List<VectorStroke>,
)

/**
 * Native offline Kotlin handwriting synthesizer powered by the exact desktop parametric
 * glyph geometry (`assets/parametric_glyphs.json`) plus optional personal profile glyph
 * overrides and style features.
 *
 * Guarantees:
 * - Zero fake handwriting fonts; real vector centerline strokes.
 * - Stable `wordId = "p{page}_w{seq}"` and `lineId = "p{page}_l{line}"`.
 * - Secondary stroke elimination (`f, i, j, t, T`) before continuous-path assembly.
 * - True continuous word-level pen contact (`continuousWordPaths = true`): chains all
 *   strokes inside a single source word into ONE pen-down polyline with zero mid-word lifts.
 * - Cooperative coroutine cancellation inside page/line loops.
 */
class NativeHandwritingEngine(
    private val glyphMap: Map<Char, GlyphTemplate>,
) : HandwritingEngine {

    override val engineId: String = "native-kotlin-parametric-v2"
    override val isReadyOffline: Boolean get() = glyphMap.isNotEmpty()

    override suspend fun synthesize(request: SynthesisRequest): Result<List<SynthesizedPage>> =
        withContext(Dispatchers.Default) {
            runCatching {
                val rng = Random(request.seed)
                val pw = request.pageWidthMm
                val ph = request.pageHeightMm
                val xMin = request.marginLeftMm
                val xMax = max(xMin + 10.0, pw - request.marginRightMm)
                val yMin = request.marginTopMm
                val yMax = max(yMin + 10.0, ph - request.marginBottomMm)
                val sizeMm = request.writingSizeMm.coerceIn(2.0, 25.0)
                val lineStepMm = max(request.lineSpacingMm, max(sizeMm * 1.15, 5.0))
                val charSpace = request.charSpacingFactor.coerceIn(0.65, 1.8)
                val wordSpaceMm = sizeMm * 0.62 * request.wordSpacingFactor.coerceIn(0.5, 2.5)
                val slantTan = tan(request.slantDeg.coerceIn(-25.0, 25.0) * PI / 180.0)
                val baseVar = request.baselineVariationMm.coerceIn(0.0, 2.5)
                val strokeVar = request.strokeVariationMm.coerceIn(0.0, 1.5)
                val hum = request.humanization.coerceIn(0.0, 1.0)

                val mergedGlyphs = if (request.customGlyphs.isEmpty()) glyphMap else glyphMap + request.customGlyphs

                val pages = mutableListOf<SynthesizedPage>()
                var curStrokes = mutableListOf<VectorStroke>()
                var cursorY = yMin + sizeMm
                var wordSeq = 0
                var lineSeq = 0

                fun flushPage() {
                    pages.add(
                        SynthesizedPage(
                            pageIndex = pages.size,
                            widthMm = pw,
                            heightMm = ph,
                            strokes = curStrokes,
                        )
                    )
                    curStrokes = mutableListOf()
                    cursorY = yMin + sizeMm
                    lineSeq = 0
                }

                val explicitPages = request.text.replace("\r\n", "\n").replace("\r", "\n").split('\u000C')
                for ((epIdx, rawPage) in explicitPages.withIndex()) {
                    currentCoroutineContext().ensureActive()
                    if (epIdx > 0 && curStrokes.isNotEmpty()) {
                        flushPage()
                    }
                    val lines = rawPage.split('\n')
                    for (line in lines) {
                        currentCoroutineContext().ensureActive()
                        if (line.isBlank()) {
                            cursorY += lineStepMm
                            if (cursorY > yMax) flushPage()
                            continue
                        }
                        var cursorX = xMin
                        var curLineId = "p${pages.size}_l$lineSeq"
                        lineSeq += 1
                        val words = line.trim().split(Regex("\\s+")).filter { it.isNotEmpty() }
                        for (word in words) {
                            val wordWidth = estimateWordWidth(word, sizeMm, charSpace, mergedGlyphs)
                            if (cursorX > xMin + 0.01 && cursorX + wordWidth > xMax) {
                                cursorX = xMin
                                cursorY += lineStepMm
                                curLineId = "p${pages.size}_l$lineSeq"
                                lineSeq += 1
                            }
                            if (cursorY > yMax) {
                                flushPage()
                                cursorX = xMin
                                curLineId = "p${pages.size}_l$lineSeq"
                                lineSeq += 1
                            }
                            wordSeq += 1
                            val wid = "p${pages.size}_w$wordSeq"
                            val wordRawStrokes = mutableListOf<VectorStroke>()
                            val wordBaseDrift = (rng.nextDouble() - 0.5) * baseVar * (0.3 + hum)

                            for (ch in word) {
                                val tpl = mergedGlyphs[ch] ?: mergedGlyphs[ch.lowercaseChar()]
                                if (tpl == null) {
                                    cursorX += sizeMm * 0.35 * charSpace
                                    continue
                                }
                                val charJitterY = wordBaseDrift + (rng.nextDouble() - 0.5) * baseVar * 0.6
                                val rawStrokes = tpl.strokes.map { st ->
                                    VectorStroke(
                                        points = st.points.map { p ->
                                            val sx = (rng.nextDouble() - 0.5) * strokeVar * hum
                                            val sy = (rng.nextDouble() - 0.5) * strokeVar * hum
                                            // Page-down Y: negative y is upward, so positive slant shifts top right.
                                            val slantedX = p.x - p.y * slantTan
                                            Point2D(
                                                x = cursorX + slantedX * sizeMm + sx,
                                                y = cursorY + p.y * sizeMm + charJitterY + sy,
                                            )
                                        },
                                        isPenDown = true,
                                        isDiagram = false,
                                        wordId = wid,
                                        lineId = curLineId,
                                    )
                                }
                                val finalCharStrokes = if (request.omitSecondaryStrokes) {
                                    CoordinateTransforms.eliminateSecondaryStrokes(ch, rawStrokes)
                                } else {
                                    rawStrokes
                                }
                                wordRawStrokes.addAll(finalCharStrokes)
                                cursorX += max(sizeMm * 0.16, tpl.advanceWidth * sizeMm * charSpace)
                            }

                            if (wordRawStrokes.isNotEmpty()) {
                                if (request.continuousWordPaths && wordRawStrokes.size > 1) {
                                    val chainedPts = ArrayList<Point2D>(wordRawStrokes.sumOf { it.points.size })
                                    for (s in wordRawStrokes) {
                                        for (pt in s.points) {
                                            if (chainedPts.isEmpty() || chainedPts.last() != pt) {
                                                chainedPts.add(pt)
                                            }
                                        }
                                    }
                                    if (chainedPts.size >= 2) {
                                        curStrokes.add(
                                            VectorStroke(
                                                points = chainedPts,
                                                isPenDown = true,
                                                isDiagram = false,
                                                wordId = wid,
                                                lineId = curLineId,
                                            )
                                        )
                                    }
                                } else {
                                    curStrokes.addAll(wordRawStrokes)
                                }
                            }
                            cursorX += wordSpaceMm
                        }
                        cursorY += lineStepMm
                        if (cursorY > yMax) flushPage()
                    }
                }
                if (curStrokes.isNotEmpty() || pages.isEmpty()) {
                    flushPage()
                }
                pages.toList()
            }
        }

    private fun estimateWordWidth(
        word: String,
        sizeMm: Double,
        charSpace: Double,
        glyphs: Map<Char, GlyphTemplate>,
    ): Double {
        var w = 0.0
        for (ch in word) {
            val tpl = glyphs[ch] ?: glyphs[ch.lowercaseChar()]
            w += if (tpl != null) max(sizeMm * 0.16, tpl.advanceWidth * sizeMm * charSpace) else sizeMm * 0.35 * charSpace
        }
        return w
    }

    companion object {
        fun fromJsonString(jsonText: String): NativeHandwritingEngine {
            val root = JSONObject(jsonText)
            val map = HashMap<Char, GlyphTemplate>(root.length())
            val keys = root.keys()
            while (keys.hasNext()) {
                val key = keys.next()
                if (key.length != 1) continue
                val obj = root.getJSONObject(key)
                val w = obj.getDouble("w")
                val adv = obj.getDouble("adv")
                val sArr = obj.getJSONArray("strokes")
                val strokes = ArrayList<VectorStroke>(sArr.length())
                for (si in 0 until sArr.length()) {
                    val pArr = sArr.getJSONArray(si)
                    val pts = ArrayList<Point2D>(pArr.length())
                    for (pi in 0 until pArr.length()) {
                        val pt = pArr.getJSONArray(pi)
                        pts.add(Point2D(pt.getDouble(0), pt.getDouble(1)))
                    }
                    if (pts.size >= 2) {
                        strokes.add(VectorStroke(points = pts))
                    }
                }
                map[key[0]] = GlyphTemplate(w, adv, strokes)
            }
            return NativeHandwritingEngine(map)
        }
    }
}

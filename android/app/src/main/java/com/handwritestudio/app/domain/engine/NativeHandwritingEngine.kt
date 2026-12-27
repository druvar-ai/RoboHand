package com.handwritestudio.app.domain.engine

import com.handwritestudio.app.domain.gcode.CoordinateTransforms
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.gcode.VectorStroke
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import org.json.JSONObject
import kotlin.math.max
import kotlin.random.Random

data class GlyphTemplate(
    val widthNorm: Double,
    val advanceWidth: Double,
    val strokes: List<VectorStroke>,
)

/**
 * Native offline Kotlin handwriting synthesizer powered by the exact desktop parametric
 * glyph geometry (`assets/parametric_glyphs.json`).
 *
 * Guarantees:
 * - Zero fake handwriting fonts; real vector strokes identical to desktop parametric shapes.
 * - Stable source-word identity (`wordId = "p{page}_w{seq}"`) across every stroke of a word.
 * - Secondary stroke elimination (`f, i, j, t, T`) before trajectory assembly.
 * - Millimeter-canonical layout with word wrapping, explicit form-feed page breaks, and cancellation.
 */
class NativeHandwritingEngine(
    private val glyphMap: Map<Char, GlyphTemplate>,
) : HandwritingEngine {

    override val engineId: String = "native-kotlin-parametric-v1"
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
                val lineStepMm = max(sizeMm * 1.45, 7.5)
                val wordSpaceMm = sizeMm * 0.62
                val pages = mutableListOf<SynthesizedPage>()
                var curStrokes = mutableListOf<VectorStroke>()
                var cursorY = yMin + sizeMm
                var wordSeq = 0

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
                        val words = line.trim().split(Regex("\\s+")).filter { it.isNotEmpty() }
                        for (word in words) {
                            val wordWidth = estimateWordWidth(word, sizeMm)
                            if (cursorX > xMin + 0.01 && cursorX + wordWidth > xMax) {
                                cursorX = xMin
                                cursorY += lineStepMm
                            }
                            if (cursorY > yMax) {
                                flushPage()
                                cursorX = xMin
                            }
                            wordSeq += 1
                            val wid = "p${pages.size}_w$wordSeq"
                            for (ch in word) {
                                val tpl = glyphMap[ch] ?: glyphMap[ch.lowercaseChar()]
                                if (tpl == null) {
                                    cursorX += sizeMm * 0.35
                                    continue
                                }
                                val jitterY = (rng.nextDouble() - 0.5) * 0.18
                                val rawStrokes = tpl.strokes.map { st ->
                                    VectorStroke(
                                        points = st.points.map { p ->
                                            Point2D(
                                                x = cursorX + p.x * sizeMm,
                                                y = cursorY + p.y * sizeMm + jitterY,
                                            )
                                        },
                                        isPenDown = true,
                                        isDiagram = false,
                                        wordId = wid,
                                    )
                                }
                                val finalCharStrokes = if (request.omitSecondaryStrokes) {
                                    CoordinateTransforms.eliminateSecondaryStrokes(ch, rawStrokes)
                                } else {
                                    rawStrokes
                                }
                                curStrokes.addAll(finalCharStrokes)
                                cursorX += max(sizeMm * 0.18, tpl.advanceWidth * sizeMm)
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

    private fun estimateWordWidth(word: String, sizeMm: Double): Double {
        var w = 0.0
        for (ch in word) {
            val tpl = glyphMap[ch] ?: glyphMap[ch.lowercaseChar()]
            w += if (tpl != null) max(sizeMm * 0.18, tpl.advanceWidth * sizeMm) else sizeMm * 0.35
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

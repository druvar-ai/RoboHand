package com.handwritestudio.app.domain.engine

import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.gcode.VectorStroke
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class NativeHandwritingEngineTest {

    private fun loadGlyphMapFromAssets(): Map<Char, GlyphTemplate> {
        val candidates = listOf(
            File("src/main/assets/parametric_glyphs.json"),
            File("app/src/main/assets/parametric_glyphs.json"),
            File("android/app/src/main/assets/parametric_glyphs.json"),
        )
        val file = candidates.firstOrNull { it.exists() }
            ?: error("parametric_glyphs.json not found from cwd=${File(".").absolutePath}")
        val text = file.readText(Charsets.UTF_8)
        return parseGlyphJsonMinimal(text)
    }

    private fun parseGlyphJsonMinimal(json: String): Map<Char, GlyphTemplate> {
        val out = LinkedHashMap<Char, GlyphTemplate>()
        var i = 0
        fun skipWs() {
            while (i < json.length && json[i].isWhitespace()) i++
        }
        fun parseString(): String {
            skipWs()
            check(json[i] == '"') { "Expected '\"' at $i" }
            i++
            val sb = StringBuilder()
            while (i < json.length && json[i] != '"') {
                if (json[i] == '\\') {
                    i++
                    when (val esc = json[i]) {
                        'u' -> {
                            val code = json.substring(i + 1, i + 5).toInt(16)
                            sb.append(code.toChar())
                            i += 4
                        }
                        '"', '\\', '/' -> sb.append(esc)
                        'n' -> sb.append('\n')
                        'r' -> sb.append('\r')
                        't' -> sb.append('\t')
                        else -> sb.append(esc)
                    }
                } else {
                    sb.append(json[i])
                }
                i++
            }
            check(json[i] == '"')
            i++
            return sb.toString()
        }
        fun parseNumber(): Double {
            skipWs()
            val start = i
            if (json[i] == '-') i++
            while (i < json.length && (json[i].isDigit() || json[i] == '.' || json[i] == 'e' || json[i] == 'E' || json[i] == '+' || json[i] == '-')) {
                if ((json[i] == '-' || json[i] == '+') && i > start && json[i - 1] != 'e' && json[i - 1] != 'E') break
                i++
            }
            return json.substring(start, i).toDouble()
        }
        fun parseStrokes(): List<VectorStroke> {
            skipWs()
            check(json[i] == '[')
            i++
            val strokes = mutableListOf<VectorStroke>()
            skipWs()
            if (json[i] == ']') { i++; return strokes }
            while (true) {
                skipWs()
                check(json[i] == '[')
                i++
                val pts = mutableListOf<Point2D>()
                skipWs()
                if (json[i] != ']') {
                    while (true) {
                        skipWs()
                        check(json[i] == '['); i++
                        val x = parseNumber()
                        skipWs(); check(json[i] == ','); i++
                        val y = parseNumber()
                        skipWs(); check(json[i] == ']'); i++
                        pts.add(Point2D(x, y))
                        skipWs()
                        if (json[i] == ',') { i++; continue }
                        check(json[i] == ']'); i++; break
                    }
                } else {
                    i++
                }
                if (pts.size >= 2) strokes.add(VectorStroke(points = pts))
                skipWs()
                if (json[i] == ',') { i++; continue }
                check(json[i] == ']'); i++; break
            }
            return strokes
        }

        skipWs()
        check(json[i] == '{'); i++
        skipWs()
        while (json[i] != '}') {
            val key = parseString()
            skipWs(); check(json[i] == ':'); i++
            skipWs(); check(json[i] == '{'); i++
            var w = 0.0
            var adv = 0.0
            var strokes: List<VectorStroke> = emptyList()
            skipWs()
            while (json[i] != '}') {
                val field = parseString()
                skipWs(); check(json[i] == ':'); i++
                when (field) {
                    "w" -> w = parseNumber()
                    "adv" -> adv = parseNumber()
                    "strokes" -> strokes = parseStrokes()
                }
                skipWs()
                if (json[i] == ',') { i++ }
            }
            i++ // '}'
            if (key.length == 1) out[key[0]] = GlyphTemplate(w, adv, strokes)
            skipWs()
            if (json[i] == ',') { i++ }
        }
        return out
    }

    @Test
    fun assetGlyphLibrary_loadsAll94Glyphs() {
        val glyphs = loadGlyphMapFromAssets()
        assertEquals(94, glyphs.size)
        assertTrue(glyphs.containsKey('A'))
        assertTrue(glyphs.containsKey('z'))
        assertTrue(glyphs.containsKey('0'))
        assertTrue(glyphs.containsKey('.'))
    }

    @Test
    fun significance_preservesSingleWordIdAndSingleContinuousStroke() = runTest {
        val engine = NativeHandwritingEngine(loadGlyphMapFromAssets())
        val pages = engine.synthesize(
            SynthesisRequest(text = "significance", continuousWordPaths = true, omitSecondaryStrokes = true)
        ).getOrThrow()
        assertEquals(1, pages.size)
        val wordIds = pages[0].strokes.mapNotNull { it.wordId }.distinct()
        assertEquals(1, wordIds.size)
        // True continuous word-level writing: ONE pen-down stroke for the entire word "significance"
        assertEquals(1, pages[0].strokes.size)
        assertTrue(pages[0].strokes[0].points.size > 20)
    }

    @Test
    fun differentPersonalProfiles_produceDifferentGeometry() = runTest {
        val engine = NativeHandwritingEngine(loadGlyphMapFromAssets())
        val p1 = engine.synthesize(
            SynthesisRequest(text = "Hello", slantDeg = -10.0, charSpacingFactor = 0.85, humanization = 0.0)
        ).getOrThrow()[0].strokes.flatMap { it.points }
        val p2 = engine.synthesize(
            SynthesisRequest(text = "Hello", slantDeg = 12.0, charSpacingFactor = 1.35, humanization = 0.0)
        ).getOrThrow()[0].strokes.flatMap { it.points }
        assertTrue("Expected different stroke x-bounds for distinct profiles", p1.last().x != p2.last().x)
    }

    @Test
    fun goldenSentence_preservesOneWordIdPerSourceWord() = runTest {
        val engine = NativeHandwritingEngine(loadGlyphMapFromAssets())
        val sample = "Hello, my name is significance lowercase."
        val pages = engine.synthesize(SynthesisRequest(text = sample)).getOrThrow()
        val wordIds = pages.flatMap { it.strokes }.mapNotNull { it.wordId }.distinct()
        assertEquals(6, wordIds.size)
    }

    @Test
    fun secondaryStrokeElimination_reducesStrokesOnTargetCharsOnly() = runTest {
        val engine = NativeHandwritingEngine(loadGlyphMapFromAssets())
        val withOmit = engine.synthesize(
            SynthesisRequest(text = "fijtT", omitSecondaryStrokes = true, continuousWordPaths = false)
        ).getOrThrow()
        val withoutOmit = engine.synthesize(
            SynthesisRequest(text = "fijtT", omitSecondaryStrokes = false, continuousWordPaths = false)
        ).getOrThrow()
        assertTrue(withOmit[0].strokes.size < withoutOmit[0].strokes.size)

        val punctOmit = engine.synthesize(
            SynthesisRequest(text = ".,!?;:", omitSecondaryStrokes = true, continuousWordPaths = false)
        ).getOrThrow()
        val punctKeep = engine.synthesize(
            SynthesisRequest(text = ".,!?;:", omitSecondaryStrokes = false, continuousWordPaths = false)
        ).getOrThrow()
        assertEquals(punctKeep[0].strokes.size, punctOmit[0].strokes.size)
    }

    @Test
    fun allFifteenRequiredWords_produceSingleContinuousStrokeEach() = runTest {
        val engine = NativeHandwritingEngine(loadGlyphMapFromAssets())
        val requiredWords = listOf(
            "significance", "tall", "writing", "Hello", "different",
            "handwriting", "minimum", "efficiency", "intelligent", "jigsaw",
            "artificial", "international", "scientific", "information", "technology",
        )
        for (word in requiredWords) {
            val pages = engine.synthesize(
                SynthesisRequest(text = word, continuousWordPaths = true, omitSecondaryStrokes = true)
            ).getOrThrow()
            val allStrokes = pages.flatMap { it.strokes }
            assertEquals("Expected 1 continuous stroke for '$word'", 1, allStrokes.size)
            assertEquals("Expected 1 wordId for '$word'", 1, allStrokes.mapNotNull { it.wordId }.distinct().size)
        }
    }

    @Test
    fun formFeed_createsMultiplePages() = runTest {
        val engine = NativeHandwritingEngine(loadGlyphMapFromAssets())
        val pages = engine.synthesize(SynthesisRequest(text = "Page one\u000CPage two")).getOrThrow()
        assertEquals(2, pages.size)
        assertTrue(pages[0].strokes.isNotEmpty())
        assertTrue(pages[1].strokes.isNotEmpty())
    }
}

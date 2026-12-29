package com.handwritestudio.app.domain.profile

import com.handwritestudio.app.domain.engine.NativeHandwritingEngine
import com.handwritestudio.app.domain.engine.SynthesisRequest
import com.handwritestudio.app.domain.export.FinalHandwrittenDocument
import com.handwritestudio.app.domain.export.GCodeExporter
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class HandwritingSampleExtractorTest {

    private fun drawThickLine(grid: BinaryGrid, x0: Int, y0: Int, x1: Int, y1: Int, thickness: Int = 2) {
        val steps = maxOf(kotlin.math.abs(x1 - x0), kotlin.math.abs(y1 - y0)).coerceAtLeast(1)
        for (i in 0..steps) {
            val x = x0 + (x1 - x0) * i / steps
            val y = y0 + (y1 - y0) * i / steps
            for (dy in 0 until thickness) {
                for (dx in 0 until thickness) {
                    grid.set(x + dx, y + dy, true)
                }
            }
        }
    }

    /**
     * Generates a synthetic sample image for "HT" with distinct physical geometry:
     * - profile A: upright narrow letters
     * - profile B: slanted wide letters
     */
    private fun makeSampleGrid(slantedWide: Boolean): BinaryGrid {
        val g = BinaryGrid(140, 60, BooleanArray(140 * 60))
        val slant = if (slantedWide) 10 else 0
        val w = if (slantedWide) 28 else 14
        // 'H'
        drawThickLine(g, 10 + slant, 12, 10, 44, 3)
        drawThickLine(g, 10 + w + slant, 12, 10 + w, 44, 3)
        drawThickLine(g, 10 + slant / 2, 28, 10 + w + slant / 2, 28, 3)
        // 'T'
        val tx = 10 + w + 26
        drawThickLine(g, tx + slant, 12, tx + w + slant, 12, 3)
        drawThickLine(g, tx + w / 2 + slant, 12, tx + w / 2, 44, 3)
        return g
    }

    @Test
    fun zhangSuen_thinsThickLineAndPreservesConnectivity() {
        val g = makeSampleGrid(slantedWide = false)
        val rawInk = g.inkCount()
        val skel = HandwritingSampleExtractor.zhangSuenThin(g)
        val skelInk = skel.inkCount()
        assertTrue("Expected skeleton to reduce ink count: $skelInk < $rawInk", skelInk < rawInk)
        assertTrue("Expected non-empty skeleton", skelInk > 10)
    }

    @Test
    fun twoDistinctSamplePhotos_produceDifferentExtractedGlyphsEngineOutputAndGCode() = runTest {
        val extA = HandwritingSampleExtractor.extractFromBinaryGrid(makeSampleGrid(slantedWide = false), guidedReferenceText = "HT")
        val extB = HandwritingSampleExtractor.extractFromBinaryGrid(makeSampleGrid(slantedWide = true), guidedReferenceText = "HT")

        assertEquals(1, extA.lineCount)
        assertEquals(1, extB.lineCount)
        assertEquals(2, extA.characters.size)
        assertEquals(2, extB.characters.size)

        val mapA = extA.characters.associate { it.label!! to it.template }
        val mapB = extB.characters.associate { it.label!! to it.template }
        assertTrue("Expected distinct glyph widths from distinct sample photos", mapA['H']!!.widthNorm != mapB['H']!!.widthNorm)
        assertTrue("Expected slanted sample to have larger slant magnitude", extB.styleFeatures.slantDeg > extA.styleFeatures.slantDeg)

        val engine = NativeHandwritingEngine(mapA)
        val pagesA = engine.synthesize(
            SynthesisRequest(text = "HT", seed = 42, slantDeg = extA.styleFeatures.slantDeg, customGlyphs = mapA, humanization = 0.0)
        ).getOrThrow()
        val pagesB = engine.synthesize(
            SynthesisRequest(text = "HT", seed = 42, slantDeg = extB.styleFeatures.slantDeg, customGlyphs = mapB, humanization = 0.0)
        ).getOrThrow()

        val gcodeA = GCodeExporter.generateSingleFile(FinalHandwrittenDocument("A", 1, pagesA, true, 1)).gcode
        val gcodeB = GCodeExporter.generateSingleFile(FinalHandwrittenDocument("B", 1, pagesB, true, 1)).gcode
        assertNotEquals("Same seed with different sample photos must produce different G-code", gcodeA, gcodeB)
    }

    @Test
    fun ruledLineSuppression_preservesVerticalCrossingStrokes() {
        val width = 120; val height = 40
        val argb = IntArray(width * height) { -1 } // white
        // Draw a long horizontal ruled line at y=20
        for (x in 0 until width) argb[20 * width + x] = 0xFF808080.toInt()
        // Draw a vertical handwriting stroke crossing at x=50
        for (y in 8..32) {
            argb[y * width + 50] = 0xFF000000.toInt()
            argb[y * width + 51] = 0xFF000000.toInt()
        }
        val (grid, removed) = HandwritingSampleExtractor.segmentInkFromArgb(argb, width, height, removeRuledLines = true)
        assertTrue("Expected ruled line detection", removed >= 1)
        assertTrue("Crossing vertical stroke must remain intact at (50,20)", grid.get(50, 20))
        assertTrue("Bare ruled line pixel should be removed at (10,20)", !grid.get(10, 20))
    }
}

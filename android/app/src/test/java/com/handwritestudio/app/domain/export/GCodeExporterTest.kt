package com.handwritestudio.app.domain.export

import com.handwritestudio.app.domain.engine.SynthesizedPage
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.gcode.VectorStroke
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class GCodeExporterTest {

    @Test
    fun generateSingleFile_combinesPagesAndKeepsWordContactContinuous() {
        val p0 = SynthesizedPage(
            pageIndex = 0,
            widthMm = 148.0,
            heightMm = 210.0,
            strokes = listOf(
                VectorStroke(
                    points = listOf(Point2D(10.0, 20.0), Point2D(25.0, 20.0)),
                    wordId = "p0_w1",
                ),
                VectorStroke(
                    points = listOf(Point2D(26.0, 20.0), Point2D(35.0, 20.0)),
                    wordId = "p0_w1", // same word: must NOT lift pen
                ),
                VectorStroke(
                    points = listOf(Point2D(45.0, 20.0), Point2D(55.0, 20.0)),
                    wordId = "p0_w2", // new word: lifts once then drops
                ),
            ),
        )
        val p1 = SynthesizedPage(
            pageIndex = 1,
            widthMm = 148.0,
            heightMm = 210.0,
            strokes = listOf(
                VectorStroke(
                    points = listOf(Point2D(10.0, 20.0), Point2D(22.0, 20.0)),
                    wordId = "p1_w1",
                ),
            ),
        )
        val doc = FinalHandwrittenDocument("Test", 1, listOf(p0, p1), omitSecondaryStrokes = true, wordCount = 3)
        val res = GCodeExporter.generateSingleFile(doc, MachineExportConfig(usableMaxYMm = 250.0))

        assertEquals(2, res.pageCount)
        assertTrue(res.gcode.contains("PAGE BREAK: page 2"))
        assertTrue(res.gcode.contains("F2100.00"))
        assertTrue(res.gcode.contains("F5400.00"))
        assertTrue(res.gcode.contains("F600.00"))
        // Exactly 3 pen-downs (1 for p0_w1, 1 for p0_w2, 1 for p1_w1)
        val penDowns = res.gcode.lines().count { it.startsWith("G1 Z10.00 ") }
        assertEquals(3, penDowns)
    }

    @Test
    fun generateSingleFile_flagsCheck4OutOfBounds() {
        val page = SynthesizedPage(
            pageIndex = 0,
            widthMm = 148.0,
            heightMm = 210.0,
            strokes = listOf(
                VectorStroke(
                    points = listOf(Point2D(10.0, 10.0), Point2D(20.0, 10.0)), // machine Y = 10 + (210-10) = 210
                    wordId = "p0_w1",
                ),
                VectorStroke(
                    points = listOf(Point2D(10.0, 0.0), Point2D(20.0, 0.0)), // machine Y = 220 > 210!
                    wordId = "p0_w2",
                ),
            ),
        )
        val doc = FinalHandwrittenDocument("OOB", 1, listOf(page), omitSecondaryStrokes = true, wordCount = 2)
        val res = GCodeExporter.generateSingleFile(doc)
        assertFalse(res.isValid)
        assertTrue(res.validationErrors.first().contains("Check 4 failed"))
    }
}

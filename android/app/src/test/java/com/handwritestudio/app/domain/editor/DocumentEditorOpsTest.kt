package com.handwritestudio.app.domain.editor

import com.handwritestudio.app.domain.engine.SynthesizedPage
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.gcode.VectorStroke
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class DocumentEditorOpsTest {

    private fun samplePage(index: Int = 0): SynthesizedPage = SynthesizedPage(
        pageIndex = index,
        widthMm = 148.0,
        heightMm = 210.0,
        strokes = listOf(
            VectorStroke(
                points = listOf(Point2D(10.0, 20.0), Point2D(20.0, 20.0)),
                wordId = "p${index}_w1",
                lineId = "p${index}_l0",
            ),
            VectorStroke(
                points = listOf(Point2D(30.0, 60.0), Point2D(40.0, 60.0)),
                wordId = "p${index}_w2",
                lineId = "p${index}_l1",
            ),
        ),
    )

    @Test
    fun hitTestAndTranslateWord_preservesRelativeGeometry() {
        val page = samplePage()
        assertEquals("p0_w1", DocumentEditorOps.hitTestWordId(page, 15.0, 20.0))
        val moved = DocumentEditorOps.translateSelected(page, setOf("p0_w1"), emptySet(), 5.0, -2.0)
        assertEquals(Point2D(15.0, 18.0), moved.strokes[0].points[0])
        assertEquals(Point2D(25.0, 18.0), moved.strokes[0].points[1])
        // Untouched word remains identical
        assertEquals(Point2D(30.0, 60.0), moved.strokes[1].points[0])
    }

    @Test
    fun deleteAndMoveBetweenPages() {
        val p0 = samplePage(0)
        val p1 = samplePage(1).copy(strokes = emptyList())
        val deleted = DocumentEditorOps.deleteSelected(p0, setOf("p0_w1"), emptySet())
        assertEquals(1, deleted.strokes.size)

        val moved = DocumentEditorOps.moveSelectedToPage(listOf(p0, p1), 0, 1, setOf("p0_w1"), emptySet())
        assertEquals(1, moved[0].strokes.size)
        assertEquals(1, moved[1].strokes.size)
        assertEquals("p0_w1", moved[1].strokes[0].wordId)
    }

    @Test
    fun compactVerticalEmptySpace_closesLargeGap() {
        val page = samplePage() // gap between y=20 and y=60 is 40 mm
        val compacted = DocumentEditorOps.compactVerticalEmptySpace(page, topMarginMm = 14.0, minGapMm = 6.0, targetGapMm = 3.5)
        val y0 = compacted.strokes[0].points[0].y
        val y1 = compacted.strokes[1].points[0].y
        assertTrue("Expected compacted gap < 10mm, got ${y1 - y0}", (y1 - y0) < 10.0)
    }
}

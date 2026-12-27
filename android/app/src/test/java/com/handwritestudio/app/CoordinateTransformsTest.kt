package com.handwritestudio.app

import com.handwritestudio.app.domain.gcode.CoordinateTransforms
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.gcode.VectorStroke
import org.junit.Assert.assertEquals
import org.junit.Test

class CoordinateTransformsTest {

    @Test
    fun homedOriginWith50mmOffsetMapsLeftEdgeToNozzleXZero() {
        val pt = CoordinateTransforms.paperToMachinePoint(
            paperXMm = 0.0,
            paperYMm = 14.0,
            paperWidthMm = 148.0,
            paperHeightMm = 210.0,
            originXMm = 50.0,
            originYMm = 10.0,
            penOffsetXMm = 50.0,
            penOffsetYMm = 0.0,
            orientation = "portrait",
        )
        assertEquals(0.0, pt.x, 1e-6)
        assertEquals(206.0, pt.y, 1e-6)
    }

    @Test
    fun eliminateSecondaryStrokesKeepsStemOfUppercaseT() {
        val crossbar = VectorStroke(points = listOf(Point2D(0.0, -1.0), Point2D(0.5, -1.0)))
        val stem = VectorStroke(points = listOf(Point2D(0.25, -1.0), Point2D(0.25, 0.0)))
        val result = CoordinateTransforms.eliminateSecondaryStrokes('T', listOf(crossbar, stem))
        assertEquals(1, result.size)
        assertEquals(stem, result.first())
    }

    @Test
    fun eliminateSecondaryStrokesKeepsPunctuationUntouched() {
        val s1 = VectorStroke(points = listOf(Point2D(0.0, -0.8), Point2D(0.0, -0.2)))
        val s2 = VectorStroke(points = listOf(Point2D(0.0, 0.0), Point2D(0.02, 0.0)))
        val result = CoordinateTransforms.eliminateSecondaryStrokes('!', listOf(s1, s2))
        assertEquals(2, result.size)
    }
}

package com.handwritestudio.app.domain.gcode

/**
 * Exact Kotlin port of desktop `core/geometry/transforms.py` coordinate convention:
 *   pen_world    = nozzle_carriage_world + offset
 *   nozzle_world = pen_target_world - offset
 */
data class Point2D(val x: Double, val y: Double)

data class VectorStroke(
    val points: List<Point2D>,
    val isPenDown: Boolean = true,
    val isDiagram: Boolean = false,
    val wordId: String? = null,
    val lineId: String? = null,
)

object CoordinateTransforms {
    fun paperToBedPenPoint(
        paperXMm: Double,
        paperYMm: Double,
        paperWidthMm: Double,
        paperHeightMm: Double,
        originXMm: Double,
        originYMm: Double,
        orientation: String = "portrait",
    ): Point2D {
        return if (orientation == "landscape") {
            Point2D(
                x = originXMm + paperYMm,
                y = originYMm + paperXMm,
            )
        } else {
            Point2D(
                x = originXMm + paperXMm,
                y = originYMm + (paperHeightMm - paperYMm),
            )
        }
    }

    fun paperToMachinePoint(
        paperXMm: Double,
        paperYMm: Double,
        paperWidthMm: Double,
        paperHeightMm: Double,
        originXMm: Double,
        originYMm: Double,
        penOffsetXMm: Double,
        penOffsetYMm: Double,
        orientation: String = "portrait",
    ): Point2D {
        val penBed = paperToBedPenPoint(
            paperXMm = paperXMm,
            paperYMm = paperYMm,
            paperWidthMm = paperWidthMm,
            paperHeightMm = paperHeightMm,
            originXMm = originXMm,
            originYMm = originYMm,
            orientation = orientation,
        )
        return Point2D(
            x = penBed.x - penOffsetXMm,
            y = penBed.y - penOffsetYMm,
        )
    }

    /**
     * Secondary stroke elimination parity with desktop `synthesizer.py`.
     * Omits dots on i/j and crossbars on t/f/T; leaves punctuation/symbols untouched.
     */
    fun eliminateSecondaryStrokes(ch: Char, strokes: List<VectorStroke>): List<VectorStroke> {
        if (strokes.size <= 1) return strokes
        return when (ch) {
            'f', 'i', 'j', 't' -> listOf(strokes.first())
            'T' -> listOf(
                strokes.maxBy { s ->
                    val ys = s.points.map { it.y }
                    (ys.maxOrNull() ?: 0.0) - (ys.minOrNull() ?: 0.0)
                }
            )
            else -> strokes
        }
    }
}

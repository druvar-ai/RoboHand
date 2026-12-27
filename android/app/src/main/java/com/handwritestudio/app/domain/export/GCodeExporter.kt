package com.handwritestudio.app.domain.export

import com.handwritestudio.app.domain.gcode.CoordinateTransforms
import kotlin.math.max
import kotlin.math.min

data class MachineExportConfig(
    val originXMm: Double = 50.0,
    val originYMm: Double = 10.0,
    val usableMinXMm: Double = 0.0,
    val usableMaxXMm: Double = 210.0,
    val usableMinYMm: Double = 10.0,
    val usableMaxYMm: Double = 210.0,
    val penOffsetXMm: Double = 50.0,
    val penOffsetYMm: Double = 0.0,
    val zPenUpMm: Double = 14.0,
    val zPenDownMm: Double = 10.0,
    val writingSpeedMmMin: Double = 2100.0,
    val travelSpeedMmMin: Double = 5400.0,
    val zSpeedMmMin: Double = 600.0,
    val orientation: String = "portrait",
)

data class GCodeExportResult(
    val gcode: String,
    val isValid: Boolean,
    val validationErrors: List<String>,
    val minX: Double,
    val maxX: Double,
    val minY: Double,
    val maxY: Double,
    val pageCount: Int,
    val strokeCount: Int,
)

/**
 * Pure Kotlin combined single-file G-code exporter.
 * Matches desktop coordinate convention (`nozzle = pen_target - offset`), verified
 * Anycubic Kobra 2 Neo speeds (`F2100`/`F5400`/`F600`), continuous word-level pen contact,
 * safe Z lifts before travel and page transitions, and Check 4 usable-limit validation.
 */
object GCodeExporter {

    fun generateSingleFile(
        doc: FinalHandwrittenDocument,
        cfg: MachineExportConfig = MachineExportConfig(),
    ): GCodeExportResult {
        val sb = StringBuilder()
        val errors = mutableListOf<String>()

        sb.appendLine("; HandWrite Studio Android - Combined Single-File G-code")
        sb.appendLine("; Pages: ${doc.pages.size} | Strokes: ${doc.totalStrokeCount} | Continuous Word Contact")
        sb.appendLine("G90 ; absolute positioning")
        sb.appendLine("G21 ; millimeters")
        sb.appendLine("G1 Z${fmt(cfg.zPenUpMm)} F${fmt(cfg.zSpeedMmMin)} ; safe pen lift before homing")
        sb.appendLine("M400")
        sb.appendLine("G28 X Y ; home XY")
        sb.appendLine("M400")

        var minX = Double.POSITIVE_INFINITY
        var maxX = Double.NEGATIVE_INFINITY
        var minY = Double.POSITIVE_INFINITY
        var maxY = Double.NEGATIVE_INFINITY
        var penIsDown = false
        var activeWordId: String? = null
        var emittedStrokes = 0

        for ((pIdx, page) in doc.pages.withIndex()) {
            if (pIdx > 0) {
                if (penIsDown) {
                    sb.appendLine("G1 Z${fmt(cfg.zPenUpMm)} F${fmt(cfg.zSpeedMmMin)}")
                    penIsDown = false
                }
                sb.appendLine("; --- PAGE BREAK: page ${pIdx + 1} ---")
                sb.appendLine("M400")
                sb.appendLine("G28 X Y")
                sb.appendLine("M400")
                sb.appendLine("G4 P3000 ; 3-second page transition wait")
            }

            sb.appendLine("; Page ${pIdx + 1} (${fmt(page.widthMm)}x${fmt(page.heightMm)} mm)")
            activeWordId = null

            for (stroke in page.strokes) {
                if (stroke.points.size < 2) continue
                val sameWord = activeWordId != null && stroke.wordId != null && stroke.wordId == activeWordId
                val machinePts = stroke.points.map { pt ->
                    CoordinateTransforms.paperToMachinePoint(
                        paperXMm = pt.x,
                        paperYMm = pt.y,
                        paperWidthMm = page.widthMm,
                        paperHeightMm = page.heightMm,
                        originXMm = cfg.originXMm,
                        originYMm = cfg.originYMm,
                        penOffsetXMm = cfg.penOffsetXMm,
                        penOffsetYMm = cfg.penOffsetYMm,
                        orientation = cfg.orientation,
                    )
                }

                for (mp in machinePts) {
                    minX = min(minX, mp.x)
                    maxX = max(maxX, mp.x)
                    minY = min(minY, mp.y)
                    maxY = max(maxY, mp.y)
                }

                val start = machinePts.first()
                if (!sameWord) {
                    if (penIsDown) {
                        sb.appendLine("G1 Z${fmt(cfg.zPenUpMm)} F${fmt(cfg.zSpeedMmMin)}")
                        penIsDown = false
                    }
                    sb.appendLine("G0 X${fmt(start.x)} Y${fmt(start.y)} F${fmt(cfg.travelSpeedMmMin)}")
                    sb.appendLine("G1 Z${fmt(cfg.zPenDownMm)} F${fmt(cfg.zSpeedMmMin)}")
                    penIsDown = true
                    activeWordId = stroke.wordId
                } else {
                    sb.appendLine("G1 X${fmt(start.x)} Y${fmt(start.y)} F${fmt(cfg.writingSpeedMmMin)}")
                }

                for (i in 1 until machinePts.size) {
                    val mp = machinePts[i]
                    sb.appendLine("G1 X${fmt(mp.x)} Y${fmt(mp.y)} F${fmt(cfg.writingSpeedMmMin)}")
                }
                emittedStrokes += 1
            }

            if (penIsDown) {
                sb.appendLine("G1 Z${fmt(cfg.zPenUpMm)} F${fmt(cfg.zSpeedMmMin)}")
                penIsDown = false
            }
        }

        sb.appendLine("M400")
        sb.appendLine("G28 X Y ; final safe homing")
        sb.appendLine("; End of combined job")

        if (emittedStrokes > 0) {
            if (minX < cfg.usableMinXMm - 0.01 || maxX > cfg.usableMaxXMm + 0.01 ||
                minY < cfg.usableMinYMm - 0.01 || maxY > cfg.usableMaxYMm + 0.01
            ) {
                errors.add(
                    "Check 4 failed: Transformed nozzle travel X[${fmt(minX)}, ${fmt(maxX)}] Y[${fmt(minY)}, ${fmt(maxY)}] " +
                        "exceeds usable printer limits X[${fmt(cfg.usableMinXMm)}, ${fmt(cfg.usableMaxXMm)}] " +
                        "Y[${fmt(cfg.usableMinYMm)}, ${fmt(cfg.usableMaxYMm)}]."
                )
            }
        }

        return GCodeExportResult(
            gcode = sb.toString(),
            isValid = errors.isEmpty(),
            validationErrors = errors,
            minX = if (minX.isFinite()) minX else 0.0,
            maxX = if (maxX.isFinite()) maxX else 0.0,
            minY = if (minY.isFinite()) minY else 0.0,
            maxY = if (maxY.isFinite()) maxY else 0.0,
            pageCount = doc.pages.size,
            strokeCount = emittedStrokes,
        )
    }

    private fun fmt(v: Double): String = String.format(java.util.Locale.US, "%.2f", v)
}

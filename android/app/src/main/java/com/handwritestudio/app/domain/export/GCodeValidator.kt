package com.handwritestudio.app.domain.export

import kotlin.math.abs
import kotlin.math.hypot

data class GCodeAuditReport(
    val isValid: Boolean,
    val errors: List<String>,
    val writingDistanceMm: Double,
    val travelDistanceMm: Double,
    val zDistanceMm: Double,
    val penLiftCount: Int,
    val penDownCount: Int,
    val estimatedWritingSeconds: Double,
    val estimatedTotalSeconds: Double,
    val endsPenUp: Boolean,
    val endsHomed: Boolean,
)

/**
 * Independent G-code parser/validator and duration estimator.
 * Parses actual emitted G-code lines rather than trusting generator metadata.
 * Note: duration estimates are linear (no firmware acceleration/jerk modeling).
 */
object GCodeValidator {

    private val paramRegex = Regex("([XYZF])([-+]?[0-9]*\\.?[0-9]+)")

    fun validateAndEstimate(
        gcode: String,
        cfg: MachineExportConfig = MachineExportConfig(),
    ): GCodeAuditReport {
        val errors = mutableListOf<String>()
        var absoluteMode = false
        var mmUnits = false
        var x = 0.0
        var y = 0.0
        var z = cfg.zPenUpMm
        var feed = cfg.travelSpeedMmMin
        var penDown = false
        var writingDist = 0.0
        var travelDist = 0.0
        var zDist = 0.0
        var penLifts = 0
        var penDowns = 0
        var writeSec = 0.0
        var travelSec = 0.0
        var zSec = 0.0
        var lastHomed = false
        val zThreshold = (cfg.zPenUpMm + cfg.zPenDownMm) * 0.5

        for ((lineIdx, rawLine) in gcode.lineSequence().withIndex()) {
            val line = rawLine.substringBefore(';').trim()
            if (line.isEmpty()) continue
            val lineNum = lineIdx + 1

            when {
                line.startsWith("G90") -> { absoluteMode = true; continue }
                line.startsWith("G91") -> { absoluteMode = false; continue }
                line.startsWith("G21") -> { mmUnits = true; continue }
                line.startsWith("G28") -> {
                    if (penDown) errors.add("Line $lineNum: G28 homing issued while pen is DOWN.")
                    x = 0.0; y = 0.0; lastHomed = true
                    continue
                }
                line.startsWith("M400") || line.startsWith("G4") -> continue
            }

            if (line.startsWith("G0") || line.startsWith("G1")) {
                val isRapid = line.startsWith("G0")
                val params = HashMap<Char, Double>(4)
                for (m in paramRegex.findAll(line)) {
                    val v = m.groupValues[2].toDoubleOrNull()
                    if (v == null || !v.isFinite()) {
                        errors.add("Line $lineNum: invalid numeric parameter in '$line'.")
                    } else {
                        params[m.groupValues[1][0]] = v
                    }
                }
                val newF = params['F']
                if (newF != null) {
                    if (newF <= 0.0) errors.add("Line $lineNum: non-positive feed rate F$newF.")
                    else feed = newF
                }
                val nx = params['X']?.let { if (absoluteMode) it else x + it } ?: x
                val ny = params['Y']?.let { if (absoluteMode) it else y + it } ?: y
                val nz = params['Z']?.let { if (absoluteMode) it else z + it } ?: z

                val dxy = hypot(nx - x, ny - y)
                val dz = abs(nz - z)

                if (dxy > 0.001) {
                    lastHomed = false
                    if (nx < cfg.usableMinXMm - 0.01 || nx > cfg.usableMaxXMm + 0.01 ||
                        ny < cfg.usableMinYMm - 0.01 || ny > cfg.usableMaxYMm + 0.01
                    ) {
                        errors.add("Line $lineNum: XY ($nx, $ny) exceeds usable bounds.")
                    }
                    if (isRapid) {
                        if (penDown) errors.add("Line $lineNum: rapid travel G0 while pen is DOWN.")
                        travelDist += dxy
                        travelSec += (dxy / (feed / 60.0))
                    } else if (penDown) {
                        writingDist += dxy
                        writeSec += (dxy / (feed / 60.0))
                    } else {
                        travelDist += dxy
                        travelSec += (dxy / (feed / 60.0))
                    }
                }

                if (dz > 0.001) {
                    zDist += dz
                    zSec += (dz / (feed / 60.0))
                    val nowDown = nz < zThreshold
                    if (nowDown && !penDown) penDowns += 1
                    else if (!nowDown && penDown) penLifts += 1
                    penDown = nowDown
                }

                x = nx; y = ny; z = nz
            }
        }

        if (!absoluteMode) errors.add("G-code does not establish absolute positioning (G90).")
        if (!mmUnits) errors.add("G-code does not establish millimeter units (G21).")
        if (penDown) errors.add("G-code ends with pen still DOWN.")

        return GCodeAuditReport(
            isValid = errors.isEmpty(),
            errors = errors,
            writingDistanceMm = writingDist,
            travelDistanceMm = travelDist,
            zDistanceMm = zDist,
            penLiftCount = penLifts,
            penDownCount = penDowns,
            estimatedWritingSeconds = writeSec,
            estimatedTotalSeconds = writeSec + travelSec + zSec,
            endsPenUp = !penDown,
            endsHomed = lastHomed,
        )
    }
}

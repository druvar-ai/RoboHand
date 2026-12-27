package com.handwritestudio.app.domain.export

import com.handwritestudio.app.domain.engine.SynthesizedPage
import com.handwritestudio.app.domain.gcode.CoordinateTransforms
import java.io.OutputStream
import java.util.Locale
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import kotlin.math.max
import kotlin.math.min

data class MachineExportConfig(
    val profileName: String = "Anycubic Kobra 2 Neo (Reference Geometry)",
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
    val isCalibrated: Boolean = false,
)

data class GCodePageFile(
    val pageIndex: Int,
    val filename: String,
    val result: GCodeExportResult,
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
 * Pure Kotlin production G-code exporter.
 *
 * - Default multi-page export produces independent page-specific G-code files (safe for
 *   manual paper placement/replacement between sheets).
 * - Preserves desktop coordinate convention (`nozzle_world = pen_target_world - offset`),
 *   verified Anycubic Kobra 2 Neo speeds (`F2100`/`F5400`/`F600`), continuous word-level
 *   pen contact, safe Z lifts, and Check 4 usable-limit validation without silent clamping.
 */
object GCodeExporter {

    private fun validateConfig(cfg: MachineExportConfig): List<String> {
        val errors = mutableListOf<String>()
        if (!cfg.originXMm.isFinite() || !cfg.originYMm.isFinite()) {
            errors.add("Invalid machine origin: non-finite coordinates.")
        }
        if (cfg.usableMinXMm >= cfg.usableMaxXMm || cfg.usableMinYMm >= cfg.usableMaxYMm) {
            errors.add("Invalid usable printer limits: min must be strictly less than max.")
        }
        if (!cfg.zPenUpMm.isFinite() || !cfg.zPenDownMm.isFinite() || cfg.zPenUpMm <= cfg.zPenDownMm) {
            errors.add("Invalid Z heights: zPenUp (${cfg.zPenUpMm}) must be strictly above zPenDown (${cfg.zPenDownMm}).")
        }
        if (cfg.writingSpeedMmMin <= 0.0 || cfg.travelSpeedMmMin <= 0.0 || cfg.zSpeedMmMin <= 0.0 ||
            !cfg.writingSpeedMmMin.isFinite() || !cfg.travelSpeedMmMin.isFinite() || !cfg.zSpeedMmMin.isFinite()
        ) {
            errors.add("Invalid feed rates: writing, travel, and Z speeds must be positive finite numbers.")
        }
        return errors
    }

    /**
     * Default safe multi-page export: emits one independent, self-contained G-code file per page.
     */
    fun generatePageFiles(
        doc: FinalHandwrittenDocument,
        cfg: MachineExportConfig = MachineExportConfig(),
        baseName: String = "handwrite",
    ): List<GCodePageFile> {
        val safeBase = baseName.replace(Regex("[^a-zA-Z0-9_-]"), "_").ifBlank { "handwrite" }
        return doc.pages.mapIndexed { idx, page ->
            val singleDoc = doc.copy(pages = listOf(page))
            val res = generateSingleFile(singleDoc, cfg, isSinglePage = true, displayPageNumber = idx + 1)
            GCodePageFile(
                pageIndex = idx,
                filename = String.format(Locale.US, "%s_page_%02d.gcode", safeBase, idx + 1),
                result = res,
            )
        }
    }

    fun writePageFilesAsZip(pageFiles: List<GCodePageFile>, outputStream: OutputStream) {
        ZipOutputStream(outputStream).use { zos ->
            for (pf in pageFiles) {
                val entry = ZipEntry(pf.filename)
                zos.putNextEntry(entry)
                zos.write(pf.result.gcode.toByteArray(Charsets.UTF_8))
                zos.closeEntry()
            }
        }
    }

    /**
     * Advanced option: emits a single combined G-code file across all pages.
     * For single-page jobs this is identical to page-specific output.
     */
    fun generateSingleFile(
        doc: FinalHandwrittenDocument,
        cfg: MachineExportConfig = MachineExportConfig(),
        isSinglePage: Boolean = false,
        displayPageNumber: Int = 1,
    ): GCodeExportResult {
        val sb = StringBuilder()
        val errors = validateConfig(cfg).toMutableList()

        sb.appendLine("; HandWrite Studio Android - ${if (isSinglePage) "Page $displayPageNumber" else "Combined Multi-Page"} G-code")
        sb.appendLine("; Machine: ${cfg.profileName} | Calibrated: ${cfg.isCalibrated}")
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
            val pageNum = if (isSinglePage) displayPageNumber else pIdx + 1
            if (pIdx > 0) {
                if (penIsDown) {
                    sb.appendLine("G1 Z${fmt(cfg.zPenUpMm)} F${fmt(cfg.zSpeedMmMin)}")
                    penIsDown = false
                }
                sb.appendLine("; --- PAGE BREAK: page $pageNum (manual paper change required) ---")
                sb.appendLine("M400")
                sb.appendLine("G28 X Y")
                sb.appendLine("M400")
                sb.appendLine("G4 P3000 ; 3-second wait (advanced combined mode only)")
            }

            sb.appendLine("; Page $pageNum (${fmt(page.widthMm)}x${fmt(page.heightMm)} mm)")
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
                    if (!mp.x.isFinite() || !mp.y.isFinite()) {
                        errors.add("Non-finite coordinate detected on page $pageNum.")
                        continue
                    }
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
        sb.appendLine("; End of job")

        if (emittedStrokes > 0 && minX.isFinite() && minY.isFinite()) {
            if (minX < cfg.usableMinXMm - 0.01 || maxX > cfg.usableMaxXMm + 0.01 ||
                minY < cfg.usableMinYMm - 0.01 || maxY > cfg.usableMaxYMm + 0.01
            ) {
                val pLabel = if (isSinglePage) "Page $displayPageNumber" else "Document"
                errors.add(
                    "$pLabel Check 4 failed: Transformed nozzle travel X[${fmt(minX)}, ${fmt(maxX)}] Y[${fmt(minY)}, ${fmt(maxY)}] " +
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

    private fun fmt(v: Double): String = String.format(Locale.US, "%.2f", v)
}

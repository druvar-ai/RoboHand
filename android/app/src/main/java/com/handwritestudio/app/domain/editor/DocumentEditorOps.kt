package com.handwritestudio.app.domain.editor

import com.handwritestudio.app.domain.engine.SynthesizedPage
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.gcode.VectorStroke
import kotlin.math.max
import kotlin.math.min

/**
 * Pure Kotlin authoritative document geometry editing operations.
 * Operates directly on `SynthesizedPage` / `VectorStroke` without regenerating handwriting.
 */
object DocumentEditorOps {

    data class StrokeBounds(val minX: Double, val minY: Double, val maxX: Double, val maxY: Double)

    fun boundsOf(stroke: VectorStroke): StrokeBounds? {
        if (stroke.points.isEmpty()) return null
        var minX = Double.POSITIVE_INFINITY
        var minY = Double.POSITIVE_INFINITY
        var maxX = Double.NEGATIVE_INFINITY
        var maxY = Double.NEGATIVE_INFINITY
        for (p in stroke.points) {
            minX = min(minX, p.x)
            minY = min(minY, p.y)
            maxX = max(maxX, p.x)
            maxY = max(maxY, p.y)
        }
        return StrokeBounds(minX, minY, maxX, maxY)
    }

    fun hitTestWordId(page: SynthesizedPage, xMm: Double, yMm: Double, padMm: Double = 2.0): String? {
        for (s in page.strokes) {
            val b = boundsOf(s) ?: continue
            if (xMm in (b.minX - padMm)..(b.maxX + padMm) && yMm in (b.minY - padMm)..(b.maxY + padMm)) {
                return s.wordId
            }
        }
        return null
    }

    fun hitTestLineId(page: SynthesizedPage, xMm: Double, yMm: Double, padMm: Double = 2.0): String? {
        for (s in page.strokes) {
            val b = boundsOf(s) ?: continue
            if (xMm in (b.minX - padMm)..(b.maxX + padMm) && yMm in (b.minY - padMm)..(b.maxY + padMm)) {
                return s.lineId
            }
        }
        return null
    }

    fun translateSelected(
        page: SynthesizedPage,
        selectedWordIds: Set<String>,
        selectedLineIds: Set<String>,
        dxMm: Double,
        dyMm: Double,
    ): SynthesizedPage {
        if (selectedWordIds.isEmpty() && selectedLineIds.isEmpty()) return page
        val updated = page.strokes.map { s ->
            val match = (s.wordId != null && s.wordId in selectedWordIds) ||
                (s.lineId != null && s.lineId in selectedLineIds)
            if (!match) s
            else s.copy(points = s.points.map { Point2D(it.x + dxMm, it.y + dyMm) })
        }
        return page.copy(strokes = updated)
    }

    fun deleteSelected(
        page: SynthesizedPage,
        selectedWordIds: Set<String>,
        selectedLineIds: Set<String>,
    ): SynthesizedPage {
        if (selectedWordIds.isEmpty() && selectedLineIds.isEmpty()) return page
        val kept = page.strokes.filterNot { s ->
            (s.wordId != null && s.wordId in selectedWordIds) ||
                (s.lineId != null && s.lineId in selectedLineIds)
        }
        return page.copy(strokes = kept)
    }

    fun moveSelectedToPage(
        pages: List<SynthesizedPage>,
        fromIndex: Int,
        toIndex: Int,
        selectedWordIds: Set<String>,
        selectedLineIds: Set<String>,
    ): List<SynthesizedPage> {
        if (fromIndex !in pages.indices || toIndex !in pages.indices || fromIndex == toIndex) return pages
        if (selectedWordIds.isEmpty() && selectedLineIds.isEmpty()) return pages

        val src = pages[fromIndex]
        val moving = mutableListOf<VectorStroke>()
        val remaining = mutableListOf<VectorStroke>()
        for (s in src.strokes) {
            val match = (s.wordId != null && s.wordId in selectedWordIds) ||
                (s.lineId != null && s.lineId in selectedLineIds)
            if (match) moving.add(s) else remaining.add(s)
        }
        if (moving.isEmpty()) return pages

        return pages.mapIndexed { idx, pg ->
            when (idx) {
                fromIndex -> pg.copy(strokes = remaining)
                toIndex -> pg.copy(strokes = pg.strokes + moving)
                else -> pg
            }
        }
    }

    /**
     * Vertical empty-space compaction on a single page: closes vertical gaps larger than
     * `minGapMm` between consecutive horizontal stroke bands while preserving intra-line geometry.
     */
    fun compactVerticalEmptySpace(
        page: SynthesizedPage,
        topMarginMm: Double = 14.0,
        minGapMm: Double = 6.0,
        targetGapMm: Double = 3.5,
    ): SynthesizedPage {
        if (page.strokes.isEmpty()) return page
        // Group strokes into horizontal bands by lineId (or vertical overlap fallback)
        val byLine = LinkedHashMap<String, MutableList<VectorStroke>>()
        for ((i, s) in page.strokes.withIndex()) {
            val key = s.lineId ?: "auto_$i"
            byLine.getOrPut(key) { mutableListOf() }.add(s)
        }
        data class Band(val key: String, val minY: Double, val maxY: Double, val strokes: List<VectorStroke>)
        val bands = byLine.entries.mapNotNull { (k, list) ->
            val ys = list.flatMap { st -> st.points.map { it.y } }
            if (ys.isEmpty()) null else Band(k, ys.min(), ys.max(), list)
        }.sortedBy { it.minY }

        if (bands.isEmpty()) return page
        var prevBottom = topMarginMm
        var cumulativeShift = 0.0
        val out = ArrayList<VectorStroke>(page.strokes.size)
        for ((idx, band) in bands.withIndex()) {
            val shiftedMin = band.minY + cumulativeShift
            val gap = shiftedMin - prevBottom
            if (idx == 0 && gap > minGapMm) {
                cumulativeShift -= (gap - 0.0)
            } else if (idx > 0 && gap > minGapMm) {
                cumulativeShift -= max(0.0, gap - targetGapMm)
            }
            for (st in band.strokes) {
                out.add(st.copy(points = st.points.map { Point2D(it.x, it.y + cumulativeShift) }))
            }
            prevBottom = band.maxY + cumulativeShift
        }
        return page.copy(strokes = out)
    }
}

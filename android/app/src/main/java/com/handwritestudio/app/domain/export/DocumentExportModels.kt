package com.handwritestudio.app.domain.export

import com.handwritestudio.app.domain.engine.SynthesizedPage

/**
 * Authoritative shared document representation consumed independently by both
 * Phase 3 Vector PDF export (android.graphics.pdf.PdfDocument) and G-Code export.
 */
data class FinalHandwrittenDocument(
    val title: String,
    val textRevision: Int,
    val pages: List<SynthesizedPage>,
    val omitSecondaryStrokes: Boolean,
    val wordCount: Int,
) {
    val totalStrokeCount: Int get() = pages.sumOf { it.strokes.size }
    val totalPointCount: Int get() = pages.sumOf { pg -> pg.strokes.sumOf { it.points.size } }
}

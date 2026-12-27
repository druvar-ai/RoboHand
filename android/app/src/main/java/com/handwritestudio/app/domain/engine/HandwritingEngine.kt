package com.handwritestudio.app.domain.engine

import com.handwritestudio.app.domain.gcode.VectorStroke

/**
 * Contract for offline-only handwriting synthesis engines on Android.
 */
data class SynthesisRequest(
    val text: String,
    val pageWidthMm: Double = 148.0,
    val pageHeightMm: Double = 210.0,
    val marginLeftMm: Double = 0.0,
    val marginRightMm: Double = 12.0,
    val marginTopMm: Double = 14.0,
    val marginBottomMm: Double = 14.0,
    val writingSizeMm: Double = 5.8,
    val lineSpacingMm: Double = 10.0,
    val charSpacingFactor: Double = 1.0,
    val wordSpacingFactor: Double = 1.0,
    val slantDeg: Double = 0.0,
    val baselineVariationMm: Double = 0.18,
    val strokeVariationMm: Double = 0.0,
    val humanization: Double = 0.2,
    val omitSecondaryStrokes: Boolean = true,
    val continuousWordPaths: Boolean = true,
    val customGlyphs: Map<Char, GlyphTemplate> = emptyMap(),
    val seed: Int = 42,
)

data class SynthesizedPage(
    val pageIndex: Int,
    val widthMm: Double,
    val heightMm: Double,
    val strokes: List<VectorStroke>,
)

interface HandwritingEngine {
    val engineId: String
    val isReadyOffline: Boolean
    suspend fun synthesize(request: SynthesisRequest): Result<List<SynthesizedPage>>
}

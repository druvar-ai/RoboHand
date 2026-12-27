package com.handwritestudio.app.domain.engine

import com.handwritestudio.app.domain.gcode.VectorStroke

/**
 * Contract for offline-only handwriting synthesis engines on Android.
 * Phase 1 defines the interface and parity contract without substituting fake fonts.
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
    val omitSecondaryStrokes: Boolean = true,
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

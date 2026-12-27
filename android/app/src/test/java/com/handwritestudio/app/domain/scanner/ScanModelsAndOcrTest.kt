package com.handwritestudio.app.domain.scanner

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ScanModelsAndOcrTest {

    @Test
    fun cropQuad_validatesConvexAndRejectsSelfIntersecting() {
        assertTrue(ScanCropQuad.FULL.isValidConvex())
        assertTrue(ScanCropQuad.FULL.isFullImage())

        val tilted = ScanCropQuad(
            tl = NormalizedPoint(0.1f, 0.12f),
            tr = NormalizedPoint(0.88f, 0.08f),
            br = NormalizedPoint(0.92f, 0.9f),
            bl = NormalizedPoint(0.08f, 0.88f),
        )
        assertTrue(tilted.isValidConvex())
        assertFalse(tilted.isFullImage())

        // Bowtie / self-intersecting quad must be rejected
        val bowtie = ScanCropQuad(
            tl = NormalizedPoint(0.1f, 0.1f),
            tr = NormalizedPoint(0.9f, 0.9f),
            br = NormalizedPoint(0.9f, 0.1f),
            bl = NormalizedPoint(0.1f, 0.9f),
        )
        assertFalse(bowtie.isValidConvex())

        // Round-trip compact serialization
        val parsed = ScanCropQuad.fromCompact(tilted.toJsonCompact())
        assertEquals(tilted.tl.x, parsed.tl.x, 1e-4f)
        assertEquals(tilted.br.y, parsed.br.y, 1e-4f)
    }

    @Test
    fun ocrMetrics_computesCerWerAndUnsupportedChars() {
        assertEquals(0.0, OcrMetrics.characterErrorRate("Hello world", "Hello world"), 1e-6)
        assertEquals(0.0, OcrMetrics.wordErrorRate("Hello world", "Hello world"), 1e-6)
        assertTrue(OcrMetrics.characterErrorRate("cat", "cut") in 0.3..0.35)
        assertEquals(0.5, OcrMetrics.wordErrorRate("hello world", "hello there"), 1e-6)

        val supported = ('a'..'z').toSet() + ('A'..'Z').toSet()
        val unsupported = OcrMetrics.findUnsupportedHandwritingChars("Hello αβ!", supported)
        assertEquals(listOf('!', 'α', 'β'), unsupported)
    }
}

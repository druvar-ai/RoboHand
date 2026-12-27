package com.handwritestudio.app.domain.import

import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.ByteArrayInputStream

class DocumentImporterTest {

    @Test
    fun extractPlainText_normalizesLineEndings() {
        val raw = "\uFEFFLine 1\r\nLine 2\rLine 3".toByteArray(Charsets.UTF_8)
        assertEquals("Line 1\nLine 2\nLine 3", DocumentImporter.extractPlainText(raw))
    }

    @Test(expected = IllegalArgumentException::class)
    fun extractPlainText_rejectsEmpty() {
        DocumentImporter.extractPlainText("   \r\n ".toByteArray(Charsets.UTF_8))
    }

    @Test(expected = IllegalArgumentException::class)
    fun extractPdfText_rejectsScannedPdfWithoutEmbeddedText() {
        val fakePdf = "%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF".toByteArray(Charsets.ISO_8859_1)
        DocumentImporter.extractPdfText(fakePdf)
    }

    @Test(expected = IllegalArgumentException::class)
    fun readBoundedBytes_rejectsOversizedInput() {
        val data = ByteArray(1024)
        DocumentImporter.readBoundedBytes(ByteArrayInputStream(data), maxBytes = 100)
    }
}

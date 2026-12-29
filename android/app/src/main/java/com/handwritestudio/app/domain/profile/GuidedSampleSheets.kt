package com.handwritestudio.app.domain.profile

import android.graphics.Color
import android.graphics.Paint
import android.graphics.pdf.PdfDocument
import java.io.OutputStream

/**
 * Guided handwriting sample reference content and printable PDF sample sheet generator.
 */
object GuidedSampleSheets {
    val UPPERCASE_LINE = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    val LOWERCASE_LINE = "abcdefghijklmnopqrstuvwxyz"
    val DIGITS_LINE = "0123456789"
    val PUNCTUATION_LINE = ".,!?;:'\"()-+=/%"
    val SAMPLE_SENTENCES = listOf(
        "The quick brown fox jumps over the lazy dog.",
        "My handwriting is unique and changes naturally as I write.",
        "Artificial intelligence and machine learning are important technologies.",
    )

    val FULL_GUIDED_TEXT: String =
        "$UPPERCASE_LINE\n$LOWERCASE_LINE\n$DIGITS_LINE\n${SAMPLE_SENTENCES.joinToString("\n")}"

    /**
     * Generates a printable A4 PDF sample sheet with crisp reference lines and writing rows.
     */
    fun exportPrintableSheetPdf(outputStream: OutputStream) {
        val pdf = PdfDocument()
        try {
            val info = PdfDocument.PageInfo.Builder(595, 842, 1).create() // A4 @ 72 pt/in
            val page = pdf.startPage(info)
            val canvas = page.canvas
            canvas.drawColor(Color.WHITE)

            val titlePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                color = Color.BLACK; textSize = 16f; isFakeBoldText = true
            }
            val labelPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                color = Color.rgb(60, 60, 60); textSize = 11f
            }
            val guideLinePaint = Paint().apply {
                color = Color.rgb(185, 205, 230); strokeWidth = 0.8f
            }
            val boxPaint = Paint().apply {
                color = Color.rgb(210, 210, 210); style = Paint.Style.STROKE; strokeWidth = 0.8f
            }

            canvas.drawText("RoboHand / HandWrite Studio — Personal Handwriting Sample Sheet", 42f, 48f, titlePaint)
            canvas.drawText("Write naturally using blue or black ink on a flat surface, then photograph cleanly.", 42f, 68f, labelPaint)

            var y = 106f
            val sections = listOf(
                "Uppercase" to UPPERCASE_LINE,
                "Lowercase" to LOWERCASE_LINE,
                "Digits" to DIGITS_LINE,
                "Punctuation" to PUNCTUATION_LINE,
                "Sentence 1" to SAMPLE_SENTENCES[0],
                "Sentence 2" to SAMPLE_SENTENCES[1],
                "Sentence 3" to SAMPLE_SENTENCES[2],
            )
            for ((title, ref) in sections) {
                canvas.drawText("$title:  $ref", 42f, y, labelPaint)
                y += 12f
                canvas.drawRect(42f, y, 553f, y + 48f, boxPaint)
                canvas.drawLine(42f, y + 36f, 553f, y + 36f, guideLinePaint)
                y += 74f
            }
            pdf.finishPage(page)
            pdf.writeTo(outputStream)
        } finally {
            pdf.close()
        }
    }
}

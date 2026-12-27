package com.handwritestudio.app.domain.export

import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.pdf.PdfDocument
import com.handwritestudio.app.domain.model.PageConfig
import java.io.OutputStream
import kotlin.math.roundToInt

/**
 * Native Android vector PDF exporter using `android.graphics.pdf.PdfDocument`.
 * Renders canonical mm coordinates to physical PDF points (1 in = 25.4 mm = 72 pt)
 * on pure white paper regardless of dark mode.
 */
object VectorPdfExporter {
    private const val MM_TO_PT = 72.0 / 25.4

    fun exportToStream(
        doc: FinalHandwrittenDocument,
        pageConfig: PageConfig,
        outputStream: OutputStream,
    ) {
        val pdf = PdfDocument()
        try {
            val inkPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                color = Color.rgb(26, 35, 126)
                style = Paint.Style.STROKE
                strokeWidth = 1.0f
                strokeCap = Paint.Cap.ROUND
                strokeJoin = Paint.Join.ROUND
            }
            val rulePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                color = Color.rgb(208, 220, 235)
                style = Paint.Style.STROKE
                strokeWidth = 0.6f
            }

            for ((idx, pg) in doc.pages.withIndex()) {
                val widthPt = (pg.widthMm * MM_TO_PT).roundToInt().coerceAtLeast(72)
                val heightPt = (pg.heightMm * MM_TO_PT).roundToInt().coerceAtLeast(72)
                val info = PdfDocument.PageInfo.Builder(widthPt, heightPt, idx + 1).create()
                val pdfPage = pdf.startPage(info)
                val canvas = pdfPage.canvas
                canvas.drawColor(Color.WHITE)

                val sx = MM_TO_PT.toFloat()
                val sy = MM_TO_PT.toFloat()

                if (pageConfig.paperType == "ruled") {
                    val stepMm = pageConfig.effectiveLineSpacingMm().coerceAtLeast(3.0)
                    var yMm = pageConfig.marginTopMm
                    while (yMm < pg.heightMm - pageConfig.marginBottomMm) {
                        val yPt = (yMm * sy)
                        canvas.drawLine(0f, yPt.toFloat(), widthPt.toFloat(), yPt.toFloat(), rulePaint)
                        yMm += stepMm
                    }
                }

                for (st in pg.strokes) {
                    if (st.points.size < 2) continue
                    val path = Path().apply {
                        val p0 = st.points.first()
                        moveTo(p0.x.toFloat() * sx, p0.y.toFloat() * sy)
                        for (i in 1 until st.points.size) {
                            val p = st.points[i]
                            lineTo(p.x.toFloat() * sx, p.y.toFloat() * sy)
                        }
                    }
                    canvas.drawPath(path, inkPaint)
                }
                pdf.finishPage(pdfPage)
            }
            pdf.writeTo(outputStream)
        } finally {
            pdf.close()
        }
    }
}

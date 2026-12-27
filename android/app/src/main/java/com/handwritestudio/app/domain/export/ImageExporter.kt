package com.handwritestudio.app.domain.export

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import com.handwritestudio.app.domain.engine.SynthesizedPage
import com.handwritestudio.app.domain.model.PageConfig
import java.io.OutputStream
import kotlin.math.roundToInt

/**
 * Offline PNG/JPEG page renderer for Android.
 * Renders one page at a time onto pure white paper (bounded max dimension to avoid OOM).
 */
object ImageExporter {

    private const val MAX_DIM_PX = 2480

    fun exportPage(
        page: SynthesizedPage,
        pageConfig: PageConfig,
        outputStream: OutputStream,
        format: Bitmap.CompressFormat = Bitmap.CompressFormat.PNG,
        dpi: Int = 150,
        includeRules: Boolean = true,
        quality: Int = 92,
    ) {
        val rawW = (page.widthMm / 25.4 * dpi).roundToInt().coerceAtLeast(300)
        val rawH = (page.heightMm / 25.4 * dpi).roundToInt().coerceAtLeast(300)
        val clampScale = minOf(1.0, MAX_DIM_PX.toDouble() / maxOf(rawW, rawH))
        val wPx = (rawW * clampScale).roundToInt().coerceAtLeast(1)
        val hPx = (rawH * clampScale).roundToInt().coerceAtLeast(1)

        val bmp = Bitmap.createBitmap(wPx, hPx, Bitmap.Config.ARGB_8888)
        try {
            val canvas = Canvas(bmp)
            canvas.drawColor(Color.WHITE)

            val sx = wPx.toFloat() / page.widthMm.toFloat()
            val sy = hPx.toFloat() / page.heightMm.toFloat()

            if (includeRules && pageConfig.paperType == "ruled") {
                val rulePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                    color = Color.rgb(208, 220, 235)
                    strokeWidth = (sx * 0.18f).coerceAtLeast(1f)
                }
                val stepMm = pageConfig.effectiveLineSpacingMm().coerceAtLeast(3.0)
                var yMm = pageConfig.marginTopMm
                while (yMm < page.heightMm - pageConfig.marginBottomMm) {
                    canvas.drawLine(0f, yMm.toFloat() * sy, wPx.toFloat(), yMm.toFloat() * sy, rulePaint)
                    yMm += stepMm
                }
            }

            val inkPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                color = Color.rgb(26, 35, 126)
                style = Paint.Style.STROKE
                strokeWidth = (sx * 0.35f).coerceIn(1.2f, 6f)
                strokeCap = Paint.Cap.ROUND
                strokeJoin = Paint.Join.ROUND
            }

            for (st in page.strokes) {
                if (st.points.size < 2) continue
                val path = Path().apply {
                    moveTo(st.points.first().x.toFloat() * sx, st.points.first().y.toFloat() * sy)
                    for (i in 1 until st.points.size) {
                        lineTo(st.points[i].x.toFloat() * sx, st.points[i].y.toFloat() * sy)
                    }
                }
                canvas.drawPath(path, inkPaint)
            }
            bmp.compress(format, quality.coerceIn(50, 100), outputStream)
        } finally {
            bmp.recycle()
        }
    }
}

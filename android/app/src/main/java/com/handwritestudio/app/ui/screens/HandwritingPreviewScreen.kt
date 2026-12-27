package com.handwritestudio.app.ui.screens

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.unit.dp
import com.handwritestudio.app.ui.viewmodel.MainViewModel

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HandwritingPreviewScreen(
    viewModel: MainViewModel,
    onBack: () -> Unit,
) {
    val pages by viewModel.generatedPages.collectAsState()
    val pageIdx by viewModel.selectedPageIndex.collectAsState()
    val cfg by viewModel.pageConfig.collectAsState()
    val isGenerating by viewModel.isGenerating.collectAsState()
    val selectedWordId by viewModel.selectedWordId.collectAsState()

    var scale by remember { mutableFloatStateOf(1f) }
    var offset by remember { mutableStateOf(Offset.Zero) }

    LaunchedEffect(Unit) {
        if (pages.isEmpty()) {
            viewModel.generateHandwritingNow()
        }
    }

    val currentPage = pages.getOrNull(pageIdx)
    val aspect = if (currentPage != null && currentPage.heightMm > 0) {
        (currentPage.widthMm / currentPage.heightMm).toFloat().coerceIn(0.4f, 2.5f)
    } else {
        (cfg.effectiveWidthMm() / cfg.effectiveHeightMm()).toFloat().coerceIn(0.4f, 2.5f)
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    val label = if (pages.isEmpty()) "Preview" else "Preview (${pageIdx + 1}/${pages.size})"
                    Text(label)
                },
                navigationIcon = { TextButton(onClick = onBack) { Text("Back") } },
                actions = {
                    TextButton(onClick = {
                        scale = 1f
                        offset = Offset.Zero
                    }) { Text("Reset Zoom") }
                },
            )
        },
    ) { inner ->
        Column(
            modifier = Modifier.fillMaxSize().padding(inner).padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f)
                    .background(Color(0xFF181A1F))
                    .clipToBounds()
                    .pointerInput(Unit) {
                        detectTransformGestures { _, pan, zoom, _ ->
                            val newScale = (scale * zoom).coerceIn(0.8f, 5f)
                            scale = newScale
                            offset += pan
                        }
                    },
                contentAlignment = Alignment.Center,
            ) {
                if (isGenerating && currentPage == null) {
                    CircularProgressIndicator()
                } else if (currentPage != null) {
                    // Always render physical paper on white surface even in dark mode
                    Canvas(
                        modifier = Modifier
                            .fillMaxWidth(0.92f)
                            .aspectRatio(aspect)
                            .graphicsLayer(
                                scaleX = scale,
                                scaleY = scale,
                                translationX = offset.x,
                                translationY = offset.y,
                            )
                            .background(Color.White),
                    ) {
                        val sx = size.width / currentPage.widthMm.toFloat()
                        val sy = size.height / currentPage.heightMm.toFloat()

                        if (cfg.paperType == "ruled") {
                            val stepMm = cfg.effectiveLineSpacingMm().toFloat().coerceAtLeast(3f)
                            var yMm = cfg.marginTopMm.toFloat()
                            while (yMm < currentPage.heightMm.toFloat() - cfg.marginBottomMm.toFloat()) {
                                val yPx = yMm * sy
                                drawLine(
                                    color = Color(0xFFD0DCEB),
                                    start = Offset(0f, yPx),
                                    end = Offset(size.width, yPx),
                                    strokeWidth = 1f,
                                )
                                yMm += stepMm
                            }
                        }

                        val inkStroke = Stroke(
                            width = (1.35f * (sx / 3.5f).coerceIn(0.6f, 2.2f)),
                            cap = StrokeCap.Round,
                            join = StrokeJoin.Round,
                        )
                        for (st in currentPage.strokes) {
                            if (st.points.size < 2) continue
                            val path = Path().apply {
                                val p0 = st.points.first()
                                moveTo(p0.x.toFloat() * sx, p0.y.toFloat() * sy)
                                for (i in 1 until st.points.size) {
                                    val p = st.points[i]
                                    lineTo(p.x.toFloat() * sx, p.y.toFloat() * sy)
                                }
                            }
                            val color = if (selectedWordId != null && st.wordId == selectedWordId) {
                                Color(0xFFD32F2F)
                            } else {
                                Color(0xFF1A237E)
                            }
                            drawPath(path = path, color = color, style = inkStroke)
                        }
                    }
                } else {
                    Text("No handwriting generated yet.", color = Color.LightGray)
                }
            }

            if (currentPage != null) {
                val uniqueWords = currentPage.strokes.mapNotNull { it.wordId }.distinct().size
                Text(
                    "Engine: ${viewModel.engineId}  |  Strokes: ${currentPage.strokes.size}  |  Words: $uniqueWords",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedButton(
                    onClick = { viewModel.selectPageIndex(pageIdx - 1) },
                    enabled = pageIdx > 0,
                    modifier = Modifier.weight(1f),
                ) { Text("Prev Page") }

                Button(
                    onClick = { viewModel.generateHandwritingNow() },
                    modifier = Modifier.weight(1f),
                ) { Text(if (isGenerating) "Generating..." else "Regenerate") }

                OutlinedButton(
                    onClick = { viewModel.selectPageIndex(pageIdx + 1) },
                    enabled = pageIdx < pages.lastIndex,
                    modifier = Modifier.weight(1f),
                ) { Text("Next Page") }
            }
            Spacer(Modifier.height(2.dp))
        }
    }
}

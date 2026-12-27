package com.handwritestudio.app.ui.screens

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.horizontalScroll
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
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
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
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import com.handwritestudio.app.domain.editor.DocumentEditorOps
import com.handwritestudio.app.ui.viewmodel.MainViewModel

private enum class PreviewTool { PAN, WORD, LINE }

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
    val selectedWordIds by viewModel.selectedWordIds.collectAsState()
    val selectedLineIds by viewModel.selectedLineIds.collectAsState()
    val canUndo by viewModel.canUndoGeometry.collectAsState()
    val canRedo by viewModel.canRedoGeometry.collectAsState()

    var tool by remember { mutableStateOf(PreviewTool.PAN) }
    var multiSelect by remember { mutableStateOf(false) }
    var scale by remember { mutableFloatStateOf(1f) }
    var offset by remember { mutableStateOf(Offset.Zero) }
    var canvasPx by remember { mutableStateOf(IntSize(1, 1)) }

    LaunchedEffect(Unit) {
        if (pages.isEmpty()) viewModel.generateHandwritingNow()
    }

    val currentPage = pages.getOrNull(pageIdx)
    val aspect = if (currentPage != null && currentPage.heightMm > 0) {
        (currentPage.widthMm / currentPage.heightMm).toFloat().coerceIn(0.4f, 2.5f)
    } else {
        (cfg.effectiveWidthMm() / cfg.effectiveHeightMm()).toFloat().coerceIn(0.4f, 2.5f)
    }
    val hasSelection = selectedWordIds.isNotEmpty() || selectedLineIds.isNotEmpty()

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Text(if (pages.isEmpty()) "Preview" else "Preview (${pageIdx + 1}/${pages.size})")
                },
                navigationIcon = { TextButton(onClick = onBack) { Text("Back") } },
                actions = {
                    TextButton(onClick = { viewModel.undoGeometry() }, enabled = canUndo) { Text("Undo") }
                    TextButton(onClick = { viewModel.redoGeometry() }, enabled = canRedo) { Text("Redo") }
                    TextButton(onClick = { scale = 1f; offset = Offset.Zero }) { Text("Reset") }
                },
            )
        },
    ) { inner ->
        Column(
            modifier = Modifier.fillMaxSize().padding(inner).padding(10.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            // Tool & selection strip
            Row(
                modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                FilterChip(selected = tool == PreviewTool.PAN, onClick = { tool = PreviewTool.PAN }, label = { Text("Pan/Zoom") })
                FilterChip(selected = tool == PreviewTool.WORD, onClick = { tool = PreviewTool.WORD }, label = { Text("Select Word") })
                FilterChip(selected = tool == PreviewTool.LINE, onClick = { tool = PreviewTool.LINE }, label = { Text("Select Line") })
                FilterChip(selected = multiSelect, onClick = { multiSelect = !multiSelect }, label = { Text("Multi") })
                if (hasSelection) {
                    TextButton(onClick = { viewModel.clearSelection() }) { Text("Clear (${selectedWordIds.size + selectedLineIds.size})") }
                }
            }

            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f)
                    .background(Color(0xFF181A1F))
                    .clipToBounds()
                    .then(
                        if (tool == PreviewTool.PAN) {
                            Modifier.pointerInput(Unit) {
                                detectTransformGestures { _, pan, zoom, _ ->
                                    scale = (scale * zoom).coerceIn(0.8f, 5f)
                                    offset += pan
                                }
                            }
                        } else Modifier
                    ),
                contentAlignment = Alignment.Center,
            ) {
                if (isGenerating && currentPage == null) {
                    CircularProgressIndicator()
                } else if (currentPage != null) {
                    Canvas(
                        modifier = Modifier
                            .fillMaxWidth(0.92f)
                            .aspectRatio(aspect)
                            .onSizeChanged { canvasPx = it }
                            .graphicsLayer(
                                scaleX = scale,
                                scaleY = scale,
                                translationX = offset.x,
                                translationY = offset.y,
                            )
                            .background(Color.White)
                            .then(
                                if (tool != PreviewTool.PAN) {
                                    Modifier
                                        .pointerInput(currentPage, tool, multiSelect, canvasPx) {
                                            detectTapGestures { tap ->
                                                val xMm = (tap.x / canvasPx.width.coerceAtLeast(1)) * currentPage.widthMm
                                                val yMm = (tap.y / canvasPx.height.coerceAtLeast(1)) * currentPage.heightMm
                                                if (tool == PreviewTool.WORD) {
                                                    val wid = DocumentEditorOps.hitTestWordId(currentPage, xMm, yMm)
                                                    if (wid != null) viewModel.toggleWordSelection(wid, multiSelect)
                                                    else if (!multiSelect) viewModel.clearSelection()
                                                } else {
                                                    val lid = DocumentEditorOps.hitTestLineId(currentPage, xMm, yMm)
                                                    if (lid != null) viewModel.toggleLineSelection(lid, multiSelect)
                                                    else if (!multiSelect) viewModel.clearSelection()
                                                }
                                            }
                                        }
                                        .pointerInput(currentPage, canvasPx) {
                                            detectDragGestures(
                                                onDragStart = { viewModel.beginDragSnapshot() },
                                                onDrag = { change, dragAmount ->
                                                    change.consume()
                                                    val dxMm = (dragAmount.x / canvasPx.width.coerceAtLeast(1)) * currentPage.widthMm
                                                    val dyMm = (dragAmount.y / canvasPx.height.coerceAtLeast(1)) * currentPage.heightMm
                                                    viewModel.dragSelectedBy(dxMm, dyMm)
                                                },
                                            )
                                        }
                                } else Modifier
                            ),
                    ) {
                        val sx = size.width / currentPage.widthMm.toFloat()
                        val sy = size.height / currentPage.heightMm.toFloat()

                        if (cfg.paperType == "ruled") {
                            val stepMm = cfg.effectiveLineSpacingMm().toFloat().coerceAtLeast(3f)
                            var yMm = cfg.marginTopMm.toFloat()
                            while (yMm < currentPage.heightMm.toFloat() - cfg.marginBottomMm.toFloat()) {
                                drawLine(
                                    color = Color(0xFFD0DCEB),
                                    start = Offset(0f, yMm * sy),
                                    end = Offset(size.width, yMm * sy),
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
                            val isSelected = (st.wordId != null && st.wordId in selectedWordIds) ||
                                (st.lineId != null && st.lineId in selectedLineIds)
                            val color = if (isSelected) Color(0xFFD32F2F) else Color(0xFF1A237E)
                            drawPath(path = path, color = color, style = inkStroke)
                        }
                    }
                } else {
                    Text("No handwriting generated yet.", color = Color.LightGray)
                }
            }

            // Editing actions strip
            Row(
                modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                OutlinedButton(onClick = { viewModel.deleteSelected() }, enabled = hasSelection) { Text("Delete") }
                OutlinedButton(onClick = { viewModel.moveSelectedToPage(-1) }, enabled = hasSelection && pageIdx > 0) { Text("To Prev Page") }
                OutlinedButton(onClick = { viewModel.moveSelectedToPage(1) }, enabled = hasSelection && pageIdx < pages.lastIndex) { Text("To Next Page") }
                OutlinedButton(onClick = { viewModel.compactCurrentPageEmptySpace() }, enabled = currentPage != null) { Text("Remove Empty Space") }
            }

            if (currentPage != null) {
                val uniqueWords = currentPage.strokes.mapNotNull { it.wordId }.distinct().size
                Text(
                    "Engine: ${viewModel.engineId}  |  Strokes: ${currentPage.strokes.size}  |  Words: $uniqueWords",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }

            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(
                    onClick = { viewModel.selectPageIndex(pageIdx - 1) },
                    enabled = pageIdx > 0,
                    modifier = Modifier.weight(1f),
                ) { Text("Prev Page") }

                Button(
                    onClick = { viewModel.generateHandwritingNow(forceOverwriteManualEdits = true) },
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

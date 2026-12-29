package com.handwritestudio.app.ui.screens

import android.Manifest
import android.content.pm.PackageManager
import android.graphics.BitmapFactory
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageCapture
import androidx.camera.core.ImageCaptureException
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import android.util.Size
import java.util.concurrent.Executors
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import com.handwritestudio.app.domain.scanner.NormalizedPoint
import com.handwritestudio.app.domain.scanner.ScanCropQuad
import com.handwritestudio.app.domain.scanner.ScanFilter
import com.handwritestudio.app.domain.scanner.ScannedPdfPageSize
import com.handwritestudio.app.domain.scanner.ScannedPdfQuality
import com.handwritestudio.app.ui.viewmodel.MainViewModel
import com.handwritestudio.app.ui.viewmodel.ScannerUiMode
import com.handwritestudio.app.ui.viewmodel.ScannerViewModel
import java.io.File
import kotlin.math.hypot

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ScannerScreen(
    scannerVm: ScannerViewModel,
    mainVm: MainViewModel,
    onBack: () -> Unit,
    onOpenTextEditor: () -> Unit,
) {
    val context = LocalContext.current
    val pages by scannerVm.pages.collectAsState()
    val selIdx by scannerVm.selectedPageIdx.collectAsState()
    val uiMode by scannerVm.uiMode.collectAsState()
    val isBusy by scannerVm.isBusy.collectAsState()
    val progressText by scannerVm.progressText.collectAsState()
    val status by scannerVm.statusMessage.collectAsState()
    val pdfSize by scannerVm.pdfPageSize.collectAsState()
    val pdfQuality by scannerVm.pdfQuality.collectAsState()

    var showDeleteConfirm by remember { mutableStateOf(false) }
    var showReplaceDialog by remember { mutableStateOf(false) }
    var hasCameraPerm by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED
        )
    }

    val permLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission()
    ) { granted ->
        hasCameraPerm = granted
        if (granted) scannerVm.setMode(ScannerUiMode.CAMERA)
    }

    val galleryLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.PickMultipleVisualMedia(maxItems = 50)
    ) { uris ->
        if (uris.isNotEmpty()) scannerVm.addGalleryUris(context, uris)
    }

    val savePdfLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.CreateDocument("application/pdf")
    ) { uri ->
        if (uri != null) scannerVm.saveScannedPdf(context, uri)
    }

    if (showDeleteConfirm) {
        AlertDialog(
            onDismissRequest = { showDeleteConfirm = false },
            title = { Text("Delete Page ${selIdx + 1}?") },
            text = { Text("This removes the scanned page from your session.") },
            confirmButton = {
                Button(onClick = { showDeleteConfirm = false; scannerVm.deleteSelectedPage() }) { Text("Delete") }
            },
            dismissButton = { TextButton(onClick = { showDeleteConfirm = false }) { Text("Cancel") } },
        )
    }

    if (showReplaceDialog) {
        AlertDialog(
            onDismissRequest = { showReplaceDialog = false },
            title = { Text("Send OCR Text to Editor") },
            text = { Text("Replace existing document text or append recognized pages?") },
            confirmButton = {
                Button(onClick = {
                    showReplaceDialog = false
                    mainVm.importPlainText("scanned_ocr.txt", scannerVm.combinedOcrText())
                    onOpenTextEditor()
                }) { Text("Replace") }
            },
            dismissButton = {
                OutlinedButton(onClick = {
                    showReplaceDialog = false
                    val existing = mainVm.editorText.value.trimEnd()
                    val combined = if (existing.isEmpty()) scannerVm.combinedOcrText()
                    else "$existing\n\u000C\n${scannerVm.combinedOcrText()}"
                    mainVm.importPlainText("scanned_ocr.txt", combined)
                    onOpenTextEditor()
                }) { Text("Append") }
            },
        )
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Scan & Create PDF (${pages.size})") },
                navigationIcon = {
                    TextButton(onClick = {
                        if (uiMode == ScannerUiMode.REVIEW) onBack()
                        else scannerVm.setMode(ScannerUiMode.REVIEW)
                    }) { Text(if (uiMode == ScannerUiMode.REVIEW) "Back" else "Done") }
                },
            )
        },
    ) { inner ->
        Column(modifier = Modifier.fillMaxSize().padding(inner)) {
            if (isBusy) {
                Row(
                    Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surfaceVariant).padding(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
                    Text(progressText.ifBlank { "Processing..." }, style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
                    if (uiMode == ScannerUiMode.OCR_REVIEW) {
                        TextButton(onClick = { scannerVm.cancelOcr() }) { Text("Cancel") }
                    }
                }
            }

            when (uiMode) {
                ScannerUiMode.CAMERA -> {
                    CameraCaptureView(
                        pageCount = pages.size,
                        hasPermission = hasCameraPerm,
                        onRequestPermission = { permLauncher.launch(Manifest.permission.CAMERA) },
                        onCaptured = { file -> scannerVm.addCapturedPhoto(file) },
                        onOpenGallery = {
                            galleryLauncher.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))
                        },
                        onReview = { scannerVm.setMode(ScannerUiMode.REVIEW) },
                    )
                }

                ScannerUiMode.CROP -> {
                    val cur = pages.getOrNull(selIdx)
                    if (cur != null) {
                        CropEditorView(
                            imagePath = cur.originalPath,
                            initialQuad = cur.cropQuad,
                            onAutoDetect = { scannerVm.autoDetectCropForSelected() },
                            onApply = { q -> scannerVm.applyCrop(q) },
                            onCancel = { scannerVm.setMode(ScannerUiMode.REVIEW) },
                        )
                    } else scannerVm.setMode(ScannerUiMode.REVIEW)
                }

                ScannerUiMode.OCR_REVIEW -> {
                    val cur = pages.getOrNull(selIdx)
                    Column(
                        modifier = Modifier.fillMaxSize().padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(
                            status,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        if (pages.isNotEmpty()) {
                            LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                itemsIndexed(pages) { i, pg ->
                                    FilterChip(
                                        selected = i == selIdx,
                                        onClick = { scannerVm.selectPage(i) },
                                        label = { Text("P${i + 1} (${pg.ocrStatus})") },
                                    )
                                }
                            }
                        }
                        if (cur != null) {
                            OutlinedTextField(
                                value = cur.ocrText,
                                onValueChange = { scannerVm.updateCurrentPageOcrText(it) },
                                label = { Text("Recognized text — Page ${selIdx + 1} (editable)") },
                                modifier = Modifier.fillMaxWidth().weight(1f),
                            )
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                OutlinedButton(onClick = { scannerVm.retryOcrCurrentPage(useOriginal = false) }) { Text("Retry") }
                                OutlinedButton(onClick = { scannerVm.retryOcrCurrentPage(useOriginal = true) }) { Text("Retry (Orig)") }
                                Button(
                                    modifier = Modifier.weight(1f),
                                    enabled = scannerVm.combinedOcrText().isNotBlank(),
                                    onClick = { showReplaceDialog = true },
                                ) { Text("To Editor") }
                            }
                        }
                    }
                }

                ScannerUiMode.REVIEW -> {
                    Column(
                        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Text(status, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)

                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Button(
                                modifier = Modifier.weight(1f),
                                onClick = {
                                    if (hasCameraPerm) scannerVm.setMode(ScannerUiMode.CAMERA)
                                    else permLauncher.launch(Manifest.permission.CAMERA)
                                },
                            ) { Text("Camera") }
                            OutlinedButton(
                                modifier = Modifier.weight(1f),
                                onClick = {
                                    galleryLauncher.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))
                                },
                            ) { Text("Gallery Photos") }
                        }

                        val cur = pages.getOrNull(selIdx)
                        if (cur != null) {
                            val bmp = remember(cur.processedPath, cur.rotationDeg, cur.enhancement, cur.cropQuad) {
                                BitmapFactory.decodeFile(cur.processedPath)?.asImageBitmap()
                            }
                            Box(
                                modifier = Modifier.fillMaxWidth().height(260.dp).background(Color(0xFF181A1F)),
                                contentAlignment = Alignment.Center,
                            ) {
                                if (bmp != null) {
                                    Image(
                                        bitmap = bmp,
                                        contentDescription = "Scanned page ${selIdx + 1}",
                                        contentScale = ContentScale.Fit,
                                        modifier = Modifier.fillMaxSize(),
                                    )
                                }
                            }

                            LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                itemsIndexed(pages) { i, pg ->
                                    val thumb = remember(pg.thumbnailPath, pg.rotationDeg, pg.enhancement, pg.cropQuad) {
                                        BitmapFactory.decodeFile(pg.thumbnailPath)?.asImageBitmap()
                                    }
                                    Column(
                                        horizontalAlignment = Alignment.CenterHorizontally,
                                        modifier = Modifier
                                            .width(64.dp)
                                            .background(if (i == selIdx) MaterialTheme.colorScheme.primaryContainer else Color.Transparent)
                                            .clickable { scannerVm.selectPage(i) }
                                            .padding(4.dp),
                                    ) {
                                        if (thumb != null) {
                                            Image(thumb, "Page ${i + 1}", Modifier.size(52.dp, 68.dp), contentScale = ContentScale.Crop)
                                        }
                                        Text("${i + 1}", style = MaterialTheme.typography.labelSmall)
                                    }
                                }
                            }

                            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                OutlinedButton(onClick = { scannerVm.setMode(ScannerUiMode.CROP) }) { Text("Crop") }
                                OutlinedButton(onClick = { scannerVm.rotateSelectedPage(-90) }) { Text("↺ 90°") }
                                OutlinedButton(onClick = { scannerVm.rotateSelectedPage(90) }) { Text("↻ 90°") }
                                OutlinedButton(onClick = { scannerVm.movePage(selIdx, -1) }, enabled = selIdx > 0) { Text("← Move") }
                                OutlinedButton(onClick = { scannerVm.movePage(selIdx, 1) }, enabled = selIdx < pages.lastIndex) { Text("Move →") }
                                TextButton(onClick = { showDeleteConfirm = true }) { Text("Delete", color = MaterialTheme.colorScheme.error) }
                            }

                            Card(Modifier.fillMaxWidth()) {
                                Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                    Text("Enhancement Filter", style = MaterialTheme.typography.labelLarge)
                                    Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                        ScanFilter.entries.forEach { f ->
                                            FilterChip(
                                                selected = cur.enhancement.filter == f,
                                                onClick = { scannerVm.applyEnhancement(cur.enhancement.copy(filter = f)) },
                                                label = { Text(f.displayName) },
                                            )
                                        }
                                    }
                                }
                            }

                            Card(Modifier.fillMaxWidth()) {
                                Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                    Text("Scanned PDF Settings (est. ~${scannerVm.estimatedPdfKb()} KB)", style = MaterialTheme.typography.labelLarge)
                                    Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                        ScannedPdfPageSize.entries.forEach { ps ->
                                            FilterChip(selected = pdfSize == ps, onClick = { scannerVm.setPdfPageSize(ps) }, label = { Text(ps.displayName) })
                                        }
                                    }
                                    Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                        ScannedPdfQuality.entries.forEach { q ->
                                            FilterChip(selected = pdfQuality == q, onClick = { scannerVm.setPdfQuality(q) }, label = { Text(q.displayName) })
                                        }
                                    }
                                }
                            }

                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Button(
                                    modifier = Modifier.weight(1f),
                                    enabled = !isBusy,
                                    onClick = { savePdfLauncher.launch("scanned_document.pdf") },
                                ) { Text("Save PDF") }
                                Button(
                                    modifier = Modifier.weight(1f),
                                    enabled = !isBusy,
                                    onClick = { scannerVm.runDirectOcrAllPages() },
                                ) { Text("Process Directly") }
                            }
                        } else {
                            Card(Modifier.fillMaxWidth()) {
                                Text(
                                    "No pages scanned yet. Tap Camera to photograph pages or Gallery Photos to import existing images.",
                                    modifier = Modifier.padding(16.dp),
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
internal fun CameraCaptureView(
    pageCount: Int,
    hasPermission: Boolean,
    onRequestPermission: () -> Unit,
    onCaptured: (File) -> Unit,
    onOpenGallery: () -> Unit,
    onReview: () -> Unit,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    var flashMode by remember { mutableIntStateOf(ImageCapture.FLASH_MODE_AUTO) }
    var captureInFlight by remember { mutableStateOf(false) }
    var liveQuad by remember { mutableStateOf<ScanCropQuad?>(null) }
    val analysisExecutor = remember { Executors.newSingleThreadExecutor() }
    val imageCapture = remember {
        ImageCapture.Builder().setCaptureMode(ImageCapture.CAPTURE_MODE_MINIMIZE_LATENCY).build()
    }
    DisposableEffect(Unit) {
        onDispose { analysisExecutor.shutdown() }
    }

    if (!hasPermission) {
        Column(
            modifier = Modifier.fillMaxSize().padding(24.dp),
            verticalArrangement = Arrangement.Center,
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Text("Camera permission is needed to photograph documents directly. Gallery import works without camera permission.")
            Spacer(Modifier.height(12.dp))
            Button(onClick = onRequestPermission) { Text("Grant Camera Permission") }
            Spacer(Modifier.height(8.dp))
            OutlinedButton(onClick = onOpenGallery) { Text("Import from Gallery") }
        }
        return
    }

    LaunchedEffect(flashMode) { imageCapture.flashMode = flashMode }

    Column(Modifier.fillMaxSize()) {
        Box(modifier = Modifier.fillMaxWidth().weight(1f)) {
            AndroidView(
                factory = { ctx ->
                    val pv = PreviewView(ctx)
                    val fut = ProcessCameraProvider.getInstance(ctx)
                    fut.addListener({
                        runCatching {
                            val provider = fut.get()
                            val preview = Preview.Builder().build().also { it.setSurfaceProvider(pv.surfaceProvider) }
                            val analysis = ImageAnalysis.Builder()
                                .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                                .setTargetResolution(Size(320, 240))
                                .build()
                                .also { ia ->
                                    var frameCounter = 0
                                    ia.setAnalyzer(analysisExecutor) { proxy ->
                                        try {
                                            frameCounter++
                                            if (frameCounter % 3 == 0) {
                                                val bmp = proxy.toBitmap()
                                                try {
                                                    val (cand, found) = com.handwritestudio.app.domain.scanner.ImageProcessor
                                                        .detectDocumentBoundsFromBitmap(bmp)
                                                    if (found) {
                                                        liveQuad = ScanCropQuad.smoothQuad(liveQuad, cand, alpha = 0.35f)
                                                    } else {
                                                        liveQuad = null
                                                    }
                                                } finally {
                                                    bmp.recycle()
                                                }
                                            }
                                        } catch (_: Throwable) {
                                        } finally {
                                            proxy.close()
                                        }
                                    }
                                }
                            provider.unbindAll()
                            provider.bindToLifecycle(
                                lifecycleOwner,
                                CameraSelector.DEFAULT_BACK_CAMERA,
                                preview,
                                imageCapture,
                                analysis,
                            )
                        }
                    }, ContextCompat.getMainExecutor(ctx))
                    pv
                },
                modifier = Modifier.fillMaxSize(),
            )
            // Live stabilized document boundary overlay (does NOT auto-trigger shutter)
            liveQuad?.let { q ->
                Canvas(Modifier.fillMaxSize()) {
                    val pts = listOf(q.tl, q.tr, q.br, q.bl).map { Offset(it.x * size.width, it.y * size.height) }
                    val path = Path().apply {
                        moveTo(pts[0].x, pts[0].y)
                        for (i in 1..3) lineTo(pts[i].x, pts[i].y)
                        close()
                    }
                    drawPath(path, Color(0xFF4F8CFF), style = Stroke(width = 6f))
                    for (p in pts) drawCircle(Color(0xFF4F8CFF), radius = 10f, center = p)
                }
            }
        }
        Row(
            modifier = Modifier.fillMaxWidth().background(Color(0xFF141416)).padding(12.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            TextButton(onClick = {
                flashMode = when (flashMode) {
                    ImageCapture.FLASH_MODE_OFF -> ImageCapture.FLASH_MODE_AUTO
                    ImageCapture.FLASH_MODE_AUTO -> ImageCapture.FLASH_MODE_ON
                    else -> ImageCapture.FLASH_MODE_OFF
                }
            }) {
                Text(
                    when (flashMode) {
                        ImageCapture.FLASH_MODE_ON -> "Flash: On"
                        ImageCapture.FLASH_MODE_AUTO -> "Flash: Auto"
                        else -> "Flash: Off"
                    }
                )
            }
            Button(
                enabled = !captureInFlight,
                onClick = {
                    captureInFlight = true
                    val outFile = File(context.cacheDir, "cam_${System.currentTimeMillis()}.jpg")
                    imageCapture.takePicture(
                        ImageCapture.OutputFileOptions.Builder(outFile).build(),
                        ContextCompat.getMainExecutor(context),
                        object : ImageCapture.OnImageSavedCallback {
                            override fun onImageSaved(output: ImageCapture.OutputFileResults) {
                                captureInFlight = false
                                onCaptured(outFile)
                            }
                            override fun onError(exc: ImageCaptureException) {
                                captureInFlight = false
                            }
                        },
                    )
                },
            ) { Text("Capture ($pageCount)") }
            TextButton(onClick = onReview) { Text("Review") }
        }
    }
}

@Composable
private fun CropEditorView(
    imagePath: String,
    initialQuad: ScanCropQuad,
    onAutoDetect: () -> ScanCropQuad,
    onApply: (ScanCropQuad) -> Unit,
    onCancel: () -> Unit,
) {
    var quad by remember(initialQuad) { mutableStateOf(initialQuad) }
    var activeCorner by remember { mutableIntStateOf(-1) }
    var boxSize by remember { mutableStateOf(IntSize(1, 1)) }
    val bmp = remember(imagePath) { BitmapFactory.decodeFile(imagePath)?.asImageBitmap() }

    Column(Modifier.fillMaxSize().padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(
            if (quad.isValidConvex()) "Drag the 4 corner handles to align document edges."
            else "Invalid corners — adjust so lines do not cross.",
            style = MaterialTheme.typography.bodySmall,
            color = if (quad.isValidConvex()) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.error,
        )
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .weight(1f)
                .background(Color.Black)
                .onSizeChanged { boxSize = it }
                .pointerInput(Unit) {
                    detectDragGestures(
                        onDragStart = { pos ->
                            val w = boxSize.width.coerceAtLeast(1).toFloat()
                            val h = boxSize.height.coerceAtLeast(1).toFloat()
                            val corners = listOf(quad.tl, quad.tr, quad.br, quad.bl)
                            activeCorner = corners.indices.minByOrNull { i ->
                                hypot((corners[i].x * w - pos.x).toDouble(), (corners[i].y * h - pos.y).toDouble())
                            } ?: -1
                        },
                        onDrag = { change, _ ->
                            change.consume()
                            val w = boxSize.width.coerceAtLeast(1).toFloat()
                            val h = boxSize.height.coerceAtLeast(1).toFloat()
                            val np = NormalizedPoint((change.position.x / w).coerceIn(0f, 1f), (change.position.y / h).coerceIn(0f, 1f))
                            quad = when (activeCorner) {
                                0 -> quad.copy(tl = np)
                                1 -> quad.copy(tr = np)
                                2 -> quad.copy(br = np)
                                3 -> quad.copy(bl = np)
                                else -> quad
                            }
                        },
                        onDragEnd = { activeCorner = -1 },
                    )
                },
        ) {
            if (bmp != null) Image(bmp, "Crop source", Modifier.fillMaxSize(), contentScale = ContentScale.FillBounds)
            Canvas(Modifier.fillMaxSize()) {
                val pts = listOf(quad.tl, quad.tr, quad.br, quad.bl).map { Offset(it.x * size.width, it.y * size.height) }
                val path = Path().apply {
                    moveTo(pts[0].x, pts[0].y)
                    for (i in 1..3) lineTo(pts[i].x, pts[i].y)
                    close()
                }
                drawPath(path, if (quad.isValidConvex()) Color(0xFF4F8CFF) else Color.Red, style = Stroke(width = 5f))
                for (p in pts) drawCircle(Color(0xFF4F8CFF), radius = 16f, center = p)
            }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = { quad = onAutoDetect() }) { Text("Auto") }
            OutlinedButton(onClick = { quad = ScanCropQuad.FULL }) { Text("Full") }
            Spacer(Modifier.weight(1f))
            TextButton(onClick = onCancel) { Text("Cancel") }
            Button(enabled = quad.isValidConvex(), onClick = { onApply(quad) }) { Text("Apply") }
        }
    }
}

package com.handwritestudio.app.ui.screens

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.profile.GuidedSampleSheets
import com.handwritestudio.app.ui.viewmodel.MainViewModel
import java.io.File
import java.io.FileOutputStream

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HandwritingProfilesScreen(
    viewModel: MainViewModel,
    onBack: () -> Unit,
) {
    val context = LocalContext.current
    val profiles by viewModel.handwritingProfiles.collectAsState()
    val activeProfile by viewModel.activeProfileEntity.collectAsState()
    val activeProfileData by viewModel.activeProfileData.collectAsState()
    val status by viewModel.statusMessage.collectAsState()
    val pendingExtraction by viewModel.pendingSampleExtraction.collectAsState()
    val isExtracting by viewModel.isExtractingSamples.collectAsState()

    var newProfileName by remember { mutableStateOf("") }
    var renameTargetId by remember { mutableStateOf<Long?>(null) }
    var renameText by remember { mutableStateOf("") }
    var sampleChar by remember { mutableStateOf("a") }
    var guidedMode by remember { mutableStateOf(true) }
    var removeRuledLines by remember { mutableStateOf(true) }
    var referenceText by remember { mutableStateOf(GuidedSampleSheets.UPPERCASE_LINE) }
    var showSampleCamera by remember { mutableStateOf(false) }
    var sampleShotCount by remember { mutableStateOf(0) }
    var hasCameraPerm by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED
        )
    }

    val camPermLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission()
    ) { granted ->
        hasCameraPerm = granted
        if (granted) showSampleCamera = true
    }

    val capturedStrokes = remember { mutableStateListOf<List<Point2D>>() }
    var currentStroke by remember { mutableStateOf<List<Point2D>>(emptyList()) }

    val importJsonLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        runCatching {
            context.contentResolver.openInputStream(uri)?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }
                ?: error("Could not read profile JSON.")
        }.onSuccess { json -> viewModel.importDesktopProfileJson(json) }
    }

    val samplePhotoLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.PickMultipleVisualMedia(maxItems = 20)
    ) { uris ->
        for (uri in uris) {
            runCatching {
                val tmp = File(context.cacheDir, "hw_sample_${System.currentTimeMillis()}_${uri.hashCode()}.img")
                context.contentResolver.openInputStream(uri)?.use { inp ->
                    FileOutputStream(tmp).use { out -> inp.copyTo(out) }
                } ?: error("Could not open sample photo.")
                viewModel.extractSamplesFromPhotoFile(
                    sampleFile = tmp,
                    referenceText = referenceText.ifBlank { null },
                    removeRuledLines = removeRuledLines,
                )
            }
        }
    }

    val sheetPdfLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.CreateDocument("application/pdf")
    ) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        runCatching {
            context.contentResolver.openOutputStream(uri)?.use { out ->
                GuidedSampleSheets.exportPrintableSheetPdf(out)
            }
        }
    }

    if (showSampleCamera) {
        Scaffold(
            topBar = {
                TopAppBar(
                    title = { Text("Capture Handwriting Sample ($sampleShotCount)") },
                    navigationIcon = { TextButton(onClick = { showSampleCamera = false }) { Text("Done") } },
                )
            },
        ) { inner ->
            Column(Modifier.fillMaxSize().padding(inner)) {
                CameraCaptureView(
                    pageCount = sampleShotCount,
                    hasPermission = hasCameraPerm,
                    onRequestPermission = { camPermLauncher.launch(Manifest.permission.CAMERA) },
                    onCaptured = { file ->
                        sampleShotCount += 1
                        viewModel.extractSamplesFromPhotoFile(
                            sampleFile = file,
                            referenceText = referenceText.ifBlank { null },
                            removeRuledLines = removeRuledLines,
                        )
                    },
                    onOpenGallery = {
                        showSampleCamera = false
                        samplePhotoLauncher.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))
                    },
                    onReview = { showSampleCamera = false },
                )
            }
        }
        return
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Handwriting Profiles") },
                navigationIcon = { TextButton(onClick = onBack) { Text("Back") } },
                actions = {
                    TextButton(onClick = { importJsonLauncher.launch(arrayOf("application/json", "*/*")) }) {
                        Text("Import JSON")
                    }
                },
            )
        },
    ) { inner ->
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(inner).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            item {
                Text(status, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                Spacer(Modifier.height(4.dp))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(
                        value = newProfileName,
                        onValueChange = { newProfileName = it },
                        label = { Text("New personal profile name") },
                        singleLine = true,
                        modifier = Modifier.weight(1f),
                    )
                    Button(
                        onClick = {
                            if (newProfileName.isNotBlank()) {
                                viewModel.createPersonalProfile(newProfileName)
                                newProfileName = ""
                            }
                        },
                        modifier = Modifier.padding(top = 8.dp),
                    ) { Text("Create") }
                }
                Spacer(Modifier.height(4.dp))
                OutlinedButton(
                    onClick = { viewModel.selectPersonalProfile(null) },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(if (activeProfile == null) "Using Default Parametric (Active)" else "Switch to Default Parametric")
                }
            }

            items(profiles, key = { it.id }) { prof ->
                val isActive = activeProfile?.id == prof.id
                Card(
                    colors = CardDefaults.cardColors(
                        containerColor = if (isActive) MaterialTheme.colorScheme.primaryContainer
                        else MaterialTheme.colorScheme.surface
                    ),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text(if (isActive) "${prof.name} (Active)" else prof.name, style = MaterialTheme.typography.titleMedium)
                        val learnedChars = if (isActive) activeProfileData?.customGlyphs?.keys?.sorted()?.joinToString("") ?: "" else ""
                        Text(
                            "Sample-derived glyphs: ${prof.templateCount}" +
                                (if (learnedChars.isNotEmpty()) "  [$learnedChars]" else "  |  Fallback parametric used for missing chars"),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        if (renameTargetId == prof.id) {
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                OutlinedTextField(
                                    value = renameText,
                                    onValueChange = { renameText = it },
                                    label = { Text("New name") },
                                    singleLine = true,
                                    modifier = Modifier.weight(1f),
                                )
                                Button(onClick = {
                                    if (renameText.isNotBlank()) {
                                        viewModel.renamePersonalProfile(prof, renameText)
                                        renameTargetId = null
                                    }
                                }) { Text("Save") }
                            }
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Button(onClick = { viewModel.selectPersonalProfile(prof) }) {
                                Text(if (isActive) "Selected" else "Use")
                            }
                            OutlinedButton(onClick = { renameTargetId = prof.id; renameText = prof.name }) { Text("Rename") }
                            TextButton(onClick = { viewModel.deletePersonalProfile(prof) }) {
                                Text("Delete", color = MaterialTheme.colorScheme.error)
                            }
                        }
                    }
                }
            }

            // Photograph-Based Personal Handwriting Sample Capture & Learning
            item {
                Card(Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text("Add Handwriting Samples (Photo → Centerline Vectors)", style = MaterialTheme.typography.titleMedium)
                        Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            FilterChip(selected = guidedMode, onClick = {
                                guidedMode = true
                                referenceText = GuidedSampleSheets.UPPERCASE_LINE
                            }, label = { Text("Guided Sample") })
                            FilterChip(selected = !guidedMode, onClick = {
                                guidedMode = false
                                referenceText = ""
                            }, label = { Text("Freeform Sample") })
                            OutlinedButton(onClick = { sheetPdfLauncher.launch("robohand_sample_sheet.pdf") }) {
                                Text("Printable Sheet PDF")
                            }
                        }

                        OutlinedTextField(
                            value = referenceText,
                            onValueChange = { referenceText = it },
                            label = { Text(if (guidedMode) "Guided reference characters (in order written)" else "Transcription (optional)") },
                            modifier = Modifier.fillMaxWidth(),
                        )

                        Row(
                            Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text("Suppress horizontal notebook ruled lines", style = MaterialTheme.typography.bodySmall)
                            Switch(checked = removeRuledLines, onCheckedChange = { removeRuledLines = it })
                        }

                        Button(
                            enabled = activeProfile != null && !isExtracting,
                            onClick = {
                                if (hasCameraPerm) showSampleCamera = true
                                else camPermLauncher.launch(Manifest.permission.CAMERA)
                            },
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text("Capture Handwriting Sample")
                        }

                        OutlinedButton(
                            enabled = activeProfile != null && !isExtracting,
                            onClick = {
                                samplePhotoLauncher.launch(
                                    PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly)
                                )
                            },
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            if (isExtracting) {
                                CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                                Spacer(Modifier.width(8.dp))
                                Text("Extracting Centerlines...")
                            } else {
                                Text("Import Handwriting Sample Photo")
                            }
                        }

                        OutlinedButton(
                            onClick = { importJsonLauncher.launch(arrayOf("application/json", "*/*")) },
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text("Import Desktop Profile")
                        }

                        pendingExtraction?.let { ext ->
                            Text(
                                "Extracted ${ext.characters.size} char(s), ${ext.lineCount} line(s) | Measured slant: ${String.format("%.1f", ext.styleFeatures.slantDeg)}° | Spacing: ${String.format("%.2f", ext.styleFeatures.charSpacingFactor)}x",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.primary,
                            )
                            LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                itemsIndexed(ext.characters.take(60)) { i, sample ->
                                    Column(
                                        horizontalAlignment = Alignment.CenterHorizontally,
                                        modifier = Modifier
                                            .width(72.dp)
                                            .background(if (sample.accepted) Color(0xFF1F2A38) else Color(0xFF2D1E1E))
                                            .padding(6.dp),
                                    ) {
                                        Canvas(Modifier.size(48.dp).background(Color.White)) {
                                            val strokeStyle = Stroke(width = 2.5f, cap = StrokeCap.Round, join = StrokeJoin.Round)
                                            for (st in sample.template.strokes) {
                                                if (st.points.size < 2) continue
                                                val p = Path().apply {
                                                    moveTo((st.points[0].x * size.width * 0.7).toFloat(), ((st.points[0].y + 1.0) * size.height * 0.85).toFloat())
                                                    for (k in 1 until st.points.size) {
                                                        lineTo((st.points[k].x * size.width * 0.7).toFloat(), ((st.points[k].y + 1.0) * size.height * 0.85).toFloat())
                                                    }
                                                }
                                                drawPath(p, Color(0xFF1A237E), style = strokeStyle)
                                            }
                                        }
                                        OutlinedTextField(
                                            value = sample.label?.toString() ?: "",
                                            onValueChange = { viewModel.updateExtractedSampleLabel(i, it.firstOrNull()) },
                                            singleLine = true,
                                            modifier = Modifier.width(56.dp),
                                        )
                                        TextButton(onClick = { viewModel.toggleExtractedSampleAccepted(i) }) {
                                            Text(if (sample.accepted) "Keep" else "Skip", style = MaterialTheme.typography.labelSmall)
                                        }
                                    }
                                }
                            }
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                OutlinedButton(onClick = { viewModel.clearPendingSamples() }) { Text("Discard") }
                                Button(
                                    modifier = Modifier.weight(1f),
                                    onClick = { viewModel.buildProfileFromPendingSamples() },
                                ) { Text("Build Handwriting Profile") }
                            }
                        }
                    }
                }
            }

            // Existing Touchscreen Character Capture (preserved)
            item {
                Card(Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text("Draw Characters on Screen", style = MaterialTheme.typography.titleMedium)
                        Text(
                            if (activeProfile == null) "Select or create a personal profile above to record your handwriting strokes."
                            else "Draw character '$sampleChar' below to save it into '${activeProfile?.name}'.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedTextField(
                                value = sampleChar,
                                onValueChange = { sampleChar = it.take(1) },
                                label = { Text("Char") },
                                singleLine = true,
                                modifier = Modifier.weight(0.35f),
                            )
                            OutlinedButton(
                                enabled = capturedStrokes.isNotEmpty(),
                                onClick = { capturedStrokes.removeAt(capturedStrokes.lastIndex) },
                                modifier = Modifier.padding(top = 8.dp),
                            ) { Text("Undo") }
                            OutlinedButton(
                                onClick = { capturedStrokes.clear(); currentStroke = emptyList() },
                                modifier = Modifier.padding(top = 8.dp),
                            ) { Text("Clear") }
                            Button(
                                enabled = activeProfile != null && sampleChar.length == 1 && capturedStrokes.isNotEmpty(),
                                onClick = {
                                    viewModel.saveCapturedGlyphSample(sampleChar[0], capturedStrokes.toList())
                                    capturedStrokes.clear()
                                    currentStroke = emptyList()
                                },
                                modifier = Modifier.padding(top = 8.dp),
                            ) { Text("Save Glyph") }
                        }

                        Canvas(
                            modifier = Modifier
                                .fillMaxWidth()
                                .height(180.dp)
                                .background(Color.White)
                                .pointerInput(Unit) {
                                    detectDragGestures(
                                        onDragStart = { offset ->
                                            currentStroke = listOf(Point2D(offset.x.toDouble(), offset.y.toDouble()))
                                        },
                                        onDrag = { change, _ ->
                                            change.consume()
                                            currentStroke = currentStroke + Point2D(
                                                change.position.x.toDouble(),
                                                change.position.y.toDouble(),
                                            )
                                        },
                                        onDragEnd = {
                                            if (currentStroke.size >= 2) capturedStrokes.add(currentStroke)
                                            currentStroke = emptyList()
                                        },
                                    )
                                }
                        ) {
                            val strokeStyle = Stroke(width = 6f, cap = StrokeCap.Round, join = StrokeJoin.Round)
                            val drawList = capturedStrokes + listOfNotNull(currentStroke.takeIf { it.size >= 2 })
                            for (pts in drawList) {
                                if (pts.size < 2) continue
                                val p = Path().apply {
                                    moveTo(pts.first().x.toFloat(), pts.first().y.toFloat())
                                    for (i in 1 until pts.size) lineTo(pts[i].x.toFloat(), pts[i].y.toFloat())
                                }
                                drawPath(p, color = Color(0xFF1A237E), style = strokeStyle)
                            }
                        }

                        Text(
                            "Offline sample-derived vector learning: Zhang-Suen centerline skeletonization + RDP vector tracing + median style extraction. Not neural model training; missing characters use parametric fallback glyphs.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        }
    }
}

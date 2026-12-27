package com.handwritestudio.app.ui.screens

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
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
import com.handwritestudio.app.ui.viewmodel.MainViewModel

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HandwritingProfilesScreen(
    viewModel: MainViewModel,
    onBack: () -> Unit,
) {
    val context = LocalContext.current
    val profiles by viewModel.handwritingProfiles.collectAsState()
    val activeProfile by viewModel.activeProfileEntity.collectAsState()
    val status by viewModel.statusMessage.collectAsState()

    var newProfileName by remember { mutableStateOf("") }
    var renameTargetId by remember { mutableStateOf<Long?>(null) }
    var renameText by remember { mutableStateOf("") }
    var sampleChar by remember { mutableStateOf("a") }

    val capturedStrokes = remember { mutableStateListOf<List<Point2D>>() }
    var currentStroke by remember { mutableStateOf<List<Point2D>>(emptyList()) }

    val importJsonLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        runCatching {
            context.contentResolver.openInputStream(uri)?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }
                ?: error("Could not read profile JSON.")
        }.onSuccess { json ->
            viewModel.importDesktopProfileJson(json)
        }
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
                Text(
                    status,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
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
                        Text(
                            if (isActive) "${prof.name} (Active)" else prof.name,
                            style = MaterialTheme.typography.titleMedium,
                        )
                        Text(
                            "Custom glyphs: ${prof.templateCount}  |  Local JSON stored on-device",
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
                            OutlinedButton(onClick = {
                                renameTargetId = prof.id
                                renameText = prof.name
                            }) { Text("Rename") }
                            TextButton(onClick = { viewModel.deletePersonalProfile(prof) }) {
                                Text("Delete", color = MaterialTheme.colorScheme.error)
                            }
                        }
                    }
                }
            }

            item {
                Card(Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text("Touchscreen Character Capture", style = MaterialTheme.typography.titleMedium)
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
                                onClick = {
                                    capturedStrokes.clear()
                                    currentStroke = emptyList()
                                },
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
                                            if (currentStroke.size >= 2) {
                                                capturedStrokes.add(currentStroke)
                                            }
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
                            "Note: On-device profiles store local vector glyph templates and style parameters (offline only). Desktop PyTorch neural/TrOCR models are not trained or executed directly on Android.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        }
    }
}

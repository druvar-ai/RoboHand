package com.handwritestudio.app.ui.screens

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.handwritestudio.app.domain.export.GCodeExporter
import com.handwritestudio.app.domain.export.MachineExportConfig
import com.handwritestudio.app.domain.export.VectorPdfExporter
import com.handwritestudio.app.ui.viewmodel.MainViewModel

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ExportScreen(
    viewModel: MainViewModel,
    onBack: () -> Unit,
) {
    val context = LocalContext.current
    val pages by viewModel.generatedPages.collectAsState()
    val cfg by viewModel.pageConfig.collectAsState()
    var exportStatus by remember { mutableStateOf("Generate handwriting first, then export PDF or combined single-file G-code offline via SAF.") }

    val gcodePreview = remember(pages, cfg) {
        if (pages.isEmpty()) null
        else GCodeExporter.generateSingleFile(
            viewModel.buildExportDocument(),
            MachineExportConfig(orientation = cfg.orientation),
        )
    }

    val pdfLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.CreateDocument("application/pdf")
    ) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        runCatching {
            val doc = viewModel.buildExportDocument()
            require(doc.pages.isNotEmpty()) { "No generated pages to export." }
            context.contentResolver.openOutputStream(uri)?.use { out ->
                VectorPdfExporter.exportToStream(doc, cfg, out)
            } ?: error("Failed to open output stream for PDF.")
            doc.pages.size
        }.onSuccess { count ->
            exportStatus = "Vector PDF exported successfully ($count page(s))."
        }.onFailure { err ->
            exportStatus = "PDF export failed: ${err.message}"
        }
    }

    val gcodeLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.CreateDocument("text/plain")
    ) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        runCatching {
            val result = gcodePreview ?: error("No generated pages to export.")
            require(result.isValid) { result.validationErrors.joinToString("\n") }
            context.contentResolver.openOutputStream(uri)?.bufferedWriter(Charsets.UTF_8)?.use { w ->
                w.write(result.gcode)
            } ?: error("Failed to open output stream for G-code.")
            result
        }.onSuccess { result ->
            exportStatus = "Combined single-file G-code exported (${result.pageCount} page(s), ${result.strokeCount} stroke(s))."
        }.onFailure { err ->
            exportStatus = "G-code export blocked: ${err.message}"
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Export (PDF & G-Code)") },
                navigationIcon = { TextButton(onClick = onBack) { Text("Back") } },
            )
        },
    ) { inner ->
        Column(
            modifier = Modifier.fillMaxSize().padding(inner).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Document Summary", style = MaterialTheme.typography.titleMedium)
                    val totalStrokes = pages.sumOf { it.strokes.size }
                    val totalPoints = pages.sumOf { p -> p.strokes.sumOf { it.points.size } }
                    Text("Pages: ${pages.size}  |  Strokes: $totalStrokes  |  Points: $totalPoints")
                    Text(
                        exportStatus,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }

            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Vector PDF Export", style = MaterialTheme.typography.titleMedium)
                    Text(
                        "Exports crisp vector paths onto white physical-dimension pages (independent of dark mode).",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Button(
                        enabled = pages.isNotEmpty(),
                        onClick = { pdfLauncher.launch("handwrite_output.pdf") },
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text("Export Vector PDF")
                    }
                }
            }

            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Combined Single-File G-Code", style = MaterialTheme.typography.titleMedium)
                    if (gcodePreview != null) {
                        Text(
                            if (gcodePreview.isValid) {
                                "Check 4 PASSED — Nozzle X[${String.format("%.1f", gcodePreview.minX)}, ${String.format("%.1f", gcodePreview.maxX)}] Y[${String.format("%.1f", gcodePreview.minY)}, ${String.format("%.1f", gcodePreview.maxY)}]"
                            } else {
                                gcodePreview.validationErrors.joinToString("\n")
                            },
                            style = MaterialTheme.typography.bodySmall,
                            color = if (gcodePreview.isValid) MaterialTheme.colorScheme.primary
                            else MaterialTheme.colorScheme.error,
                        )
                    }
                    OutlinedButton(
                        enabled = gcodePreview != null && gcodePreview.isValid,
                        onClick = { gcodeLauncher.launch("handwrite_combined.gcode") },
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text("Export Combined .gcode (F2100/F5400/F600)")
                    }
                }
            }
            Spacer(Modifier.height(4.dp))
        }
    }
}

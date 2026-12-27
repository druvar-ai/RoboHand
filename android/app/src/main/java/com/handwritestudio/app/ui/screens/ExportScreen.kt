package com.handwritestudio.app.ui.screens

import android.graphics.Bitmap
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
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
import com.handwritestudio.app.domain.export.GCodeValidator
import com.handwritestudio.app.domain.export.ImageExporter
import com.handwritestudio.app.domain.export.MachineExportConfig
import com.handwritestudio.app.domain.export.VectorPdfExporter
import com.handwritestudio.app.domain.storage.BackupManager
import com.handwritestudio.app.ui.viewmodel.MainViewModel
import java.util.Locale

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ExportScreen(
    viewModel: MainViewModel,
    onBack: () -> Unit,
) {
    val context = LocalContext.current
    val pages by viewModel.generatedPages.collectAsState()
    val pageIdx by viewModel.selectedPageIndex.collectAsState()
    val cfg by viewModel.pageConfig.collectAsState()
    val editorText by viewModel.editorText.collectAsState()
    var exportStatus by remember {
        mutableStateOf("Independent local exports via Android SAF: PDF, separate page G-code, PNG/JPEG images, and SHA-256 verified backup ZIP.")
    }

    val machineCfg = remember(cfg.orientation) { MachineExportConfig(orientation = cfg.orientation) }

    val pageGcodeFiles = remember(pages, machineCfg) {
        if (pages.isEmpty()) emptyList()
        else GCodeExporter.generatePageFiles(viewModel.buildExportDocument(), machineCfg, "handwrite")
    }
    val allPagesValid = pageGcodeFiles.isNotEmpty() && pageGcodeFiles.all { it.result.isValid }
    val firstAudit = remember(pageGcodeFiles) {
        pageGcodeFiles.firstOrNull()?.let { GCodeValidator.validateAndEstimate(it.result.gcode, machineCfg) }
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
            } ?: error("Failed to open PDF output stream.")
            doc.pages.size
        }.onSuccess { count ->
            exportStatus = "Vector PDF exported ($count page(s))."
        }.onFailure { err ->
            exportStatus = "PDF export failed: ${err.message}"
        }
    }

    val gcodeZipLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.CreateDocument("application/zip")
    ) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        runCatching {
            require(allPagesValid) { "One or more pages failed Check 4 validation." }
            context.contentResolver.openOutputStream(uri)?.use { out ->
                GCodeExporter.writePageFilesAsZip(pageGcodeFiles, out)
            } ?: error("Failed to open ZIP output stream.")
            pageGcodeFiles.size
        }.onSuccess { count ->
            exportStatus = "Exported $count separate page-specific G-code file(s) in ZIP."
        }.onFailure { err ->
            exportStatus = "G-code ZIP export blocked: ${err.message}"
        }
    }

    val gcodeSinglePageLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.CreateDocument("text/plain")
    ) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        runCatching {
            val pf = pageGcodeFiles.getOrNull(pageIdx) ?: error("No page selected.")
            require(pf.result.isValid) { pf.result.validationErrors.joinToString("\n") }
            context.contentResolver.openOutputStream(uri)?.bufferedWriter(Charsets.UTF_8)?.use { w ->
                w.write(pf.result.gcode)
            } ?: error("Failed to open G-code output stream.")
            pf.filename
        }.onSuccess { fname ->
            exportStatus = "Exported current page G-code ($fname)."
        }.onFailure { err ->
            exportStatus = "Current-page G-code export blocked: ${err.message}"
        }
    }

    val gcodeCombinedLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.CreateDocument("text/plain")
    ) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        runCatching {
            val res = GCodeExporter.generateSingleFile(viewModel.buildExportDocument(), machineCfg)
            require(res.isValid) { res.validationErrors.joinToString("\n") }
            context.contentResolver.openOutputStream(uri)?.bufferedWriter(Charsets.UTF_8)?.use { w ->
                w.write(res.gcode)
            } ?: error("Failed to open combined G-code stream.")
            res
        }.onSuccess { res ->
            exportStatus = "Exported advanced combined G-code (${res.pageCount} page(s), ${res.strokeCount} stroke(s))."
        }.onFailure { err ->
            exportStatus = "Combined G-code export blocked: ${err.message}"
        }
    }

    val pngLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.CreateDocument("image/png")
    ) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        runCatching {
            val pg = pages.getOrNull(pageIdx) ?: error("No page selected.")
            context.contentResolver.openOutputStream(uri)?.use { out ->
                ImageExporter.exportPage(pg, cfg, out, Bitmap.CompressFormat.PNG, dpi = 150)
            } ?: error("Failed to open PNG output stream.")
            pageIdx + 1
        }.onSuccess { pNum ->
            exportStatus = "Exported page $pNum as PNG (150 DPI, white paper)."
        }.onFailure { err ->
            exportStatus = "PNG export failed: ${err.message}"
        }
    }

    val backupLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.CreateDocument("application/zip")
    ) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        runCatching {
            val entries = linkedMapOf(
                "document.txt" to editorText.toByteArray(Charsets.UTF_8),
                "metadata.txt" to "pages=${pages.size}\npreset=${cfg.preset.name}\n".toByteArray(Charsets.UTF_8),
            )
            context.contentResolver.openOutputStream(uri)?.use { out ->
                BackupManager.createBackupZip(entries, out)
            } ?: error("Failed to open backup output stream.")
        }.onSuccess {
            exportStatus = "Local SHA-256 verified backup ZIP saved."
        }.onFailure { err ->
            exportStatus = "Backup failed: ${err.message}"
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Export & Backup") },
                navigationIcon = { TextButton(onClick = onBack) { Text("Back") } },
            )
        },
    ) { inner ->
        Column(
            modifier = Modifier.fillMaxSize().padding(inner).verticalScroll(rememberScrollState()).padding(16.dp),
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
                        "Actual vector handwriting paths on pure white physical-dimension pages (72 pt/in).",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Button(
                        enabled = pages.isNotEmpty(),
                        onClick = { pdfLauncher.launch("handwrite_output.pdf") },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Export Vector PDF") }
                }
            }

            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Page-Specific G-Code (Default Safe)", style = MaterialTheme.typography.titleMedium)
                    Text(
                        "Calibration status: UNVERIFIED reference geometry (Anycubic Kobra 2 Neo: F2100/F5400/F600). Confirm physical clearance before printing.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    if (firstAudit != null) {
                        val estMin = String.format(Locale.US, "%.1f", firstAudit.estimatedTotalSeconds / 60.0)
                        Text(
                            if (allPagesValid && firstAudit.isValid) {
                                "Check 4 PASSED | Page 1 est. ${estMin} min (linear, no accel model) | Write ${String.format(Locale.US, "%.0f", firstAudit.writingDistanceMm)} mm | Travel ${String.format(Locale.US, "%.0f", firstAudit.travelDistanceMm)} mm | Lifts: ${firstAudit.penLiftCount}"
                            } else {
                                (pageGcodeFiles.flatMap { it.result.validationErrors } + firstAudit.errors).distinct().joinToString("\n")
                            },
                            style = MaterialTheme.typography.bodySmall,
                            color = if (allPagesValid && firstAudit.isValid) MaterialTheme.colorScheme.primary
                            else MaterialTheme.colorScheme.error,
                        )
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(
                            enabled = allPagesValid,
                            onClick = { gcodeZipLauncher.launch("handwrite_pages_gcode.zip") },
                            modifier = Modifier.weight(1f),
                        ) { Text("All Pages (.zip)") }
                        OutlinedButton(
                            enabled = pageGcodeFiles.getOrNull(pageIdx)?.result?.isValid == true,
                            onClick = { gcodeSinglePageLauncher.launch("handwrite_page_${pageIdx + 1}.gcode") },
                            modifier = Modifier.weight(1f),
                        ) { Text("Page ${pageIdx + 1} (.gcode)") }
                    }
                    TextButton(
                        enabled = allPagesValid,
                        onClick = { gcodeCombinedLauncher.launch("handwrite_combined_advanced.gcode") },
                    ) { Text("Advanced: Combined single-file .gcode") }
                }
            }

            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Image & Local Backup", style = MaterialTheme.typography.titleMedium)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedButton(
                            enabled = pages.isNotEmpty(),
                            onClick = { pngLauncher.launch("handwrite_page_${pageIdx + 1}.png") },
                            modifier = Modifier.weight(1f),
                        ) { Text("Export PNG (Page ${pageIdx + 1})") }
                        OutlinedButton(
                            onClick = { backupLauncher.launch("handwrite_backup.zip") },
                            modifier = Modifier.weight(1f),
                        ) { Text("Local Backup (.zip)") }
                    }
                }
            }
            Spacer(Modifier.height(4.dp))
        }
    }
}

package com.handwritestudio.app.ui.screens

import android.provider.OpenableColumns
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
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.handwritestudio.app.domain.import.DocumentImporter
import com.handwritestudio.app.domain.scanner.OfflineOcrEngine
import com.handwritestudio.app.ui.viewmodel.MainViewModel
import kotlinx.coroutines.launch
import java.io.File

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DocumentImportScreen(
    viewModel: MainViewModel,
    onBack: () -> Unit,
    onImportedOpenEditor: () -> Unit,
    onOpenScanner: () -> Unit = {},
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var importStatus by remember {
        mutableStateOf("Select a local TXT, DOCX, text-based PDF, or scanned PDF (offline OCR fallback enabled).")
    }
    var isProcessing by remember { mutableStateOf(false) }

    val launcher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri == null) {
            importStatus = "Import cancelled."
            return@rememberLauncherForActivityResult
        }
        scope.launch {
            isProcessing = true
            runCatching {
                val resolver = context.contentResolver
                var displayName = "imported"
                resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                    if (c.moveToFirst()) displayName = c.getString(0) ?: displayName
                }
                val bytes = resolver.openInputStream(uri)?.use { stream ->
                    DocumentImporter.readBoundedBytes(stream)
                } ?: error("Unable to open document stream.")

                val lower = displayName.lowercase()
                val text = when {
                    lower.endsWith(".docx") -> DocumentImporter.extractDocxText(bytes)
                    lower.endsWith(".pdf") -> {
                        runCatching { DocumentImporter.extractPdfText(bytes) }.getOrElse {
                            importStatus = "No embedded text found; running offline ML Kit OCR via PdfRenderer..."
                            val tmpPdf = File(context.cacheDir, "import_ocr_${System.currentTimeMillis()}.pdf")
                            try {
                                tmpPdf.writeBytes(bytes)
                                OfflineOcrEngine.recognizePdfFile(
                                    pdfFile = tmpPdf,
                                    onProgress = { cur, tot -> importStatus = "Offline OCR PDF page $cur/$tot..." },
                                ).getOrThrow()
                            } finally {
                                tmpPdf.delete()
                            }
                        }
                    }
                    else -> DocumentImporter.extractPlainText(bytes)
                }
                viewModel.importPlainText(displayName, text)
                displayName to text.length
            }.onSuccess { (name, len) ->
                importStatus = "Imported '$name' ($len chars) offline."
                onImportedOpenEditor()
            }.onFailure { err ->
                importStatus = "Import blocked: ${err.message}"
            }
            isProcessing = false
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Document Import (Offline)") },
                navigationIcon = { TextButton(onClick = onBack) { Text("Back") } },
            )
        },
    ) { inner ->
        Column(
            modifier = Modifier.fillMaxSize().padding(inner).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Import TXT, DOCX, or PDF (Text & Scanned)", style = MaterialTheme.typography.titleMedium)
                    Text(
                        importStatus,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Button(
                        enabled = !isProcessing,
                        onClick = {
                            launcher.launch(
                                arrayOf(
                                    "text/plain",
                                    "application/pdf",
                                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                )
                            )
                        },
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(if (isProcessing) "Processing..." else "Choose Document")
                    }
                }
            }

            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Scan Physical Pages", style = MaterialTheme.typography.titleMedium)
                    Text(
                        "Capture multi-page photographs with the camera or pick from gallery, crop, enhance, save a scanned PDF, or run offline OCR directly.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    OutlinedButton(
                        onClick = onOpenScanner,
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Scan & Create PDF") }
                }
            }
            Spacer(Modifier.height(4.dp))
        }
    }
}

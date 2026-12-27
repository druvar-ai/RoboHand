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
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.handwritestudio.app.ui.viewmodel.MainViewModel

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DocumentImportScreen(
    viewModel: MainViewModel,
    onBack: () -> Unit,
    onImportedOpenEditor: () -> Unit,
) {
    val context = LocalContext.current
    var importStatus by remember { mutableStateOf("Select a local plain-text (.txt) file via Android Storage Access Framework.") }

    val launcher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri == null) {
            importStatus = "Import cancelled."
            return@rememberLauncherForActivityResult
        }
        runCatching {
            val resolver = context.contentResolver
            var displayName = "imported.txt"
            resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst()) displayName = c.getString(0) ?: displayName
            }
            val text = resolver.openInputStream(uri)?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }
                ?: error("Unable to open document stream.")
            viewModel.importPlainText(displayName, text)
            displayName to text.length
        }.onSuccess { (name, len) ->
            importStatus = "Imported '$name' ($len chars) offline."
            onImportedOpenEditor()
        }.onFailure { err ->
            importStatus = "Import failed: ${err.message}"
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
                    Text("Plain-Text Import (.txt)", style = MaterialTheme.typography.titleMedium)
                    Text(
                        importStatus,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Button(
                        onClick = { launcher.launch(arrayOf("text/plain")) },
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text("Choose .txt Document")
                    }
                }
            }

            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Scanned Handwritten PDF OCR", style = MaterialTheme.typography.titleSmall)
                    Text(
                        "On-device handwritten PDF OCR is planned for a later phase. Use plain-text documents in Phase 2 — no fake or cloud OCR is performed.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            Spacer(Modifier.height(4.dp))
        }
    }
}

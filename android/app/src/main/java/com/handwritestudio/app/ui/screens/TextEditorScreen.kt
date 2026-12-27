package com.handwritestudio.app.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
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
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.unit.dp
import com.handwritestudio.app.ui.viewmodel.MainViewModel

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TextEditorScreen(
    viewModel: MainViewModel,
    onBack: () -> Unit,
    onOpenPreview: () -> Unit,
) {
    val text by viewModel.editorText.collectAsState()
    val query by viewModel.searchQuery.collectAsState()
    val matches by viewModel.searchMatches.collectAsState()
    val activeIdx by viewModel.activeSearchIndex.collectAsState()
    var showSearch by remember { mutableStateOf(false) }

    val undoStack = remember { mutableStateListOf<String>() }
    val redoStack = remember { mutableStateListOf<String>() }

    var fieldValue by remember(text) {
        val sel = if (activeIdx in matches.indices) {
            TextRange(matches[activeIdx].start, matches[activeIdx].end)
        } else {
            TextRange(text.length)
        }
        mutableStateOf(TextFieldValue(text = text, selection = sel))
    }

    val wordCount = remember(text) {
        text.trim().split(Regex("\\s+")).count { it.isNotEmpty() }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Text Editor") },
                navigationIcon = { TextButton(onClick = onBack) { Text("Back") } },
                actions = {
                    TextButton(onClick = { showSearch = !showSearch }) {
                        Text(if (showSearch) "Hide Find" else "Find")
                    }
                },
            )
        },
    ) { inner ->
        Column(
            modifier = Modifier.fillMaxSize().padding(inner).padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            if (showSearch) {
                Card(Modifier.fillMaxWidth()) {
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        OutlinedTextField(
                            value = query,
                            onValueChange = { viewModel.updateSearchQuery(it) },
                            label = { Text("Search document") },
                            singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                        TextButton(onClick = { viewModel.prevSearchMatch() }, enabled = matches.isNotEmpty()) {
                            Text("↑")
                        }
                        TextButton(onClick = { viewModel.nextSearchMatch() }, enabled = matches.isNotEmpty()) {
                            Text("↓")
                        }
                        val counter = if (matches.isEmpty()) "0/0" else "${activeIdx + 1}/${matches.size}"
                        Text(counter, style = MaterialTheme.typography.labelMedium)
                    }
                }
            }

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                OutlinedButton(
                    onClick = {
                        if (undoStack.isNotEmpty()) {
                            val prev = undoStack.removeAt(undoStack.lastIndex)
                            redoStack.add(text)
                            viewModel.updateEditorText(prev)
                        }
                    },
                    enabled = undoStack.isNotEmpty(),
                ) { Text("Undo") }

                OutlinedButton(
                    onClick = {
                        if (redoStack.isNotEmpty()) {
                            val next = redoStack.removeAt(redoStack.lastIndex)
                            undoStack.add(text)
                            viewModel.updateEditorText(next)
                        }
                    },
                    enabled = redoStack.isNotEmpty(),
                ) { Text("Redo") }

                Spacer(Modifier.weight(1f))
                Text(
                    "$wordCount words",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }

            OutlinedTextField(
                value = fieldValue,
                onValueChange = { next ->
                    if (next.text != text) {
                        undoStack.add(text)
                        if (undoStack.size > 40) undoStack.removeAt(0)
                        redoStack.clear()
                        viewModel.updateEditorText(next.text)
                    }
                    fieldValue = next
                },
                label = { Text("Document text (use form-feed \\f for manual page break)") },
                modifier = Modifier.fillMaxWidth().weight(1f),
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Button(
                    onClick = {
                        viewModel.generateHandwritingNow()
                        onOpenPreview()
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("Generate & Open Handwriting Preview")
                }
            }
            Spacer(Modifier.height(4.dp))
        }
    }
}

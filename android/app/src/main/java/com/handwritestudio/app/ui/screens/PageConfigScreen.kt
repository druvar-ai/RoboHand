package com.handwritestudio.app.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.handwritestudio.app.domain.model.PaperPreset
import com.handwritestudio.app.ui.viewmodel.MainViewModel
import kotlin.math.roundToInt

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun PageConfigScreen(
    viewModel: MainViewModel,
    onBack: () -> Unit,
    onOpenPreview: () -> Unit,
) {
    val cfg by viewModel.pageConfig.collectAsState()
    val hasManualEdits by viewModel.hasManualEdits.collectAsState()
    var showOverwriteDialog by remember { mutableStateOf(false) }

    if (showOverwriteDialog) {
        AlertDialog(
            onDismissRequest = { showOverwriteDialog = false },
            title = { Text("Discard Manual Edits?") },
            text = { Text("Regenerating handwriting will replace your manual drag/delete/move edits on the preview canvas.") },
            confirmButton = {
                Button(onClick = {
                    showOverwriteDialog = false
                    viewModel.generateHandwritingNow(forceOverwriteManualEdits = true)
                    onOpenPreview()
                }) { Text("Regenerate") }
            },
            dismissButton = {
                TextButton(onClick = { showOverwriteDialog = false }) { Text("Cancel") }
            },
        )
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Page & Handwriting Settings") },
                navigationIcon = { TextButton(onClick = onBack) { Text("Back") } },
            )
        },
    ) { inner ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(inner)
                .verticalScroll(rememberScrollState())
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text("Paper Preset", style = MaterialTheme.typography.titleMedium)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                PaperPreset.entries.filter { it != PaperPreset.CUSTOM }.forEach { preset ->
                    FilterChip(
                        selected = cfg.preset == preset,
                        onClick = { viewModel.selectPreset(preset) },
                        label = {
                            Text("${preset.displayName} (${preset.widthMm.toInt()}×${preset.heightMm.toInt()} mm)")
                        },
                    )
                }
            }

            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Orientation & Ruling", style = MaterialTheme.typography.titleSmall)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf("portrait", "landscape").forEach { orient ->
                            FilterChip(
                                selected = cfg.orientation == orient,
                                onClick = { viewModel.updatePageConfig({ it.copy(orientation = orient) }) },
                                label = { Text(orient.replaceFirstChar { it.uppercase() }) },
                            )
                        }
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column {
                            Text("Ruled Guidelines", style = MaterialTheme.typography.bodyLarge)
                            Text(
                                "Effective spacing: ${String.format("%.1f", cfg.effectiveLineSpacingMm())} mm",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Switch(
                            checked = cfg.paperType == "ruled",
                            onCheckedChange = { checked ->
                                viewModel.updatePageConfig({
                                    it.copy(paperType = if (checked) "ruled" else "unruled")
                                })
                            },
                        )
                    }
                    Slider(
                        value = cfg.effectiveLineSpacingMm().toFloat(),
                        onValueChange = { v ->
                            viewModel.updatePageConfig({
                                if (it.paperType == "ruled") it.copy(ruleSpacingMm = v.toDouble())
                                else it.copy(unruledLineSpacingMm = v.toDouble())
                            })
                        },
                        valueRange = 5f..16f,
                    )
                }
            }

            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Scale: ${cfg.handwritingScalePct}% (${String.format("%.1f", cfg.scaledWritingSizeMm())} mm)")
                    Slider(
                        value = cfg.handwritingScalePct.toFloat(),
                        onValueChange = { v -> viewModel.updatePageConfig({ it.copy(handwritingScalePct = v.roundToInt()) }) },
                        valueRange = 60f..160f,
                    )

                    Text("Character Spacing: ${String.format("%.2f", cfg.charSpacingFactor)}x")
                    Slider(
                        value = cfg.charSpacingFactor.toFloat(),
                        onValueChange = { v -> viewModel.updatePageConfig({ it.copy(charSpacingFactor = v.toDouble()) }) },
                        valueRange = 0.7f..1.5f,
                    )

                    Text("Word Spacing: ${String.format("%.2f", cfg.wordSpacingFactor)}x")
                    Slider(
                        value = cfg.wordSpacingFactor.toFloat(),
                        onValueChange = { v -> viewModel.updatePageConfig({ it.copy(wordSpacingFactor = v.toDouble()) }) },
                        valueRange = 0.6f..2.0f,
                    )

                    Text("Slant: ${String.format("%.1f", cfg.slantDeg)}°")
                    Slider(
                        value = cfg.slantDeg.toFloat(),
                        onValueChange = { v -> viewModel.updatePageConfig({ it.copy(slantDeg = v.toDouble()) }) },
                        valueRange = -15f..15f,
                    )

                    Text("Baseline Variation: ${String.format("%.2f", cfg.baselineVariationMm)} mm")
                    Slider(
                        value = cfg.baselineVariationMm.toFloat(),
                        onValueChange = { v -> viewModel.updatePageConfig({ it.copy(baselineVariationMm = v.toDouble()) }) },
                        valueRange = 0f..1.5f,
                    )

                    Text("Stroke Variation: ${String.format("%.2f", cfg.strokeVariationMm)} mm")
                    Slider(
                        value = cfg.strokeVariationMm.toFloat(),
                        onValueChange = { v -> viewModel.updatePageConfig({ it.copy(strokeVariationMm = v.toDouble()) }) },
                        valueRange = 0f..0.8f,
                    )

                    Text("Humanization: ${(cfg.humanization * 100).roundToInt()}%")
                    Slider(
                        value = cfg.humanization.toFloat(),
                        onValueChange = { v -> viewModel.updatePageConfig({ it.copy(humanization = v.toDouble()) }) },
                        valueRange = 0f..1f,
                    )
                }
            }

            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text("Omit Secondary Strokes", style = MaterialTheme.typography.bodyLarge)
                            Text(
                                "Fast mode: omits dots on i/j and crossbars on t/f/T.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Switch(
                            checked = cfg.omitSecondaryStrokes,
                            onCheckedChange = { checked ->
                                viewModel.updatePageConfig({ it.copy(omitSecondaryStrokes = checked) })
                            },
                        )
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text("Continuous Word Paths", style = MaterialTheme.typography.bodyLarge)
                            Text(
                                "Chains all strokes inside each source word into one pen-down path.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Switch(
                            checked = cfg.continuousWordPaths,
                            onCheckedChange = { checked ->
                                viewModel.updatePageConfig({ it.copy(continuousWordPaths = checked) })
                            },
                        )
                    }
                }
            }

            Spacer(Modifier.height(4.dp))
            Button(
                onClick = {
                    if (hasManualEdits) showOverwriteDialog = true
                    else {
                        viewModel.generateHandwritingNow(forceOverwriteManualEdits = true)
                        onOpenPreview()
                    }
                },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Apply & Preview Handwriting")
            }
        }
    }
}

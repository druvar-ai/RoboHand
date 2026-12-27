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
                                onClick = {
                                    viewModel.updatePageConfig({ it.copy(orientation = orient) })
                                },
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
                                "Effective spacing: ${cfg.effectiveLineSpacingMm()} mm",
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
                }
            }

            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        "Handwriting Scale: ${cfg.handwritingScalePct}% (${String.format("%.1f", cfg.scaledWritingSizeMm())} mm)",
                        style = MaterialTheme.typography.titleSmall,
                    )
                    Slider(
                        value = cfg.handwritingScalePct.toFloat(),
                        onValueChange = { v ->
                            viewModel.updatePageConfig(
                                { it.copy(handwritingScalePct = v.roundToInt()) },
                                debounce = true,
                            )
                        },
                        valueRange = 60f..160f,
                    )

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text("Omit Secondary Strokes", style = MaterialTheme.typography.bodyLarge)
                            Text(
                                "Fast mode: omits dots on i/j and crossbars on t/f/T while keeping word continuity.",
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
                }
            }

            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text("Page Geometry Summary", style = MaterialTheme.typography.titleSmall)
                    Text(
                        "Size: ${cfg.effectiveWidthMm()} × ${cfg.effectiveHeightMm()} mm",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    Text(
                        "Margins (L/R/T/B): ${cfg.marginLeftMm} / ${cfg.marginRightMm} / ${cfg.marginTopMm} / ${cfg.marginBottomMm} mm",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }

            Spacer(Modifier.height(4.dp))
            Button(
                onClick = {
                    viewModel.generateHandwritingNow()
                    onOpenPreview()
                },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Apply & Preview Handwriting")
            }
        }
    }
}

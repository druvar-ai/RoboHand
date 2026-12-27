package com.handwritestudio.app.ui.navigation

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
import androidx.compose.material3.OutlinedTextField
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
import androidx.compose.ui.unit.dp
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import com.handwritestudio.app.ui.screens.DocumentImportScreen
import com.handwritestudio.app.ui.screens.ExportScreen
import com.handwritestudio.app.ui.screens.HandwritingPreviewScreen
import com.handwritestudio.app.ui.screens.HandwritingProfilesScreen
import com.handwritestudio.app.ui.screens.PageConfigScreen
import com.handwritestudio.app.ui.screens.ScannerScreen
import com.handwritestudio.app.ui.screens.TextEditorScreen
import com.handwritestudio.app.ui.viewmodel.MainViewModel
import com.handwritestudio.app.ui.viewmodel.ScannerViewModel

enum class AppRoute(val route: String, val title: String, val phaseLabel: String) {
    HOME("home", "Home", "v1.1.0 Active"),
    PROJECTS("projects", "Projects", "Active (Room SQLite)"),
    SCANNER("scanner", "Scan & Create PDF", "Active (CameraX, Crop, Enhance, Offline OCR)"),
    DOCUMENT_IMPORT("document_import", "Document Import", "Active (TXT / DOCX / Text & Scanned PDF)"),
    TEXT_EDITOR("text_editor", "Text Editor", "Active (Find & Undo/Redo)"),
    HANDWRITING_PROFILES("handwriting_profiles", "Handwriting Profiles", "Active (Personal Capture & JSON Import)"),
    PAGE_CONFIG("page_config", "Page Configuration", "Active (Presets & Ruling)"),
    HANDWRITING_SETTINGS("handwriting_settings", "Handwriting Settings", "Active (Slant, Spacing, Continuity)"),
    HANDWRITING_PREVIEW("handwriting_preview", "Handwriting Preview", "Active (Select, Drag, Edit, Compact)"),
    EXPORT("export", "Export (PDF & G-Code)", "Active (Vector PDF & Single .gcode)"),
    PRINTER_CONFIG("printer_config", "Printer Configuration", "Kobra 2 Neo Seeded"),
    SETTINGS("settings", "Application Settings", "Offline-First Policy"),
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HandWriteNavHost(
    viewModel: MainViewModel,
    scannerViewModel: ScannerViewModel,
) {
    val navController = rememberNavController()
    val projects by viewModel.projects.collectAsState()
    val machines by viewModel.machineProfiles.collectAsState()
    val status by viewModel.statusMessage.collectAsState()
    val activeProject by viewModel.activeProject.collectAsState()
    val activeProfile by viewModel.activeProfileEntity.collectAsState()

    NavHost(navController = navController, startDestination = AppRoute.HOME.route) {
        composable(AppRoute.HOME.route) {
            Scaffold(
                topBar = { TopAppBar(title = { Text("HandWrite Studio") }) },
            ) { inner ->
                LazyColumn(
                    modifier = Modifier.fillMaxSize().padding(inner).padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    item {
                        Text(
                            text = status,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Spacer(Modifier.height(4.dp))
                        Text(
                            text = "Projects: ${projects.size}  |  Machines: ${machines.size}  |  Engine: ${if (viewModel.engineReadyOffline) "Ready" else "Missing"}",
                            style = MaterialTheme.typography.titleSmall,
                        )
                        Text(
                            text = "Profile: ${activeProfile?.name ?: "Default Parametric"}" +
                                (activeProject?.let { "  |  Project: ${it.name}" } ?: ""),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.primary,
                        )
                    }
                    items(AppRoute.entries.filter { it != AppRoute.HOME }) { dest ->
                        Card(
                            onClick = { navController.navigate(dest.route) },
                            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column(Modifier.padding(16.dp)) {
                                Text(dest.title, style = MaterialTheme.typography.titleMedium)
                                Text(
                                    dest.phaseLabel,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                }
            }
        }

        composable(AppRoute.PROJECTS.route) {
            var newName by remember { mutableStateOf("") }
            Scaffold(
                topBar = {
                    TopAppBar(
                        title = { Text("Projects (Local Room DB)") },
                        navigationIcon = {
                            TextButton(onClick = { navController.popBackStack() }) { Text("Back") }
                        },
                    )
                },
            ) { inner ->
                Column(Modifier.fillMaxSize().padding(inner).padding(16.dp)) {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(
                            value = newName,
                            onValueChange = { newName = it },
                            label = { Text("Project name") },
                            singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                        Button(
                            onClick = {
                                if (newName.isNotBlank()) {
                                    viewModel.createProject(newName)
                                    newName = ""
                                }
                            },
                            modifier = Modifier.padding(top = 8.dp),
                        ) { Text("Create") }
                    }
                    Spacer(Modifier.height(12.dp))
                    LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        items(projects, key = { it.id }) { proj ->
                            Card(
                                onClick = {
                                    viewModel.selectProject(proj)
                                    navController.navigate(AppRoute.TEXT_EDITOR.route)
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Row(
                                    Modifier.fillMaxWidth().padding(14.dp),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                ) {
                                    Column(Modifier.weight(1f)) {
                                        Text(proj.name, style = MaterialTheme.typography.titleMedium)
                                        Text(
                                            proj.projectDir,
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            maxLines = 1,
                                        )
                                    }
                                    TextButton(onClick = { viewModel.deleteProject(proj) }) {
                                        Text("Delete", color = MaterialTheme.colorScheme.error)
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        composable(AppRoute.SCANNER.route) {
            ScannerScreen(
                scannerVm = scannerViewModel,
                mainVm = viewModel,
                onBack = { navController.popBackStack() },
                onOpenTextEditor = { navController.navigate(AppRoute.TEXT_EDITOR.route) },
            )
        }

        composable(AppRoute.DOCUMENT_IMPORT.route) {
            DocumentImportScreen(
                viewModel = viewModel,
                onBack = { navController.popBackStack() },
                onImportedOpenEditor = { navController.navigate(AppRoute.TEXT_EDITOR.route) },
                onOpenScanner = { navController.navigate(AppRoute.SCANNER.route) },
            )
        }

        composable(AppRoute.TEXT_EDITOR.route) {
            TextEditorScreen(
                viewModel = viewModel,
                onBack = { navController.popBackStack() },
                onOpenPreview = { navController.navigate(AppRoute.HANDWRITING_PREVIEW.route) },
            )
        }

        composable(AppRoute.HANDWRITING_PROFILES.route) {
            HandwritingProfilesScreen(
                viewModel = viewModel,
                onBack = { navController.popBackStack() },
            )
        }

        composable(AppRoute.PAGE_CONFIG.route) {
            PageConfigScreen(
                viewModel = viewModel,
                onBack = { navController.popBackStack() },
                onOpenPreview = { navController.navigate(AppRoute.HANDWRITING_PREVIEW.route) },
            )
        }

        composable(AppRoute.HANDWRITING_SETTINGS.route) {
            PageConfigScreen(
                viewModel = viewModel,
                onBack = { navController.popBackStack() },
                onOpenPreview = { navController.navigate(AppRoute.HANDWRITING_PREVIEW.route) },
            )
        }

        composable(AppRoute.HANDWRITING_PREVIEW.route) {
            HandwritingPreviewScreen(
                viewModel = viewModel,
                onBack = { navController.popBackStack() },
            )
        }

        composable(AppRoute.EXPORT.route) {
            ExportScreen(
                viewModel = viewModel,
                onBack = { navController.popBackStack() },
            )
        }

        listOf(AppRoute.PRINTER_CONFIG, AppRoute.SETTINGS).forEach { dest ->
            composable(dest.route) {
                Scaffold(
                    topBar = {
                        TopAppBar(
                            title = { Text(dest.title) },
                            navigationIcon = {
                                TextButton(onClick = { navController.popBackStack() }) { Text("Back") }
                            },
                        )
                    },
                ) { inner ->
                    Column(Modifier.fillMaxSize().padding(inner).padding(20.dp)) {
                        Text(dest.title, style = MaterialTheme.typography.headlineSmall)
                        Spacer(Modifier.height(8.dp))
                        Text(
                            if (dest == AppRoute.SETTINGS) {
                                "Offline-first storage active. No INTERNET permission declared; allowBackup=false. Engine: ${viewModel.engineId}."
                            } else {
                                "Seeded machine: Anycubic Kobra 2 Neo\n" +
                                    "origin_x=50 mm, origin_y=10 mm\n" +
                                    "pen_offset_x=+50 mm, pen_offset_z=-10 mm\n" +
                                    "usable X[0, 210], Y[10, 210] mm\n" +
                                    "speeds: writing F2100, travel F5400, Z F600 mm/min"
                            },
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        }
    }
}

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
import com.handwritestudio.app.ui.viewmodel.MainViewModel

enum class AppRoute(val route: String, val title: String, val phaseLabel: String) {
    HOME("home", "Home", "Phase 1 Foundation"),
    PROJECTS("projects", "Projects", "Active (Room SQLite)"),
    DOCUMENT_IMPORT("document_import", "Document Import", "Phase 2 Planned"),
    TEXT_EDITOR("text_editor", "Text Editor", "Phase 2 Planned"),
    HANDWRITING_PROFILES("handwriting_profiles", "Handwriting Profiles", "Phase 3 Planned"),
    HANDWRITING_SETTINGS("handwriting_settings", "Handwriting Settings", "Phase 3 Planned"),
    PAGE_CONFIG("page_config", "Page Configuration", "Phase 2 Planned"),
    HANDWRITING_PREVIEW("handwriting_preview", "Handwriting Preview", "Phase 3 Planned"),
    PRINTER_CONFIG("printer_config", "Printer Configuration", "Phase 4 Planned"),
    EXPORT("export", "Export (PDF & G-Code)", "Phase 4 Planned"),
    SETTINGS("settings", "Application Settings", "Phase 1 Foundation"),
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HandWriteNavHost(viewModel: MainViewModel) {
    val navController = rememberNavController()
    val projects by viewModel.projects.collectAsState()
    val machines by viewModel.machineProfiles.collectAsState()
    val status by viewModel.statusMessage.collectAsState()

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
                            text = "Offline projects: ${projects.size}  |  Machine profiles: ${machines.size}",
                            style = MaterialTheme.typography.titleSmall,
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
                            Card(Modifier.fillMaxWidth()) {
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

        AppRoute.entries.filter { it != AppRoute.HOME && it != AppRoute.PROJECTS }.forEach { dest ->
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
                            "Status: ${dest.phaseLabel}. This Phase 1 foundation screen is wired into offline-first navigation and will be implemented in the corresponding phase.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        }
    }
}

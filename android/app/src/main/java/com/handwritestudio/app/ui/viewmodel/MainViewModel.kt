package com.handwritestudio.app.ui.viewmodel

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import com.handwritestudio.app.data.db.MachineProfileEntity
import com.handwritestudio.app.data.db.ProjectEntity
import com.handwritestudio.app.data.repository.HandWriteRepository
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch

class MainViewModel(
    private val repository: HandWriteRepository,
) : ViewModel() {

    val projects: StateFlow<List<ProjectEntity>> = repository.observeProjects()
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), emptyList())

    val machineProfiles: StateFlow<List<MachineProfileEntity>> = repository.observeMachineProfiles()
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), emptyList())

    private val _statusMessage = MutableStateFlow("Offline-first mode active (Room SQLite)")
    val statusMessage: StateFlow<String> = _statusMessage.asStateFlow()

    fun createProject(name: String) {
        viewModelScope.launch {
            runCatching { repository.createProject(name) }
                .onSuccess { _statusMessage.value = "Created project '$name' locally." }
                .onFailure { _statusMessage.value = "Failed: ${it.message}" }
        }
    }

    fun deleteProject(project: ProjectEntity) {
        viewModelScope.launch {
            runCatching { repository.deleteProject(project) }
                .onSuccess { _statusMessage.value = "Deleted '${project.name}'." }
                .onFailure { _statusMessage.value = "Delete failed: ${it.message}" }
        }
    }

    companion object {
        fun factory(repository: HandWriteRepository): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T {
                    return MainViewModel(repository) as T
                }
            }
    }
}

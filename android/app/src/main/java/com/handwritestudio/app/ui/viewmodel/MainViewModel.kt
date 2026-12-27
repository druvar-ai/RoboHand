package com.handwritestudio.app.ui.viewmodel

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import com.handwritestudio.app.data.db.MachineProfileEntity
import com.handwritestudio.app.data.db.ProjectEntity
import com.handwritestudio.app.data.repository.HandWriteRepository
import com.handwritestudio.app.data.storage.LocalFileStore
import com.handwritestudio.app.domain.editor.SearchMatch
import com.handwritestudio.app.domain.editor.TextSearchHelper
import com.handwritestudio.app.domain.engine.HandwritingEngine
import com.handwritestudio.app.domain.engine.SynthesisRequest
import com.handwritestudio.app.domain.engine.SynthesizedPage
import com.handwritestudio.app.domain.model.PageConfig
import com.handwritestudio.app.domain.model.PaperPreset
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.util.concurrent.atomic.AtomicLong

class MainViewModel(
    private val repository: HandWriteRepository,
    private val engine: HandwritingEngine,
    private val fileStore: LocalFileStore,
) : ViewModel() {

    val projects: StateFlow<List<ProjectEntity>> = repository.observeProjects()
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), emptyList())

    val machineProfiles: StateFlow<List<MachineProfileEntity>> = repository.observeMachineProfiles()
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), emptyList())

    private val _statusMessage = MutableStateFlow("Offline-first mode active (Room SQLite)")
    val statusMessage: StateFlow<String> = _statusMessage.asStateFlow()

    private val _activeProject = MutableStateFlow<ProjectEntity?>(null)
    val activeProject: StateFlow<ProjectEntity?> = _activeProject.asStateFlow()

    private val _editorText = MutableStateFlow("Hello, my name is significance lowercase.")
    val editorText: StateFlow<String> = _editorText.asStateFlow()

    private val _textRevision = MutableStateFlow(0L)
    val textRevision: StateFlow<Long> = _textRevision.asStateFlow()

    private val _pageConfig = MutableStateFlow(PageConfig())
    val pageConfig: StateFlow<PageConfig> = _pageConfig.asStateFlow()

    private val _generatedPages = MutableStateFlow<List<SynthesizedPage>>(emptyList())
    val generatedPages: StateFlow<List<SynthesizedPage>> = _generatedPages.asStateFlow()

    private val _selectedPageIndex = MutableStateFlow(0)
    val selectedPageIndex: StateFlow<Int> = _selectedPageIndex.asStateFlow()

    private val _isGenerating = MutableStateFlow(false)
    val isGenerating: StateFlow<Boolean> = _isGenerating.asStateFlow()

    private val _searchQuery = MutableStateFlow("")
    val searchQuery: StateFlow<String> = _searchQuery.asStateFlow()

    private val _searchMatches = MutableStateFlow<List<SearchMatch>>(emptyList())
    val searchMatches: StateFlow<List<SearchMatch>> = _searchMatches.asStateFlow()

    private val _activeSearchIndex = MutableStateFlow(-1)
    val activeSearchIndex: StateFlow<Int> = _activeSearchIndex.asStateFlow()

    private val _selectedWordId = MutableStateFlow<String?>(null)
    val selectedWordId: StateFlow<String?> = _selectedWordId.asStateFlow()

    private val requestCounter = AtomicLong(0L)
    private var generationJob: Job? = null

    val engineId: String get() = engine.engineId
    val engineReadyOffline: Boolean get() = engine.isReadyOffline

    fun createProject(name: String) {
        viewModelScope.launch {
            runCatching { repository.createProject(name) }
                .onSuccess { newId ->
                    _activeProject.value = projects.value.firstOrNull { it.id == newId }
                    _statusMessage.value = "Created project '$name' locally."
                }
                .onFailure { _statusMessage.value = "Failed: ${it.message}" }
        }
    }

    fun selectProject(project: ProjectEntity) {
        _activeProject.value = project
        viewModelScope.launch {
            val loaded = withContext(Dispatchers.IO) {
                val file = File(project.projectDir, "document.txt")
                if (file.exists()) file.readText(Charsets.UTF_8) else ""
            }
            if (loaded.isNotEmpty()) {
                _editorText.value = loaded
                _textRevision.value += 1
                recomputeSearch(_searchQuery.value, loaded)
            }
            _statusMessage.value = "Opened project '${project.name}'."
        }
    }

    fun deleteProject(project: ProjectEntity) {
        viewModelScope.launch {
            runCatching { repository.deleteProject(project) }
                .onSuccess {
                    if (_activeProject.value?.id == project.id) _activeProject.value = null
                    _statusMessage.value = "Deleted '${project.name}'."
                }
                .onFailure { _statusMessage.value = "Delete failed: ${it.message}" }
        }
    }

    fun updateEditorText(newText: String, scheduleSave: Boolean = true) {
        _editorText.value = newText
        _textRevision.value += 1
        recomputeSearch(_searchQuery.value, newText)
        if (scheduleSave) {
            val proj = _activeProject.value
            if (proj != null) {
                viewModelScope.launch(Dispatchers.IO) {
                    runCatching {
                        fileStore.atomicWriteText(File(proj.projectDir, "document.txt"), newText)
                    }
                }
            }
        }
    }

    fun importPlainText(filename: String, content: String) {
        updateEditorText(content)
        _statusMessage.value = "Imported '$filename' (${content.length} chars)."
        generateHandwritingNow()
    }

    fun updateSearchQuery(query: String) {
        _searchQuery.value = query
        recomputeSearch(query, _editorText.value)
    }

    fun nextSearchMatch() {
        val matches = _searchMatches.value
        _activeSearchIndex.value = TextSearchHelper.nextIndex(_activeSearchIndex.value, matches.size)
    }

    fun prevSearchMatch() {
        val matches = _searchMatches.value
        _activeSearchIndex.value = TextSearchHelper.prevIndex(_activeSearchIndex.value, matches.size)
    }

    private fun recomputeSearch(query: String, text: String) {
        val matches = TextSearchHelper.findAllMatches(text, query)
        _searchMatches.value = matches
        _activeSearchIndex.value = if (matches.isEmpty()) -1 else 0
    }

    fun selectPreset(preset: PaperPreset) {
        _pageConfig.value = _pageConfig.value.copy(
            preset = preset,
            widthMm = preset.widthMm,
            heightMm = preset.heightMm,
            paperType = preset.defaultPaperType,
            ruleSpacingMm = preset.defaultRuleSpacingMm,
        )
        scheduleDebouncedGeneration()
    }

    fun updatePageConfig(transform: (PageConfig) -> PageConfig, debounce: Boolean = true) {
        _pageConfig.value = transform(_pageConfig.value)
        if (debounce) {
            scheduleDebouncedGeneration()
        } else {
            generateHandwritingNow()
        }
    }

    fun selectPageIndex(index: Int) {
        val total = _generatedPages.value.size
        if (total > 0) {
            _selectedPageIndex.value = index.coerceIn(0, total - 1)
            _selectedWordId.value = null
        }
    }

    fun selectWordId(wordId: String?) {
        _selectedWordId.value = wordId
    }

    /**
     * Single-flight, debounced, latest-request-wins async handwriting generation.
     */
    fun scheduleDebouncedGeneration(delayMs: Long = 300L) {
        val reqId = requestCounter.incrementAndGet()
        generationJob?.cancel()
        generationJob = viewModelScope.launch {
            delay(delayMs)
            runGeneration(reqId)
        }
    }

    fun generateHandwritingNow() {
        val reqId = requestCounter.incrementAndGet()
        generationJob?.cancel()
        generationJob = viewModelScope.launch {
            runGeneration(reqId)
        }
    }

    private suspend fun runGeneration(reqId: Long) {
        _isGenerating.value = true
        val cfg = _pageConfig.value
        val req = SynthesisRequest(
            text = _editorText.value,
            pageWidthMm = cfg.effectiveWidthMm(),
            pageHeightMm = cfg.effectiveHeightMm(),
            marginLeftMm = cfg.marginLeftMm,
            marginRightMm = cfg.marginRightMm,
            marginTopMm = cfg.marginTopMm,
            marginBottomMm = cfg.marginBottomMm,
            writingSizeMm = cfg.scaledWritingSizeMm(),
            omitSecondaryStrokes = cfg.omitSecondaryStrokes,
        )
        val result = engine.synthesize(req)
        if (reqId != requestCounter.get()) return // stale result rejected
        result
            .onSuccess { pages ->
                _generatedPages.value = pages
                if (_selectedPageIndex.value >= pages.size) {
                    _selectedPageIndex.value = (pages.size - 1).coerceAtLeast(0)
                }
                val totalStrokes = pages.sumOf { it.strokes.size }
                _statusMessage.value = "Generated ${pages.size} page(s), $totalStrokes stroke(s) offline."
            }
            .onFailure { err ->
                _statusMessage.value = "Generation failed: ${err.message}"
            }
        _isGenerating.value = false
    }

    companion object {
        fun factory(
            repository: HandWriteRepository,
            engine: HandwritingEngine,
            fileStore: LocalFileStore,
        ): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T {
                    return MainViewModel(repository, engine, fileStore) as T
                }
            }
    }
}

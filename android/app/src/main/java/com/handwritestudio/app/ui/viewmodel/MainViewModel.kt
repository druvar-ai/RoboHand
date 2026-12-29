package com.handwritestudio.app.ui.viewmodel

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import com.handwritestudio.app.data.db.HandwritingProfileEntity
import com.handwritestudio.app.data.db.MachineProfileEntity
import com.handwritestudio.app.data.db.ProjectEntity
import com.handwritestudio.app.data.repository.HandWriteRepository
import com.handwritestudio.app.data.storage.LocalFileStore
import com.handwritestudio.app.domain.editor.DocumentEditorOps
import com.handwritestudio.app.domain.editor.SearchMatch
import com.handwritestudio.app.domain.editor.TextSearchHelper
import com.handwritestudio.app.domain.engine.HandwritingEngine
import com.handwritestudio.app.domain.engine.SynthesisRequest
import com.handwritestudio.app.domain.engine.SynthesizedPage
import com.handwritestudio.app.domain.export.FinalHandwrittenDocument
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.model.PageConfig
import com.handwritestudio.app.domain.model.PaperPreset
import com.handwritestudio.app.domain.profile.ExtractedCharacterSample
import com.handwritestudio.app.domain.profile.HandwritingSampleExtractor
import com.handwritestudio.app.domain.profile.PersonalHandwritingProfile
import com.handwritestudio.app.domain.profile.PersonalStyleFeatures
import com.handwritestudio.app.domain.profile.SampleExtractionResult
import com.handwritestudio.app.domain.scanner.ImageProcessor
import com.handwritestudio.app.domain.storage.GeometryStore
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

    val handwritingProfiles: StateFlow<List<HandwritingProfileEntity>> =
        repository.observeHandwritingProfiles()
            .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), emptyList())

    val machineProfiles: StateFlow<List<MachineProfileEntity>> = repository.observeMachineProfiles()
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), emptyList())

    private val _statusMessage = MutableStateFlow("Offline-first mode active (Room SQLite)")
    val statusMessage: StateFlow<String> = _statusMessage.asStateFlow()

    private val _activeProject = MutableStateFlow<ProjectEntity?>(null)
    val activeProject: StateFlow<ProjectEntity?> = _activeProject.asStateFlow()

    private val _activeProfileEntity = MutableStateFlow<HandwritingProfileEntity?>(null)
    val activeProfileEntity: StateFlow<HandwritingProfileEntity?> = _activeProfileEntity.asStateFlow()

    private val _activeProfileData = MutableStateFlow<PersonalHandwritingProfile?>(null)
    val activeProfileData: StateFlow<PersonalHandwritingProfile?> = _activeProfileData.asStateFlow()

    private val _pendingSampleExtraction = MutableStateFlow<SampleExtractionResult?>(null)
    val pendingSampleExtraction: StateFlow<SampleExtractionResult?> = _pendingSampleExtraction.asStateFlow()

    private val _isExtractingSamples = MutableStateFlow(false)
    val isExtractingSamples: StateFlow<Boolean> = _isExtractingSamples.asStateFlow()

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

    private val _hasManualEdits = MutableStateFlow(false)
    val hasManualEdits: StateFlow<Boolean> = _hasManualEdits.asStateFlow()

    private val _searchQuery = MutableStateFlow("")
    val searchQuery: StateFlow<String> = _searchQuery.asStateFlow()

    private val _searchMatches = MutableStateFlow<List<SearchMatch>>(emptyList())
    val searchMatches: StateFlow<List<SearchMatch>> = _searchMatches.asStateFlow()

    private val _activeSearchIndex = MutableStateFlow(-1)
    val activeSearchIndex: StateFlow<Int> = _activeSearchIndex.asStateFlow()

    // Authoritative multi-selection sets
    private val _selectedWordIds = MutableStateFlow<Set<String>>(emptySet())
    val selectedWordIds: StateFlow<Set<String>> = _selectedWordIds.asStateFlow()

    private val _selectedLineIds = MutableStateFlow<Set<String>>(emptySet())
    val selectedLineIds: StateFlow<Set<String>> = _selectedLineIds.asStateFlow()

    // Document-level undo/redo for interactive geometry edits
    private val geometryUndoStack = ArrayDeque<List<SynthesizedPage>>()
    private val geometryRedoStack = ArrayDeque<List<SynthesizedPage>>()

    private val _canUndoGeometry = MutableStateFlow(false)
    val canUndoGeometry: StateFlow<Boolean> = _canUndoGeometry.asStateFlow()

    private val _canRedoGeometry = MutableStateFlow(false)
    val canRedoGeometry: StateFlow<Boolean> = _canRedoGeometry.asStateFlow()

    private val requestCounter = AtomicLong(0L)
    private var generationJob: Job? = null

    val engineId: String get() = engine.engineId
    val engineReadyOffline: Boolean get() = engine.isReadyOffline

    // --- Projects ---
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
            val (loadedText, loadedPages) = withContext(Dispatchers.IO) {
                val txtFile = File(project.projectDir, "document.txt")
                val geomFile = File(project.projectDir, "geometry.hwsg")
                val txt = if (txtFile.exists()) txtFile.readText(Charsets.UTF_8) else ""
                val pgs = GeometryStore.loadPagesOrNull(geomFile)
                txt to pgs
            }
            if (loadedText.isNotEmpty()) {
                _editorText.value = loadedText
                _textRevision.value += 1
                recomputeSearch(_searchQuery.value, loadedText)
            }
            if (loadedPages != null && loadedPages.isNotEmpty()) {
                _generatedPages.value = loadedPages
                _selectedPageIndex.value = 0
                _hasManualEdits.value = true
                _statusMessage.value = "Restored '${project.name}' with ${loadedPages.size} saved page(s)."
            } else {
                _statusMessage.value = "Opened project '${project.name}'."
            }
        }
    }

    private fun persistActiveGeometryAsync() {
        val proj = _activeProject.value ?: return
        val pagesSnapshot = _generatedPages.value
        if (pagesSnapshot.isEmpty()) return
        viewModelScope.launch(Dispatchers.IO) {
            runCatching {
                GeometryStore.savePagesAtomic(File(proj.projectDir, "geometry.hwsg"), pagesSnapshot)
            }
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

    // --- Personal Handwriting Profiles ---
    fun createPersonalProfile(name: String, features: PersonalStyleFeatures = PersonalStyleFeatures()) {
        viewModelScope.launch {
            val profileData = PersonalHandwritingProfile(name = name.trim(), features = features)
            runCatching {
                repository.createHandwritingProfile(
                    name = profileData.name,
                    initialJson = profileData.toJsonString(),
                    templateCount = 0,
                )
            }.onSuccess {
                _statusMessage.value = "Created personal profile '${profileData.name}'."
            }.onFailure {
                _statusMessage.value = "Create profile failed: ${it.message}"
            }
        }
    }

    fun renamePersonalProfile(entity: HandwritingProfileEntity, newName: String) {
        viewModelScope.launch {
            runCatching { repository.renameHandwritingProfile(entity, newName) }
                .onSuccess {
                    if (_activeProfileEntity.value?.id == entity.id) {
                        _activeProfileEntity.value = entity.copy(name = newName.trim())
                    }
                    _statusMessage.value = "Renamed profile to '${newName.trim()}'."
                }
                .onFailure { _statusMessage.value = "Rename failed: ${it.message}" }
        }
    }

    fun deletePersonalProfile(entity: HandwritingProfileEntity) {
        viewModelScope.launch {
            runCatching { repository.deleteHandwritingProfile(entity) }
                .onSuccess {
                    if (_activeProfileEntity.value?.id == entity.id) {
                        _activeProfileEntity.value = null
                        _activeProfileData.value = null
                    }
                    _statusMessage.value = "Deleted profile '${entity.name}'."
                }
                .onFailure { _statusMessage.value = "Delete profile failed: ${it.message}" }
        }
    }

    fun selectPersonalProfile(entity: HandwritingProfileEntity?) {
        _activeProfileEntity.value = entity
        if (entity == null) {
            _activeProfileData.value = null
            _statusMessage.value = "Switched to default parametric handwriting."
            scheduleDebouncedGeneration(100L)
            return
        }
        viewModelScope.launch {
            val parsed = withContext(Dispatchers.IO) {
                runCatching {
                    val text = File(entity.profileJsonPath).readText(Charsets.UTF_8)
                    PersonalHandwritingProfile.fromJsonString(text)
                }.getOrElse { PersonalHandwritingProfile(name = entity.name) }
            }
            _activeProfileData.value = parsed
            _pageConfig.value = _pageConfig.value.copy(
                slantDeg = parsed.features.slantDeg,
                charSpacingFactor = parsed.features.charSpacingFactor,
                wordSpacingFactor = parsed.features.wordSpacingFactor,
                baselineVariationMm = parsed.features.baselineVariationMm,
                strokeVariationMm = parsed.features.strokeVariationMm,
                humanization = parsed.features.humanization,
            )
            _statusMessage.value = "Active profile: '${entity.name}' (${parsed.templateCount} custom glyph(s))."
            scheduleDebouncedGeneration(100L)
        }
    }

    fun saveCapturedGlyphSample(ch: Char, rawStrokes: List<List<Point2D>>) {
        val entity = _activeProfileEntity.value ?: run {
            _statusMessage.value = "Select or create a personal profile first."
            return
        }
        val tpl = PersonalHandwritingProfile.normalizeCapturedStrokes(rawStrokes) ?: run {
            _statusMessage.value = "Draw at least one clear stroke before saving."
            return
        }
        val current = _activeProfileData.value ?: PersonalHandwritingProfile(name = entity.name)
        val updated = current.copy(customGlyphs = current.customGlyphs + (ch to tpl))
        _activeProfileData.value = updated
        viewModelScope.launch {
            runCatching {
                repository.updateHandwritingProfileData(
                    profile = entity,
                    profileJson = updated.toJsonString(),
                    templateCount = updated.templateCount,
                    featuresJson = updated.featuresJson(),
                )
            }.onSuccess {
                _statusMessage.value = "Saved personal sample for '$ch' (${updated.templateCount} custom glyphs)."
            }.onFailure {
                _statusMessage.value = "Save sample failed: ${it.message}"
            }
        }
    }

    fun importDesktopProfileJson(jsonText: String) {
        viewModelScope.launch {
            runCatching {
                val parsed = PersonalHandwritingProfile.fromJsonString(jsonText)
                val uniqueName = "${parsed.name}_${System.currentTimeMillis() % 10000}"
                repository.createHandwritingProfile(
                    name = uniqueName,
                    description = "Imported compatible profile JSON",
                    initialJson = parsed.copy(name = uniqueName).toJsonString(),
                    templateCount = parsed.templateCount,
                )
                parsed
            }.onSuccess { parsed ->
                _statusMessage.value = "Imported profile '${parsed.name}' (${parsed.templateCount} glyph overrides)."
            }.onFailure {
                _statusMessage.value = "Profile import failed: ${it.message}"
            }
        }
    }

    /**
     * Extracts real centerline vector glyphs and personal style features from a sample
     * photograph file using EXIF correction -> perspective crop -> adaptive blue/black ink
     * segmentation -> ruled-line removal -> Zhang-Suen thinning -> stroke tracing -> RDP.
     */
    fun extractSamplesFromPhotoFile(
        sampleFile: File,
        referenceText: String?,
        removeRuledLines: Boolean = true,
    ) {
        viewModelScope.launch {
            _isExtractingSamples.value = true
            runCatching {
                withContext(Dispatchers.Default) {
                    val base = ImageProcessor.decodeSampledWithExif(sampleFile, maxDim = 1400)
                    val (quad, found) = ImageProcessor.detectDocumentBoundsFromBitmap(base)
                    val cropped = if (found) ImageProcessor.applyPerspectiveCrop(base, quad) else base
                    if (cropped !== base) base.recycle()
                    try {
                        val w = cropped.width
                        val h = cropped.height
                        val argb = IntArray(w * h)
                        cropped.getPixels(argb, 0, w, 0, 0, w, h)
                        val (grid, removed) = HandwritingSampleExtractor.segmentInkFromArgb(
                            argb = argb,
                            width = w,
                            height = h,
                            removeRuledLines = removeRuledLines,
                        )
                        HandwritingSampleExtractor.extractFromBinaryGrid(
                            grid = grid,
                            guidedReferenceText = referenceText,
                            ruledLinesRemoved = removed,
                        )
                    } finally {
                        cropped.recycle()
                    }
                }
            }.onSuccess { result ->
                val existing = _pendingSampleExtraction.value
                val merged = if (existing == null) {
                    result
                } else {
                    SampleExtractionResult(
                        lineCount = existing.lineCount + result.lineCount,
                        characters = existing.characters + result.characters,
                        styleFeatures = result.styleFeatures,
                        ruledLinesRemoved = existing.ruledLinesRemoved + result.ruledLinesRemoved,
                    )
                }
                _pendingSampleExtraction.value = merged
                _statusMessage.value = "Added ${result.characters.size} char(s) (total pending: ${merged.characters.size} across ${merged.lineCount} line(s)). Review labels then tap Build Handwriting Profile."
            }.onFailure { err ->
                _statusMessage.value = "Sample extraction failed: ${err.message}"
            }
            _isExtractingSamples.value = false
        }
    }

    fun updateExtractedSampleLabel(index: Int, newLabel: Char?) {
        val cur = _pendingSampleExtraction.value ?: return
        if (index !in cur.characters.indices) return
        val updated = cur.characters.toMutableList()
        updated[index] = updated[index].copy(label = newLabel)
        _pendingSampleExtraction.value = cur.copy(characters = updated)
    }

    fun toggleExtractedSampleAccepted(index: Int) {
        val cur = _pendingSampleExtraction.value ?: return
        if (index !in cur.characters.indices) return
        val updated = cur.characters.toMutableList()
        updated[index] = updated[index].copy(accepted = !updated[index].accepted)
        _pendingSampleExtraction.value = cur.copy(characters = updated)
    }

    fun clearPendingSamples() {
        _pendingSampleExtraction.value = null
    }

    /**
     * Merges accepted extracted centerline glyphs + measured personal style features into
     * the currently active personal handwriting profile and persists atomically.
     */
    fun buildProfileFromPendingSamples() {
        val entity = _activeProfileEntity.value ?: run {
            _statusMessage.value = "Select or create a personal profile first."
            return
        }
        val extraction = _pendingSampleExtraction.value ?: return
        val acceptedLabeled = extraction.characters.filter { it.accepted && it.label != null }
        if (acceptedLabeled.isEmpty()) {
            _statusMessage.value = "Assign labels to at least one accepted character sample before building."
            return
        }
        val current = _activeProfileData.value ?: PersonalHandwritingProfile(name = entity.name)
        val mergedGlyphs = LinkedHashMap(current.customGlyphs)
        for (sample in acceptedLabeled) {
            mergedGlyphs[sample.label!!] = sample.template
        }
        val updated = current.copy(
            features = extraction.styleFeatures,
            customGlyphs = mergedGlyphs,
        )
        _activeProfileData.value = updated
        _pageConfig.value = _pageConfig.value.copy(
            slantDeg = updated.features.slantDeg,
            charSpacingFactor = updated.features.charSpacingFactor,
            wordSpacingFactor = updated.features.wordSpacingFactor,
            baselineVariationMm = updated.features.baselineVariationMm,
            strokeVariationMm = updated.features.strokeVariationMm,
            humanization = updated.features.humanization,
        )
        viewModelScope.launch {
            runCatching {
                repository.updateHandwritingProfileData(
                    profile = entity,
                    profileJson = updated.toJsonString(),
                    templateCount = updated.templateCount,
                    featuresJson = updated.featuresJson(),
                )
            }.onSuccess {
                _pendingSampleExtraction.value = null
                _statusMessage.value = "Built '${entity.name}' with ${updated.templateCount} personal glyph(s) (slant ${String.format("%.1f", updated.features.slantDeg)}°). Missing chars use parametric fallback."
            }.onFailure { err ->
                _statusMessage.value = "Build profile failed: ${err.message}"
            }
        }
    }

    // --- Text Editor & Search ---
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
        generateHandwritingNow(forceOverwriteManualEdits = true)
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

    // --- Page Config & Handwriting Settings ---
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
        if (debounce) scheduleDebouncedGeneration() else generateHandwritingNow(forceOverwriteManualEdits = true)
    }

    // --- Interactive Handwriting Editing ---
    fun selectPageIndex(index: Int) {
        val total = _generatedPages.value.size
        if (total > 0) {
            _selectedPageIndex.value = index.coerceIn(0, total - 1)
            clearSelection()
        }
    }

    fun toggleWordSelection(wordId: String, multi: Boolean) {
        _selectedLineIds.value = emptySet()
        _selectedWordIds.value = if (multi) {
            val cur = _selectedWordIds.value
            if (wordId in cur) cur - wordId else cur + wordId
        } else {
            setOf(wordId)
        }
    }

    fun toggleLineSelection(lineId: String, multi: Boolean) {
        _selectedWordIds.value = emptySet()
        _selectedLineIds.value = if (multi) {
            val cur = _selectedLineIds.value
            if (lineId in cur) cur - lineId else cur + lineId
        } else {
            setOf(lineId)
        }
    }

    fun clearSelection() {
        _selectedWordIds.value = emptySet()
        _selectedLineIds.value = emptySet()
    }

    private fun pushGeometryUndo() {
        geometryUndoStack.addLast(_generatedPages.value)
        if (geometryUndoStack.size > 30) geometryUndoStack.removeFirst()
        geometryRedoStack.clear()
        updateUndoRedoFlags()
    }

    private fun updateUndoRedoFlags() {
        _canUndoGeometry.value = geometryUndoStack.isNotEmpty()
        _canRedoGeometry.value = geometryRedoStack.isNotEmpty()
    }

    fun beginDragSnapshot() {
        if (_selectedWordIds.value.isNotEmpty() || _selectedLineIds.value.isNotEmpty()) {
            pushGeometryUndo()
        }
    }

    fun dragSelectedBy(dxMm: Double, dyMm: Double) {
        val idx = _selectedPageIndex.value
        val pages = _generatedPages.value
        if (idx !in pages.indices) return
        val updatedPage = DocumentEditorOps.translateSelected(
            page = pages[idx],
            selectedWordIds = _selectedWordIds.value,
            selectedLineIds = _selectedLineIds.value,
            dxMm = dxMm,
            dyMm = dyMm,
        )
        _generatedPages.value = pages.toMutableList().apply { set(idx, updatedPage) }
        _hasManualEdits.value = true
    }

    fun deleteSelected() {
        val idx = _selectedPageIndex.value
        val pages = _generatedPages.value
        if (idx !in pages.indices) return
        if (_selectedWordIds.value.isEmpty() && _selectedLineIds.value.isEmpty()) return
        pushGeometryUndo()
        val updatedPage = DocumentEditorOps.deleteSelected(
            pages[idx],
            _selectedWordIds.value,
            _selectedLineIds.value,
        )
        _generatedPages.value = pages.toMutableList().apply { set(idx, updatedPage) }
        clearSelection()
        _hasManualEdits.value = true
        persistActiveGeometryAsync()
        _statusMessage.value = "Deleted selected handwriting elements."
    }

    fun moveSelectedToPage(delta: Int) {
        val from = _selectedPageIndex.value
        val to = from + delta
        val pages = _generatedPages.value
        if (from !in pages.indices || to !in pages.indices) return
        if (_selectedWordIds.value.isEmpty() && _selectedLineIds.value.isEmpty()) return
        pushGeometryUndo()
        _generatedPages.value = DocumentEditorOps.moveSelectedToPage(
            pages, from, to, _selectedWordIds.value, _selectedLineIds.value,
        )
        _selectedPageIndex.value = to
        _hasManualEdits.value = true
        persistActiveGeometryAsync()
        _statusMessage.value = "Moved selected content to page ${to + 1}."
    }

    fun compactCurrentPageEmptySpace() {
        val idx = _selectedPageIndex.value
        val pages = _generatedPages.value
        if (idx !in pages.indices) return
        pushGeometryUndo()
        val compacted = DocumentEditorOps.compactVerticalEmptySpace(
            page = pages[idx],
            topMarginMm = _pageConfig.value.marginTopMm,
        )
        _generatedPages.value = pages.toMutableList().apply { set(idx, compacted) }
        _hasManualEdits.value = true
        persistActiveGeometryAsync()
        _statusMessage.value = "Compacted vertical empty space on page ${idx + 1}."
    }

    fun undoGeometry() {
        if (geometryUndoStack.isEmpty()) return
        geometryRedoStack.addLast(_generatedPages.value)
        _generatedPages.value = geometryUndoStack.removeLast()
        updateUndoRedoFlags()
    }

    fun redoGeometry() {
        if (geometryRedoStack.isEmpty()) return
        geometryUndoStack.addLast(_generatedPages.value)
        _generatedPages.value = geometryRedoStack.removeLast()
        updateUndoRedoFlags()
    }

    // --- Export Snapshot ---
    fun buildExportDocument(): FinalHandwrittenDocument {
        val pages = _generatedPages.value
        val title = _activeProject.value?.name ?: "HandWrite_Document"
        val words = _editorText.value.trim().split(Regex("\\s+")).count { it.isNotEmpty() }
        return FinalHandwrittenDocument(
            title = title,
            textRevision = _textRevision.value.toInt(),
            pages = pages,
            omitSecondaryStrokes = _pageConfig.value.omitSecondaryStrokes,
            wordCount = words,
        )
    }

    // --- Single-flight, latest-request-wins async generation ---
    fun scheduleDebouncedGeneration(delayMs: Long = 300L) {
        if (_hasManualEdits.value) return // protect manual edits from silent overwrite
        val reqId = requestCounter.incrementAndGet()
        val expectedTextRev = _textRevision.value
        val expectedProfileId = _activeProfileEntity.value?.id
        val expectedProjectId = _activeProject.value?.id
        generationJob?.cancel()
        generationJob = viewModelScope.launch {
            delay(delayMs)
            runGeneration(reqId, expectedTextRev, expectedProfileId, expectedProjectId)
        }
    }

    fun generateHandwritingNow(forceOverwriteManualEdits: Boolean = false) {
        if (forceOverwriteManualEdits) _hasManualEdits.value = false
        val reqId = requestCounter.incrementAndGet()
        val expectedTextRev = _textRevision.value
        val expectedProfileId = _activeProfileEntity.value?.id
        val expectedProjectId = _activeProject.value?.id
        generationJob?.cancel()
        generationJob = viewModelScope.launch {
            runGeneration(reqId, expectedTextRev, expectedProfileId, expectedProjectId)
        }
    }

    private suspend fun runGeneration(
        reqId: Long,
        expectedTextRev: Long,
        expectedProfileId: Long?,
        expectedProjectId: Long?,
    ) {
        _isGenerating.value = true
        val cfg = _pageConfig.value
        val customGlyphs = _activeProfileData.value?.customGlyphs ?: emptyMap()
        val req = SynthesisRequest(
            text = _editorText.value,
            pageWidthMm = cfg.effectiveWidthMm(),
            pageHeightMm = cfg.effectiveHeightMm(),
            marginLeftMm = cfg.marginLeftMm,
            marginRightMm = cfg.marginRightMm,
            marginTopMm = cfg.marginTopMm,
            marginBottomMm = cfg.marginBottomMm,
            writingSizeMm = cfg.scaledWritingSizeMm(),
            lineSpacingMm = cfg.effectiveLineSpacingMm(),
            charSpacingFactor = cfg.charSpacingFactor,
            wordSpacingFactor = cfg.wordSpacingFactor,
            slantDeg = cfg.slantDeg,
            baselineVariationMm = cfg.baselineVariationMm,
            strokeVariationMm = cfg.strokeVariationMm,
            humanization = cfg.humanization,
            omitSecondaryStrokes = cfg.omitSecondaryStrokes,
            continuousWordPaths = cfg.continuousWordPaths,
            customGlyphs = customGlyphs,
        )
        val result = engine.synthesize(req)
        if (reqId != requestCounter.get() ||
            expectedTextRev != _textRevision.value ||
            expectedProfileId != _activeProfileEntity.value?.id ||
            expectedProjectId != _activeProject.value?.id
        ) {
            return // stale result rejected
        }
        result
            .onSuccess { pages ->
                _generatedPages.value = pages
                _hasManualEdits.value = false
                geometryUndoStack.clear()
                geometryRedoStack.clear()
                updateUndoRedoFlags()
                clearSelection()
                if (_selectedPageIndex.value >= pages.size) {
                    _selectedPageIndex.value = (pages.size - 1).coerceAtLeast(0)
                }
                val totalStrokes = pages.sumOf { it.strokes.size }
                val profLabel = _activeProfileEntity.value?.name ?: "Default Parametric"
                persistActiveGeometryAsync()
                _statusMessage.value = "Generated ${pages.size} page(s), $totalStrokes stroke(s) [$profLabel]."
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

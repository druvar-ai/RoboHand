package com.handwritestudio.app.ui.viewmodel

import android.content.Context
import android.net.Uri
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import com.handwritestudio.app.data.repository.DocumentScannerRepository
import com.handwritestudio.app.domain.scanner.ImageProcessor
import com.handwritestudio.app.domain.scanner.OfflineOcrEngine
import com.handwritestudio.app.domain.scanner.ScanCropQuad
import com.handwritestudio.app.domain.scanner.ScanEnhancementParams
import com.handwritestudio.app.domain.scanner.ScanPageData
import com.handwritestudio.app.domain.scanner.ScannedPdfGenerator
import com.handwritestudio.app.domain.scanner.ScannedPdfPageSize
import com.handwritestudio.app.domain.scanner.ScannedPdfQuality
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

enum class ScannerUiMode { REVIEW, CAMERA, CROP, OCR_REVIEW }

class ScannerViewModel(
    private val scannerRepo: DocumentScannerRepository,
) : ViewModel() {

    private val _sessionId = MutableStateFlow<String?>(null)
    val sessionId: StateFlow<String?> = _sessionId.asStateFlow()

    private val _pages = MutableStateFlow<List<ScanPageData>>(emptyList())
    val pages: StateFlow<List<ScanPageData>> = _pages.asStateFlow()

    private val _selectedPageIdx = MutableStateFlow(0)
    val selectedPageIdx: StateFlow<Int> = _selectedPageIdx.asStateFlow()

    private val _uiMode = MutableStateFlow(ScannerUiMode.REVIEW)
    val uiMode: StateFlow<ScannerUiMode> = _uiMode.asStateFlow()

    private val _isBusy = MutableStateFlow(false)
    val isBusy: StateFlow<Boolean> = _isBusy.asStateFlow()

    private val _progressText = MutableStateFlow("")
    val progressText: StateFlow<String> = _progressText.asStateFlow()

    private val _statusMessage = MutableStateFlow("Capture documents with camera or import photos from gallery.")
    val statusMessage: StateFlow<String> = _statusMessage.asStateFlow()

    private val _pdfPageSize = MutableStateFlow(ScannedPdfPageSize.A4)
    val pdfPageSize: StateFlow<ScannedPdfPageSize> = _pdfPageSize.asStateFlow()

    private val _pdfQuality = MutableStateFlow(ScannedPdfQuality.BALANCED)
    val pdfQuality: StateFlow<ScannedPdfQuality> = _pdfQuality.asStateFlow()

    private var ocrJob: Job? = null

    init {
        viewModelScope.launch {
            _sessionId.value = scannerRepo.createOrGetSession("Scan ${System.currentTimeMillis() % 10000}")
        }
    }

    private suspend fun ensureSession(): String {
        return _sessionId.value ?: scannerRepo.createOrGetSession("Scan").also { _sessionId.value = it }
    }

    fun setMode(mode: ScannerUiMode) { _uiMode.value = mode }
    fun selectPage(index: Int) {
        if (_pages.value.isNotEmpty()) _selectedPageIdx.value = index.coerceIn(0, _pages.value.lastIndex)
    }
    fun setPdfPageSize(size: ScannedPdfPageSize) { _pdfPageSize.value = size }
    fun setPdfQuality(quality: ScannedPdfQuality) { _pdfQuality.value = quality }

    fun addCapturedPhoto(file: File) {
        viewModelScope.launch {
            _isBusy.value = true
            _progressText.value = "Auto-cropping & applying OCR / Document filter..."
            runCatching {
                val sid = ensureSession()
                val added = scannerRepo.addPageFromFile(sid, file, _pages.value.size)
                _pages.value = _pages.value + added
                _selectedPageIdx.value = _pages.value.lastIndex
                _statusMessage.value = if (added.autoDetectSucceeded) {
                    "Page ${_pages.value.size} auto-cropped & enhanced (OCR / Document)."
                } else {
                    "Page ${_pages.value.size} enhanced (OCR / Document). Clear edges not found — full photo kept; adjust crop manually if needed."
                }
            }.onFailure { err ->
                _statusMessage.value = "Capture processing failed: ${err.message}"
            }
            _progressText.value = ""
            _isBusy.value = false
        }
    }

    fun addGalleryUris(context: Context, uris: List<Uri>) {
        if (uris.isEmpty()) return
        viewModelScope.launch {
            _isBusy.value = true
            var addedCount = 0
            runCatching {
                val sid = ensureSession()
                for ((i, uri) in uris.withIndex()) {
                    _progressText.value = "Importing image ${i + 1}/${uris.size}..."
                    val page = scannerRepo.addPageFromUri(context, sid, uri, _pages.value.size)
                    _pages.value = _pages.value + page
                    addedCount++
                }
                if (_pages.value.isNotEmpty()) _selectedPageIdx.value = _pages.value.lastIndex
                _statusMessage.value = "Imported $addedCount photo(s) from gallery."
            }.onFailure { err ->
                _statusMessage.value = "Gallery import error: ${err.message}"
            }
            _progressText.value = ""
            _isBusy.value = false
        }
    }

    fun rotateSelectedPage(deltaDeg: Int) {
        val idx = _selectedPageIdx.value
        val cur = _pages.value.getOrNull(idx) ?: return
        val updated = cur.copy(rotationDeg = ((cur.rotationDeg + deltaDeg) % 360 + 360) % 360)
        reprocessPage(idx, updated)
    }

    fun applyCrop(quad: ScanCropQuad) {
        val idx = _selectedPageIdx.value
        val cur = _pages.value.getOrNull(idx) ?: return
        if (!quad.isValidConvex()) {
            _statusMessage.value = "Invalid crop corners (must be convex and non-overlapping)."
            return
        }
        reprocessPage(idx, cur.copy(cropQuad = quad.clamped()))
        _uiMode.value = ScannerUiMode.REVIEW
    }

    fun autoDetectCropForSelected(): ScanCropQuad {
        val cur = _pages.value.getOrNull(_selectedPageIdx.value) ?: return ScanCropQuad.FULL
        return ImageProcessor.detectDocumentBounds(File(cur.originalPath))
    }

    fun applyEnhancement(params: ScanEnhancementParams) {
        val idx = _selectedPageIdx.value
        val cur = _pages.value.getOrNull(idx) ?: return
        reprocessPage(idx, cur.copy(enhancement = params))
    }

    private fun reprocessPage(idx: Int, updated: ScanPageData) {
        viewModelScope.launch {
            _isBusy.value = true
            runCatching {
                val saved = scannerRepo.updateAndReprocessPage(updated)
                _pages.value = _pages.value.toMutableList().apply { set(idx, saved) }
            }.onFailure { err ->
                _statusMessage.value = "Processing failed: ${err.message}"
            }
            _isBusy.value = false
        }
    }

    fun movePage(idx: Int, delta: Int) {
        val target = idx + delta
        val list = _pages.value.toMutableList()
        if (idx !in list.indices || target !in list.indices) return
        val item = list.removeAt(idx)
        list.add(target, item)
        val reindexed = list.mapIndexed { i, p -> p.copy(orderIndex = i) }
        _pages.value = reindexed
        _selectedPageIdx.value = target
        viewModelScope.launch { scannerRepo.persistPageOrder(reindexed) }
    }

    fun deleteSelectedPage() {
        val idx = _selectedPageIdx.value
        val cur = _pages.value.getOrNull(idx) ?: return
        viewModelScope.launch {
            scannerRepo.deletePage(cur)
            val remaining = _pages.value.filterIndexed { i, _ -> i != idx }.mapIndexed { i, p -> p.copy(orderIndex = i) }
            _pages.value = remaining
            _selectedPageIdx.value = (idx - 1).coerceAtLeast(0).coerceAtMost((remaining.size - 1).coerceAtLeast(0))
            scannerRepo.persistPageOrder(remaining)
            _statusMessage.value = "Removed page ${idx + 1}."
        }
    }

    fun saveScannedPdf(context: Context, uri: Uri) {
        val snapshot = _pages.value
        if (snapshot.isEmpty()) {
            _statusMessage.value = "No scanned pages to save."
            return
        }
        viewModelScope.launch {
            _isBusy.value = true
            runCatching {
                withContext(Dispatchers.IO) {
                    context.contentResolver.openOutputStream(uri)?.use { out ->
                        ScannedPdfGenerator.generate(
                            pages = snapshot,
                            pageSize = _pdfPageSize.value,
                            quality = _pdfQuality.value,
                            marginMm = 6.0,
                            outputStream = out,
                            onProgress = { cur, tot -> _progressText.value = "Building PDF page $cur/$tot..." },
                        )
                    } ?: error("Could not open PDF output stream.")
                }
            }.onSuccess {
                _statusMessage.value = "Scanned PDF saved (${snapshot.size} page(s))."
            }.onFailure { err ->
                _statusMessage.value = "Save PDF failed: ${err.message}"
            }
            _progressText.value = ""
            _isBusy.value = false
        }
    }

    fun runDirectOcrAllPages() {
        val snapshot = _pages.value
        if (snapshot.isEmpty()) {
            _statusMessage.value = "Add at least one page before running OCR."
            return
        }
        ocrJob?.cancel()
        ocrJob = viewModelScope.launch {
            _isBusy.value = true
            _uiMode.value = ScannerUiMode.OCR_REVIEW
            val updated = snapshot.toMutableList()
            for (i in updated.indices) {
                _progressText.value = "Offline OCR page ${i + 1}/${updated.size}..."
                val pg = updated[i]
                val file = File(pg.processedPath).takeIf { it.exists() } ?: File(pg.originalPath)
                val res = OfflineOcrEngine.recognizePageFile(file, i)
                val nextPg = if (res.error == null) {
                    pg.copy(ocrText = res.text, ocrStatus = "done", ocrError = null)
                } else {
                    pg.copy(ocrStatus = "failed", ocrError = res.error)
                }
                updated[i] = scannerRepo.savePageOcr(nextPg)
                _pages.value = updated.toList()
            }
            _progressText.value = ""
            _isBusy.value = false
            val okCount = updated.count { it.ocrStatus == "done" }
            _statusMessage.value = "Offline OCR complete: $okCount/${updated.size} page(s) recognized. Review before continuing."
        }
    }

    fun retryOcrCurrentPage(useOriginal: Boolean = false) {
        val idx = _selectedPageIdx.value
        val pg = _pages.value.getOrNull(idx) ?: return
        viewModelScope.launch {
            _isBusy.value = true
            _progressText.value = if (useOriginal) "Retrying OCR (original) on page ${idx + 1}..." else "Retrying OCR on page ${idx + 1}..."
            val file = if (useOriginal) File(pg.originalPath)
            else File(pg.processedPath).takeIf { it.exists() } ?: File(pg.originalPath)
            val res = OfflineOcrEngine.recognizePageFile(file, idx)
            val nextPg = if (res.error == null) {
                pg.copy(ocrText = res.text, ocrStatus = "done", ocrError = null)
            } else {
                pg.copy(ocrStatus = "failed", ocrError = res.error)
            }
            val saved = scannerRepo.savePageOcr(nextPg)
            _pages.value = _pages.value.toMutableList().apply { set(idx, saved) }
            _progressText.value = ""
            _isBusy.value = false
        }
    }

    fun cancelOcr() {
        ocrJob?.cancel()
        _progressText.value = ""
        _isBusy.value = false
        _statusMessage.value = "OCR cancelled."
    }

    fun updateCurrentPageOcrText(newText: String) {
        val idx = _selectedPageIdx.value
        val cur = _pages.value.getOrNull(idx) ?: return
        val updated = cur.copy(ocrText = newText)
        _pages.value = _pages.value.toMutableList().apply { set(idx, updated) }
        viewModelScope.launch { scannerRepo.savePageOcr(updated) }
    }

    fun combinedOcrText(): String {
        return _pages.value
            .map { it.ocrText.trim() }
            .filter { it.isNotEmpty() }
            .joinToString("\n\u000C\n")
    }

    fun estimatedPdfKb(): Long = ScannedPdfGenerator.estimatePdfSizeBytes(_pages.value, _pdfQuality.value) / 1024L

    companion object {
        fun factory(repo: DocumentScannerRepository): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(modelClass: Class<T>): T {
                    return ScannerViewModel(repo) as T
                }
            }
    }
}

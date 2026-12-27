package com.handwritestudio.app.data.repository

import android.content.Context
import android.net.Uri
import com.handwritestudio.app.data.db.HandWriteDatabase
import com.handwritestudio.app.data.db.ScanPageEntity
import com.handwritestudio.app.data.db.ScanSessionEntity
import com.handwritestudio.app.domain.scanner.ImageProcessor
import com.handwritestudio.app.domain.scanner.ScanCropQuad
import com.handwritestudio.app.domain.scanner.ScanEnhancementParams
import com.handwritestudio.app.domain.scanner.ScanFilter
import com.handwritestudio.app.domain.scanner.ScanPageData
import com.handwritestudio.app.domain.scanner.ScannerDefaults
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.withContext
import java.io.File
import java.io.FileOutputStream
import java.util.UUID

class DocumentScannerRepository(
    private val db: HandWriteDatabase,
    private val filesDir: File,
) {
    private val scansRoot: File get() = File(filesDir, "scans").apply { mkdirs() }

    fun observeSessions(): Flow<List<ScanSessionEntity>> = db.scanSessionDao().observeSessions()

    suspend fun createOrGetSession(name: String = "Scan Session"): String = withContext(Dispatchers.IO) {
        val id = UUID.randomUUID().toString().take(12)
        File(scansRoot, id).mkdirs()
        val now = System.currentTimeMillis()
        db.scanSessionDao().upsertSession(
            ScanSessionEntity(sessionId = id, name = name, status = "active", createdAtMs = now, updatedAtMs = now)
        )
        id
    }

    suspend fun loadPages(sessionId: String): List<ScanPageData> = withContext(Dispatchers.IO) {
        db.scanSessionDao().getPages(sessionId).map { it.toDomain() }
    }

    suspend fun addPageFromFile(
        sessionId: String,
        sourceFile: File,
        orderIndex: Int,
        defaults: ScannerDefaults = ScannerDefaults(),
    ): ScanPageData =
        withContext(Dispatchers.IO) {
            val dir = File(scansRoot, sessionId).apply { mkdirs() }
            val stamp = "${System.currentTimeMillis()}_${UUID.randomUUID().toString().take(6)}"
            val orig = File(dir, "orig_$stamp.jpg")
            val proc = File(dir, "proc_$stamp.jpg")
            val thumb = File(dir, "thumb_$stamp.jpg")
            sourceFile.copyTo(orig, overwrite = true)

            val (detectedQuad, detectOk) = if (defaults.autoDetectCorners) {
                ImageProcessor.detectDocumentBoundsWithStatus(orig)
            } else {
                ScanCropQuad.FULL to false
            }
            val effectiveQuad = if (defaults.autoCrop && defaults.autoPerspective && detectOk) detectedQuad else ScanCropQuad.FULL
            val filter = if (defaults.autoEnhance) defaults.defaultFilter else ScanFilter.ORIGINAL
            val enh = ScanEnhancementParams(filter = filter)
            ImageProcessor.processAndSave(orig, proc, thumb, 0, effectiveQuad, enh)

            val entity = ScanPageEntity(
                sessionId = sessionId,
                orderIndex = orderIndex,
                originalPath = orig.absolutePath,
                processedPath = proc.absolutePath,
                thumbnailPath = thumb.absolutePath,
                rotationDeg = 0,
                cropQuadCompact = effectiveQuad.toJsonCompact(),
                filterName = enh.filter.name,
                brightness = enh.brightness,
                contrast = enh.contrast,
                threshold = enh.threshold,
            )
            val newId = db.scanSessionDao().insertPage(entity)
            entity.copy(id = newId).toDomain().copy(autoDetectSucceeded = detectOk)
        }

    suspend fun addPageFromUri(
        context: Context,
        sessionId: String,
        uri: Uri,
        orderIndex: Int,
        defaults: ScannerDefaults = ScannerDefaults(),
    ): ScanPageData =
        withContext(Dispatchers.IO) {
            val tmp = File(scansRoot, "tmp_${System.currentTimeMillis()}.img")
            try {
                context.contentResolver.openInputStream(uri)?.use { inp ->
                    FileOutputStream(tmp).use { out -> inp.copyTo(out) }
                } ?: error("Could not read selected image URI.")
                addPageFromFile(sessionId, tmp, orderIndex, defaults)
            } finally {
                tmp.delete()
            }
        }

    suspend fun updateAndReprocessPage(page: ScanPageData): ScanPageData = withContext(Dispatchers.IO) {
        val orig = File(page.originalPath)
        val proc = File(page.processedPath)
        val thumb = File(page.thumbnailPath)
        ImageProcessor.processAndSave(orig, proc, thumb, page.rotationDeg, page.cropQuad, page.enhancement)
        val entity = page.toEntity()
        db.scanSessionDao().updatePage(entity)
        page
    }

    suspend fun savePageOcr(page: ScanPageData): ScanPageData = withContext(Dispatchers.IO) {
        db.scanSessionDao().updatePage(page.toEntity())
        page
    }

    suspend fun persistPageOrder(pages: List<ScanPageData>) = withContext(Dispatchers.IO) {
        pages.forEachIndexed { idx, p ->
            db.scanSessionDao().updatePage(p.copy(orderIndex = idx).toEntity())
        }
    }

    suspend fun deletePage(page: ScanPageData) = withContext(Dispatchers.IO) {
        db.scanSessionDao().deletePage(page.toEntity())
        listOf(page.originalPath, page.processedPath, page.thumbnailPath).forEach { path ->
            runCatching {
                val f = File(path)
                if (f.canonicalPath.startsWith(scansRoot.canonicalPath + File.separator)) f.delete()
            }
        }
    }

    private fun ScanPageEntity.toDomain() = ScanPageData(
        id = id,
        sessionId = sessionId,
        orderIndex = orderIndex,
        originalPath = originalPath,
        processedPath = processedPath,
        thumbnailPath = thumbnailPath,
        rotationDeg = rotationDeg,
        cropQuad = ScanCropQuad.fromCompact(cropQuadCompact),
        enhancement = ScanEnhancementParams(
            filter = runCatching { ScanFilter.valueOf(filterName) }.getOrDefault(ScanFilter.ENHANCED_COLOR),
            brightness = brightness,
            contrast = contrast,
            threshold = threshold,
        ),
        ocrText = ocrText,
        ocrStatus = ocrStatus,
        ocrError = ocrError,
    )

    private fun ScanPageData.toEntity() = ScanPageEntity(
        id = id,
        sessionId = sessionId,
        orderIndex = orderIndex,
        originalPath = originalPath,
        processedPath = processedPath,
        thumbnailPath = thumbnailPath,
        rotationDeg = rotationDeg,
        cropQuadCompact = cropQuad.toJsonCompact(),
        filterName = enhancement.filter.name,
        brightness = enhancement.brightness,
        contrast = enhancement.contrast,
        threshold = enhancement.threshold,
        ocrText = ocrText,
        ocrStatus = ocrStatus,
        ocrError = ocrError,
    )
}

package com.handwritestudio.app.data.repository

import com.handwritestudio.app.data.db.AppSettingEntity
import com.handwritestudio.app.data.db.HandWriteDatabase
import com.handwritestudio.app.data.db.HandwritingProfileEntity
import com.handwritestudio.app.data.db.MachineProfileEntity
import com.handwritestudio.app.data.db.ProjectEntity
import com.handwritestudio.app.data.storage.LocalFileStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.withContext
import java.io.File

class HandWriteRepository(
    private val db: HandWriteDatabase,
    private val fileStore: LocalFileStore,
) {
    fun observeProjects(): Flow<List<ProjectEntity>> = db.projectDao().observeAll()
    fun observeHandwritingProfiles(): Flow<List<HandwritingProfileEntity>> = db.handwritingProfileDao().observeAll()
    fun observeMachineProfiles(): Flow<List<MachineProfileEntity>> = db.machineProfileDao().observeAll()

    suspend fun createProject(name: String, description: String = ""): Long = withContext(Dispatchers.IO) {
        val cleanName = name.trim()
        require(cleanName.isNotEmpty()) { "Project name cannot be empty." }
        val slug = cleanName.replace(Regex("[^a-zA-Z0-9_-]"), "_").take(48)
        val dir = File(fileStore.projectsDir, "${slug}_${System.currentTimeMillis()}")
        dir.mkdirs()
        fileStore.atomicWriteText(File(dir, "document.txt"), "")
        val now = System.currentTimeMillis()
        db.projectDao().insert(
            ProjectEntity(
                name = cleanName,
                description = description.trim(),
                projectDir = dir.absolutePath,
                createdAtMs = now,
                updatedAtMs = now,
            )
        )
    }

    suspend fun deleteProject(project: ProjectEntity) = withContext(Dispatchers.IO) {
        db.projectDao().delete(project)
        fileStore.deleteProjectDirSafely(File(project.projectDir))
    }

    suspend fun seedDefaultMachineIfMissing() = withContext(Dispatchers.IO) {
        db.machineProfileDao().insertIgnore(
            MachineProfileEntity(
                name = "Anycubic Kobra 2 Neo (Verified Geometry)",
                modelName = "Anycubic Kobra 2 Neo",
                isCalibrated = false,
                configJson = """
                    {
                      "origin_x_mm": 50.0,
                      "origin_y_mm": 10.0,
                      "usable_min_x_mm": 0.0,
                      "usable_max_x_mm": 210.0,
                      "usable_min_y_mm": 10.0,
                      "usable_max_y_mm": 210.0,
                      "pen_offset_x_mm": 50.0,
                      "pen_offset_y_mm": 0.0,
                      "pen_offset_z_mm": -10.0,
                      "writing_speed_mm_min": 2100.0,
                      "travel_speed_mm_min": 5400.0,
                      "z_speed_mm_min": 600.0
                    }
                """.trimIndent(),
            )
        )
    }

    suspend fun createHandwritingProfile(
        name: String,
        description: String = "",
        initialJson: String = "{}",
        templateCount: Int = 0,
    ): Long = withContext(Dispatchers.IO) {
        val cleanName = name.trim()
        require(cleanName.isNotEmpty()) { "Profile name cannot be empty." }
        val slug = cleanName.replace(Regex("[^a-zA-Z0-9_-]"), "_").take(48)
        val file = File(fileStore.profilesDir, "${slug}_${System.currentTimeMillis()}.json")
        fileStore.atomicWriteText(file, initialJson)
        db.handwritingProfileDao().insert(
            HandwritingProfileEntity(
                name = cleanName,
                description = description.trim(),
                profileJsonPath = file.absolutePath,
                templateCount = templateCount,
                updatedAtMs = System.currentTimeMillis(),
            )
        )
    }

    suspend fun renameHandwritingProfile(profile: HandwritingProfileEntity, newName: String) =
        withContext(Dispatchers.IO) {
            val clean = newName.trim()
            require(clean.isNotEmpty()) { "Profile name cannot be empty." }
            db.handwritingProfileDao().update(
                profile.copy(name = clean, updatedAtMs = System.currentTimeMillis())
            )
        }

    suspend fun updateHandwritingProfileData(
        profile: HandwritingProfileEntity,
        profileJson: String,
        templateCount: Int,
        featuresJson: String = "{}",
    ) = withContext(Dispatchers.IO) {
        fileStore.atomicWriteText(File(profile.profileJsonPath), profileJson)
        db.handwritingProfileDao().update(
            profile.copy(
                templateCount = templateCount,
                featuresJson = featuresJson,
                updatedAtMs = System.currentTimeMillis(),
            )
        )
    }

    suspend fun deleteHandwritingProfile(profile: HandwritingProfileEntity) = withContext(Dispatchers.IO) {
        db.handwritingProfileDao().delete(profile)
        val file = File(profile.profileJsonPath)
        val canonicalRoot = fileStore.profilesDir.canonicalPath
        if (file.canonicalPath.startsWith(canonicalRoot + File.separator) && file.exists()) {
            file.delete()
        }
    }

    suspend fun getSetting(key: String): String? = withContext(Dispatchers.IO) {
        db.appSettingDao().get(key)
    }

    suspend fun putSetting(key: String, valueJson: String) = withContext(Dispatchers.IO) {
        db.appSettingDao().put(AppSettingEntity(key = key, valueJson = valueJson))
    }
}

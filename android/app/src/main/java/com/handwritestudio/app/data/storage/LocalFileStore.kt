package com.handwritestudio.app.data.storage

import java.io.File
import java.io.IOException

/**
 * Atomic app-private file storage for large trajectory geometry, documents, and local ML models.
 * Keeps Room SQLite compact and prevents partial-file corruption during lifecycle kills.
 */
class LocalFileStore(private val rootDir: File) {

    val projectsDir: File get() = File(rootDir, "projects").apply { mkdirs() }
    val modelsDir: File get() = File(rootDir, "models").apply { mkdirs() }
    val profilesDir: File get() = File(rootDir, "profiles").apply { mkdirs() }

    @Throws(IOException::class)
    fun atomicWriteText(target: File, content: String) {
        val parent = target.parentFile ?: throw IOException("Target file has no parent directory: $target")
        parent.mkdirs()
        val tmp = File(parent, "${target.name}.tmp")
        tmp.writeText(content, Charsets.UTF_8)
        if (target.exists() && !target.delete()) {
            tmp.delete()
            throw IOException("Failed to replace existing file: $target")
        }
        if (!tmp.renameTo(target)) {
            tmp.delete()
            throw IOException("Atomic rename failed for: $target")
        }
    }

    fun deleteProjectDirSafely(projectDir: File): Boolean {
        val canonicalRoot = projectsDir.canonicalPath
        val canonicalTarget = projectDir.canonicalPath
        require(canonicalTarget.startsWith(canonicalRoot + File.separator)) {
            "Refusing to delete directory outside app-private projects root"
        }
        return if (projectDir.exists()) projectDir.deleteRecursively() else true
    }
}

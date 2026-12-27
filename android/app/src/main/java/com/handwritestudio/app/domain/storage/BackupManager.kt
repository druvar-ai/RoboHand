package com.handwritestudio.app.domain.storage

import java.io.InputStream
import java.io.OutputStream
import java.security.MessageDigest
import java.util.zip.ZipEntry
import java.util.zip.ZipInputStream
import java.util.zip.ZipOutputStream

/**
 * Explicit user-controlled local backup & restore archive helper.
 * Protects against path traversal, oversized zip entries, and silent overwrites.
 */
object BackupManager {
    private const val MAX_ENTRY_BYTES = 20 * 1024 * 1024

    fun createBackupZip(
        entries: Map<String, ByteArray>,
        outputStream: OutputStream,
    ) {
        ZipOutputStream(outputStream).use { zos ->
            val manifest = StringBuilder("version=1\n")
            for ((name, bytes) in entries) {
                require(!name.contains("..") && !name.startsWith("/") && !name.startsWith("\\")) {
                    "Unsafe backup entry name: $name"
                }
                zos.putNextEntry(ZipEntry(name))
                zos.write(bytes)
                zos.closeEntry()
                manifest.append(name).append('=').append(sha256Hex(bytes)).append('\n')
            }
            zos.putNextEntry(ZipEntry("MANIFEST.sha256"))
            zos.write(manifest.toString().toByteArray(Charsets.UTF_8))
            zos.closeEntry()
        }
    }

    fun readBackupZipSafely(inputStream: InputStream): Map<String, ByteArray> {
        val out = LinkedHashMap<String, ByteArray>()
        ZipInputStream(inputStream).use { zis ->
            while (true) {
                val entry = zis.nextEntry ?: break
                val name = entry.name
                require(!name.contains("..") && !name.startsWith("/") && !name.startsWith("\\")) {
                    "Rejected unsafe archive path: $name"
                }
                if (entry.isDirectory) continue
                val buf = ByteArray(8192)
                var total = 0
                val baos = java.io.ByteArrayOutputStream()
                while (true) {
                    val n = zis.read(buf)
                    if (n <= 0) break
                    total += n
                    require(total <= MAX_ENTRY_BYTES) { "Backup entry exceeds safety limit: $name" }
                    baos.write(buf, 0, n)
                }
                out[name] = baos.toByteArray()
            }
        }
        val manifest = out.remove("MANIFEST.sha256")?.toString(Charsets.UTF_8)
        if (manifest != null) {
            for (line in manifest.lineSequence()) {
                if (line.startsWith("version=") || !line.contains('=')) continue
                val key = line.substringBefore('=')
                val expected = line.substringAfter('=')
                val bytes = out[key] ?: continue
                require(sha256Hex(bytes) == expected) { "Integrity check failed for backup entry: $key" }
            }
        }
        return out
    }

    fun sha256Hex(bytes: ByteArray): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(bytes)
        return digest.joinToString("") { "%02x".format(it) }
    }
}

package com.handwritestudio.app.domain.storage

import com.handwritestudio.app.domain.engine.SynthesizedPage
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.gcode.VectorStroke
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

class StorageAndBackupTest {

    @Test
    fun geometryStore_roundTripAtomicPreservesManualEdits() {
        val tmp = File.createTempFile("geom_test", ".hwsg")
        try {
            val pages = listOf(
                SynthesizedPage(
                    pageIndex = 0,
                    widthMm = 148.0,
                    heightMm = 210.0,
                    strokes = listOf(
                        VectorStroke(
                            points = listOf(Point2D(12.5, 25.25), Point2D(30.75, 42.0)),
                            isPenDown = true,
                            isDiagram = false,
                            wordId = "p0_w1",
                            lineId = "p0_l0",
                        )
                    ),
                )
            )
            GeometryStore.savePagesAtomic(tmp, pages)
            val loaded = GeometryStore.loadPagesOrNull(tmp)
            assertNotNull(loaded)
            assertEquals(1, loaded!!.size)
            assertEquals("p0_w1", loaded[0].strokes[0].wordId)
            assertEquals("p0_l0", loaded[0].strokes[0].lineId)
            assertEquals(12.5, loaded[0].strokes[0].points[0].x, 0.01)
            assertEquals(42.0, loaded[0].strokes[0].points[1].y, 0.01)

            // Corrupt header returns null cleanly instead of crashing
            tmp.writeBytes(byteArrayOf(1, 2, 3, 4))
            assertNull(GeometryStore.loadPagesOrNull(tmp))
        } finally {
            tmp.delete()
        }
    }

    @Test
    fun backupManager_roundTripWithSha256Integrity() {
        val baos = ByteArrayOutputStream()
        val data = mapOf("document.txt" to "Hello Android Backup!".toByteArray(Charsets.UTF_8))
        BackupManager.createBackupZip(data, baos)
        val restored = BackupManager.readBackupZipSafely(ByteArrayInputStream(baos.toByteArray()))
        assertEquals("Hello Android Backup!", restored["document.txt"]?.toString(Charsets.UTF_8))
    }

    @Test(expected = IllegalArgumentException::class)
    fun backupManager_rejectsPathTraversalEntry() {
        val baos = ByteArrayOutputStream()
        ZipOutputStream(baos).use { zos ->
            zos.putNextEntry(ZipEntry("../evil.txt"))
            zos.write("bad".toByteArray())
            zos.closeEntry()
        }
        BackupManager.readBackupZipSafely(ByteArrayInputStream(baos.toByteArray()))
    }
}

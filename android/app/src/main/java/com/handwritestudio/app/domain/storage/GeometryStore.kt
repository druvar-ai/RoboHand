package com.handwritestudio.app.domain.storage

import com.handwritestudio.app.domain.engine.SynthesizedPage
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.gcode.VectorStroke
import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.IOException

/**
 * Compact binary geometry persistence (`HWSG` v1) for fast save/reopen of edited
 * handwriting pages with zero redundant JSON overhead.
 * Uses atomic temp-write + rename to survive process death mid-save.
 */
object GeometryStore {
    private const val MAGIC = 0x48575347 // "HWSG"
    private const val VERSION = 1

    @Throws(IOException::class)
    fun savePagesAtomic(target: File, pages: List<SynthesizedPage>) {
        val parent = target.parentFile ?: throw IOException("No parent directory for $target")
        parent.mkdirs()
        val tmp = File(parent, "${target.name}.tmp")
        DataOutputStream(BufferedOutputStream(FileOutputStream(tmp))).use { out ->
            out.writeInt(MAGIC)
            out.writeInt(VERSION)
            out.writeInt(pages.size)
            for (pg in pages) {
                out.writeInt(pg.pageIndex)
                out.writeDouble(pg.widthMm)
                out.writeDouble(pg.heightMm)
                out.writeInt(pg.strokes.size)
                for (st in pg.strokes) {
                    out.writeBoolean(st.isPenDown)
                    out.writeBoolean(st.isDiagram)
                    out.writeUTF(st.wordId ?: "")
                    out.writeUTF(st.lineId ?: "")
                    out.writeInt(st.points.size)
                    for (p in st.points) {
                        out.writeFloat(p.x.toFloat())
                        out.writeFloat(p.y.toFloat())
                    }
                }
            }
        }
        if (target.exists() && !target.delete()) {
            tmp.delete()
            throw IOException("Failed to replace geometry file: $target")
        }
        if (!tmp.renameTo(target)) {
            tmp.delete()
            throw IOException("Atomic rename failed for geometry file: $target")
        }
    }

    fun loadPagesOrNull(source: File): List<SynthesizedPage>? {
        if (!source.exists()) return null
        return runCatching {
            DataInputStream(BufferedInputStream(FileInputStream(source))).use { inp ->
                val magic = inp.readInt()
                val version = inp.readInt()
                require(magic == MAGIC && version == VERSION) { "Invalid geometry file header." }
                val pageCount = inp.readInt()
                require(pageCount in 0..2000) { "Invalid page count: $pageCount" }
                val pages = ArrayList<SynthesizedPage>(pageCount)
                for (pi in 0 until pageCount) {
                    val pageIdx = inp.readInt()
                    val w = inp.readDouble()
                    val h = inp.readDouble()
                    val strokeCount = inp.readInt()
                    require(strokeCount in 0..500_000) { "Invalid stroke count: $strokeCount" }
                    val strokes = ArrayList<VectorStroke>(strokeCount)
                    for (si in 0 until strokeCount) {
                        val isDown = inp.readBoolean()
                        val isDiag = inp.readBoolean()
                        val wid = inp.readUTF().ifEmpty { null }
                        val lid = inp.readUTF().ifEmpty { null }
                        val ptCount = inp.readInt()
                        require(ptCount in 0..200_000) { "Invalid point count: $ptCount" }
                        val pts = ArrayList<Point2D>(ptCount)
                        for (k in 0 until ptCount) {
                            pts.add(Point2D(inp.readFloat().toDouble(), inp.readFloat().toDouble()))
                        }
                        strokes.add(VectorStroke(pts, isDown, isDiag, wid, lid))
                    }
                    pages.add(SynthesizedPage(pageIdx, w, h, strokes))
                }
                pages
            }
        }.getOrNull()
    }
}

package com.handwritestudio.app.domain.export

import com.handwritestudio.app.domain.engine.SynthesizedPage
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.gcode.VectorStroke
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream

class GCodeValidatorAndPageFilesTest {

    @Test
    fun pageSpecificFiles_defaultMultiPageExportProducesIndependentFiles() {
        val p0 = SynthesizedPage(0, 148.0, 210.0, listOf(VectorStroke(listOf(Point2D(10.0, 40.0), Point2D(30.0, 40.0)), wordId = "p0_w1")))
        val p1 = SynthesizedPage(1, 148.0, 210.0, listOf(VectorStroke(listOf(Point2D(10.0, 40.0), Point2D(25.0, 40.0)), wordId = "p1_w1")))
        val doc = FinalHandwrittenDocument("Multi", 1, listOf(p0, p1), true, 2)
        val cfg = MachineExportConfig()

        val files = GCodeExporter.generatePageFiles(doc, cfg, "assignment")
        assertEquals(2, files.size)
        assertEquals("assignment_page_01.gcode", files[0].filename)
        assertEquals("assignment_page_02.gcode", files[1].filename)

        for (f in files) {
            assertTrue(f.result.isValid)
            val audit = GCodeValidator.validateAndEstimate(f.result.gcode, cfg)
            assertTrue("Audit errors: ${audit.errors}", audit.isValid)
            assertTrue(audit.endsPenUp)
            assertTrue(audit.endsHomed)
            assertEquals(1, audit.penDownCount)
            assertEquals(1, audit.penLiftCount)
            assertTrue(audit.writingDistanceMm > 10.0)
            assertTrue(audit.estimatedTotalSeconds > 0.0)
        }

        val baos = ByteArrayOutputStream()
        GCodeExporter.writePageFilesAsZip(files, baos)
        assertTrue(baos.size() > 100)
    }

    @Test
    fun validator_catchesBadGCodeState() {
        val badGcode = """
            G90
            G21
            G1 Z10.00 F600.00
            G0 X20.00 Y20.00 F5400.00
        """.trimIndent()
        val audit = GCodeValidator.validateAndEstimate(badGcode)
        assertFalse(audit.isValid)
        assertTrue(audit.errors.any { it.contains("G0 while pen is DOWN") })
        assertTrue(audit.errors.any { it.contains("ends with pen still DOWN") })
    }
}

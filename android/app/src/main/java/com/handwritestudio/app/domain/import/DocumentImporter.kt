package com.handwritestudio.app.domain.import

import org.xmlpull.v1.XmlPullParser
import org.xmlpull.v1.XmlPullParserFactory
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.util.zip.InflaterInputStream
import java.util.zip.ZipInputStream

/**
 * Pure Kotlin offline document importer supporting TXT, DOCX, and text-based PDF.
 * Enforces size limits, UTF-8 hygiene, paragraph/line preservation, and explicit
 * empty-document rejection. Zero cloud services; scanned PDFs return a clear blocker message.
 */
object DocumentImporter {
    const val MAX_FILE_BYTES: Int = 15 * 1024 * 1024

    fun readBoundedBytes(stream: InputStream, maxBytes: Int = MAX_FILE_BYTES): ByteArray {
        val out = ByteArrayOutputStream()
        val buf = ByteArray(8192)
        var total = 0
        while (true) {
            val n = stream.read(buf)
            if (n <= 0) break
            total += n
            require(total <= maxBytes) { "Document exceeds maximum allowed size (${maxBytes / (1024 * 1024)} MB)." }
            out.write(buf, 0, n)
        }
        return out.toByteArray()
    }

    fun extractPlainText(bytes: ByteArray): String {
        val text = bytes.toString(Charsets.UTF_8)
            .removePrefix("\uFEFF")
            .replace("\r\n", "\n")
            .replace("\r", "\n")
        require(text.isNotBlank()) { "Imported TXT document is empty." }
        return text
    }

    fun extractDocxText(bytes: ByteArray): String {
        var docXml: ByteArray? = null
        ZipInputStream(ByteArrayInputStream(bytes)).use { zis ->
            while (true) {
                val entry = zis.nextEntry ?: break
                if (entry.name == "word/document.xml") {
                    docXml = readBoundedBytes(zis, MAX_FILE_BYTES)
                    break
                }
            }
        }
        val xmlBytes = docXml ?: error("Invalid DOCX file: missing word/document.xml.")
        val factory = XmlPullParserFactory.newInstance()
        factory.isNamespaceAware = false
        val parser = factory.newPullParser()
        parser.setInput(ByteArrayInputStream(xmlBytes), "UTF-8")

        val sb = StringBuilder()
        var inText = false
        var event = parser.eventType
        while (event != XmlPullParser.END_DOCUMENT) {
            when (event) {
                XmlPullParser.START_TAG -> {
                    val tag = parser.name
                    if (tag == "w:t" || tag == "t") inText = true
                    if (tag == "w:br" || tag == "br") sb.append('\n')
                    if (tag == "w:tab" || tag == "tab") sb.append(' ')
                }
                XmlPullParser.TEXT -> {
                    if (inText) sb.append(parser.text)
                }
                XmlPullParser.END_TAG -> {
                    val tag = parser.name
                    if (tag == "w:t" || tag == "t") inText = false
                    if (tag == "w:p" || tag == "p") sb.append('\n')
                }
            }
            event = parser.next()
        }
        val result = sb.toString().replace(Regex("\n{3,}"), "\n\n").trim()
        require(result.isNotBlank()) { "DOCX contains no extractable text." }
        return result
    }

    /**
     * Best-effort offline text extraction for text-based PDFs (FlateDecode content streams + Tj/TJ operators).
     * Clearly reports when a PDF is scanned/image-based rather than silently importing an empty document.
     */
    fun extractPdfText(bytes: ByteArray): String {
        val rawLatin = bytes.toString(Charsets.ISO_8859_1)
        require(rawLatin.startsWith("%PDF-")) { "Invalid PDF header." }

        val sb = StringBuilder()
        var searchPos = 0
        while (true) {
            val sStart = rawLatin.indexOf("stream", searchPos)
            if (sStart < 0) break
            var dataStart = sStart + 6
            if (dataStart < rawLatin.length && rawLatin[dataStart] == '\r') dataStart++
            if (dataStart < rawLatin.length && rawLatin[dataStart] == '\n') dataStart++
            val sEnd = rawLatin.indexOf("endstream", dataStart)
            if (sEnd < 0) break
            searchPos = sEnd + 9

            val headerWindow = rawLatin.substring((sStart - 250).coerceAtLeast(0), sStart)
            val streamBytes = bytes.copyOfRange(dataStart, sEnd)
            val contentText = if (headerWindow.contains("/FlateDecode")) {
                runCatching {
                    InflaterInputStream(ByteArrayInputStream(streamBytes)).use { inf ->
                        readBoundedBytes(inf, 8 * 1024 * 1024).toString(Charsets.ISO_8859_1)
                    }
                }.getOrNull() ?: continue
            } else {
                streamBytes.toString(Charsets.ISO_8859_1)
            }

            if (contentText.contains("Tj") || contentText.contains("TJ")) {
                extractPdfLiterals(contentText, sb)
            }
        }
        val cleaned = sb.toString()
            .replace(Regex("[ \t]+"), " ")
            .replace(Regex("\n{3,}"), "\n\n")
            .trim()
        require(cleaned.isNotBlank()) {
            "No embedded text found in this PDF. Scanned/image-based handwritten PDF OCR is not supported offline on Android in this build. Use a text-based PDF, DOCX, or TXT file."
        }
        return cleaned
    }

    private fun extractPdfLiterals(streamText: String, out: StringBuilder) {
        var i = 0
        var lastLine = false
        while (i < streamText.length) {
            val c = streamText[i]
            if (c == '(') {
                i++
                var depth = 1
                val lit = StringBuilder()
                while (i < streamText.length && depth > 0) {
                    val ch = streamText[i]
                    if (ch == '\\' && i + 1 < streamText.length) {
                        i++
                        when (val esc = streamText[i]) {
                            'n' -> lit.append('\n')
                            'r' -> lit.append('\r')
                            't' -> lit.append('\t')
                            '(', ')', '\\' -> lit.append(esc)
                            else -> lit.append(esc)
                        }
                    } else if (ch == '(') {
                        depth++
                        lit.append(ch)
                    } else if (ch == ')') {
                        depth--
                        if (depth > 0) lit.append(ch)
                    } else {
                        lit.append(ch)
                    }
                    i++
                }
                val s = lit.toString()
                if (s.isNotEmpty() && s.all { it.code in 9..126 || it.code >= 160 }) {
                    out.append(s)
                    lastLine = true
                }
                continue
            } else if (c == 'T' && i + 1 < streamText.length) {
                val next = streamText[i + 1]
                if ((next == 'd' || next == 'D' || next == '*') && lastLine) {
                    out.append('\n')
                    lastLine = false
                }
            }
            i++
        }
        if (lastLine) out.append('\n')
    }
}

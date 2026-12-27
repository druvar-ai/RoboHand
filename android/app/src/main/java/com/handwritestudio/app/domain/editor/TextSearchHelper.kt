package com.handwritestudio.app.domain.editor

/**
 * Pure Kotlin safe literal case-insensitive full-document search (parity with desktop TextEditorPage).
 * Zero regex injection; handles punctuation, symbols, repeated occurrences, and wrap-around.
 */
data class SearchMatch(val start: Int, val end: Int)

object TextSearchHelper {
    fun findAllMatches(text: String, query: String): List<SearchMatch> {
        if (query.isEmpty() || text.isEmpty()) return emptyList()
        val hay = text.lowercase()
        val needle = query.lowercase()
        val out = mutableListOf<SearchMatch>()
        var pos = 0
        while (true) {
            val idx = hay.indexOf(needle, pos)
            if (idx < 0) break
            out.add(SearchMatch(idx, idx + needle.length))
            pos = idx + needle.length
        }
        return out
    }

    fun nextIndex(current: Int, total: Int): Int {
        if (total <= 0) return -1
        return ((current + 1) % total + total) % total
    }

    fun prevIndex(current: Int, total: Int): Int {
        if (total <= 0) return -1
        return ((current - 1) % total + total) % total
    }
}

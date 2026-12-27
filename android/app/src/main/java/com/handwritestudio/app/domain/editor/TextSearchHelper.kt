package com.handwritestudio.app.domain.editor

/**
 * Pure Kotlin safe literal full-document search & replace helper.
 * Zero regex injection; handles punctuation, symbols, repeated occurrences, case toggle, and wrap-around.
 */
data class SearchMatch(val start: Int, val end: Int)

object TextSearchHelper {
    fun findAllMatches(
        text: String,
        query: String,
        caseSensitive: Boolean = false,
    ): List<SearchMatch> {
        if (query.isEmpty() || text.isEmpty()) return emptyList()
        val hay = if (caseSensitive) text else text.lowercase()
        val needle = if (caseSensitive) query else query.lowercase()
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

    fun replaceMatch(text: String, match: SearchMatch, replacement: String): String {
        if (match.start < 0 || match.end > text.length || match.start > match.end) return text
        return text.substring(0, match.start) + replacement + text.substring(match.end)
    }

    fun replaceAll(
        text: String,
        query: String,
        replacement: String,
        caseSensitive: Boolean = false,
    ): Pair<String, Int> {
        val matches = findAllMatches(text, query, caseSensitive)
        if (matches.isEmpty()) return text to 0
        val sb = StringBuilder(text.length + matches.size * replacement.length)
        var cursor = 0
        for (m in matches) {
            sb.append(text, cursor, m.start)
            sb.append(replacement)
            cursor = m.end
        }
        sb.append(text, cursor, text.length)
        return sb.toString() to matches.size
    }
}

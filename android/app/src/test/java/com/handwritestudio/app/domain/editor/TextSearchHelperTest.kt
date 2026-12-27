package com.handwritestudio.app.domain.editor

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class TextSearchHelperTest {

    @Test
    fun findAllMatches_caseInsensitiveAndMultiple() {
        val text = "Hello world, hello HELLO!"
        val matches = TextSearchHelper.findAllMatches(text, "hello")
        assertEquals(3, matches.size)
        assertEquals(SearchMatch(0, 5), matches[0])
        assertEquals(SearchMatch(13, 18), matches[1])
        assertEquals(SearchMatch(19, 24), matches[2])
    }

    @Test
    fun findAllMatches_literalSpecialRegexChars() {
        val text = "cost is (a+b)*2 = ? and [x.y]"
        assertEquals(1, TextSearchHelper.findAllMatches(text, "(a+b)*2").size)
        assertEquals(1, TextSearchHelper.findAllMatches(text, "[x.y]").size)
        assertEquals(1, TextSearchHelper.findAllMatches(text, "?").size)
    }

    @Test
    fun findAllMatches_emptyQueryOrText() {
        assertTrue(TextSearchHelper.findAllMatches("hello", "").isEmpty())
        assertTrue(TextSearchHelper.findAllMatches("", "hello").isEmpty())
    }

    @Test
    fun wrapAroundNavigation() {
        assertEquals(0, TextSearchHelper.nextIndex(2, 3))
        assertEquals(1, TextSearchHelper.nextIndex(0, 3))
        assertEquals(2, TextSearchHelper.prevIndex(0, 3))
        assertEquals(0, TextSearchHelper.prevIndex(1, 3))
        assertEquals(-1, TextSearchHelper.nextIndex(0, 0))
        assertEquals(-1, TextSearchHelper.prevIndex(0, 0))
    }

    @Test
    fun caseSensitiveSearchAndReplaceAll() {
        val text = "Hello hello HELLO"
        assertEquals(1, TextSearchHelper.findAllMatches(text, "hello", caseSensitive = true).size)
        val (replaced, count) = TextSearchHelper.replaceAll(text, "hello", "hi", caseSensitive = false)
        assertEquals(3, count)
        assertEquals("hi hi hi", replaced)
        val single = TextSearchHelper.replaceMatch(text, SearchMatch(6, 11), "world")
        assertEquals("Hello world HELLO", single)
    }
}

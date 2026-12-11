package com.zeroloss.receiver.measure

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class InOrderTest {
    private val ms = 1_000_000L

    @Test fun aSwappedPairComesOutInOrder() {
        val o = InOrder<String>(1000)
        assertTrue(o.takesDirect(10))
        assertFalse(o.takesDirect(12))
        assertEquals(emptyList<String>(), o.push(12, "c", 1 * ms))
        assertFalse(o.takesDirect(11)) // something waits: through the buffer
        assertEquals(listOf("b", "c"), o.push(11, "b", 2 * ms))
        assertEquals(0, o.heldCount)
        assertTrue(o.takesDirect(13))
    }

    @Test fun aGapIsGivenUpAfterTheWindow() {
        val o = InOrder<String>(1000)
        o.push(1, "a", 0)
        o.push(3, "c", 10 * ms)
        o.push(4, "d", 20 * ms)
        assertEquals(emptyList<String>(), o.release(1009 * ms))
        assertEquals(listOf("c", "d"), o.release(1010 * ms))
        assertEquals(emptyList<String>(), o.push(2, "b", 1100 * ms)) // given up: never late
        assertFalse(o.takesDirect(2))
        assertEquals(listOf("e"), o.push(5, "e", 1200 * ms))
    }

    @Test fun flushHandsOnEverythingAndStartsAgain() {
        val o = InOrder<String>(1000)
        o.push(7, "a", 0)
        o.push(9, "c", 1)
        assertEquals(emptyList<String>(), o.push(9, "c2", 2))
        assertEquals(listOf("c"), o.flush())
        assertTrue(o.takesDirect(100))
    }
}

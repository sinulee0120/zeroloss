package com.zeroloss.receiver.measure

/**
 * Hands packets on in sequence order, holding the ones after a gap for the reorder window
 * (same as core/blocks/in_order.py, docs/20-spec-gaps.md GAP-233).
 *
 * 2026-12-05: the TS analysis was fed in arrival order, so a datagram the router only
 * swapped with its neighbour (reo, not an error: 05 2.1) made CC errors -- a yellow cell
 * with no loss. A gap holds every later packet until it is filled or the window since the
 * first held one ran out (the sequence tracker finalizes the gap at that same time).
 * A packet older than what was already handed on is dropped (one the tracker gave up).
 */
class InOrder<T>(windowMs: Long = 1000) {
    private val windowNs = windowMs * 1_000_000L
    private var next: Long? = null
    private val held = LinkedHashMap<Long, Pair<Long, T>>() // ext seq -> (arrival ns, item), by arrival

    val heldCount: Int get() = held.size

    /** Nothing waits and this is the next one: the caller hands it on as it is (no copy). */
    fun takesDirect(ext: Long): Boolean {
        val n = next
        if (held.isNotEmpty() || (n != null && ext != n)) return false
        next = ext + 1
        return true
    }

    /** Items now in order, this one among them when nothing before it is missing. */
    fun push(ext: Long, item: T, arrivalNs: Long): List<T> {
        val n = next ?: ext.also { next = it }
        if (ext < n || held.containsKey(ext)) return emptyList()
        held[ext] = Pair(arrivalNs, item)
        return release(arrivalNs)
    }

    /** Items in order; a gap whose window ran out by [nowNs] is skipped. */
    fun release(nowNs: Long): List<T> {
        val out = ArrayList<T>()
        while (held.isNotEmpty()) {
            val n = next ?: break
            val got = held.remove(n)
            if (got != null) {
                out.add(got.second)
                next = n + 1
                continue
            }
            val oldest = held.values.first().first
            if (oldest + windowNs > nowNs) break
            next = held.keys.min() // the gap is lost: go on after it
        }
        return out
    }

    /** Everything held, in order; the next packet starts a new sequence. */
    fun flush(): List<T> {
        val out = held.keys.sorted().map { held.getValue(it).second }
        held.clear()
        next = null
        return out
    }
}

package net.scoutguide.app.car

import kotlin.math.asin
import kotlin.math.cos
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.sqrt

object Geo {
    private const val EARTH_RADIUS_M = 6_371_000.0

    /** Great-circle distance in metres. */
    fun distanceM(lat1: Double, lon1: Double, lat2: Double, lon2: Double): Double {
        val dLat = Math.toRadians(lat2 - lat1)
        val dLon = Math.toRadians(lon2 - lon1)
        val a = sin(dLat / 2).pow(2) + cos(Math.toRadians(lat1)) * cos(Math.toRadians(lat2)) * sin(dLon / 2).pow(2)
        return 2 * EARTH_RADIUS_M * asin(sqrt(a.coerceIn(0.0, 1.0)))
    }
}

/**
 * Decides when the car app sends GET /api/near.
 *
 * Rules:
 * - The first position starts a request.
 * - Then one request after each 200 m of movement. A parked car sends no request.
 * - 5 seconds or more between two requests. A forced request (refresh button, layer change) needs 2 seconds.
 * - No request while one is in progress (30 seconds at most) and no request during a wait time.
 */
class MoveGate(
    private val minMoveM: Double = 200.0,
    private val minGapMs: Long = 5_000,
    private val forcedGapMs: Long = 2_000,
    private val inFlightLimitMs: Long = 30_000,
) {
    private var hasLast = false
    private var lastLat = 0.0
    private var lastLon = 0.0
    private var lastMs = 0L
    private var inFlightSinceMs: Long? = null
    private var waitUntilMs = 0L

    fun shouldFetch(lat: Double, lon: Double, nowMs: Long, force: Boolean = false): Boolean {
        if (nowMs < waitUntilMs) return false
        val started = inFlightSinceMs
        if (started != null) {
            if (nowMs - started < inFlightLimitMs) return false
            // The request did not end. Forget it and the last point.
            inFlightSinceMs = null
            hasLast = false
        }
        if (!hasLast) return true
        val gap = nowMs - lastMs
        if (force) return gap >= forcedGapMs
        if (gap < minGapMs) return false
        return Geo.distanceM(lastLat, lastLon, lat, lon) >= minMoveM
    }

    /** A request started. */
    fun started(nowMs: Long) {
        inFlightSinceMs = nowMs
    }

    /** A request ended with a list for this point. */
    fun fetched(lat: Double, lon: Double, nowMs: Long) {
        hasLast = true
        lastLat = lat
        lastLon = lon
        lastMs = nowMs
        inFlightSinceMs = null
    }

    /** A request failed. Send no request before the given time. */
    fun backoff(untilMs: Long) {
        inFlightSinceMs = null
        waitUntilMs = untilMs
    }

    fun reset() {
        hasLast = false
        inFlightSinceMs = null
        waitUntilMs = 0L
    }
}

/**
 * Limits the car alerts: one alert each 60 seconds at most, and one alert for each listing.
 * The library says that frequent alerts distract the driver.
 */
class AlertLimiter(private val minGapMs: Long = 60_000, private val maxRemembered: Int = 500) {
    private val seen = LinkedHashSet<Long>()
    private var lastAlertMs: Long? = null

    /** Return the nearest listing that needs an alert now, or null. The caller must show the alert. */
    fun pick(items: List<NearItem>, nowMs: Long): NearItem? {
        val last = lastAlertMs
        if (last != null && nowMs - last < minGapMs) return null
        val item = items.firstOrNull { it.kind == NearItem.KIND_LISTING && it.alert && it.id !in seen } ?: return null
        remember(item.id)
        lastAlertMs = nowMs
        return item
    }

    /** The ids that had an alert, oldest first, as text for the phone storage. */
    fun export(): String = seen.joinToString(",")

    fun restore(text: String?) {
        seen.clear()
        text?.split(',')?.forEach { part -> part.trim().toLongOrNull()?.takeIf { it > 0 }?.let { remember(it) } }
    }

    private fun remember(id: Long) {
        seen.remove(id)
        seen.add(id)
        while (seen.size > maxRemembered) seen.remove(seen.first())
    }
}

enum class ListUpdate { SHOW, HOLD }

/**
 * Decides if a new list goes to the car screen immediately.
 *
 * Android Auto counts a list with new row titles as a new template step, and a task has 5 steps at most.
 * Only a host with app-driven refresh (ConstraintManager.isAppDrivenRefreshEnabled) permits free updates.
 * On each other host a new list waits until the person taps the refresh button of the host.
 * These cases are permitted on each host: the first list after the loading state, a person request,
 * and a list with the same row count and the same row titles (only the distances changed).
 */
object ListUpdatePolicy {
    fun decide(appDrivenRefresh: Boolean, listOnScreen: Boolean, userAsked: Boolean, sameShape: Boolean): ListUpdate =
        if (appDrivenRefresh || !listOnScreen || userAsked || sameShape) ListUpdate.SHOW else ListUpdate.HOLD

    fun sameShape(old: List<NearItem>, new: List<NearItem>): Boolean =
        old.size == new.size && old.indices.all { CarText.rowTitle(old[it]) == CarText.rowTitle(new[it]) }
}

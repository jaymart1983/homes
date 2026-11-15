package net.scoutguide.app.car

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** MoveGate, AlertLimiter and ListUpdatePolicy: the rules that limit requests, alerts and list changes. */
class DrivePolicyTest {
    // 0.001 degree of latitude is about 111 m.
    private val lat = 40.57
    private val lon = -111.86

    @Test
    fun distance() {
        assertEquals(111.2, Geo.distanceM(lat, lon, lat + 0.001, lon), 0.5)
        assertEquals(0.0, Geo.distanceM(lat, lon, lat, lon), 0.001)
        assertEquals(84.5, Geo.distanceM(lat, lon, lat, lon + 0.001), 0.5)
    }

    @Test
    fun firstPositionStartsARequest() {
        val gate = MoveGate()
        assertTrue(gate.shouldFetch(lat, lon, 0))
    }

    @Test
    fun oneRequestForEach200Metres() {
        val gate = MoveGate()
        var requests = 0
        var now = 0L
        // Drive 2 km north in steps of about 11 m, one step each second (40 km/h).
        for (step in 0..180) {
            val here = lat + step * 0.0001
            if (gate.shouldFetch(here, lon, now)) {
                gate.fetched(here, lon, now)
                requests++
            }
            now += 1000
        }
        // The first position, then one request for each 200 m: 2,000 m / 200 m = 10.
        assertTrue("requests = $requests", requests in 10..11)
    }

    @Test
    fun aParkedCarSendsNoSecondRequest() {
        val gate = MoveGate()
        gate.fetched(lat, lon, 0)
        for (minute in 1..120) {
            // GPS noise of about 20 m.
            assertFalse(gate.shouldFetch(lat + 0.0002, lon, minute * 60_000L))
        }
    }

    @Test
    fun fastMovementKeepsTheMinimumGap() {
        val gate = MoveGate()
        gate.fetched(lat, lon, 0)
        assertFalse(gate.shouldFetch(lat + 0.01, lon, 1_000))
        assertFalse(gate.shouldFetch(lat + 0.01, lon, 4_999))
        assertTrue(gate.shouldFetch(lat + 0.01, lon, 5_000))
    }

    @Test
    fun aForcedRequestNeedsNoMovementButKeepsAShortGap() {
        val gate = MoveGate()
        gate.fetched(lat, lon, 0)
        assertFalse(gate.shouldFetch(lat, lon, 1_000, force = true))
        assertTrue(gate.shouldFetch(lat, lon, 2_000, force = true))
    }

    @Test
    fun backoffStopsEachRequest() {
        val gate = MoveGate()
        gate.fetched(lat, lon, 0)
        gate.backoff(untilMs = 60_000)
        assertFalse(gate.shouldFetch(lat + 0.01, lon, 30_000))
        assertFalse(gate.shouldFetch(lat + 0.01, lon, 30_000, force = true))
        assertTrue(gate.shouldFetch(lat + 0.01, lon, 60_000))
    }

    @Test
    fun aRequestInFlightStopsASecondRequest() {
        val gate = MoveGate()
        assertTrue(gate.shouldFetch(lat, lon, 0))
        gate.started(0)
        assertFalse(gate.shouldFetch(lat + 0.01, lon, 10_000))
        assertFalse(gate.shouldFetch(lat + 0.01, lon, 10_000, force = true))
        // A request that never ends does not block the car app for more than 30 seconds.
        assertTrue(gate.shouldFetch(lat + 0.01, lon, 30_000))
        gate.fetched(lat, lon, 31_000)
        assertFalse(gate.shouldFetch(lat, lon, 40_000))
    }

    @Test
    fun resetForgetsTheLastPoint() {
        val gate = MoveGate()
        gate.fetched(lat, lon, 0)
        gate.reset()
        assertTrue(gate.shouldFetch(lat, lon, 1))
    }

    private fun item(id: Long, alert: Boolean) = NearItem(
        kind = NearItem.KIND_LISTING, id = id, lat = lat, lon = lon, distanceM = id.toInt(), alert = alert, isNew = alert,
    )

    @Test
    fun oneAlertEachSixtySeconds() {
        val limiter = AlertLimiter()
        val items = listOf(item(1, false), item(2, true), item(3, true))
        assertEquals(2L, limiter.pick(items, 0)?.id)
        assertNull(limiter.pick(items, 1_000))
        assertNull(limiter.pick(items, 59_999))
        // Listing 2 had its alert. Listing 3 is next.
        assertEquals(3L, limiter.pick(items, 60_000)?.id)
        assertNull(limiter.pick(items, 200_000))
    }

    @Test
    fun noAlertForARowWithoutTheMark() {
        val limiter = AlertLimiter()
        assertNull(limiter.pick(listOf(item(1, false)), 0))
        assertNull(limiter.pick(emptyList(), 0))
        // Only a listing can have an alert.
        val place = item(9, true).copy(kind = NearItem.KIND_PLACE)
        assertNull(limiter.pick(listOf(place), 0))
    }

    @Test
    fun aListingGetsOneAlertOnlyAlsoAfterARestart() {
        val limiter = AlertLimiter()
        assertEquals(2L, limiter.pick(listOf(item(2, true)), 0)?.id)
        val restored = AlertLimiter()
        restored.restore(limiter.export())
        assertNull(restored.pick(listOf(item(2, true)), 0))
        assertEquals(5L, restored.pick(listOf(item(2, true), item(5, true)), 0)?.id)
    }

    @Test
    fun theSeenListHasALimit() {
        val limiter = AlertLimiter(minGapMs = 0, maxRemembered = 3)
        for (id in 1L..5L) assertEquals(id, limiter.pick(listOf(item(id, true)), id)?.id)
        assertEquals("3,4,5", limiter.export())
        limiter.restore("x,,7, 8 ,-1,99999999999999999999,9,10")
        assertEquals("8,9,10", limiter.export())
    }

    @Test
    fun listUpdatePolicy() {
        // Host with app-driven refresh: each new list is shown.
        assertEquals(ListUpdate.SHOW, ListUpdatePolicy.decide(appDrivenRefresh = true, listOnScreen = true, userAsked = false, sameShape = false))
        // Host without it: a new list waits for the refresh button.
        assertEquals(ListUpdate.HOLD, ListUpdatePolicy.decide(appDrivenRefresh = false, listOnScreen = true, userAsked = false, sameShape = false))
        // The refresh button, a layer change or a notification tap shows the list.
        assertEquals(ListUpdate.SHOW, ListUpdatePolicy.decide(appDrivenRefresh = false, listOnScreen = true, userAsked = true, sameShape = false))
        // After the loading state the list is shown.
        assertEquals(ListUpdate.SHOW, ListUpdatePolicy.decide(appDrivenRefresh = false, listOnScreen = false, userAsked = false, sameShape = false))
        // The same rows with new distances are a permitted refresh on each host.
        assertEquals(ListUpdate.SHOW, ListUpdatePolicy.decide(appDrivenRefresh = false, listOnScreen = true, userAsked = false, sameShape = true))
    }

    @Test
    fun sameShapeComparesCountAndTitles() {
        val a = listOf(item(1, false).copy(price = 500_000), item(2, false).copy(price = 600_000))
        val moved = a.map { it.copy(distanceM = it.distanceM + 50) }
        assertTrue(ListUpdatePolicy.sameShape(a, moved))
        assertFalse(ListUpdatePolicy.sameShape(a, a.reversed()))
        assertFalse(ListUpdatePolicy.sameShape(a, a.take(1)))
        assertFalse(ListUpdatePolicy.sameShape(a, listOf(a[0], a[1].copy(price = 610_000))))
        assertTrue(ListUpdatePolicy.sameShape(emptyList(), emptyList()))
    }
}

package net.scoutguide.app.car

import java.util.concurrent.Executor
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** CarController with a fake transport, a fake clock and direct executors. No test sends a request. */
class CarControllerTest {
    private val token = "sgd_" + "a".repeat(43)
    private val lat = 40.57
    private val lon = -111.86
    private var now = 1_000_000L
    private val direct = Executor { it.run() }
    private val alerts = mutableListOf<NearItem>()
    private var changes = 0

    private class Store(var value: String?) : TokenSource {
        override fun get() = value
        override fun put(token: String): Boolean {
            value = token
            return true
        }
        override fun clear() {
            value = null
        }
    }

    private class Memory : CarMemory {
        override var layerKey: String? = null
        override var alertedIds: String? = null
    }

    private class Server : Transport {
        val urls = mutableListOf<String>()
        var answer: (String) -> HttpResult = { HttpResult(200, body(listOf(1, 2)), null) }
        override fun get(url: String, bearer: String): HttpResult {
            urls += url
            return answer(url)
        }
    }

    /** A timer that runs a task only when the test moves the clock with advance(). */
    private inner class Timer : RetryTimer {
        var dueMs: Long? = null
        var task: Runnable? = null
        var sets = 0
        override fun set(delayMs: Long, task: Runnable) {
            sets++
            dueMs = now + delayMs
            this.task = task
        }
        override fun cancel() {
            dueMs = null
            task = null
        }
    }

    private val timer = Timer()

    /** Move the clock. Run the timer task if its time came. No position arrives. */
    private fun advance(ms: Long) {
        now += ms
        val due = timer.dueMs ?: return
        if (now < due) return
        val task = timer.task
        timer.cancel()
        task?.run()
    }

    private val server = Server()
    private val store = Store(token)
    private val memory = Memory()

    private fun controller(): CarController =
        CarController(store, NearClient(server), memory, { now }, direct, direct, timer) { alerts += it }
            .also { c -> c.onChange = { changes++ } }

    @Before
    fun reset() {
        ItemCache.clear()
    }

    private fun ids(c: CarController) = (c.state as ScreenState.Ready).items.map { it.id }

    @Test
    fun noCodeGivesTheSetupStateAndNoRequest() {
        store.value = null
        val c = controller()
        c.start(locationPermission = true)
        c.onLocation(lat, lon)
        assertEquals(ScreenState.NoToken, c.state)
        assertTrue(server.urls.isEmpty())
    }

    @Test
    fun noPermissionGivesNoRequest() {
        val c = controller()
        c.start(locationPermission = false)
        c.onLocation(lat, lon)
        assertEquals(ScreenState.NoLocation, c.state)
        assertTrue(server.urls.isEmpty())
        // The person allows the location on the phone.
        c.start(locationPermission = true)
        assertEquals(listOf(1L, 2L), ids(c))
    }

    @Test
    fun firstPositionLoadsTheList() {
        val c = controller()
        c.start(locationPermission = true)
        assertEquals(ScreenState.Loading, c.state)
        assertTrue(server.urls.isEmpty())
        c.onLocation(lat, lon)
        assertEquals(listOf(1L, 2L), ids(c))
        assertEquals(1, server.urls.size)
        assertTrue(server.urls[0].contains("layer=listings"))
        assertEquals(1, changes)
    }

    @Test
    fun oneRequestForEach200Metres() {
        val c = controller()
        c.start(true)
        for (step in 0..90) {
            c.onLocation(lat + step * 0.0001, lon)
            now += 1000
        }
        // 1,000 m: the first position and one request for each 200 m.
        assertTrue("requests = ${server.urls.size}", server.urls.size in 5..6)
    }

    @Test
    fun hostWithoutAppDrivenRefreshHoldsANewListForTheRefreshButton() {
        val c = controller()
        c.appDrivenRefresh = false
        c.start(true)
        c.onLocation(lat, lon)
        assertEquals(1, changes)
        server.answer = { HttpResult(200, body(listOf(3, 4)), null) }
        now += 60_000
        c.onLocation(lat + 0.01, lon)
        // The list on the screen did not change. The new list waits.
        assertEquals(listOf(1L, 2L), ids(c))
        assertTrue(c.hasPendingList)
        assertEquals(1, changes)
        // The refresh button shows the waiting list.
        now += 10_000
        c.onUserRefresh()
        assertEquals(listOf(3L, 4L), ids(c))
        assertFalse(c.hasPendingList)
    }

    @Test
    fun hostWithAppDrivenRefreshShowsEachNewList() {
        val c = controller()
        c.appDrivenRefresh = true
        c.start(true)
        c.onLocation(lat, lon)
        server.answer = { HttpResult(200, body(listOf(3, 4)), null) }
        now += 60_000
        c.onLocation(lat + 0.01, lon)
        assertEquals(listOf(3L, 4L), ids(c))
        assertFalse(c.hasPendingList)
        assertEquals(2, changes)
    }

    @Test
    fun sameRowsWithNewDistancesAreShownOnEachHost() {
        val c = controller()
        c.appDrivenRefresh = false
        c.start(true)
        c.onLocation(lat, lon)
        server.answer = { HttpResult(200, body(listOf(1, 2), distance = 900), null) }
        now += 60_000
        c.onLocation(lat + 0.01, lon)
        assertEquals(901, (c.state as ScreenState.Ready).items[0].distanceM)
        assertFalse(c.hasPendingList)
    }

    @Test
    fun layerChangeLoadsTheNewLayerAndStoresTheChoice() {
        val c = controller()
        c.start(true)
        c.onLocation(lat, lon)
        server.answer = { url ->
            assertTrue(url, url.contains("layer=events"))
            HttpResult(200, """{"layer":"events","items":[{"kind":"event","id":9,"lat":40.5,"lon":-111.8,"distance_m":5,"title":"Show"}]}""", null)
        }
        now += 100
        c.selectLayer(Layer.EVENTS)
        assertEquals(Layer.EVENTS, c.layer)
        assertEquals("events", memory.layerKey)
        assertEquals(listOf(9L), ids(c))
        // A new controller starts with the stored layer.
        assertEquals(Layer.EVENTS, controller().layer)
    }

    @Test
    fun layerChangeDuringARequestDropsTheOldAnswerAndSendsNoThirdRequest() {
        // The answers come later, in the sequence that the test selects.
        val waiting = ArrayList<Runnable>()
        val later = Executor { waiting += it }
        server.answer = { url ->
            if (url.contains("layer=events")) {
                HttpResult(200, """{"layer":"events","items":[{"kind":"event","id":9,"lat":40.5,"lon":-111.8,"distance_m":5,"title":"Show"}]}""", null)
            } else {
                HttpResult(200, body(listOf(1, 2)), null)
            }
        }
        val c = CarController(store, NearClient(server), memory, { now }, direct, later, timer) { alerts += it }
        c.start(locationPermission = true)
        c.onLocation(lat, lon)
        assertEquals(1, server.urls.size)
        c.selectLayer(Layer.EVENTS)
        assertEquals(2, server.urls.size)
        assertEquals(2, waiting.size)

        // The answer of the listings request comes first. It is for the old layer.
        waiting[0].run()
        assertEquals(ScreenState.Loading, c.state)
        assertEquals("The old answer must not start a request.", 2, server.urls.size)

        waiting[1].run()
        assertEquals(listOf(9L), ids(c))
        assertEquals(2, server.urls.size)

        // The request of the new layer was in progress during the old answer. The gate must know this.
        now += 10_000
        c.onLocation(lat + 0.01, lon)
        assertEquals(3, server.urls.size)
        assertTrue(server.urls[2].contains("layer=events"))
    }

    @Test
    fun aWaitTimeStaysWhenAnOldAnswerComes() {
        val waiting = ArrayList<Runnable>()
        val later = Executor { waiting += it }
        val c = CarController(store, NearClient(server), memory, { now }, direct, later, timer) { alerts += it }
        c.start(locationPermission = true)
        c.onLocation(lat, lon)
        c.selectLayer(Layer.EVENTS)
        // The server refuses the events request for 120 seconds.
        server.answer = { HttpResult(429, "", 120) }
        c.selectLayer(Layer.PLACES)
        assertEquals(3, server.urls.size)
        waiting[2].run()
        // Now the two old answers come. They must not remove the wait time.
        waiting[0].run()
        waiting[1].run()
        assertEquals(3, server.urls.size)
        now += 60_000
        c.onUserRefresh()
        assertEquals(3, server.urls.size)
        now += 61_000
        c.onUserRefresh()
        assertEquals(4, server.urls.size)
    }

    @Test
    fun refusedCodeKeepsTheCodeAndWaits() {
        val c = controller()
        server.answer = { HttpResult(401, "", null) }
        c.start(true)
        c.onLocation(lat, lon)
        assertEquals(ScreenState.TokenRefused, c.state)
        assertEquals(token, store.value)
        now += 60_000
        c.onLocation(lat + 0.01, lon)
        c.onUserRefresh()
        assertEquals(1, server.urls.size)
        // A new code from the setup screen starts a new request.
        server.answer = { HttpResult(200, body(listOf(1)), null) }
        now += 5 * 60_000
        c.start(true)
        assertEquals(listOf(1L), ids(c))
    }

    @Test
    fun errorBeforeTheFirstListShowsAnErrorAndRetriesLater() {
        val c = controller()
        server.answer = { throw java.io.IOException("offline") }
        c.start(true)
        c.onLocation(lat, lon)
        assertEquals(ScreenState.Error(Failure.NETWORK), c.state)
        server.answer = { HttpResult(200, body(listOf(1)), null) }
        now += 5_000
        c.onUserRefresh()
        assertEquals(ScreenState.Error(Failure.NETWORK), c.state)
        now += 10_000
        c.onUserRefresh()
        assertEquals(listOf(1L), ids(c))
    }

    @Test
    fun errorAfterAListKeepsTheList() {
        val c = controller()
        c.start(true)
        c.onLocation(lat, lon)
        server.answer = { HttpResult(500, "", null) }
        now += 60_000
        c.onLocation(lat + 0.01, lon)
        assertEquals(listOf(1L, 2L), ids(c))
    }

    @Test
    fun rateLimitWaitsForTheRetryTime() {
        val c = controller()
        c.start(true)
        c.onLocation(lat, lon)
        server.answer = { HttpResult(429, "", 120) }
        now += 60_000
        c.onLocation(lat + 0.01, lon)
        assertEquals(2, server.urls.size)
        server.answer = { HttpResult(200, body(listOf(5)), null) }
        now += 119_000
        c.onLocation(lat + 0.02, lon)
        assertEquals(2, server.urls.size)
        now += 1_000
        c.onLocation(lat + 0.02, lon)
        assertEquals(3, server.urls.size)
    }

    @Test
    fun oneAlertForEachListingAndOneEachMinute() {
        val c = controller()
        server.answer = { HttpResult(200, body(listOf(1, 2, 3), alert = setOf(2, 3)), null) }
        c.start(true)
        c.onLocation(lat, lon)
        assertEquals(listOf(2L), alerts.map { it.id })
        assertEquals("2", memory.alertedIds)
        now += 30_000
        c.onLocation(lat + 0.01, lon)
        assertEquals(1, alerts.size)
        now += 30_000
        c.onLocation(lat + 0.02, lon)
        assertEquals(listOf(2L, 3L), alerts.map { it.id })
        // After a restart the same listings give no alert.
        val again = controller()
        again.start(true)
        now += 120_000
        again.onLocation(lat, lon)
        assertEquals(2, alerts.size)
    }

    @Test
    fun aHeldListStillGivesItsAlert() {
        val c = controller()
        c.appDrivenRefresh = false
        c.start(true)
        c.onLocation(lat, lon)
        server.answer = { HttpResult(200, body(listOf(7, 8), alert = setOf(7)), null) }
        now += 60_000
        c.onLocation(lat + 0.01, lon)
        assertTrue(c.hasPendingList)
        assertEquals(listOf(7L), alerts.map { it.id })
        assertEquals(7L, ItemCache.find(NearItem.KIND_LISTING, 7)?.id)
        assertNull(ItemCache.find(NearItem.KIND_LISTING, 99))
    }

    @Test
    fun aFailureWithNoNewPositionStartsASecondRequestAfter15Seconds() {
        val c = controller()
        server.answer = { throw java.io.IOException("offline") }
        c.start(true)
        c.onLocation(lat, lon)
        assertEquals(ScreenState.Error(Failure.NETWORK), c.state)
        assertEquals(1, server.urls.size)
        server.answer = { HttpResult(200, body(listOf(1)), null) }
        // The car does not move. No position arrives and no person taps refresh.
        advance(14_999)
        assertEquals(1, server.urls.size)
        advance(1)
        assertEquals(2, server.urls.size)
        assertEquals(listOf(1L), ids(c))
        assertNull(timer.dueMs)
    }

    @Test
    fun eachFailureStartsOneMoreRetry() {
        val c = controller()
        server.answer = { HttpResult(500, "", null) }
        c.start(true)
        c.onLocation(lat, lon)
        advance(15_000)
        advance(15_000)
        assertEquals(3, server.urls.size)
        assertEquals(ScreenState.Error(Failure.SERVER), c.state)
        // One timer for each failure. No second timer runs at the same time.
        assertEquals(3, timer.sets)
    }

    @Test
    fun aRateLimitWithNoNewPositionRetriesAfterTheRetryTime() {
        val c = controller()
        server.answer = { HttpResult(429, "", 120) }
        c.start(true)
        c.onLocation(lat, lon)
        assertEquals(ScreenState.Error(Failure.SERVER), c.state)
        server.answer = { HttpResult(200, body(listOf(5)), null) }
        advance(119_000)
        assertEquals(1, server.urls.size)
        advance(1_000)
        assertEquals(2, server.urls.size)
        assertEquals(listOf(5L), ids(c))
    }

    @Test
    fun aRefusedCodeWithNoNewPositionRetriesAfter5Minutes() {
        val c = controller()
        server.answer = { HttpResult(403, "", null) }
        c.start(true)
        c.onLocation(lat, lon)
        assertEquals(ScreenState.TokenRefused, c.state)
        server.answer = { HttpResult(200, body(listOf(1)), null) }
        advance(5 * 60_000 - 1)
        assertEquals(1, server.urls.size)
        advance(1)
        assertEquals(2, server.urls.size)
        assertEquals(listOf(1L), ids(c))
    }

    @Test
    fun aTimerRetryIsNotAPersonRequest() {
        val c = controller()
        c.appDrivenRefresh = false
        c.start(true)
        c.onLocation(lat, lon)
        server.answer = { HttpResult(500, "", null) }
        now += 60_000
        c.onLocation(lat + 0.01, lon)
        assertEquals(listOf(1L, 2L), ids(c))
        // The retry gets a list with new rows. The host has no free updates, so the list waits.
        server.answer = { HttpResult(200, body(listOf(3, 4)), null) }
        advance(15_000)
        assertEquals(3, server.urls.size)
        assertEquals(listOf(1L, 2L), ids(c))
        assertTrue(c.hasPendingList)
    }

    @Test
    fun closeCancelsTheRetryTimer() {
        val c = controller()
        server.answer = { throw java.io.IOException("offline") }
        c.start(true)
        c.onLocation(lat, lon)
        val task = timer.task
        c.close()
        assertNull(timer.dueMs)
        // A task that the timer already started must also send no request.
        now += 15_000
        task?.run()
        assertEquals(1, server.urls.size)
    }

    @Test
    fun aLayerChangeCancelsTheRetryOfTheOldLayer() {
        val c = controller()
        server.answer = { HttpResult(429, "", 120) }
        c.start(true)
        c.onLocation(lat, lon)
        server.answer = { HttpResult(200, body(listOf(1)), null) }
        now += 1_000
        c.selectLayer(Layer.PLACES)
        assertEquals(2, server.urls.size)
        assertNull(timer.dueMs)
        advance(120_000)
        assertEquals(2, server.urls.size)
    }

    @Test
    fun aGoodAnswerAfterAnErrorGoesToTheScreenOnAHostWithoutAppDrivenRefresh() {
        val c = controller()
        c.appDrivenRefresh = false
        server.answer = { HttpResult(500, "", null) }
        c.start(true)
        c.onLocation(lat, lon)
        assertEquals(ScreenState.Error(Failure.SERVER), c.state)
        server.answer = { HttpResult(200, body(listOf(1, 2)), null) }
        // A new position starts the request. It is not a person request.
        now += 60_000
        c.onLocation(lat + 0.01, lon)
        assertEquals(listOf(1L, 2L), ids(c))
        assertFalse(c.hasPendingList)
    }

    @Test
    fun aGoodTimerRetryAfterAnErrorGoesToTheScreenOnAHostWithoutAppDrivenRefresh() {
        val c = controller()
        c.appDrivenRefresh = false
        server.answer = { throw java.io.IOException("offline") }
        c.start(true)
        c.onLocation(lat, lon)
        server.answer = { HttpResult(200, body(listOf(1, 2)), null) }
        advance(15_000)
        assertEquals(listOf(1L, 2L), ids(c))
        assertFalse(c.hasPendingList)
    }

    @Test
    fun aClosedControllerSendsNoRequest() {
        val c = controller()
        c.start(true)
        c.close()
        c.onLocation(lat, lon)
        assertTrue(server.urls.isEmpty())
    }

    companion object {
        fun body(ids: List<Int>, alert: Set<Int> = emptySet(), distance: Int = 100): String {
            val rows = ids.joinToString(",") {
                """{"kind":"listing","id":$it,"lat":40.57,"lon":-111.86,"distance_m":${distance + it},"address":"$it Car St",
                    "city":"Sandy","price":${600000 + it * 1000},"beds":4,"baths":2.5,"sqft":2600,"status":"active",
                    "is_new":${it in alert},"price_changed":false,"alert":${it in alert}}"""
            }
            return """{"layer":"listings","items":[$rows]}"""
        }
    }
}

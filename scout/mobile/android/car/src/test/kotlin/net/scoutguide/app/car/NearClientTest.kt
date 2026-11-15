package net.scoutguide.app.car

import java.io.IOException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

/** NearParser and NearClient with a fake transport. No test sends a request. */
class NearClientTest {
    private val token = "sgd_" + "a".repeat(43)
    private val body = """
        {"layer":"listings","generated_at":"2026-11-15T18:00:00+00:00","items":[
          {"kind":"listing","id":1,"lat":40.571,"lon":-111.86,"distance_m":111,"address":"1 Car St B","city":"Sandy",
           "price":601000,"beds":4,"baths":2.5,"sqft":2600,"status":"active","is_new":false,"price_changed":true,"alert":false},
          {"kind":"listing","id":2,"lat":40.572,"lon":-111.86,"distance_m":222,"address":null,"city":null,
           "price":null,"beds":null,"baths":null,"sqft":null,"status":"active","is_new":true,"price_changed":false,"alert":true}
        ]}
    """.trimIndent()

    private class Fake(private val answer: () -> HttpResult) : Transport {
        val urls = mutableListOf<String>()
        val bearers = mutableListOf<String>()
        override fun get(url: String, bearer: String): HttpResult {
            urls += url
            bearers += bearer
            return answer()
        }
    }

    @Test
    fun parsesTheListingFields() {
        val result = NearParser.parse(body)
        assertEquals(Layer.LISTINGS, result.layer)
        assertEquals(2, result.items.size)
        val first = result.items[0]
        assertEquals(
            NearItem(
                kind = "listing", id = 1, lat = 40.571, lon = -111.86, distanceM = 111, address = "1 Car St B",
                city = "Sandy", price = 601000, beds = 4, baths = 2.5, sqft = 2600, status = "active",
                isNew = false, priceChanged = true, alert = false,
            ),
            first,
        )
        val second = result.items[1]
        assertNull(second.address)
        assertNull(second.city)
        assertNull(second.price)
        assertNull(second.baths)
        assertTrue(second.alert && second.isNew)
    }

    @Test
    fun parsesPlacesAndEvents() {
        val places = NearParser.parse(
            """{"layer":"campgrounds","items":[{"kind":"place","id":101,"lat":40.5,"lon":-111.8,"distance_m":9,
               "title":"Near Camp","category":"campground","address":null,"city":"Sandy","status":"unknown"}]}""",
        )
        assertEquals(Layer.CAMPGROUNDS, places.layer)
        assertEquals("Near Camp", places.items[0].title)
        assertEquals("campground", places.items[0].category)
        val events = NearParser.parse(
            """{"layer":"events","items":[{"kind":"event","id":201,"lat":40.5,"lon":-111.8,"distance_m":9,
               "title":"Soon Show","category":"music","venue":"Test Hall","starts_at":"2026-11-21T02:00:00+00:00","all_day":false}]}""",
        )
        assertEquals("Test Hall", events.items[0].venue)
        assertEquals("2026-11-21T02:00:00+00:00", events.items[0].startsAt)
        assertFalse(events.items[0].allDay)
    }

    @Test
    fun dropsRowsThatAreNotValid() {
        val text = """{"layer":"listings","items":[
            {"kind":"listing","id":1,"lat":91,"lon":0,"distance_m":1},
            {"kind":"listing","id":2,"lat":0,"lon":181,"distance_m":1},
            {"kind":"listing","id":0,"lat":0,"lon":0,"distance_m":1},
            {"kind":"mail","id":3,"lat":0,"lon":0,"distance_m":1},
            {"kind":"listing","id":4,"lon":0,"distance_m":1},
            "text", null, 5,
            {"kind":"listing","id":6,"lat":"x","lon":0,"distance_m":1},
            {"kind":"listing","id":7,"lat":40.5,"lon":-111.8,"distance_m":-5,"price":-1,"beds":"many"}
        ]}"""
        val result = NearParser.parse(text)
        assertEquals(listOf(7L), result.items.map { it.id })
        assertEquals(0, result.items[0].distanceM)
        assertNull(result.items[0].price)
        assertNull(result.items[0].beds)
    }

    @Test
    fun keepsTwelveRowsAtMostAndCutsLongText() {
        val rows = (1..40).joinToString(",") {
            """{"kind":"place","id":$it,"lat":1,"lon":2,"distance_m":$it,"title":"${"T".repeat(900)}"}"""
        }
        val result = NearParser.parse("""{"layer":"places","items":[$rows]}""")
        assertEquals(NearParser.MAX_ITEMS, result.items.size)
        assertEquals(NearParser.MAX_FIELD, result.items[0].title!!.length)
    }

    @Test
    fun refusesABodyThatIsNotTheContract() {
        for (text in listOf("", "[]", "<html>", """{"layer":"mail","items":[]}""", """{"layer":"listings"}""", """{"items":[]}""")) {
            try {
                NearParser.parse(text)
                fail("No error for: $text")
            } catch (expected: NearFormatException) {
                // Correct.
            }
        }
    }

    @Test
    fun requestUrlAndHeader() {
        val fake = Fake { HttpResult(200, body, null) }
        val outcome = NearClient(fake).fetch(token, 40.5700123, -111.8600456, Layer.EVENTS)
        assertTrue(outcome is NearOutcome.Ok)
        assertEquals(
            listOf("https://app.scoutguide.net/api/near?lat=40.57001&lon=-111.86005&layer=events&limit=6"),
            fake.urls,
        )
        assertEquals(listOf(token), fake.bearers)
        // The token is never in the URL.
        assertFalse(fake.urls[0].contains("sgd_"))
    }

    @Test
    fun urlDoesNotDependOnThePhoneLanguage() {
        val old = java.util.Locale.getDefault()
        java.util.Locale.setDefault(java.util.Locale.GERMANY)
        try {
            assertEquals(
                "https://app.scoutguide.net/api/near?lat=40.50000&lon=-111.25000&layer=listings&limit=6",
                NearClient.url(40.5, -111.25, Layer.LISTINGS),
            )
        } finally {
            java.util.Locale.setDefault(old)
        }
    }

    @Test
    fun mapsEachAnswer() {
        fun fetch(result: HttpResult) = NearClient(Fake { result }).fetch(token, 40.0, -111.0, Layer.LISTINGS)
        assertEquals(NearOutcome.Unauthorized, fetch(HttpResult(401, "", null)))
        assertEquals(NearOutcome.Unauthorized, fetch(HttpResult(403, "", null)))
        assertEquals(NearOutcome.RateLimited(17), fetch(HttpResult(429, "", 17)))
        assertEquals(NearOutcome.RateLimited(60), fetch(HttpResult(429, "", null)))
        assertEquals(NearOutcome.RateLimited(600), fetch(HttpResult(429, "", 999_999)))
        assertEquals(NearOutcome.RateLimited(1), fetch(HttpResult(429, "", -4)))
        assertEquals(NearOutcome.Failed(Failure.SERVER), fetch(HttpResult(500, "", null)))
        assertEquals(NearOutcome.Failed(Failure.SERVER), fetch(HttpResult(302, "", null)))
        assertEquals(NearOutcome.Failed(Failure.SERVER), fetch(HttpResult(422, "", null)))
        assertEquals(NearOutcome.Failed(Failure.FORMAT), fetch(HttpResult(200, "<html>", null)))
        val network = NearClient(Fake { throw IOException("no route") }).fetch(token, 40.0, -111.0, Layer.LISTINGS)
        assertEquals(NearOutcome.Failed(Failure.NETWORK), network)
    }

    @Test
    fun aTokenWithABadFormSendsNoRequest() {
        val fake = Fake { HttpResult(200, body, null) }
        assertEquals(NearOutcome.Unauthorized, NearClient(fake).fetch("abc", 40.0, -111.0, Layer.LISTINGS))
        assertEquals(NearOutcome.Unauthorized, NearClient(fake).fetch("sgd_x\r\nHost: evil", 40.0, -111.0, Layer.LISTINGS))
        assertTrue(fake.urls.isEmpty())
    }

    @Test
    fun aPositionOutsideTheRangeSendsNoRequest() {
        val fake = Fake { HttpResult(200, body, null) }
        assertEquals(NearOutcome.Failed(Failure.FORMAT), NearClient(fake).fetch(token, 95.0, 0.0, Layer.LISTINGS))
        assertEquals(NearOutcome.Failed(Failure.FORMAT), NearClient(fake).fetch(token, Double.NaN, 0.0, Layer.LISTINGS))
        assertTrue(fake.urls.isEmpty())
    }

    @Test
    fun theRealTransportRefusesEachOtherUrl() {
        val transport = HttpsTransport()
        val bad = listOf(
            "http://app.scoutguide.net/api/near?lat=1&lon=2",
            "https://app.scoutguide.net.evil.example/api/near?lat=1&lon=2",
            "https://evil.example/api/near?lat=1&lon=2",
            "https://app.scoutguide.net/api/listings.geojson",
            "https://app.scoutguide.net/api/near/../auth/me?x=1",
            "https://app.scoutguide.net@evil.example/api/near?lat=1",
            "https://www.redfin.com/api/near?lat=1&lon=2",
        )
        for (url in bad) {
            try {
                transport.get(url, token)
                fail("No error for: $url")
            } catch (expected: IllegalArgumentException) {
                // Correct. The transport opened no connection.
            }
        }
    }
}

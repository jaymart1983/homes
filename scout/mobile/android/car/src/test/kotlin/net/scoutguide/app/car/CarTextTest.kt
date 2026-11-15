package net.scoutguide.app.car

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class CarTextTest {
    private fun listing(
        price: Int? = 625_000, beds: Int? = 4, baths: Double? = 2.5, sqft: Int? = 2600,
        isNew: Boolean = false, priceChanged: Boolean = false, address: String? = "12 Oak St", city: String? = "Sandy",
    ) = NearItem(
        kind = NearItem.KIND_LISTING, id = 7, lat = 40.571, lon = -111.86, distanceM = 320,
        address = address, city = city, price = price, beds = beds, baths = baths, sqft = sqft,
        status = "active", isNew = isNew, priceChanged = priceChanged,
    )

    @Test
    fun shortPrice() {
        assertEquals("$625k", CarText.priceShort(625_000))
        assertEquals("$625k", CarText.priceShort(624_500))
        assertEquals("$225k", CarText.priceShort(225_000))
        assertEquals("$1M", CarText.priceShort(1_000_000))
        assertEquals("$1M", CarText.priceShort(999_600))
        assertEquals("$1.2M", CarText.priceShort(1_200_000))
        assertEquals("$1.3M", CarText.priceShort(1_250_000))
        assertEquals("$950", CarText.priceShort(950))
        assertEquals("No price", CarText.priceShort(null))
        assertEquals("No price", CarText.priceShort(0))
    }

    @Test
    fun markerLabelHasThreeCharactersAtMost() {
        assertEquals("625", CarText.markerLabel(listing(price = 625_000)))
        assertEquals("225", CarText.markerLabel(listing(price = 225_400)))
        assertEquals("1.2", CarText.markerLabel(listing(price = 1_200_000)))
        assertEquals("1M", CarText.markerLabel(listing(price = 1_000_000)))
        assertEquals("1M", CarText.markerLabel(listing(price = 999_600)))
        assertEquals("12M", CarText.markerLabel(listing(price = 12_400_000)))
        assertEquals("<1", CarText.markerLabel(listing(price = 400)))
        assertNull(CarText.markerLabel(listing(price = null)))
        for (price in listOf(1, 999, 1_000, 99_999, 999_499, 999_500, 9_949_999, 9_950_000, 99_999_999, Int.MAX_VALUE)) {
            val label = CarText.markerLabel(listing(price = price))!!
            assertTrue("$price gives $label", label.length in 1..3)
        }
        // A place and an event use the default marker of the host.
        assertNull(CarText.markerLabel(NearItem(kind = NearItem.KIND_PLACE, id = 1, lat = 0.0, lon = 0.0, distanceM = 1)))
    }

    @Test
    fun listingRowText() {
        assertEquals("$625k · 4 bd · 2.5 ba", CarText.rowTitle(listing()))
        assertEquals("$625k · 3 bd · 2 ba", CarText.rowTitle(listing(beds = 3, baths = 2.0)))
        assertEquals("$625k", CarText.rowTitle(listing(beds = null, baths = null)))
        assertEquals("No price · 4 bd · 2.5 ba", CarText.rowTitle(listing(price = null)))
        assertEquals("12 Oak St", CarText.rowText(listing()))
        assertEquals("12 Oak St · New", CarText.rowText(listing(isNew = true)))
        assertEquals("12 Oak St · Price change", CarText.rowText(listing(priceChanged = true)))
        assertEquals("12 Oak St · New", CarText.rowText(listing(isNew = true, priceChanged = true)))
        assertEquals("Sandy", CarText.rowText(listing(address = null)))
        assertEquals("", CarText.rowText(listing(address = " ", city = null)))
    }

    @Test
    fun placeAndEventRowText() {
        val place = NearItem(
            kind = NearItem.KIND_PLACE, id = 3, lat = 1.0, lon = 2.0, distanceM = 5,
            title = "Near Coffee", category = "coffee", address = "1 Main St", city = "Sandy",
        )
        assertEquals("Near Coffee", CarText.rowTitle(place))
        assertEquals("1 Main St", CarText.rowText(place))
        val event = NearItem(
            kind = NearItem.KIND_EVENT, id = 4, lat = 1.0, lon = 2.0, distanceM = 5,
            title = "Soon Show", venue = "Test Hall", startsAt = "2026-11-21T02:00:00+00:00",
        )
        assertEquals("Soon Show", CarText.rowTitle(event))
        assertEquals("Test Hall", CarText.rowText(event))
        assertEquals("Scout", CarText.rowTitle(event.copy(title = " ")))
    }

    @Test
    fun rowTextIsCut() {
        val long = listing(address = "A".repeat(300))
        assertTrue(CarText.rowText(long).length <= CarText.MAX_TEXT)
        val place = NearItem(kind = NearItem.KIND_PLACE, id = 3, lat = 1.0, lon = 2.0, distanceM = 5, title = "T".repeat(300))
        assertTrue(CarText.rowTitle(place).length <= CarText.MAX_TEXT)
    }

    @Test
    fun listingDetailRowsAreFourAtMost() {
        val rows = CarText.detailRows(listing(isNew = true))
        assertEquals(
            listOf(
                DetailRow(DetailLabel.PRICE, "$625,000"),
                DetailRow(DetailLabel.ADDRESS, "12 Oak St, Sandy"),
                DetailRow(DetailLabel.SIZE, "4 bd · 2.5 ba · 2,600 sq ft"),
                DetailRow(DetailLabel.STATUS, "Active · New"),
            ),
            rows,
        )
        val bare = CarText.detailRows(listing(price = null, beds = null, baths = null, sqft = null, address = null, city = null))
        assertEquals(listOf(DetailRow(DetailLabel.PRICE, "No price"), DetailRow(DetailLabel.STATUS, "Active")), bare)
        assertTrue(rows.size <= 4)
    }

    @Test
    fun eventDetailRows() {
        val event = NearItem(
            kind = NearItem.KIND_EVENT, id = 4, lat = 1.0, lon = 2.0, distanceM = 5, title = "Soon Show",
            venue = "Test Hall", category = "music", startsAt = "2026-11-21T02:00:00+00:00",
        )
        val rows = CarText.detailRows(event, java.util.TimeZone.getTimeZone("America/Denver"))
        assertEquals(DetailRow(DetailLabel.WHEN, "Fri, Nov 20, 7:00 PM"), rows[0])
        assertEquals(DetailRow(DetailLabel.WHERE, "Test Hall"), rows[1])
        assertEquals(DetailRow(DetailLabel.TYPE, "Music"), rows[2])
        val allDay = CarText.detailRows(event.copy(allDay = true), java.util.TimeZone.getTimeZone("America/Denver"))
        assertEquals(DetailRow(DetailLabel.WHEN, "Fri, Nov 20"), allDay[0])
        val badTime = CarText.detailRows(event.copy(startsAt = "soon"), java.util.TimeZone.getTimeZone("America/Denver"))
        assertEquals(DetailLabel.WHERE, badTime[0].label)
    }

    @Test
    fun navigationUriUsesThePoint() {
        assertEquals("geo:40.571000,-111.860000", CarText.navUri(listing()))
        // The decimal point does not depend on the phone language.
        val old = java.util.Locale.getDefault()
        java.util.Locale.setDefault(java.util.Locale.GERMANY)
        try {
            assertEquals("geo:40.571000,-111.860000", CarText.navUri(listing()))
            assertEquals("$1.2M", CarText.priceShort(1_200_000))
        } finally {
            java.util.Locale.setDefault(old)
        }
    }

    @Test
    fun deepLinkPath() {
        assertEquals("/l/7", CarText.deepLinkPath(listing()))
        assertEquals("/p/3", CarText.deepLinkPath(NearItem(kind = NearItem.KIND_PLACE, id = 3, lat = 0.0, lon = 0.0, distanceM = 0)))
        assertEquals("/e/4", CarText.deepLinkPath(NearItem(kind = NearItem.KIND_EVENT, id = 4, lat = 0.0, lon = 0.0, distanceM = 0)))
    }
}

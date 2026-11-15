package net.scoutguide.app.car

import java.text.ParseException
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone
import kotlin.math.roundToInt
import kotlin.math.roundToLong

/** Label of one row of the detail screen. The screen maps it to a string resource. */
enum class DetailLabel { PRICE, ADDRESS, SIZE, STATUS, PLACE, WHEN, WHERE, TYPE }

data class DetailRow(val label: DetailLabel, val value: String)

/**
 * Text of the car screens. This object uses no Android type, so plain JUnit tests can run it.
 *
 * Android Auto limits: a marker label has 3 characters at most, a list row has 2 text lines,
 * a pane has 4 rows. Numbers use the US format on each phone language.
 */
object CarText {
    const val MAX_TEXT = 80
    const val NO_PRICE = "No price"
    private const val SEP = " · "

    /** "$625k", "$1.2M" or "No price". */
    fun priceShort(price: Int?): String {
        if (price == null || price <= 0) return NO_PRICE
        if (price < 1000) return "$$price"
        val thousands = (price / 1000.0).roundToLong()
        if (thousands < 1000) return "$${thousands}k"
        val tenths = (price / 100_000.0).roundToLong()
        return if (tenths % 10 == 0L) "$${tenths / 10}M" else "$${tenths / 10}.${tenths % 10}M"
    }

    /** Marker label of a listing: the price in thousands ("625"), or in millions ("1.2", "12M"). */
    fun markerLabel(item: NearItem): String? {
        val price = item.price
        if (item.kind != NearItem.KIND_LISTING || price == null || price <= 0) return null
        val thousands = (price / 1000.0).roundToLong()
        if (thousands < 1) return "<1"
        if (thousands < 1000) return thousands.toString()
        val tenths = (price / 100_000.0).roundToLong()
        if (tenths < 100) return if (tenths % 10 == 0L) "${tenths / 10}M" else "${tenths / 10}.${tenths % 10}"
        val millions = (price / 1_000_000.0).roundToLong()
        return if (millions < 100) "${millions}M" else "99+"
    }

    fun rowTitle(item: NearItem): String {
        if (item.kind != NearItem.KIND_LISTING) return cut(item.title?.trim().orEmpty().ifEmpty { "Scout" })
        val parts = mutableListOf(priceShort(item.price))
        item.beds?.let { parts.add("$it bd") }
        item.baths?.let { parts.add("${number(it)} ba") }
        return cut(parts.joinToString(SEP))
    }

    /** Second line of a row. The screen puts the distance before this text. */
    fun rowText(item: NearItem): String {
        val base = when (item.kind) {
            NearItem.KIND_LISTING -> firstText(item.address, item.city)
            NearItem.KIND_EVENT -> firstText(item.venue, item.city)
            else -> firstText(item.address, item.city)
        }
        return cut(listOfNotNull(base.ifEmpty { null }, flag(item)).joinToString(SEP))
    }

    fun detailTitle(item: NearItem): String =
        if (item.kind == NearItem.KIND_LISTING) cut(firstText(item.address, item.city).ifEmpty { priceShort(item.price) })
        else rowTitle(item)

    /** Rows of the detail screen, 4 at most. */
    fun detailRows(item: NearItem, zone: TimeZone = TimeZone.getDefault()): List<DetailRow> {
        val rows = ArrayList<DetailRow>()
        fun add(label: DetailLabel, value: String?) {
            if (!value.isNullOrBlank()) rows.add(DetailRow(label, cut(value)))
        }
        when (item.kind) {
            NearItem.KIND_LISTING -> {
                val price = item.price
                add(DetailLabel.PRICE, if (price != null && price > 0) String.format(Locale.US, "$%,d", price) else NO_PRICE)
                add(DetailLabel.ADDRESS, join(", ", item.address, item.city))
                add(
                    DetailLabel.SIZE,
                    join(
                        SEP,
                        item.beds?.let { "$it bd" },
                        item.baths?.let { "${number(it)} ba" },
                        item.sqft?.let { String.format(Locale.US, "%,d sq ft", it) },
                    ),
                )
                add(DetailLabel.STATUS, join(SEP, label(item.status), flag(item)))
            }
            NearItem.KIND_EVENT -> {
                add(DetailLabel.WHEN, eventTime(item.startsAt, item.allDay, zone))
                add(DetailLabel.WHERE, item.venue)
                add(DetailLabel.TYPE, label(item.category))
            }
            else -> {
                add(DetailLabel.PLACE, item.title)
                add(DetailLabel.ADDRESS, join(", ", item.address, item.city))
                add(DetailLabel.TYPE, label(item.category))
                add(DetailLabel.STATUS, label(item.status?.takeIf { it != "unknown" }))
            }
        }
        return rows.take(4)
    }

    /** Target of the "Navigate" action: the point of the row. */
    fun navUri(item: NearItem): String = String.format(Locale.US, "geo:%.6f,%.6f", item.lat, item.lon)

    /** Path of the row in the Scout app (PLAN.md section 7.5). */
    fun deepLinkPath(item: NearItem): String = when (item.kind) {
        NearItem.KIND_LISTING -> "/l/${item.id}"
        NearItem.KIND_EVENT -> "/e/${item.id}"
        else -> "/p/${item.id}"
    }

    private fun flag(item: NearItem): String? = when {
        item.kind != NearItem.KIND_LISTING -> null
        item.isNew -> "New"
        item.priceChanged -> "Price change"
        else -> null
    }

    private fun number(value: Double): String =
        if (value == value.roundToInt().toDouble()) value.roundToInt().toString() else String.format(Locale.US, "%.1f", value)

    private fun label(key: String?): String? {
        val text = key?.replace('_', ' ')?.trim().orEmpty()
        return if (text.isEmpty()) null else text.substring(0, 1).uppercase(Locale.US) + text.substring(1)
    }

    private fun eventTime(iso: String?, allDay: Boolean, zone: TimeZone): String? {
        if (iso == null) return null
        // The server sends an ISO 8601 time. Remove the fraction of a second, if there is one.
        val plain = iso.replace(Regex("\\.\\d+"), "")
        val date = try {
            SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssXXX", Locale.US).apply { isLenient = false }.parse(plain)
        } catch (e: ParseException) {
            null
        } ?: return null
        val out = SimpleDateFormat(if (allDay) "EEE, MMM d" else "EEE, MMM d, h:mm a", Locale.US)
        out.timeZone = zone
        return out.format(date)
    }

    private fun firstText(vararg values: String?): String = values.firstOrNull { !it.isNullOrBlank() }?.trim().orEmpty()

    private fun join(separator: String, vararg values: String?): String? =
        values.filter { !it.isNullOrBlank() }.joinToString(separator) { it!!.trim() }.ifEmpty { null }

    private fun cut(text: String): String = if (text.length <= MAX_TEXT) text else text.take(MAX_TEXT - 1) + "…"
}

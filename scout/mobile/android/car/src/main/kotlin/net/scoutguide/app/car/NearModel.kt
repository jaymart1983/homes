package net.scoutguide.app.car

import org.json.JSONException
import org.json.JSONObject

/** Map layers of the car app. The key is the layer value of GET /api/near. */
enum class Layer(val key: String) {
    LISTINGS("listings"),
    EVENTS("events"),
    CAMPGROUNDS("campgrounds"),
    PLACES("places");

    companion object {
        fun fromKey(key: String?): Layer? = entries.firstOrNull { it.key == key }
    }
}

/** One row of GET /api/near. A field that the layer does not have is null or false. */
data class NearItem(
    val kind: String,
    val id: Long,
    val lat: Double,
    val lon: Double,
    val distanceM: Int,
    val title: String? = null,
    val address: String? = null,
    val city: String? = null,
    val price: Int? = null,
    val beds: Int? = null,
    val baths: Double? = null,
    val sqft: Int? = null,
    val status: String? = null,
    val category: String? = null,
    val venue: String? = null,
    val startsAt: String? = null,
    val allDay: Boolean = false,
    val isNew: Boolean = false,
    val priceChanged: Boolean = false,
    val alert: Boolean = false,
) {
    companion object {
        const val KIND_LISTING = "listing"
        const val KIND_PLACE = "place"
        const val KIND_EVENT = "event"
        val KINDS = setOf(KIND_LISTING, KIND_PLACE, KIND_EVENT)
    }
}

data class NearResult(val layer: Layer, val items: List<NearItem>)

/** The response body is not the contract of GET /api/near. */
class NearFormatException(message: String) : Exception(message)

/**
 * Reads the JSON body of GET /api/near.
 *
 * The parser reads each value with a type check. It drops a row that has no valid id, kind or point.
 * It keeps 12 rows at most and cuts each text to 200 characters. The server text is data only.
 */
object NearParser {
    const val MAX_ITEMS = 12
    const val MAX_FIELD = 200

    fun parse(text: String): NearResult {
        try {
            val root = JSONObject(text)
            val layer = Layer.fromKey(root.opt("layer") as? String)
                ?: throw NearFormatException("The layer value is not known.")
            val array = root.optJSONArray("items") ?: throw NearFormatException("The items list is missing.")
            val items = ArrayList<NearItem>()
            for (i in 0 until array.length()) {
                if (items.size >= MAX_ITEMS) break
                val row = array.opt(i) as? JSONObject ?: continue
                item(row)?.let { items.add(it) }
            }
            return NearResult(layer, items)
        } catch (e: JSONException) {
            throw NearFormatException("The body is not valid JSON.")
        }
    }

    private fun item(o: JSONObject): NearItem? {
        val kind = o.opt("kind") as? String
        val id = (o.opt("id") as? Number)?.toLong()
        val lat = (o.opt("lat") as? Number)?.toDouble()
        val lon = (o.opt("lon") as? Number)?.toDouble()
        if (kind !in NearItem.KINDS || id == null || id <= 0 || lat == null || lon == null) return null
        if (!(lat >= -90.0 && lat <= 90.0) || !(lon >= -180.0 && lon <= 180.0)) return null
        return NearItem(
            kind = kind!!,
            id = id,
            lat = lat,
            lon = lon,
            distanceM = ((o.opt("distance_m") as? Number)?.toInt() ?: 0).coerceAtLeast(0),
            title = text(o, "title"),
            address = text(o, "address"),
            city = text(o, "city"),
            price = positive(o, "price"),
            beds = positive(o, "beds"),
            baths = (o.opt("baths") as? Number)?.toDouble()?.takeIf { it > 0.0 && it < 100.0 },
            sqft = positive(o, "sqft"),
            status = text(o, "status"),
            category = text(o, "category"),
            venue = text(o, "venue"),
            startsAt = text(o, "starts_at"),
            allDay = o.opt("all_day") == true,
            isNew = o.opt("is_new") == true,
            priceChanged = o.opt("price_changed") == true,
            alert = o.opt("alert") == true,
        )
    }

    private fun text(o: JSONObject, key: String): String? =
        (o.opt(key) as? String)?.trim()?.take(MAX_FIELD)?.ifEmpty { null }

    private fun positive(o: JSONObject, key: String): Int? =
        (o.opt(key) as? Number)?.toLong()?.takeIf { it > 0 && it <= Int.MAX_VALUE }?.toInt()
}

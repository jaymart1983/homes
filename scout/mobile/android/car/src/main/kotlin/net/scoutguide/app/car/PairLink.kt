package net.scoutguide.app.car

import java.net.URI
import java.net.URISyntaxException

/**
 * Reads the car code (the near:read device token) from a text.
 *
 * Accepted forms:
 * - the plain code: sgd_ and 43 URL-safe characters
 * - the QR code link: https://app.scoutguide.net/car/pair#<code>
 * - the phone link: net.scoutguide.app.car://pair#<code>
 *
 * The code is only in the URL fragment. A fragment is not sent to a server.
 * Each other text gives null.
 */
object PairLink {
    const val APP_HOST = "app.scoutguide.net"
    const val PAIR_PATH = "/car/pair"
    const val PHONE_SCHEME = "net.scoutguide.app.car"
    const val PHONE_HOST = "pair"
    private const val MAX_INPUT = 300
    val TOKEN = Regex("sgd_[A-Za-z0-9_-]{43}")

    fun isToken(text: String?): Boolean = text != null && TOKEN.matches(text)

    fun tokenFrom(text: String?): String? {
        val value = text?.trim() ?: return null
        if (value.isEmpty() || value.length > MAX_INPUT) return null
        if (isToken(value)) return value
        val uri = try {
            URI(value)
        } catch (e: URISyntaxException) {
            return null
        }
        if (uri.isOpaque || uri.rawQuery != null || uri.rawUserInfo != null || uri.port != -1) return null
        val scheme = uri.scheme?.lowercase() ?: return null
        val host = uri.host?.lowercase() ?: return null
        val path = uri.rawPath ?: ""
        val known = (scheme == "https" && host == APP_HOST && path == PAIR_PATH) ||
            (scheme == PHONE_SCHEME && host == PHONE_HOST && path.isEmpty())
        if (!known) return null
        return uri.rawFragment?.takeIf { isToken(it) }
    }
}

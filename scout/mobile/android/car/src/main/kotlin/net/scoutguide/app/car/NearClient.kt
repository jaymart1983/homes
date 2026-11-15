package net.scoutguide.app.car

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.URI
import java.net.URISyntaxException
import java.net.URL
import java.util.Locale
import javax.net.ssl.HttpsURLConnection

data class HttpResult(val code: Int, val body: String, val retryAfterS: Int?)

/** Sends one GET request with a bearer token. A test uses a fake. */
fun interface Transport {
    @Throws(IOException::class)
    fun get(url: String, bearer: String): HttpResult
}

enum class Failure { NETWORK, SERVER, FORMAT }

sealed class NearOutcome {
    data class Ok(val result: NearResult) : NearOutcome()

    /** The server refused the token. The person must connect the car app again. */
    data object Unauthorized : NearOutcome()
    data class RateLimited(val retryAfterS: Int) : NearOutcome()
    data class Failed(val failure: Failure) : NearOutcome()
}

/**
 * Client of GET https://app.scoutguide.net/api/near. This is the only request of the car app.
 * The token goes in the Authorization header, never in the URL.
 */
class NearClient(private val transport: Transport) {

    fun fetch(token: String, lat: Double, lon: Double, layer: Layer, limit: Int = DEFAULT_LIMIT): NearOutcome {
        if (!PairLink.isToken(token)) return NearOutcome.Unauthorized
        if (!(lat >= -90.0 && lat <= 90.0) || !(lon >= -180.0 && lon <= 180.0)) return NearOutcome.Failed(Failure.FORMAT)
        val answer = try {
            transport.get(url(lat, lon, layer, limit), token)
        } catch (e: IOException) {
            return NearOutcome.Failed(Failure.NETWORK)
        }
        return when (answer.code) {
            200 -> try {
                NearOutcome.Ok(NearParser.parse(answer.body))
            } catch (e: NearFormatException) {
                NearOutcome.Failed(Failure.FORMAT)
            }
            401, 403 -> NearOutcome.Unauthorized
            429 -> NearOutcome.RateLimited((answer.retryAfterS ?: 60).coerceIn(1, 600))
            else -> NearOutcome.Failed(Failure.SERVER)
        }
    }

    companion object {
        const val ORIGIN = "https://app.scoutguide.net"
        const val PATH = "/api/near"
        const val DEFAULT_LIMIT = 6

        /** The request URL. 5 decimal places are about 1 m. */
        fun url(lat: Double, lon: Double, layer: Layer, limit: Int = DEFAULT_LIMIT): String = String.format(
            Locale.US, "%s%s?lat=%.5f&lon=%.5f&layer=%s&limit=%d", ORIGIN, PATH, lat, lon, layer.key, limit.coerceIn(1, 12),
        )
    }
}

/**
 * HTTPS transport. It connects only to https://app.scoutguide.net/api/near and follows no redirect.
 * Thus the token cannot go to another host or another path.
 */
class HttpsTransport(private val timeoutMs: Int = 10_000) : Transport {

    override fun get(url: String, bearer: String): HttpResult {
        val uri = try {
            URI(url)
        } catch (e: URISyntaxException) {
            throw IllegalArgumentException("The URL is not valid.")
        }
        val allowed = uri.scheme == "https" && uri.host == PairLink.APP_HOST && uri.port == -1 &&
            uri.rawUserInfo == null && uri.rawPath == NearClient.PATH && uri.rawFragment == null
        require(allowed) { "The car app sends requests only to ${NearClient.ORIGIN}${NearClient.PATH}." }
        val connection = URL(url).openConnection() as HttpsURLConnection
        try {
            connection.requestMethod = "GET"
            connection.instanceFollowRedirects = false
            connection.connectTimeout = timeoutMs
            connection.readTimeout = timeoutMs
            connection.useCaches = false
            connection.setRequestProperty("Authorization", "Bearer $bearer")
            connection.setRequestProperty("Accept", "application/json")
            val code = connection.responseCode
            val retryAfter = connection.getHeaderField("Retry-After")?.trim()?.toIntOrNull()
            val body = if (code == 200) readLimited(connection) else ""
            return HttpResult(code, body, retryAfter)
        } finally {
            connection.disconnect()
        }
    }

    private fun readLimited(connection: HttpsURLConnection): String {
        val out = ByteArrayOutputStream()
        connection.inputStream.use { input ->
            val buffer = ByteArray(8192)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                out.write(buffer, 0, n)
                if (out.size() > MAX_BODY_BYTES) throw IOException("The response is too large.")
            }
        }
        return out.toString(Charsets.UTF_8.name())
    }

    private companion object {
        const val MAX_BODY_BYTES = 256 * 1024
    }
}

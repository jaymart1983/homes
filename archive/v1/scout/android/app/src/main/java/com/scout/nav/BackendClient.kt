package com.scout.nav

import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

/**
 * Talks to the Scout backend over Tailscale. baseUrl is the backend's tailnet
 * address, e.g. "http://100.x.y.z:8000" (or a MagicDNS name).
 */
class BackendClient(
    private val baseUrl: String,
    private val http: OkHttpClient = OkHttpClient(),
) {
    private val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }
    private val JSON = "application/json".toMediaType()

    fun planMostHouses(req: MostHousesRequest): Itinerary {
        val body = json.encodeToString(MostHousesRequest.serializer(), req).toRequestBody(JSON)
        val request = Request.Builder().url("$baseUrl/route/most-houses").post(body).build()
        http.newCall(request).execute().use { resp: Response ->
            val text = resp.body?.string().orEmpty()
            check(resp.isSuccessful) { "most-houses failed: ${resp.code} $text" }
            return json.decodeFromString(Itinerary.serializer(), text)
        }
    }

    /** Report arrival at a stop; backend advances and returns the next AdvanceEvent. */
    fun reportArrived(itineraryId: String, stopId: String): AdvanceEvent {
        val payload = """{"itinerary_id":"$itineraryId","stop_id":"$stopId"}"""
            .toRequestBody(JSON)
        val request = Request.Builder().url("$baseUrl/relay/arrived").post(payload).build()
        http.newCall(request).execute().use { resp ->
            val text = resp.body?.string().orEmpty()
            check(resp.isSuccessful) { "relay/arrived failed: ${resp.code} $text" }
            return json.decodeFromString(AdvanceEvent.serializer(), text)
        }
    }

    /**
     * Live activity / advance stream. Emits AdvanceEvent whenever the backend
     * broadcasts one (alternative to ntfy; use whichever is live).
     */
    fun advanceEvents(): Flow<AdvanceEvent> = callbackFlow {
        val wsUrl = baseUrl.replaceFirst("http", "ws") + "/ws/activity"
        val req = Request.Builder().url(wsUrl).build()
        val ws: WebSocket = http.newWebSocket(req, object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                runCatching {
                    val obj = json.parseToJsonElement(text)
                    if (obj.toString().contains("\"advance\"")) {
                        trySend(json.decodeFromString(AdvanceEvent.serializer(), text))
                    }
                }
            }
        })
        awaitClose { ws.close(1000, null) }
    }
}

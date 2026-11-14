package com.scout.nav

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/**
 * Wire models mirroring the backend (FastAPI) JSON. Shared conceptually with the
 * Kotlin Multiplatform core; kept here for the Android scaffold.
 */

@Serializable
data class LatLng(val lat: Double, val lng: Double)

@Serializable
data class RouteFilters(
    @SerialName("min_beds") val minBeds: Int? = null,
    @SerialName("open_house_only") val openHouseOnly: Boolean = false,
    @SerialName("max_price") val maxPrice: Int? = null,
)

@Serializable
data class MostHousesRequest(
    val origin: LatLng,
    val destination: LatLng,
    val filters: RouteFilters = RouteFilters(),
    @SerialName("max_stops") val maxStops: Int? = null,
    @SerialName("corridor_m") val corridorM: Double? = null,
    val randomness: Double = 0.0,
    val mode: String = "relay", // "relay" (uncapped, leg-by-leg) | "handoff" (~9 cap)
)

@Serializable
data class RouteStop(
    val id: String,
    val seq: Int,
    val lat: Double,
    val lng: Double,
    val score: Double,
    @SerialName("detour_m") val detourM: Double,
    val address: String? = null,
    val price: Int? = null,
)

@Serializable
data class Itinerary(
    @SerialName("itinerary_id") val itineraryId: String? = null,
    val origin: LatLng,
    val destination: LatLng,
    val stops: List<RouteStop>,
    @SerialName("direct_m") val directM: Double,
    @SerialName("total_added_m") val totalAddedM: Double,
    val considered: Int,
    val mode: String,
)

/** Emitted by the backend (websocket + ntfy) when the relay should advance. */
@Serializable
data class AdvanceEvent(
    @SerialName("itinerary_id") val itineraryId: String,
    @SerialName("next_stop") val nextStop: RouteStop? = null,
    @SerialName("completed_ids") val completedIds: List<String> = emptyList(),
    @SerialName("final_destination") val finalDestination: LatLng,
    val message: String,
)

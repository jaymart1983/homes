package com.scout.nav

import android.content.Context

/**
 * The "step away from Google" seam. All app code talks to this interface; the
 * concrete provider (Google Nav SDK now, MapLibre+Valhalla later) is the only
 * thing that changes. Providers differ in styling/marker/nav-UI control, so this
 * targets the common needs and each adapter absorbs its own quirks.
 */
interface MapNavProvider {

    /** In-app turn-by-turn to a single destination (phone surface). */
    fun startInAppNavigation(context: Context, destination: LatLng, label: String? = null)

    /** Update the markers shown on the in-app map (house pins). */
    fun setMarkers(markers: List<RouteStop>)

    /** Stop in-app guidance. */
    fun stopInAppNavigation()

    /**
     * Per-leg in-CAR navigation always hands off to the OS maps app regardless
     * of provider (Android Auto / CarPlay can't render our custom nav surface
     * without a heavyweight NAV-category app). Kept here so callers have one
     * entry point.
     */
    fun handoffCarLeg(context: Context, destination: LatLng) =
        NavHandoff.navigateTo(context, destination.lat, destination.lng)

    val name: String
}

/**
 * Google Navigation SDK adapter (STUB).
 *
 * Wire-up steps (Android Studio):
 *   1. Add the Navigation SDK dependency + a Google Maps Platform API key with
 *      the Navigation SDK enabled (free tier: ~1,000 destination requests/month).
 *   2. Host a NavigationView / SupportNavigationFragment on the phone map pane.
 *   3. In startInAppNavigation(): build a Waypoint (Waypoint.builder().setLatLng)
 *      and call navigator.setDestination(...) then navigator.startGuidance().
 *   4. setMarkers(): drop custom markers on the embedded GoogleMap (house pins).
 *
 * The car leg always uses the handoff (default in the interface).
 */
class GoogleNavProvider : MapNavProvider {
    override val name = "google-nav-sdk"

    override fun startInAppNavigation(context: Context, destination: LatLng, label: String?) {
        // TODO: navigator.setDestination(Waypoint.builder()
        //         .setLatLng(destination.lat, destination.lng).setTitle(label ?: "").build())
        //       navigator.startGuidance()
        throw NotImplementedError("Wire up Google Navigation SDK; see class doc.")
    }

    override fun setMarkers(markers: List<RouteStop>) {
        // TODO: googleMap.clear(); markers.forEach { googleMap.addMarker(...) }
    }

    override fun stopInAppNavigation() {
        // TODO: navigator.stopGuidance(); navigator.clearDestinations()
    }
}

/**
 * Future MapLibre + self-hosted Valhalla adapter goes here (uncapped in-app
 * routing, no Google billing). Implements the same interface; nothing else in
 * the app changes when you switch.
 */
// class MapLibreValhallaProvider(private val valhallaBaseUrl: String) : MapNavProvider { ... }

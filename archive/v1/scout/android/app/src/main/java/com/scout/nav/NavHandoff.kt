package com.scout.nav

import android.content.Context
import android.content.Intent
import android.net.Uri

/**
 * Per-leg handoff to the Google Maps app. Each call navigates a SINGLE
 * destination; the leg-relay calls this repeatedly as the user advances.
 * This is what shows turn-by-turn on the Android Auto screen.
 *
 * Re-targeting note: firing a new navigation intent REPLACES the current Maps
 * route — there is no API to "stop" Maps, so launching a fresh leg supersedes
 * the previous one. That is exactly the desired "I picked a different house"
 * behaviour, and is allowed because it is triggered by a foreground tap.
 */
object NavHandoff {

    fun navigateTo(context: Context, lat: Double, lng: Double) {
        val uri = Uri.parse("google.navigation:q=$lat,$lng&mode=d")
        val intent = Intent(Intent.ACTION_VIEW, uri).apply {
            setPackage("com.google.android.apps.maps")
            // FLAG_ACTIVITY_NEW_TASK required when launched from a non-Activity context
            // (service / notification PendingIntent).
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        context.startActivity(intent)
    }

    fun navigateTo(context: Context, stop: RouteStop) = navigateTo(context, stop.lat, stop.lng)

    /** PendingIntent-friendly intent for use inside the advance notification action. */
    fun buildNavIntent(lat: Double, lng: Double): Intent =
        Intent(Intent.ACTION_VIEW, Uri.parse("google.navigation:q=$lat,$lng&mode=d")).apply {
            setPackage("com.google.android.apps.maps")
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
}

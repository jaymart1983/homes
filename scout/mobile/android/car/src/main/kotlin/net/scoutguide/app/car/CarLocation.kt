package net.scoutguide.app.car

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Build
import android.os.Bundle
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import androidx.core.content.ContextCompat

/**
 * Reads the phone position while Android Auto holds the car session.
 *
 * The car app has no foreground service and no background location permission.
 * The position stays in memory. The app sends it only to GET /api/near.
 */
class CarLocationSource(private val context: Context, private val onFix: (Double, Double) -> Unit) {
    private val manager = context.getSystemService(Context.LOCATION_SERVICE) as? LocationManager
    private var running = false

    private val listener = object : LocationListener {
        override fun onLocationChanged(location: Location) = onFix(location.latitude, location.longitude)

        // Android 10 and earlier call these functions. They have no default there.
        @Deprecated("Android calls this function on old versions only.")
        override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) = Unit
        override fun onProviderEnabled(provider: String) = Unit
        override fun onProviderDisabled(provider: String) = Unit
    }

    fun hasPermission(): Boolean = PERMISSIONS.any {
        ContextCompat.checkSelfPermission(context, it) == PackageManager.PERMISSION_GRANTED
    }

    @SuppressLint("MissingPermission")
    fun start() {
        val manager = manager ?: return
        if (running || !hasPermission()) return
        val providers = wanted().filter { it in manager.allProviders }
        try {
            for (provider in providers) {
                manager.getLastKnownLocation(provider)?.takeIf { isFresh(it) }?.let { onFix(it.latitude, it.longitude) }
                manager.requestLocationUpdates(provider, MIN_TIME_MS, MIN_DISTANCE_M, listener, Looper.getMainLooper())
            }
            running = providers.isNotEmpty()
        } catch (e: SecurityException) {
            Log.w(TAG, "The phone refused the location request.")
        } catch (e: IllegalArgumentException) {
            Log.w(TAG, "The phone has no location provider.")
        }
    }

    fun stop() {
        if (!running) return
        running = false
        try {
            manager?.removeUpdates(listener)
        } catch (e: SecurityException) {
            // The permission went away. Android removed the updates.
        }
    }

    private fun wanted(): List<String> =
        if (Build.VERSION.SDK_INT >= 31) listOf(LocationManager.FUSED_PROVIDER)
        else listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER)

    private fun isFresh(location: Location): Boolean =
        SystemClock.elapsedRealtimeNanos() - location.elapsedRealtimeNanos < MAX_LAST_AGE_NS

    companion object {
        val PERMISSIONS = listOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
        private const val MIN_TIME_MS = 5_000L
        private const val MIN_DISTANCE_M = 25f
        private const val MAX_LAST_AGE_NS = 120_000_000_000L
    }
}

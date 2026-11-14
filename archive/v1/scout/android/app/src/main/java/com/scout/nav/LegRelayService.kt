package com.scout.nav

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.content.pm.PackageManager
import android.location.Location
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.google.android.gms.location.FusedLocationProviderClient
import com.google.android.gms.location.LocationCallback
import com.google.android.gms.location.LocationRequest
import com.google.android.gms.location.LocationResult
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * Foreground service that drives the leg-relay while you navigate.
 *
 * Flow:
 *   - You start an itinerary (from the app UI) -> service holds the ordered stops.
 *   - It tracks GPS; when you get within ARRIVAL_RADIUS_M of the current stop, it
 *     reports arrival to the backend, receives the next AdvanceEvent, and posts
 *     the Android Auto advance notification (CarAdvanceNotifier).
 *   - Tapping "Navigate" on that notification fires the next-leg Maps handoff.
 *
 * Requires a foreground service + "Allow all the time" location so it keeps
 * detecting arrival while Google Maps is the foreground/car app.
 */
class LegRelayService : Service() {

    companion object {
        const val EXTRA_ITINERARY_ID = "itinerary_id"
        const val EXTRA_BASE_URL = "base_url"
        private const val FGS_CHANNEL = "scout_relay_fgs"
        private const val FGS_ID = 7
        private const val ARRIVAL_RADIUS_M = 120f   // tune per GPS noise / parking
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private lateinit var fused: FusedLocationProviderClient
    private lateinit var backend: BackendClient

    private var itinerary: Itinerary? = null
    private var currentStop: RouteStop? = null
    private val completed = mutableSetOf<String>()
    private var advancing = false

    private val locationCallback = object : LocationCallback() {
        override fun onLocationResult(result: LocationResult) {
            val loc = result.lastLocation ?: return
            onLocation(loc)
        }
    }

    override fun onCreate() {
        super.onCreate()
        fused = LocationServices.getFusedLocationProviderClient(this)
        CarAdvanceNotifier.ensureChannel(this)
        startInForeground()
        requestLocationUpdates()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val baseUrl = intent?.getStringExtra(EXTRA_BASE_URL) ?: return START_STICKY
        val itineraryId = intent.getStringExtra(EXTRA_ITINERARY_ID)
        backend = BackendClient(baseUrl)
        // In a fuller build the itinerary is fetched/restored by id; here it is
        // handed in via a shared holder when the user starts a route.
        itinerary = RelayHolder.itinerary
        currentStop = itinerary?.stops?.firstOrNull()
        currentStop?.let { NavHandoff.navigateTo(this, it) } // start first leg
        return START_STICKY
    }

    private fun onLocation(loc: Location) {
        val stop = currentStop ?: return
        if (advancing) return
        val results = FloatArray(1)
        Location.distanceBetween(loc.latitude, loc.longitude, stop.lat, stop.lng, results)
        if (results[0] <= ARRIVAL_RADIUS_M) advanceTo(stop)
    }

    private fun advanceTo(arrived: RouteStop) {
        val it = itinerary ?: return
        advancing = true
        scope.launch {
            runCatching {
                val event = backend.reportArrived(it.itineraryId.orEmpty(), arrived.id)
                completed.add(arrived.id)
                // Surface the basic Android Auto advance notification.
                CarAdvanceNotifier.showAdvance(this@LegRelayService, event)
                currentStop = event.nextStop
            }
            advancing = false
        }
    }

    private fun requestLocationUpdates() {
        val fine = ContextCompat.checkSelfPermission(
            this, Manifest.permission.ACCESS_FINE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED
        if (!fine) return // UI must request location (incl. background) before starting
        val request = LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, 4000L)
            .setMinUpdateDistanceMeters(15f)
            .build()
        fused.requestLocationUpdates(request, locationCallback, mainLooper)
    }

    private fun startInForeground() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            getSystemService(NotificationManager::class.java).createNotificationChannel(
                NotificationChannel(FGS_CHANNEL, "Route relay",
                    NotificationManager.IMPORTANCE_LOW)
            )
        }
        val notif: Notification = NotificationCompat.Builder(this, FGS_CHANNEL)
            .setSmallIcon(android.R.drawable.ic_menu_mylocation)
            .setContentTitle("Scout route active")
            .setContentText("Watching for your next stop…")
            .setOngoing(true)
            .build()
        startForeground(FGS_ID, notif)
    }

    override fun onDestroy() {
        fused.removeLocationUpdates(locationCallback)
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}

/** Minimal shared holder so the UI can hand the planned itinerary to the service. */
object RelayHolder {
    @Volatile var itinerary: Itinerary? = null
}

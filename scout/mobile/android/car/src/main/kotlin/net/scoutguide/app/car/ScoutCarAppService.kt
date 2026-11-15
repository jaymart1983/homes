package net.scoutguide.app.car

import android.content.Intent
import android.content.pm.ApplicationInfo
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import androidx.car.app.CarAppService
import androidx.car.app.Screen
import androidx.car.app.ScreenManager
import androidx.car.app.Session
import androidx.car.app.constraints.ConstraintManager
import androidx.car.app.validation.HostValidator
import androidx.car.app.versioning.CarAppApiLevels
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.LifecycleOwner
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * Entry point of the Scout car app (AA-01). Android Auto binds this service.
 * Category: point of interest. Template: PlaceListMapTemplate. The host draws the map.
 */
class ScoutCarAppService : CarAppService() {

    override fun createHostValidator(): HostValidator {
        // A debug build accepts each host, so that the Desktop Head Unit works with a debug phone app.
        // A release build accepts only the hosts of the library list (Android Auto and Android Automotive).
        val debuggable = applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0
        return if (debuggable) {
            HostValidator.ALLOW_ALL_HOSTS_VALIDATOR
        } else {
            HostValidator.Builder(applicationContext)
                .addAllowedHosts(androidx.car.app.R.array.hosts_allowlist_sample)
                .build()
        }
    }

    override fun onCreateSession(): Session = ScoutSession()
}

/** One Android Auto session. It owns the controller, the position source and the request thread. */
class ScoutSession : Session() {
    private var controller: CarController? = null
    private var location: CarLocationSource? = null
    private var worker: ExecutorService? = null

    override fun onCreateScreen(intent: Intent): Screen {
        val context = carContext
        val handler = Handler(Looper.getMainLooper())
        val notifier = CarNotifier(context)
        val prefs = CarPrefs(context)
        val thread = Executors.newSingleThreadExecutor()
        val made = CarController(
            tokens = KeystoreTokenStore.of(context),
            client = NearClient(HttpsTransport()),
            memory = prefs,
            clock = { SystemClock.elapsedRealtime() },
            background = thread,
            main = { handler.post(it) },
            retry = HandlerRetryTimer(handler),
            onAlert = { notifier.alert(it) },
        )
        made.appDrivenRefresh = hostTest(prefs)
        val source = CarLocationSource(context) { lat, lon -> made.onLocation(lat, lon) }
        controller = made
        location = source
        worker = thread

        lifecycle.addObserver(object : DefaultLifecycleObserver {
            override fun onStart(owner: LifecycleOwner) {
                // The person can change the code or the permission on the phone. Read both again.
                made.start(source.hasPermission())
                source.start()
            }

            override fun onDestroy(owner: LifecycleOwner) {
                // The position updates run from the first start to the end of the session.
                // Thus an alert can come while a navigation app is on the car screen.
                source.stop()
                made.close()
                thread.shutdownNow()
            }
        })

        val nearby = NearbyScreen(context, made, notifier, source)
        val item = CarNotifier.itemFrom(intent) ?: return nearby
        context.getCarService(ScreenManager::class.java).push(nearby)
        return DetailScreen(context, item, notifier)
    }

    override fun onNewIntent(intent: Intent) {
        // A tap on a car alert. Open the detail screen above the list.
        val item = CarNotifier.itemFrom(intent) ?: return
        val manager = carContext.getCarService(ScreenManager::class.java)
        manager.popToRoot()
        manager.push(DetailScreen(carContext, item, CarNotifier(carContext)))
        controller?.onUserRefresh()
    }

    /**
     * Ask the host if it permits list updates that the app starts (row AA-01).
     * Write the result to the log and to the phone storage. The setup screen shows it.
     */
    private fun hostTest(prefs: CarPrefs): Boolean {
        val level = carContext.carAppApiLevel
        val appDriven = level >= CarAppApiLevels.LEVEL_6 &&
            carContext.getCarService(ConstraintManager::class.java).isAppDrivenRefreshEnabled
        val host = carContext.hostInfo?.packageName ?: "unknown host"
        val day = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(Date())
        val record = "isAppDrivenRefreshEnabled=$appDriven, Car API level $level, host $host, $day"
        Log.i(TAG, "Host test: $record")
        prefs.hostRecord = record
        return appDriven
    }
}

/** RetryTimer on the main thread. */
class HandlerRetryTimer(private val handler: Handler) : RetryTimer {
    private var waiting: Runnable? = null

    override fun set(delayMs: Long, task: Runnable) {
        cancel()
        waiting = task
        handler.postDelayed(task, delayMs)
    }

    override fun cancel() {
        waiting?.let { handler.removeCallbacks(it) }
        waiting = null
    }
}

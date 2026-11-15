package net.scoutguide.app.car

import java.util.concurrent.Executor

/** Where the car app keeps the car code. The real store encrypts it (KeystoreTokenStore). */
interface TokenSource {
    fun get(): String?
    fun put(token: String): Boolean
    fun clear()
}

/** Small values that stay after a restart: the layer and the listings that had an alert. */
interface CarMemory {
    var layerKey: String?
    var alertedIds: String?
}

/**
 * One timer for the retry after a failed request. Only one task waits at a time.
 * The real timer posts to the main thread (HandlerRetryTimer). Tests use a fake.
 */
interface RetryTimer {
    /** Run the task on the main thread after the delay. Replace a task that waits. */
    fun set(delayMs: Long, task: Runnable)

    /** Drop the task that waits. */
    fun cancel()
}

sealed class ScreenState {
    /** The phone has no car code. */
    data object NoToken : ScreenState()

    /** The server refused the car code. */
    data object TokenRefused : ScreenState()

    /** The app has no location permission. */
    data object NoLocation : ScreenState()
    data object Loading : ScreenState()
    data class Ready(val items: List<NearItem>) : ScreenState()
    data class Error(val failure: Failure) : ScreenState()
}

/**
 * State of the car app for one Android Auto session. Call each function on the main thread.
 *
 * - A position starts GET /api/near only when MoveGate permits it (one request for each 200 m).
 * - ListUpdatePolicy decides if a new list goes to the screen or waits for the refresh button.
 * - AlertLimiter picks one alert each 60 seconds at most.
 * - A failed request starts a timer. The timer sends the request again at the end of the wait time,
 *   because a parked car gets no new position.
 * - The controller does not store the position and does not write it to a log.
 */
class CarController(
    private val tokens: TokenSource,
    private val client: NearClient,
    private val memory: CarMemory,
    private val clock: () -> Long,
    private val background: Executor,
    private val main: Executor,
    private val retry: RetryTimer,
    private val onAlert: (NearItem) -> Unit,
) {
    private val gate = MoveGate()
    private val alerts = AlertLimiter().also { it.restore(memory.alertedIds) }
    private var fix: Pair<Double, Double>? = null
    private var pending: List<NearItem>? = null
    private var closed = false

    /** Result of ConstraintManager.isAppDrivenRefreshEnabled() for the host of this session. */
    var appDrivenRefresh: Boolean = false

    /** The screen sets this. The controller calls it when the template must change. */
    var onChange: (() -> Unit)? = null

    var layer: Layer = Layer.fromKey(memory.layerKey) ?: Layer.LISTINGS
        private set

    var state: ScreenState = ScreenState.Loading
        private set

    var hasLocationPermission: Boolean = true
        private set

    /** True when a newer list waits for the refresh button. */
    val hasPendingList: Boolean get() = pending != null

    /** Set the first state. Call it when the session starts and when the permission or the code changed. */
    fun start(locationPermission: Boolean) {
        hasLocationPermission = locationPermission
        val next = when {
            tokens.get() == null -> ScreenState.NoToken
            !locationPermission -> ScreenState.NoLocation
            state is ScreenState.Ready -> state
            else -> ScreenState.Loading
        }
        if (next != state) {
            if (next !is ScreenState.Ready) pending = null
            gate.reset()
            retry.cancel()
            show(next)
        }
        request(force = true, userAsked = true)
    }

    fun onLocation(lat: Double, lon: Double) {
        fix = lat to lon
        request(force = false)
    }

    /** The person tapped the refresh button of the host, or opened the app from an alert. */
    fun onUserRefresh() {
        pending?.let {
            pending = null
            show(ScreenState.Ready(it))
        }
        request(force = true, userAsked = true)
    }

    fun selectLayer(next: Layer) {
        if (next == layer) return
        layer = next
        memory.layerKey = next.key
        pending = null
        gate.reset()
        retry.cancel()
        if (state is ScreenState.Ready || state is ScreenState.Error) show(ScreenState.Loading)
        request(force = true, userAsked = true)
    }

    fun close() {
        closed = true
        onChange = null
        retry.cancel()
    }

    /**
     * force: use the short time gap of the gate and ignore the 200 m rule.
     * userAsked: a person action started the request, so the new list can go to the screen on each host.
     */
    private fun request(force: Boolean, userAsked: Boolean = false) {
        if (closed || state is ScreenState.NoToken || state is ScreenState.NoLocation) return
        val token = tokens.get()
        if (token == null) {
            show(ScreenState.NoToken)
            return
        }
        val (lat, lon) = fix ?: return
        val now = clock()
        if (!gate.shouldFetch(lat, lon, now, force)) return
        gate.started(now)
        // This request replaces the retry that waits.
        retry.cancel()
        val asked = layer
        background.execute {
            val outcome = client.fetch(token, lat, lon, asked)
            main.execute { handle(outcome, asked, lat, lon, userAsked) }
        }
    }

    private fun handle(outcome: NearOutcome, asked: Layer, lat: Double, lon: Double, userAsked: Boolean) {
        if (closed) return
        val now = clock()
        // The person changed the layer during the request. Drop this answer.
        // selectLayer started the request for the new layer. The gate holds the state of that request.
        if (asked != layer) return
        when (outcome) {
            is NearOutcome.Ok -> {
                gate.fetched(lat, lon, now)
                val items = outcome.result.items
                ItemCache.put(items)
                val current = state
                val update = ListUpdatePolicy.decide(
                    appDrivenRefresh = appDrivenRefresh,
                    // The Error state shows a text and no list. The first good answer must replace it.
                    listOnScreen = current is ScreenState.Ready,
                    userAsked = userAsked,
                    sameShape = current is ScreenState.Ready && ListUpdatePolicy.sameShape(current.items, items),
                )
                if (update == ListUpdate.SHOW) {
                    pending = null
                    show(ScreenState.Ready(items))
                } else {
                    pending = items
                }
                alerts.pick(items, now)?.let {
                    memory.alertedIds = alerts.export()
                    onAlert(it)
                }
            }
            NearOutcome.Unauthorized -> {
                // Keep the code. A network device can also answer 403. Try again after 5 minutes.
                backoff(now, 5 * 60_000L)
                pending = null
                show(ScreenState.TokenRefused)
            }
            is NearOutcome.RateLimited -> {
                backoff(now, outcome.retryAfterS * 1000L)
                if (state is ScreenState.Loading) show(ScreenState.Error(Failure.SERVER))
            }
            is NearOutcome.Failed -> {
                backoff(now, 15_000L)
                // Keep a list that is on the screen. An old list is better than an error text.
                if (state is ScreenState.Loading) show(ScreenState.Error(outcome.failure))
            }
        }
    }

    /** Send no request during the wait time. Then send one, also when no new position arrives. */
    private fun backoff(now: Long, waitMs: Long) {
        gate.backoff(now + waitMs)
        retry.set(waitMs) {
            // The timer is not a person. A new list obeys ListUpdatePolicy.
            if (!closed) request(force = true)
        }
    }

    private fun show(next: ScreenState) {
        if (next == state) return
        state = next
        onChange?.invoke()
    }
}

/** The last rows of each layer, so that an alert tap can open the detail screen with no request. */
object ItemCache {
    private const val MAX = 60
    private val items = LinkedHashMap<String, NearItem>()

    @Synchronized
    fun put(rows: List<NearItem>) {
        for (row in rows) {
            val key = key(row.kind, row.id)
            items.remove(key)
            items[key] = row
        }
        while (items.size > MAX) items.remove(items.keys.first())
    }

    @Synchronized
    fun find(kind: String, id: Long): NearItem? = items[key(kind, id)]

    @Synchronized
    fun clear() = items.clear()

    private fun key(kind: String, id: Long) = "$kind:$id"
}

package com.scout.nav

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.net.Uri
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

/**
 * NATIVE IN-APP PUSH.
 *
 * Replaces the third-party ntfy app: the Scout app itself maintains a live
 * WebSocket to the backend's activity hub and raises notifications. No FCM.
 *
 * Behaviour:
 *  - Reads the backend base URL from the SAME SharedPreferences MainActivity
 *    uses (name "scout_prefs", key "base_url").
 *  - Opens a WebSocket to <base http->ws>/ws/activity (OkHttp).
 *  - On each (re)connect, HTTP GETs /notifications?since_id=<last_notif_id> to
 *    replay anything missed while disconnected.
 *  - "alert" messages raise a HIGH-importance notification on `scout_alerts`.
 *    For category=="captcha" the tap opens data.novnc_url in a browser; for
 *    other categories the tap opens MainActivity.
 *  - "hello" and "advance" are ignored (advance is handled by the leg-relay's
 *    CarAdvanceNotifier; we must not duplicate it).
 *  - Reconnects automatically with capped exponential backoff.
 *  - Runs as a foreground service with a low-importance ongoing notification.
 *
 * Everything is wrapped defensively; this service must never crash the app.
 */
class PushService : Service() {

    companion object {
        private const val TAG = "PushService"

        // Mirror MainActivity's SharedPreferences exactly.
        private const val PREFS = "scout_prefs"
        private const val KEY_BASE_URL = "base_url"
        private const val DEFAULT_BASE_URL = "http://unraid.falcon-neon.ts.net:8000"
        private const val KEY_LAST_NOTIF_ID = "last_notif_id"

        private const val FGS_CHANNEL = "scout_push_fgs"
        // v1.3: bumped from "scout_alerts" -> "scout_alerts_v2" so a FRESH channel is
        // created at IMPORTANCE_HIGH. Channel importance is sticky once created, so the
        // old low-importance channel (if it ever got created low) can't be repaired in
        // place — only a new channel id gets the correct importance + sound + vibration.
        const val ALERTS_CHANNEL = "scout_alerts_v2"
        private const val FGS_ID = 9

        // Unique notification ids for alerts, well clear of FGS_ID so we never
        // overwrite the ongoing foreground notification.
        private val alertSeq = AtomicInteger(1000)

        private const val BACKOFF_MIN_MS = 2_000L
        private const val BACKOFF_MAX_MS = 60_000L

        fun start(context: Context) {
            try {
                val svc = Intent(context, PushService::class.java)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    context.startForegroundService(svc)
                } else {
                    context.startService(svc)
                }
            } catch (t: Throwable) {
                Log.e(TAG, "start() failed", t)
            }
        }

        /**
         * Create (idempotently) the alerts + FGS channels. Safe to call from anywhere
         * with any Context. Channel importance is sticky after first creation.
         */
        fun ensureChannels(context: Context) {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
            val nm = context.getSystemService(NotificationManager::class.java) ?: return
            nm.createNotificationChannel(
                NotificationChannel(
                    FGS_CHANNEL, "Scout connection",
                    NotificationManager.IMPORTANCE_LOW,
                ).apply { description = "Keeps Scout connected for push notifications" }
            )
            nm.createNotificationChannel(
                NotificationChannel(
                    ALERTS_CHANNEL, "Scout alerts",
                    NotificationManager.IMPORTANCE_HIGH,
                ).apply {
                    description = "Campground, listing, captcha and system alerts"
                    enableVibration(true)
                    enableLights(true)
                    // Default notification sound at high importance (heads-up + sound).
                    setSound(
                        android.media.RingtoneManager.getDefaultUri(
                            android.media.RingtoneManager.TYPE_NOTIFICATION
                        ),
                        Notification.AUDIO_ATTRIBUTES_DEFAULT,
                    )
                }
            )
        }

        /**
         * THE single notification posting code path used by both real alerts and the
         * Settings "Send test notification" button. Posts a HIGH-importance alert on
         * the alerts channel with a guaranteed-valid stock small icon and a UNIQUE id.
         * Logs (never swallows) any failure; never throws.
         *
         * @return the notification id used, or -1 on failure.
         */
        fun postNotification(
            context: Context,
            title: String,
            message: String,
            tap: PendingIntent? = null,
            id: Int? = null,
        ): Int {
            return try {
                ensureChannels(context)
                val builder = NotificationCompat.Builder(context, ALERTS_CHANNEL)
                    // Stock system drawable: ALWAYS exists, valid as a status-bar small
                    // icon. A missing/0 resource or a mipmap/adaptive icon can make
                    // notify() throw IllegalArgumentException on some OEMs.
                    .setSmallIcon(android.R.drawable.ic_dialog_info)
                    .setContentTitle(title.ifEmpty { "Scout" })
                    .setContentText(message)
                    .setStyle(NotificationCompat.BigTextStyle().bigText(message))
                    .setPriority(NotificationCompat.PRIORITY_HIGH)
                    .setDefaults(NotificationCompat.DEFAULT_ALL)
                    .setCategory(NotificationCompat.CATEGORY_MESSAGE)
                    .setAutoCancel(true)
                if (tap != null) builder.setContentIntent(tap)

                // Unique id per notification so alerts stack and NEVER collide with the
                // ongoing foreground notification (FGS_ID).
                val notifId = id?.takeIf { it > 0 }?.let { 1000 + it } ?: alertSeq.incrementAndGet()
                NotificationManagerCompat.from(context).notify(notifId, builder.build())
                Log.i(TAG, "posted notification id=$notifId title='$title'")
                notifId
            } catch (t: Throwable) {
                // Real failures get logged instead of vanishing.
                Log.e(TAG, "postNotification failed title='$title'", t)
                -1
            }
        }
    }

    private lateinit var prefs: SharedPreferences

    private val http: OkHttpClient = OkHttpClient.Builder()
        .pingInterval(30, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    private var webSocket: WebSocket? = null
    private val started = AtomicBoolean(false)
    private var closed = false
    private var backoff = BACKOFF_MIN_MS
    private val mainHandler = android.os.Handler(android.os.Looper.getMainLooper())

    private fun baseUrl(): String =
        prefs.getString(KEY_BASE_URL, DEFAULT_BASE_URL)?.trim()?.trimEnd('/')
            ?.ifEmpty { DEFAULT_BASE_URL } ?: DEFAULT_BASE_URL

    private fun lastNotifId(): Int = prefs.getInt(KEY_LAST_NOTIF_ID, 0)

    /**
     * Best-effort self-report to the backend's POST /push-debug {event, detail}.
     * Used to diagnose, server-side, whether THIS background service connects and
     * receives messages (distinct from the WebView's own socket). Swallows ALL
     * failures and runs off the calling thread so it never blocks the socket.
     */
    private fun reportDebug(event: String, detail: String) {
        Thread {
            runCatching {
                val url = baseUrl() + "/push-debug"
                val payload = JSONObject()
                    .put("event", event)
                    .put("detail", detail)
                    .toString()
                val body = okhttp3.RequestBody.create(
                    "application/json; charset=utf-8".toMediaTypeOrNull(), payload
                )
                val req = Request.Builder().url(url).post(body).build()
                http.newCall(req).execute().use { /* ignore response */ }
            }
        }.start()
    }

    private fun bumpLastNotifId(id: Int) {
        if (id > lastNotifId()) prefs.edit().putInt(KEY_LAST_NOTIF_ID, id).apply()
    }

    override fun onCreate() {
        super.onCreate()
        prefs = getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        ensureChannels(this)
        startInForeground()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (started.compareAndSet(false, true)) {
            connect()
        }
        return START_STICKY
    }

    // ---- WebSocket lifecycle ----

    // The ws url of the most recent connect attempt, for self-reporting on open.
    @Volatile private var lastWsUrl: String = ""

    private fun connect() {
        if (closed) return
        // base.replaceFirst("http","ws") turns http->ws AND https->wss (since
        // "https" begins with "http", only the leading "http" is replaced, leaving
        // "wss://host:8443/ws/activity"). Correct for the https://host:8443 case.
        val wsUrl = try {
            baseUrl().replaceFirst("http", "ws") + "/ws/activity"
        } catch (_: Throwable) { return }
        lastWsUrl = wsUrl

        val req = try {
            Request.Builder().url(wsUrl).build()
        } catch (_: Throwable) { scheduleReconnect(); return }

        try {
            webSocket = http.newWebSocket(req, listener)
        } catch (_: Throwable) {
            scheduleReconnect()
        }
    }

    private val listener = object : WebSocketListener() {
        override fun onOpen(ws: WebSocket, response: Response) {
            backoff = BACKOFF_MIN_MS
            reportDebug("ws_open", lastWsUrl)
            // Replay anything missed while we were disconnected.
            Thread { runCatching { replayMissed() } }.start()
        }

        override fun onMessage(ws: WebSocket, text: String) {
            runCatching {
                val type = runCatching { JSONObject(text).optString("type") }.getOrDefault("")
                val detail = runCatching {
                    val o = JSONObject(text)
                    val t = o.optString("type")
                    if (t == "alert") "alert category=" + o.optString("category", "system") else t
                }.getOrDefault(type.ifEmpty { "?" })
                reportDebug("ws_msg", detail)
            }
            runCatching { handleMessage(text) }
        }

        override fun onClosing(ws: WebSocket, code: Int, reason: String) {
            reportDebug("ws_close", "onClosing code=$code reason=$reason")
            runCatching { ws.close(1000, null) }
        }

        override fun onClosed(ws: WebSocket, code: Int, reason: String) {
            reportDebug("ws_close", "onClosed code=$code reason=$reason")
            if (!closed) scheduleReconnect()
        }

        override fun onFailure(ws: WebSocket, t: Throwable, response: Response?) {
            reportDebug("ws_close", "onFailure " + (t.message ?: t.toString()))
            if (!closed) scheduleReconnect()
        }
    }

    private fun scheduleReconnect() {
        if (closed) return
        val delay = backoff
        backoff = (backoff * 2).coerceAtMost(BACKOFF_MAX_MS)
        mainHandler.postDelayed({ if (!closed) connect() }, delay)
    }

    // ---- Message handling ----

    private fun handleMessage(text: String) {
        val obj = JSONObject(text)
        when (obj.optString("type")) {
            "alert" -> postAlert(obj)
            // "hello" and "advance" are intentionally ignored.
            else -> { /* ignore */ }
        }
    }

    /** Raise a notification for an alert object and track the max id seen. */
    private fun postAlert(obj: JSONObject) {
        val id = obj.optInt("id", 0)
        val category = obj.optString("category", "system")
        val title = obj.optString("title").ifEmpty { "Scout" }
        val message = obj.optString("message")
        val data = obj.optJSONObject("data")

        // data.link is a hash-route string for routable categories (e.g.
        // "tab=listings&q=Meridian%2C%20ID" or "modal=campground:232041"). When
        // present, tapping deep-links MainActivity's WebView to <baseUrl>/ui/#<link>.
        val link = data?.optString("link").orEmpty()

        val tap: PendingIntent = if (category == "captcha") {
            val novnc = data?.optString("novnc_url").orEmpty()
            if (novnc.isNotEmpty()) browserPending(novnc, id) else mainActivityPending(id)
        } else if (link.isNotEmpty()) {
            mainActivityPending(id, link)
        } else {
            mainActivityPending(id)
        }

        // Single shared posting path (also used by the Settings test button).
        try {
            val notifId = postNotification(
                context = this,
                title = title,
                message = message,
                tap = tap,
                id = if (id != 0) id else null,
            )
            if (notifId > 0) {
                reportDebug("posted", "id=$notifId title=$title")
            } else {
                reportDebug("post_error", "postNotification returned -1 title=$title")
            }
        } catch (t: Throwable) {
            reportDebug("post_error", t.message ?: t.toString())
        }
        bumpLastNotifId(id)
    }

    /** GET /notifications?since_id=<last> and post any missed alerts. */
    private fun replayMissed() {
        val since = lastNotifId()
        val url = baseUrl() + "/notifications?since_id=" + since
        val req = Request.Builder().url(url).get().build()
        http.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) return
            val body = resp.body?.string().orEmpty()
            if (body.isBlank()) return
            // Backend may return a bare array or an object wrapping one.
            val arr: JSONArray = when {
                body.trimStart().startsWith("[") -> JSONArray(body)
                else -> {
                    val o = JSONObject(body)
                    o.optJSONArray("notifications")
                        ?: o.optJSONArray("alerts")
                        ?: o.optJSONArray("items")
                        ?: JSONArray()
                }
            }
            for (i in 0 until arr.length()) {
                val item = arr.optJSONObject(i) ?: continue
                // Normalise to an "alert" shape; replayed items may omit "type".
                if (item.optString("type", "alert") == "advance") continue
                runCatching { postAlert(item) }
            }
        }
    }

    // ---- PendingIntents ----

    /**
     * PendingIntent that opens MainActivity. When [deeplink] is non-null the link
     * (a hash-route string like "tab=listings&q=...") is attached as the "deeplink"
     * extra; MainActivity then loads <baseUrl>/ui/#<deeplink>.
     *
     * SINGLE_TOP|CLEAR_TOP routes the tap into the existing MainActivity (delivering
     * onNewIntent in the warm case) rather than spawning a new instance. A UNIQUE
     * requestCode per notification combined with FLAG_UPDATE_CURRENT guarantees the
     * extras are NOT collapsed/shared across simultaneously-pending notifications.
     */
    private fun mainActivityPending(reqCode: Int, deeplink: String? = null): PendingIntent {
        val intent = Intent().setClassName(this, "com.scout.app.MainActivity")
            .addFlags(
                Intent.FLAG_ACTIVITY_NEW_TASK or
                    Intent.FLAG_ACTIVITY_CLEAR_TOP or
                    Intent.FLAG_ACTIVITY_SINGLE_TOP,
            )
        if (!deeplink.isNullOrEmpty()) intent.putExtra("deeplink", deeplink)
        // When reqCode is 0 (e.g. the ongoing FGS intent or alerts with no backend
        // id) but we still need distinct extras, fall back to a fresh sequence value.
        val code = if (deeplink.isNullOrEmpty() || reqCode != 0) reqCode
                   else alertSeq.incrementAndGet()
        return PendingIntent.getActivity(
            this, code, intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
    }

    private fun browserPending(url: String, reqCode: Int): PendingIntent {
        val intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        return PendingIntent.getActivity(
            this, reqCode, intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
    }

    // ---- Channels + foreground ----

    private fun startInForeground() {
        val notif: Notification = NotificationCompat.Builder(this, FGS_CHANNEL)
            .setSmallIcon(android.R.drawable.stat_notify_sync)
            .setContentTitle("Scout connected")
            .setContentText("Listening for alerts")
            .setOngoing(true)
            .setContentIntent(mainActivityPending(0))
            .build()
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(
                    FGS_ID, notif,
                    android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC,
                )
            } else {
                startForeground(FGS_ID, notif)
            }
        } catch (_: Throwable) {
            runCatching { startForeground(FGS_ID, notif) }
        }
    }

    override fun onDestroy() {
        closed = true
        runCatching { webSocket?.close(1000, null) }
        webSocket = null
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}

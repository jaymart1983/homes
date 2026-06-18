package com.scout.app

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.webkit.GeolocationPermissions
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AlertDialog
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import com.scout.nav.Itinerary
import com.scout.nav.LegRelayService
import com.scout.nav.NavHandoff
import com.scout.nav.PushService
import com.scout.nav.RelayHolder
import kotlinx.serialization.json.Json

/**
 * Thin native shell. A WebView loads the backend's web UI; UI changes ship from
 * the server, no APK rebuild required. Native code only does what must be native:
 * location/notification permissions, the leg-relay foreground service, the
 * Android Auto advance notification, and Maps handoff — exposed to the web UI via
 * the `ScoutNative` JS bridge.
 *
 * IMPORTANT (v1.2): the WebView no longer fills the whole screen. A persistent
 * NATIVE bottom bar (status dot + Settings + Reload) is always visible so the
 * user can reach Settings / reload / retry even when the web page fails to load
 * (e.g. backend URL changed, server unreachable). A native error overlay covers
 * the WebView on a main-frame load error. None of this depends on the WebView
 * rendering anything.
 */
class MainActivity : ComponentActivity() {

    companion object {
        private const val PREFS = "scout_prefs"
        private const val KEY_BASE_URL = "base_url"
        // v1.2: default moved to the working HTTPS endpoint. Still overridable in Settings.
        const val DEFAULT_BASE_URL = "https://scout.iamjason.net:8443"
        private const val REQ_PERMISSIONS = 100

        private const val DOT_GREEN = 0xFF2E7D32.toInt()
        private const val DOT_RED = 0xFFC62828.toInt()
        private const val DOT_AMBER = 0xFFF9A825.toInt()
        private const val BAR_BG = 0xFF1C1C1E.toInt()
    }

    private lateinit var webView: WebView
    private lateinit var prefs: SharedPreferences

    private lateinit var statusView: TextView
    private lateinit var errorOverlay: LinearLayout
    private lateinit var errorMessage: TextView

    // Guards onPageFinished from clearing an error set during the same load.
    private var loadHadError = false

    private val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }

    private fun baseUrl(): String =
        prefs.getString(KEY_BASE_URL, DEFAULT_BASE_URL)?.trim()?.trimEnd('/') ?: DEFAULT_BASE_URL

    private fun uiUrl(): String = baseUrl() + "/ui/"

    /**
     * UI url with an optional hash deep link appended. [link] is a hash-route string
     * (already URL-encoded where needed, e.g. "tab=listings&q=Meridian%2C%20ID" or
     * "modal=campground:232041"); the web app re-routes off `location.hash` on load.
     */
    private fun uiUrl(link: String?): String =
        if (link.isNullOrEmpty()) uiUrl() else uiUrl() + "#" + link

    private fun hostOf(url: String): String =
        runCatching { Uri.parse(url).host }.getOrNull()?.takeIf { it.isNotEmpty() } ?: url

    private fun versionName(): String =
        runCatching { packageManager.getPackageInfo(packageName, 0).versionName }
            .getOrNull() ?: "?"

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = getSharedPreferences(PREFS, Context.MODE_PRIVATE)

        // ---- Build the layout natively: [ WebView (weight=1) ] over [ bottom bar ].
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = ViewGroup.LayoutParams(MATCH, MATCH)
        }

        // WebView + error overlay share a stacking container that takes the weight.
        val content = android.widget.FrameLayout(this).apply {
            layoutParams = LinearLayout.LayoutParams(MATCH, 0, 1f)
        }

        webView = WebView(this)
        content.addView(
            webView,
            android.widget.FrameLayout.LayoutParams(MATCH, MATCH)
        )

        errorOverlay = buildErrorOverlay()
        content.addView(
            errorOverlay,
            android.widget.FrameLayout.LayoutParams(MATCH, MATCH)
        )

        root.addView(content)
        root.addView(buildBottomBar())
        setContentView(root)

        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            setGeolocationEnabled(true)
            mediaPlaybackRequiresUserGesture = false
            // Default is HTTPS now, but allow mixed/cleartext so a user can still
            // point Settings at a local http backend over Tailscale.
            mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            cacheMode = WebSettings.LOAD_DEFAULT
            useWideViewPort = true
            loadWithOverviewMode = true
        }

        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(
                view: WebView, request: WebResourceRequest
            ): Boolean = handleExternal(request.url)

            override fun onPageStarted(view: WebView?, url: String?, favicon: android.graphics.Bitmap?) {
                loadHadError = false
                setStatusLoading()
            }

            override fun onReceivedError(
                view: WebView, request: WebResourceRequest, error: WebResourceError
            ) {
                if (request.isForMainFrame) showError()
            }

            override fun onReceivedHttpError(
                view: WebView,
                request: WebResourceRequest,
                errorResponse: WebResourceResponse
            ) {
                if (request.isForMainFrame) showError()
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                if (!loadHadError) {
                    hideError()
                    setStatusOk()
                }
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            override fun onGeolocationPermissionsShowPrompt(
                origin: String?, callback: GeolocationPermissions.Callback?
            ) {
                // Origin is our own backend; grant if we have OS location permission.
                val granted = ContextCompat.checkSelfPermission(
                    this@MainActivity, Manifest.permission.ACCESS_FINE_LOCATION
                ) == PackageManager.PERMISSION_GRANTED
                callback?.invoke(origin, granted, false)
            }
        }

        webView.addJavascriptInterface(ScoutBridge(), "ScoutNative")

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (webView.canGoBack()) webView.goBack() else finish()
            }
        })

        requestRuntimePermissions()

        // Start the native in-app push service (replaces ntfy). It maintains a
        // WebSocket to the backend and raises notifications itself.
        startPushIfAllowed()

        // Cold start: if launched by tapping an alert notification carrying a
        // "deeplink" extra, land directly on the filtered/modal view.
        val deeplink = intent?.getStringExtra("deeplink")
        setStatusLoading()
        webView.loadUrl(uiUrl(deeplink))
    }

    /**
     * Warm start: a notification tap (PendingIntent uses SINGLE_TOP|CLEAR_TOP) is
     * delivered here instead of a fresh onCreate. Persist the new intent so any later
     * lookup sees it, then route the WebView to the deep link if one is present.
     */
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        val deeplink = intent.getStringExtra("deeplink")
        if (!deeplink.isNullOrEmpty()) {
            loadHadError = false
            setStatusLoading()
            webView.loadUrl(uiUrl(deeplink))
        }
    }

    // ---- Native chrome: bottom bar + error overlay ----

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun buildBottomBar(): View {
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setBackgroundColor(BAR_BG)
            layoutParams = LinearLayout.LayoutParams(MATCH, dp(52))
            setPadding(dp(12), 0, dp(8), 0)
        }

        statusView = TextView(this).apply {
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
            setTextColor(Color.WHITE)
            textSize = 13f
            maxLines = 1
            ellipsize = android.text.TextUtils.TruncateAt.END
        }
        bar.addView(statusView)

        val settingsBtn = barButton("⚙ Settings") { showSettings() }
        val reloadBtn = barButton("⟳ Reload") {
            loadHadError = false
            setStatusLoading()
            webView.loadUrl(uiUrl())
        }
        bar.addView(settingsBtn)
        bar.addView(reloadBtn)
        return bar
    }

    private fun barButton(label: String, onClick: () -> Unit): TextView =
        TextView(this).apply {
            text = label
            setTextColor(Color.WHITE)
            textSize = 14f
            gravity = Gravity.CENTER
            isClickable = true
            isFocusable = true
            setPadding(dp(12), dp(10), dp(12), dp(10))
            val tv = android.util.TypedValue()
            theme.resolveAttribute(android.R.attr.selectableItemBackground, tv, true)
            setBackgroundResource(tv.resourceId)
            layoutParams = LinearLayout.LayoutParams(WRAP, WRAP).apply {
                marginStart = dp(4)
            }
            setOnClickListener { onClick() }
        }

    private fun buildErrorOverlay(): LinearLayout {
        val overlay = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(0xFF101012.toInt())
            setPadding(dp(28), dp(28), dp(28), dp(28))
            visibility = View.GONE
            isClickable = true // swallow taps so they don't hit the WebView behind
        }
        val title = TextView(this).apply {
            text = "Can't reach the server"
            setTextColor(Color.WHITE)
            textSize = 18f
            gravity = Gravity.CENTER
        }
        errorMessage = TextView(this).apply {
            setTextColor(0xFFB0B0B0.toInt())
            textSize = 14f
            gravity = Gravity.CENTER
            setPadding(0, dp(10), 0, dp(20))
        }
        val retry = Button(this).apply {
            text = "Retry"
            setOnClickListener {
                loadHadError = false
                setStatusLoading()
                webView.loadUrl(uiUrl())
            }
        }
        val openSettings = Button(this).apply {
            text = "Open Settings"
            setOnClickListener { showSettings() }
        }
        overlay.addView(title)
        overlay.addView(errorMessage)
        overlay.addView(retry)
        overlay.addView(openSettings)
        return overlay
    }

    private fun setStatusLoading() {
        runOnUiThread {
            statusView.text = "● Loading…"
            statusView.setTextColor(DOT_AMBER)
        }
    }

    private fun setStatusOk() {
        runOnUiThread {
            // White host text with a green dot prefix (just the "●" coloured).
            statusView.setTextColor(Color.WHITE)
            val text = "● " + hostOf(baseUrl())
            val span = android.text.SpannableString(text)
            span.setSpan(
                android.text.style.ForegroundColorSpan(DOT_GREEN),
                0, 1, android.text.Spannable.SPAN_EXCLUSIVE_EXCLUSIVE
            )
            statusView.text = span
        }
    }

    private fun showError() {
        loadHadError = true
        runOnUiThread {
            errorMessage.text = "Can't reach ${baseUrl()}\nCheck the backend URL in Settings."
            errorOverlay.visibility = View.VISIBLE
            statusView.text = "● Offline / can't reach server"
            statusView.setTextColor(DOT_RED)
        }
    }

    private fun hideError() {
        runOnUiThread { errorOverlay.visibility = View.GONE }
    }

    private fun startPushIfAllowed() {
        val notifOk = Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
        if (notifOk) PushService.start(this)
    }

    /** Stop then restart PushService so it picks up a changed base URL. */
    private fun restartPush() {
        runCatching { stopService(Intent(this, PushService::class.java)) }
        startPushIfAllowed()
    }

    /**
     * Fire an Intent (instead of loading in the WebView) for navigation handoffs,
     * tel/mailto, and external https links. Returns true if handled externally.
     */
    private fun handleExternal(uri: Uri): Boolean {
        val scheme = uri.scheme?.lowercase() ?: return false
        return when {
            scheme == "google.navigation" || scheme == "geo" -> {
                launchIntent(Intent(Intent.ACTION_VIEW, uri))
                true
            }
            scheme == "tel" || scheme == "mailto" || scheme == "sms" -> {
                launchIntent(Intent(Intent.ACTION_VIEW, uri))
                true
            }
            scheme == "http" || scheme == "https" -> {
                // Keep our own backend in the WebView; everything else opens externally.
                val host = uri.host ?: ""
                if (baseUrl().contains(host) && host.isNotEmpty()) {
                    false
                } else {
                    launchIntent(Intent(Intent.ACTION_VIEW, uri))
                    true
                }
            }
            else -> {
                // intent:// or app-specific schemes: hand to the OS.
                launchIntent(Intent(Intent.ACTION_VIEW, uri))
                true
            }
        }
    }

    private fun launchIntent(intent: Intent) {
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        runCatching { startActivity(intent) }
    }

    // ---- Native Settings dialog (works regardless of WebView state) ----

    private fun showSettings() {
        val container = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(8), dp(20), 0)
        }
        val input = EditText(this).apply {
            inputType = InputType.TYPE_TEXT_VARIATION_URI
            setText(baseUrl())
            hint = DEFAULT_BASE_URL
        }
        // Self-test: post a local high-importance notification immediately, with no
        // socket/backend involved, using the EXACT same posting code path as real
        // alerts (PushService.postNotification). Lets the user confirm native
        // notifications work on their device independent of the backend.
        val testBtn = Button(this).apply {
            text = "Send test notification"
            setPadding(0, dp(8), 0, dp(8))
            setOnClickListener {
                val notifId = PushService.postNotification(
                    context = this@MainActivity,
                    title = "Scout test",
                    message = "If you can see this, native notifications work. 🎉",
                )
                val msg = if (notifId >= 0) {
                    "Test notification posted (id=$notifId). Check your shade."
                } else {
                    "Failed to post — see Logcat tag PushService."
                }
                android.widget.Toast.makeText(this@MainActivity, msg, android.widget.Toast.LENGTH_LONG).show()
            }
        }
        val version = TextView(this).apply {
            text = "Scout v${versionName()}"
            setPadding(0, dp(14), 0, 0)
            textSize = 12f
        }
        container.addView(input)
        container.addView(testBtn)
        container.addView(version)

        AlertDialog.Builder(this)
            .setTitle("Backend base URL")
            .setMessage("e.g. $DEFAULT_BASE_URL")
            .setView(container)
            .setPositiveButton("Save") { _, _ ->
                val v = input.text.toString().trim().trimEnd('/')
                if (v.isNotEmpty()) {
                    prefs.edit().putString(KEY_BASE_URL, v).apply()
                    loadHadError = false
                    setStatusLoading()
                    webView.loadUrl(uiUrl())
                    restartPush()
                }
            }
            .setNeutralButton("Reconnect push") { _, _ -> restartPush() }
            .setNegativeButton("Cancel", null)
            .show()
    }

    // ---- Runtime permissions ----

    private fun requestRuntimePermissions() {
        val needed = mutableListOf<String>()
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION)
            != PackageManager.PERMISSION_GRANTED) {
            needed += Manifest.permission.ACCESS_FINE_LOCATION
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
            != PackageManager.PERMISSION_GRANTED) {
            needed += Manifest.permission.POST_NOTIFICATIONS
        }
        if (needed.isNotEmpty()) {
            ActivityCompat.requestPermissions(this, needed.toTypedArray(), REQ_PERMISSIONS)
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int, permissions: Array<out String>, grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        // Now that notification permission may have been granted, (re)start push.
        startPushIfAllowed()
        // Background location must be requested separately, after fine location is granted.
        if (requestCode == REQ_PERMISSIONS &&
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION)
                == PackageManager.PERMISSION_GRANTED &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_BACKGROUND_LOCATION)
                != PackageManager.PERMISSION_GRANTED) {
            ActivityCompat.requestPermissions(
                this, arrayOf(Manifest.permission.ACCESS_BACKGROUND_LOCATION), REQ_PERMISSIONS + 1
            )
        }
    }

    // ---- JS bridge exposed to the web UI as `ScoutNative` ----

    inner class ScoutBridge {

        /**
         * Parse itinerary JSON, stash it in RelayHolder, and start the foreground
         * leg-relay service pointed at the current backend base URL.
         */
        @JavascriptInterface
        fun startRelay(itineraryJson: String): Boolean {
            return try {
                val itinerary = json.decodeFromString(Itinerary.serializer(), itineraryJson)
                RelayHolder.itinerary = itinerary
                val svc = Intent(this@MainActivity, LegRelayService::class.java).apply {
                    putExtra(LegRelayService.EXTRA_BASE_URL, baseUrl())
                    putExtra(LegRelayService.EXTRA_ITINERARY_ID, itinerary.itineraryId.orEmpty())
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    startForegroundService(svc)
                } else {
                    startService(svc)
                }
                true
            } catch (e: Throwable) {
                false
            }
        }

        /** Hand off a single-destination navigation to Google Maps. */
        @JavascriptInterface
        fun navigateTo(lat: Double, lng: Double): Boolean {
            return try {
                NavHandoff.navigateTo(this@MainActivity, lat, lng)
                true
            } catch (e: Throwable) {
                false
            }
        }

        /** Return last-known location as JSON, or null on failure / no permission. */
        @SuppressLint("MissingPermission")
        @JavascriptInterface
        fun geo(): String? {
            return try {
                if (ContextCompat.checkSelfPermission(
                        this@MainActivity, Manifest.permission.ACCESS_FINE_LOCATION
                    ) != PackageManager.PERMISSION_GRANTED) return null
                val lm = getSystemService(Context.LOCATION_SERVICE)
                        as android.location.LocationManager
                val providers = lm.getProviders(true)
                var best: android.location.Location? = null
                for (p in providers) {
                    val l = lm.getLastKnownLocation(p) ?: continue
                    if (best == null || l.accuracy < best!!.accuracy) best = l
                }
                best?.let { """{"lat":${it.latitude},"lng":${it.longitude},"accuracy":${it.accuracy}}""" }
            } catch (e: Throwable) {
                null
            }
        }
    }
}

private const val MATCH = ViewGroup.LayoutParams.MATCH_PARENT
private const val WRAP = ViewGroup.LayoutParams.WRAP_CONTENT

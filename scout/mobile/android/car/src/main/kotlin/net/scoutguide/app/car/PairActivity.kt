package net.scoutguide.app.car

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import android.widget.Toast

/**
 * Setup screen of the car app on the phone.
 *
 * It stores the car code (the near:read device token) from Scout > Settings > Car app.
 * The code comes from the QR code link, from the phone link or from a paste into the text field.
 * A link never stores a code without a tap of the person. Another app could send such a link.
 */
class PairActivity : Activity() {
    private lateinit var tokens: TokenSource
    private lateinit var prefs: CarPrefs

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // The code is a credential. Keep it out of screenshots and the recent apps view.
        window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        tokens = KeystoreTokenStore.of(this)
        prefs = CarPrefs(this)
        setContentView(R.layout.scout_car_pair)
        val code = findViewById<EditText>(R.id.scout_car_code)
        findViewById<Button>(R.id.scout_car_connect).setOnClickListener {
            val token = PairLink.tokenFrom(code.text?.toString())
            if (token == null) toast(R.string.scout_car_pair_bad_code) else store(token)
        }
        findViewById<Button>(R.id.scout_car_disconnect).setOnClickListener {
            tokens.clear()
            render()
        }
        findViewById<Button>(R.id.scout_car_permissions).setOnClickListener { askPermissions() }
        findViewById<Button>(R.id.scout_car_close).setOnClickListener { finish() }
        render()
        if (savedInstanceState == null) handleLink(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleLink(intent)
    }

    override fun onResume() {
        super.onResume()
        render()
    }

    private fun handleLink(intent: Intent?) {
        if (intent?.action != Intent.ACTION_VIEW) return
        val link = intent.dataString
        // Use the link one time only. A screen rotation must not ask again.
        intent.data = null
        val token = PairLink.tokenFrom(link)
        if (token == null) {
            toast(R.string.scout_car_pair_bad_code)
            return
        }
        AlertDialog.Builder(this)
            .setMessage(R.string.scout_car_pair_confirm)
            .setPositiveButton(R.string.scout_car_pair_connect) { _, _ -> store(token) }
            .setNegativeButton(android.R.string.cancel, null)
            .show()
    }

    private fun store(token: String) {
        if (!tokens.put(token)) {
            toast(R.string.scout_car_pair_store_failed)
            return
        }
        findViewById<EditText>(R.id.scout_car_code).setText("")
        render()
        askPermissions()
    }

    private fun askPermissions() {
        val wanted = ArrayList(CarLocationSource.PERMISSIONS)
        if (Build.VERSION.SDK_INT >= 33) wanted.add(Manifest.permission.POST_NOTIFICATIONS)
        requestPermissions(wanted.toTypedArray(), 1)
    }

    private fun render() {
        val connected = tokens.get() != null
        findViewById<TextView>(R.id.scout_car_status).setText(
            if (connected) R.string.scout_car_pair_connected else R.string.scout_car_pair_not_connected,
        )
        findViewById<Button>(R.id.scout_car_disconnect).isEnabled = connected
        val record = prefs.hostRecord
        findViewById<TextView>(R.id.scout_car_host).text =
            if (record == null) getString(R.string.scout_car_pair_host_none) else getString(R.string.scout_car_pair_host, record)
    }

    private fun toast(text: Int) = Toast.makeText(this, text, Toast.LENGTH_LONG).show()
}

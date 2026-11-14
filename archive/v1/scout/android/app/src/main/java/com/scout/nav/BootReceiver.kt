package com.scout.nav

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * Restarts the native push service after device reboot so alerts keep flowing
 * without the user having to open the app first. Nice-to-have; failures are
 * swallowed so a boot broadcast can never crash.
 */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        if (intent?.action == Intent.ACTION_BOOT_COMPLETED) {
            runCatching { PushService.start(context) }
        }
    }
}

package com.scout.nav

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import androidx.car.app.notification.CarAppExtender
import androidx.car.app.notification.CarPendingIntent
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat

/**
 * BASIC ANDROID AUTO ADVANCE NOTIFICATION.
 *
 * When the leg-relay reaches a stop, the backend emits an AdvanceEvent and this
 * posts a notification that:
 *   - shows on the PHONE as a heads-up notification, and
 *   - is extended with CarAppExtender so it also surfaces on the ANDROID AUTO
 *     screen, with a "Navigate" action.
 *
 * Tapping "Navigate" fires the next-leg google.navigation: handoff. A launch
 * from a notification's PendingIntent is an allowed background activity start on
 * modern Android, which is why the relay leans on a tap rather than trying to
 * auto-launch Maps from the background.
 *
 * NOTE (validate on a real head unit): exactly how this renders and behaves on
 * the Android Auto screen *while Maps is actively navigating* is the piece to
 * test early — see the build brief. On the phone it is well-understood.
 */
object CarAdvanceNotifier {

    private const val CHANNEL_ID = "scout_advance"
    private const val NOTIF_ID = 42

    fun ensureChannel(context: Context) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Route advance",
                NotificationManager.IMPORTANCE_HIGH, // heads-up + eligible for AA surfacing
            ).apply { description = "Next-stop prompts while driving a house route" }
            context.getSystemService(NotificationManager::class.java)
                .createNotificationChannel(channel)
        }
    }

    /**
     * @param nextStop the stop to navigate to, or null when only the final
     *                 destination remains (we then offer the destination).
     */
    fun showAdvance(context: Context, event: AdvanceEvent) {
        ensureChannel(context)

        val target = event.nextStop?.let { it.lat to it.lng }
            ?: (event.finalDestination.lat to event.finalDestination.lng)
        val title = if (event.nextStop != null) "Next stop" else "Final destination"
        val text = event.message

        // PendingIntent that launches the next-leg Maps handoff when tapped.
        val navIntent = NavHandoff.buildNavIntent(target.first, target.second)
        val phonePending = PendingIntent.getActivity(
            context, event.hashCode(), navIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

        // CarAppExtender makes the notification appear on Android Auto and adds a
        // car-safe action. CarPendingIntent wraps the intent for the car host.
        val carAction = CarAppExtender.Builder()
            .setContentTitle(title)
            .setContentText(text)
            .setContentIntent(
                CarPendingIntent.getCarApp(
                    context, event.hashCode(),
                    Intent(Intent.ACTION_VIEW, android.net.Uri.parse(
                        "google.navigation:q=${target.first},${target.second}&mode=d"
                    )).setPackage("com.google.android.apps.maps")
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                    PendingIntent.FLAG_IMMUTABLE,
                )
            )
            .build()

        val notification: Notification = NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_menu_directions)
            .setContentTitle(title)
            .setContentText(text)
            .setCategory(NotificationCompat.CATEGORY_NAVIGATION)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setContentIntent(phonePending)
            .addAction(
                android.R.drawable.ic_menu_directions, "Navigate", phonePending,
            )
            .extend(carAction)
            .setOngoing(false)
            .setAutoCancel(true)
            .build()

        NotificationManagerCompat.from(context).notify(NOTIF_ID, notification)
    }

    fun cancel(context: Context) =
        NotificationManagerCompat.from(context).cancel(NOTIF_ID)
}

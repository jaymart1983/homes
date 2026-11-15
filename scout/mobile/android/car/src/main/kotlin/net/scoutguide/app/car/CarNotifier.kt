package net.scoutguide.app.car

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import androidx.car.app.notification.CarAppExtender
import androidx.car.app.notification.CarPendingIntent
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat

/**
 * Notifications of the car app.
 *
 * - alert: a heads-up message on the car screen for a new listing. A tap opens the detail screen.
 * - later: a message on the phone with a link to the row in the Scout app.
 * - setup: a message on the phone that opens the setup screen.
 * The controller limits the alerts to one each 60 seconds.
 */
class CarNotifier(private val context: Context) {

    fun canNotify(): Boolean {
        val granted = Build.VERSION.SDK_INT < 33 ||
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
        return granted && NotificationManagerCompat.from(context).areNotificationsEnabled()
    }

    fun alert(item: NearItem): Boolean {
        val text = listOf(CarText.rowTitle(item), CarText.rowText(item)).filter { it.isNotEmpty() }.joinToString(" · ")
        val carIntent = Intent(Intent.ACTION_VIEW)
            .setComponent(ComponentName(context, ScoutCarAppService::class.java))
            .setData(itemUri(item))
        val builder = base(context.getString(R.string.scout_car_alert_title), text)
            .setContentIntent(appLink(item))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_RECOMMENDATION)
            .extend(
                CarAppExtender.Builder()
                    .setImportance(NotificationManager.IMPORTANCE_HIGH)
                    .setContentIntent(CarPendingIntent.getCarApp(context, requestCode(item), carIntent, PendingIntent.FLAG_UPDATE_CURRENT))
                    .build(),
            )
        return post(NOTIFY_ALERT_BASE + requestCode(item) % 1000, builder)
    }

    fun later(item: NearItem): Boolean {
        val text = listOf(CarText.detailTitle(item), CarText.rowTitle(item)).distinct().joinToString(" · ")
        val builder = base(context.getString(R.string.scout_car_later_title), text).setContentIntent(appLink(item))
        return post(NOTIFY_LATER_BASE + requestCode(item) % 1000, builder)
    }

    fun setup(): Boolean {
        val intent = Intent(context, PairActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        val pending = PendingIntent.getActivity(context, 1, intent, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val builder = base(context.getString(R.string.scout_car_setup_title), context.getString(R.string.scout_car_setup_text))
            .setContentIntent(pending)
        return post(NOTIFY_SETUP, builder)
    }

    private fun base(title: String, text: String): NotificationCompat.Builder {
        ensureChannel()
        return NotificationCompat.Builder(context, context.getString(R.string.scout_car_channel_id))
            .setSmallIcon(R.drawable.ic_scout_car)
            .setContentTitle(title)
            .setContentText(text)
            .setAutoCancel(true)
            .setOnlyAlertOnce(true)
    }

    private fun post(id: Int, builder: NotificationCompat.Builder): Boolean {
        if (!canNotify()) return false
        return try {
            NotificationManagerCompat.from(context).notify(id, builder.build())
            true
        } catch (e: SecurityException) {
            false
        }
    }

    /** A link to the row in the Scout app on the phone. Only this app can open the intent. */
    private fun appLink(item: NearItem): PendingIntent {
        val uri = Uri.parse(NearClient.ORIGIN + CarText.deepLinkPath(item))
        val intent = Intent(Intent.ACTION_VIEW, uri).setPackage(context.packageName).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        return PendingIntent.getActivity(
            context, requestCode(item), intent, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }

    private fun ensureChannel() {
        if (Build.VERSION.SDK_INT < 26) return
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        val channel = NotificationChannel(
            context.getString(R.string.scout_car_channel_id),
            context.getString(R.string.scout_car_channel_name),
            NotificationManager.IMPORTANCE_HIGH,
        )
        channel.description = context.getString(R.string.scout_car_channel_description)
        // createNotificationChannel does not change a channel that exists. The user settings stay.
        manager.createNotificationChannel(channel)
    }

    companion object {
        const val ITEM_SCHEME = "scoutcar"
        const val ITEM_HOST = "item"
        private const val NOTIFY_SETUP = 7100
        private const val NOTIFY_ALERT_BASE = 7200
        private const val NOTIFY_LATER_BASE = 8200

        /** scoutcar://item/<kind>/<id>. The session reads it and opens the detail screen. */
        fun itemUri(item: NearItem): Uri = Uri.parse("$ITEM_SCHEME://$ITEM_HOST/${item.kind}/${item.id}")

        /** Return the cached row for an item URI, or null. */
        fun itemFrom(intent: Intent?): NearItem? {
            val uri = intent?.data ?: return null
            if (uri.scheme != ITEM_SCHEME || uri.host != ITEM_HOST) return null
            val parts = uri.pathSegments
            if (parts.size != 2 || parts[0] !in NearItem.KINDS) return null
            val id = parts[1].toLongOrNull() ?: return null
            return ItemCache.find(parts[0], id)
        }

        private fun requestCode(item: NearItem): Int = ((item.id % 1_000_000).toInt() * 3) + NearItem.KINDS.indexOf(item.kind)
    }
}

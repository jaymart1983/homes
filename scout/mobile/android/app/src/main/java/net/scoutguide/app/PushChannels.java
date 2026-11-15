package net.scoutguide.app;

import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.Context;
import android.os.Build;

/**
 * Makes the notification channels of the shell.
 *
 * <p>The server sets android.notification.channel_id in each FCM message. Use one of these IDs:
 *
 * <ul>
 *   <li>scout_alerts: saved-search matches, price changes and system alerts. This is the default.
 *   <li>scout_mail: new mail and held mail (M8b).
 * </ul>
 */
final class PushChannels {

    private PushChannels() {}

    static void create(Context context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            return;
        }
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (manager == null) {
            return;
        }
        NotificationChannel alerts = new NotificationChannel(
            context.getString(R.string.scout_channel_alerts_id),
            context.getString(R.string.scout_channel_alerts_name),
            NotificationManager.IMPORTANCE_HIGH
        );
        alerts.setDescription(context.getString(R.string.scout_channel_alerts_description));
        NotificationChannel mail = new NotificationChannel(
            context.getString(R.string.scout_channel_mail_id),
            context.getString(R.string.scout_channel_mail_name),
            NotificationManager.IMPORTANCE_DEFAULT
        );
        mail.setDescription(context.getString(R.string.scout_channel_mail_description));
        // createNotificationChannel does not change a channel that exists. The user settings stay.
        manager.createNotificationChannel(alerts);
        manager.createNotificationChannel(mail);
    }
}

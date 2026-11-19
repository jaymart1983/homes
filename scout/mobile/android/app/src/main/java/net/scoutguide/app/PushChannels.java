package net.scoutguide.app;

import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.Context;
import android.os.Build;

/**
 * Makes the notification channels of the shell.
 *
 * <p>The server sets android.notification.channel_id in each FCM message (scout/scout/jobs/push_native.py).
 * Use one of these IDs:
 *
 * <ul>
 *   <li>scout_alerts: saved-search matches, price changes and system alerts. This is the default.
 *   <li>scout_files: File updates (review requests, reviews, comments) and finished AiR research.
 * </ul>
 */
final class PushChannels {

    /** The mail channel of older builds. The Mail feature is removed. */
    static final String REMOVED_MAIL_CHANNEL_ID = "scout_mail";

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
        NotificationChannel files = new NotificationChannel(
            context.getString(R.string.scout_channel_files_id),
            context.getString(R.string.scout_channel_files_name),
            NotificationManager.IMPORTANCE_DEFAULT
        );
        files.setDescription(context.getString(R.string.scout_channel_files_description));
        // createNotificationChannel does not change a channel that exists. The user settings stay.
        manager.createNotificationChannel(alerts);
        manager.createNotificationChannel(files);
        // An install of an older build has the mail channel. Remove it from the app settings.
        manager.deleteNotificationChannel(REMOVED_MAIL_CHANNEL_ID);
    }
}

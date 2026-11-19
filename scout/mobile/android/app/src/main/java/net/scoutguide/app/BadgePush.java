package net.scoutguide.app;

import android.app.Notification;
import android.app.NotificationManager;
import android.content.Context;
import android.os.Build;
import android.service.notification.StatusBarNotification;

/**
 * The badge of the Android shell.
 *
 * <p>The badge is the count of unread notifications. The web app shows the same count on the Profile
 * button (GET /api/notifications, unread_count). FCM shows each notification itself while the app is
 * closed. The server sets the channel, the tag and notification_count (scout/scout/jobs/push_native.py).
 * The launcher shows a dot, and the count on a long press, for the notifications that are active.
 * Android has no method that sets a number on the app icon without a notification.
 *
 * <p>Thus this class does one thing: when the unread count is 0, it removes the active File and AiR
 * notifications. Each of them has a row in the notification list of the web app. The dot of the launcher
 * then goes away. Saved-search matches and system alerts stay.
 */
final class BadgePush {

    /** The largest badge number. The server uses the same limit (scout/scout/jobs/push.py, MAX_BADGE). */
    static final int MAX_BADGE = 9999;

    /**
     * The server uses the notification kind as the tag (scout/scout/notify, scout.jobs.push.make_payload).
     * File kinds start with "file." and AiR kinds start with "air.".
     */
    static final String[] FILES_TAG_PREFIXES = {"file.", "air."};

    private BadgePush() {}

    /** Return the count in the range 0 to MAX_BADGE, or -1 when the value is not a valid count. */
    static int clampCount(Integer value) {
        if (value == null || value < 0) {
            return -1;
        }
        return Math.min(value, MAX_BADGE);
    }

    /** True if the notification is a File or AiR notification: the files channel, or a File or AiR tag. */
    static boolean isFilesNotification(String channelId, String tag, String filesChannelId) {
        if (channelId != null && channelId.equals(filesChannelId)) {
            return true;
        }
        if (tag == null) {
            return false;
        }
        for (String prefix : FILES_TAG_PREFIXES) {
            if (tag.startsWith(prefix)) {
                return true;
            }
        }
        return false;
    }

    /**
     * Apply the count of unread notifications. With the count 0, remove the active File and AiR notifications.
     *
     * @return the count of notifications that this call removed
     */
    static int apply(Context context, int count) {
        if (count != 0) {
            return 0;
        }
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (manager == null) {
            return 0;
        }
        String filesChannel = context.getString(R.string.scout_channel_files_id);
        int removed = 0;
        for (StatusBarNotification active : manager.getActiveNotifications()) {
            Notification notification = active.getNotification();
            String channel = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O ? notification.getChannelId() : null;
            if (isFilesNotification(channel, active.getTag(), filesChannel)) {
                manager.cancel(active.getTag(), active.getId());
                removed++;
            }
        }
        return removed;
    }
}

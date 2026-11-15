package net.scoutguide.app;

import android.app.Notification;
import android.app.NotificationManager;
import android.content.Context;
import android.os.Build;
import android.service.notification.StatusBarNotification;

/**
 * Mail notifications and the badge of the Android shell (M8b).
 *
 * <p>FCM shows each mail notification itself while the app is closed. The server sets the channel
 * scout_mail, the tag "mail-&lt;thread id&gt;" and notification_count (scout/scout/jobs/push_native.py).
 * The launcher shows a dot, and the count on a long press, for the notifications that are active.
 * Android has no method that sets a number on the app icon without a notification.
 *
 * <p>Thus this class does one thing: when the count of unread Inbox threads is 0, it removes the active
 * mail notifications. The dot of the launcher then goes away. Other alerts stay.
 *
 * <p>The design names the file MailPush.kt. The Android project of MOB-03 has only Java code and no
 * Kotlin plugin, so this file is Java.
 */
final class MailPush {

    /** The largest badge number. The server uses the same limit (scout/scout/jobs/push.py, MAX_BADGE). */
    static final int MAX_BADGE = 9999;

    /** The server starts the tag of each mail notification with this text. */
    static final String MAIL_TAG_PREFIX = "mail-";

    private MailPush() {}

    /** Return the count in the range 0 to MAX_BADGE, or -1 when the value is not a valid count. */
    static int clampCount(Integer value) {
        if (value == null || value < 0) {
            return -1;
        }
        return Math.min(value, MAX_BADGE);
    }

    /** True if the notification is a mail notification: the mail channel, or a tag that starts with "mail-". */
    static boolean isMail(String channelId, String tag, String mailChannelId) {
        if (channelId != null && channelId.equals(mailChannelId)) {
            return true;
        }
        return tag != null && tag.startsWith(MAIL_TAG_PREFIX);
    }

    /**
     * Apply the count of unread Inbox threads. With the count 0, remove the active mail notifications.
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
        String mailChannel = context.getString(R.string.scout_channel_mail_id);
        int removed = 0;
        for (StatusBarNotification active : manager.getActiveNotifications()) {
            Notification notification = active.getNotification();
            String channel = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O ? notification.getChannelId() : null;
            if (isMail(channel, active.getTag(), mailChannel)) {
                manager.cancel(active.getTag(), active.getId());
                removed++;
            }
        }
        return removed;
    }
}

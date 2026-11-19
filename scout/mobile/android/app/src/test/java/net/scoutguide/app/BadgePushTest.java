package net.scoutguide.app;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

/** Tests of the pure rules of BadgePush. */
public class BadgePushTest {

    @Test
    public void countIsLimitedToTheRange() {
        assertEquals(0, BadgePush.clampCount(0));
        assertEquals(12, BadgePush.clampCount(12));
        assertEquals(9999, BadgePush.clampCount(123456));
        assertEquals(-1, BadgePush.clampCount(-1));
        assertEquals(-1, BadgePush.clampCount(null));
    }

    @Test
    public void filesNotificationsAreOnTheFilesChannelOrHaveAFileOrAirTag() {
        assertTrue(BadgePush.isFilesNotification("scout_files", null, "scout_files"));
        assertTrue(BadgePush.isFilesNotification("scout_alerts", "file.comment", "scout_files"));
        assertTrue(BadgePush.isFilesNotification(null, "file.review_requested", "scout_files"));
        assertTrue(BadgePush.isFilesNotification(null, "air.run_done", "scout_files"));
        assertFalse(BadgePush.isFilesNotification("scout_alerts", "ss-4", "scout_files"));
        assertFalse(BadgePush.isFilesNotification("scout_alerts", "alert-provider.disabled", "scout_files"));
        assertFalse(BadgePush.isFilesNotification(null, null, "scout_files"));
        assertFalse(BadgePush.isFilesNotification("scout_alerts", "files", "scout_files"));
        // A notification of an older server build: the old mail tags are no longer special.
        assertFalse(BadgePush.isFilesNotification("scout_mail", "mail-T1", "scout_files"));
    }
}

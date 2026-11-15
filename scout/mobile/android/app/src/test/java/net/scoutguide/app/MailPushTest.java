package net.scoutguide.app;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

/** Tests of the pure rules of MailPush (M8b). */
public class MailPushTest {

    @Test
    public void countIsLimitedToTheRange() {
        assertEquals(0, MailPush.clampCount(0));
        assertEquals(12, MailPush.clampCount(12));
        assertEquals(9999, MailPush.clampCount(123456));
        assertEquals(-1, MailPush.clampCount(-1));
        assertEquals(-1, MailPush.clampCount(null));
    }

    @Test
    public void mailNotificationsAreOnTheMailChannelOrHaveAMailTag() {
        assertTrue(MailPush.isMail("scout_mail", null, "scout_mail"));
        assertTrue(MailPush.isMail("scout_mail", "mail-T1", "scout_mail"));
        assertTrue(MailPush.isMail(null, "mail-held", "scout_mail"));
        assertFalse(MailPush.isMail("scout_alerts", "ss-4", "scout_mail"));
        assertFalse(MailPush.isMail(null, null, "scout_mail"));
        assertFalse(MailPush.isMail("scout_alerts", "mailbox", "scout_mail"));
    }
}

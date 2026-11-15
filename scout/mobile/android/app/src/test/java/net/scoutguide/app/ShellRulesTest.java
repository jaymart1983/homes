package net.scoutguide.app;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

/** Tests of the pure rules of ShellRules (MOB-03 review fixes). */
public class ShellRulesTest {

    @Test
    public void aMainFrameServerErrorShowsTheErrorPage() {
        for (int status : new int[] {500, 502, 503, 504, 520, 523, 530, 599}) {
            assertTrue(String.valueOf(status), ShellRules.showsErrorPage(true, status));
        }
    }

    @Test
    public void aMainFrameStatusBelow500KeepsTheServerPage() {
        for (int status : new int[] {0, 200, 304, 400, 401, 403, 404, 429, 499}) {
            assertFalse(String.valueOf(status), ShellRules.showsErrorPage(true, status));
        }
    }

    @Test
    public void anErrorOfAnotherResourceNeverShowsTheErrorPage() {
        for (int status : new int[] {401, 404, 500, 502, 530}) {
            assertFalse(String.valueOf(status), ShellRules.showsErrorPage(false, status));
        }
    }

    @Test
    public void theHistoryFlagHasTheAndroidValue() {
        // Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY. The Android stub jar of a unit test has no constant values check.
        assertEquals(0x00100000, ShellRules.FLAG_LAUNCHED_FROM_HISTORY);
    }

    @Test
    public void aFirstLaunchKeepsItsIntent() {
        assertFalse(ShellRules.isOldLaunchIntent(false, 0));
        // FLAG_ACTIVITY_NEW_TASK and FLAG_ACTIVITY_RESET_TASK_IF_NEEDED of a launcher start.
        assertFalse(ShellRules.isOldLaunchIntent(false, 0x10000000 | 0x00200000));
    }

    @Test
    public void aRestoredActivityDoesNotUseItsIntentAgain() {
        assertTrue(ShellRules.isOldLaunchIntent(true, 0));
        assertTrue(ShellRules.isOldLaunchIntent(true, 0x10000000));
    }

    @Test
    public void aStartFromTheRecentsListDoesNotUseItsIntentAgain() {
        assertTrue(ShellRules.isOldLaunchIntent(false, 0x00100000));
        assertTrue(ShellRules.isOldLaunchIntent(false, 0x10000000 | 0x00100000));
    }
}

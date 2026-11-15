package net.scoutguide.app;

/**
 * Pure rules of the Scout Android shell (MOB-03).
 *
 * <p>This class uses no Android type, so plain JUnit tests can run it.
 */
final class ShellRules {

    /** The value of android.content.Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY. */
    static final int FLAG_LAUNCHED_FROM_HISTORY = 0x00100000;

    private ShellRules() {}

    /**
     * Tells if the shell replaces the page with the local error page after an HTTP error answer.
     *
     * <ul>
     *   <li>Only a main-frame answer counts. An error of an image or an API call does not change the page.
     *   <li>A status below 500 (for example 401, 403 or 404) is an answer of the app. The server page stays.
     *   <li>A status of 500 or more means that the app server or the tunnel does not work.
     * </ul>
     */
    static boolean showsErrorPage(boolean mainFrame, int status) {
        return mainFrame && status >= 500;
    }

    /**
     * Tells if the intent of a new activity is the intent of an earlier start.
     *
     * <p>Android gives the first intent again after recreate(), after "Don't keep activities", after a
     * process stop and after a start from the recents list. The shell must not open its link or its push
     * target a second time.
     *
     * @param hasSavedState true if onCreate got a saved instance state
     * @param intentFlags the flags of the intent
     */
    static boolean isOldLaunchIntent(boolean hasSavedState, int intentFlags) {
        return hasSavedState || (intentFlags & FLAG_LAUNCHED_FROM_HISTORY) != 0;
    }
}

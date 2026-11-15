package net.scoutguide.app;

import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.webkit.CookieManager;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebView;
import com.getcapacitor.BridgeActivity;
import com.getcapacitor.PluginHandle;
import com.getcapacitor.WebViewListener;

/**
 * The Scout Android shell (MOB-03).
 *
 * <p>Capacitor loads https://app.scoutguide.net (server.url in scout/mobile/capacitor.config.ts). The shared
 * shell script (scout/mobile/src/shell.ts) handles App Links, push taps, the restore of the last view and
 * the resume event. The local error page (www/offline.html) waits for the server and opens the app again.
 *
 * <p>This activity adds the Android parts:
 *
 * <ol>
 *   <li>It registers ScoutShellPlugin. The plugin adds the shell script to each app page.
 *   <li>It sets the Scout link policy (ShellWebViewClient).
 *   <li>It makes the notification channels for FCM.
 *   <li>It writes the session cookie to disk at each pause.
 *   <li>It makes the activity again when the web view renderer stops. Without this, the full app stops.
 * </ol>
 */
public class MainActivity extends BridgeActivity {

    static final String TAG = "ScoutShell";

    private final Handler mainHandler = new Handler(Looper.getMainLooper());

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        // Register local plugins before super.onCreate. Capacitor makes the bridge in super.onCreate.
        registerPlugin(ScoutShellPlugin.class);
        super.onCreate(savedInstanceState);
        if (bridge == null || bridge.getWebView() == null) {
            Log.e(TAG, "The bridge did not start. The shell cannot add its Android functions.");
            return;
        }
        PushChannels.create(this);

        ScoutShellPlugin shellPlugin = shellPlugin();
        String localOrigin = bridge.getServerUrl() != null ? localErrorOrigin() : bridge.getLocalUrl();
        bridge.setWebViewClient(new ShellWebViewClient(bridge, new LinkPolicy(localOrigin), shellPlugin));
        bridge.addWebViewListener(new ShellListener(shellPlugin));
    }

    @Override
    public void onPause() {
        // Android can stop the process at each time after a pause. Write the session cookie to disk now.
        CookieManager.getInstance().flush();
        super.onPause();
    }

    private ScoutShellPlugin shellPlugin() {
        PluginHandle handle = bridge.getPlugin("ScoutShell");
        if (handle != null && handle.getInstance() instanceof ScoutShellPlugin) {
            return (ScoutShellPlugin) handle.getInstance();
        }
        Log.e(TAG, "The ScoutShell plugin did not load. Links from frames use a full page load.");
        return null;
    }

    /** The origin of the local error page (server.errorPath), for example https://localhost. */
    private String localErrorOrigin() {
        return bridge.getScheme() + "://" + bridge.getHost();
    }

    /** Watches page loads and renderer stops. */
    private final class ShellListener extends WebViewListener {

        private final ScoutShellPlugin shellPlugin;

        ShellListener(ScoutShellPlugin shellPlugin) {
            this.shellPlugin = shellPlugin;
        }

        @Override
        public void onPageLoaded(WebView webView) {
            if (shellPlugin != null) {
                shellPlugin.injectAfterPageLoad(webView);
            }
        }

        @Override
        public boolean onRenderProcessGone(WebView webView, RenderProcessGoneDetail detail) {
            // The shell script opens the last view again after the new start (resume.ts).
            Log.w(TAG, "The web view renderer stopped. The shell makes the activity again.");
            mainHandler.post(MainActivity.this::recreate);
            return true;
        }
    }
}

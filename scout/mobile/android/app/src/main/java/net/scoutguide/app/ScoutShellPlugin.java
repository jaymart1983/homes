package net.scoutguide.app;

import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.os.Build;
import android.util.Log;
import android.webkit.WebView;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.net.URISyntaxException;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.Locale;

/**
 * Local Capacitor plugin of the Scout Android shell (MOB-03). The JavaScript name is "ScoutShell".
 * It is the Android version of scout/mobile/ios/App/App/ScoutShellPlugin.swift (MOB-02).
 *
 * <ul>
 *   <li>At load, it adds public/scout-shell.js (built from scout/mobile/src/shell.ts) to each page of the
 *       app origin. The script runs after the DOM is ready, as the iPhone shell does at document end.
 *   <li>Event "appLink": a link to the app origin from a sub-frame opens the view in the main frame.
 *   <li>info(): the build number and the version.
 *   <li>setBadge(count): the count of unread notifications. The count 0 removes the File and AiR
 *       notifications (BadgePush).
 * </ul>
 */
@CapacitorPlugin(name = "ScoutShell")
public class ScoutShellPlugin extends Plugin {

    static final String SHELL_SCRIPT_ASSET = "public/scout-shell.js";

    private String shellScript;
    private boolean documentStartScriptAdded;

    @Override
    public void load() {
        shellScript = readShellScript();
        if (shellScript == null) {
            Log.e(MainActivity.TAG, "public/scout-shell.js is missing. Run npm run sync:android in scout/mobile.");
            return;
        }
        String origin = appOrigin();
        if (origin == null) {
            Log.e(MainActivity.TAG, "The app origin is not valid. The shell script does not run.");
            return;
        }
        // Capacitor calls plugin load() before the first page load. So the script runs on the first page too.
        if (WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
            try {
                WebViewCompat.addDocumentStartJavaScript(
                    getBridge().getWebView(),
                    wrapForDomReady(shellScript),
                    Collections.singleton(origin)
                );
                documentStartScriptAdded = true;
            } catch (IllegalArgumentException e) {
                Log.w(MainActivity.TAG, "The web view refused the origin rule. The shell uses the page-load fallback.", e);
            }
        }
    }

    /**
     * Fallback for an old web view without DOCUMENT_START_SCRIPT. MainActivity calls it after each page load.
     * The script itself does nothing on a second start (window.__scoutShellStarted).
     */
    void injectAfterPageLoad(WebView webView) {
        if (documentStartScriptAdded || shellScript == null) {
            return;
        }
        String origin = appOrigin();
        String url = webView.getUrl();
        if (origin == null || url == null || !url.startsWith(origin + "/")) {
            return;
        }
        webView.evaluateJavascript(shellScript, null);
    }

    /** Send the "appLink" event to scout/mobile/src/shell.ts. */
    void openInApp(String path) {
        JSObject data = new JSObject();
        data.put("path", path);
        notifyListeners("appLink", data);
    }

    @PluginMethod
    @SuppressWarnings("deprecation") // versionCode is the only value before API 28.
    public void info(PluginCall call) {
        JSObject ret = new JSObject();
        try {
            PackageManager pm = getContext().getPackageManager();
            PackageInfo pi = pm.getPackageInfo(getContext().getPackageName(), 0);
            long code = Build.VERSION.SDK_INT >= Build.VERSION_CODES.P ? pi.getLongVersionCode() : pi.versionCode;
            ret.put("build", String.valueOf(code));
            ret.put("version", pi.versionName == null ? "" : pi.versionName);
        } catch (PackageManager.NameNotFoundException e) {
            ret.put("build", "");
            ret.put("version", "");
        }
        call.resolve(ret);
    }

    /** The shell script (scout/mobile/src/push.ts) calls this with the count of unread notifications. */
    @PluginMethod
    public void setBadge(PluginCall call) {
        int count = BadgePush.clampCount(call.getInt("count"));
        if (count < 0) {
            call.reject("The count must be a whole number from 0.");
            return;
        }
        int removed = BadgePush.apply(getContext(), count);
        JSObject ret = new JSObject();
        ret.put("count", count);
        ret.put("removed", removed);
        call.resolve(ret);
    }

    private String appOrigin() {
        String serverUrl = getBridge().getServerUrl();
        String base = serverUrl != null ? serverUrl : getBridge().getLocalUrl();
        if (base == null) {
            return null;
        }
        try {
            URI uri = new URI(base);
            if (uri.getScheme() == null || uri.getHost() == null) {
                return null;
            }
            String port = uri.getPort() == -1 ? "" : ":" + uri.getPort();
            return uri.getScheme().toLowerCase(Locale.ROOT) + "://" + uri.getHost().toLowerCase(Locale.ROOT) + port;
        } catch (URISyntaxException e) {
            return null;
        }
    }

    private String readShellScript() {
        try (InputStream in = getContext().getAssets().open(SHELL_SCRIPT_ASSET)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) {
                out.write(buf, 0, n);
            }
            return out.toString(StandardCharsets.UTF_8.name());
        } catch (IOException e) {
            return null;
        }
    }

    /** Run the script when the DOM is ready. The iPhone shell runs it at document end. */
    static String wrapForDomReady(String script) {
        return "(function(){var run=function(){\n"
            + script
            + "\n};if(document.readyState==='loading'){document.addEventListener('DOMContentLoaded',run,{once:true});}"
            + "else{run();}})();";
    }
}

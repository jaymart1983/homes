package net.scoutguide.app;

import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.net.Uri;
import android.util.Log;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import com.getcapacitor.Bridge;
import com.getcapacitor.BridgeWebViewClient;

/**
 * The Capacitor web view client with the Scout link policy (LinkPolicy).
 *
 * <ul>
 *   <li>A tap on a link uses LinkPolicy: a system app, the main frame of the app, or the Capacitor default.
 *   <li>A sub-frame load without a tap (for example the mail frame) stays in its frame. Capacitor would open
 *       each other host in the browser.
 *   <li>A main-frame load without a tap uses the Capacitor default.
 *   <li>An HTTP error answer shows the local error page only for a main-frame status of 500 or more
 *       (ShellRules.showsErrorPage). Capacitor would show it for each status of 400 or more.
 * </ul>
 */
final class ShellWebViewClient extends BridgeWebViewClient {

    private final Bridge bridge;
    private final LinkPolicy policy;
    private final ScoutShellPlugin shellPlugin;

    ShellWebViewClient(Bridge bridge, LinkPolicy policy, ScoutShellPlugin shellPlugin) {
        super(bridge);
        this.bridge = bridge;
        this.policy = policy;
        this.shellPlugin = shellPlugin;
    }

    @Override
    public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
        Uri uri = request.getUrl();
        String url = uri == null ? null : uri.toString();
        boolean mainFrame = request.isForMainFrame();
        if (!request.hasGesture()) {
            if (!mainFrame && policy.decide(url, false).kind == LinkPolicy.Kind.OPEN_EXTERNAL) {
                // A frame load to another host stays in the frame. It does not open the browser.
                return false;
            }
            return super.shouldOverrideUrlLoading(view, request);
        }
        LinkPolicy.Decision decision = policy.decide(url, mainFrame);
        switch (decision.kind) {
            case BLOCK:
                Log.w(MainActivity.TAG, "The shell blocked a link with a scheme that is not permitted.");
                return true;
            case OPEN_EXTERNAL:
                openExternal(uri);
                return true;
            case OPEN_IN_APP:
                if (shellPlugin != null) {
                    shellPlugin.openInApp(decision.path);
                } else {
                    view.loadUrl("https://" + LinkPolicy.APP_HOST + decision.path);
                }
                return true;
            case USE_DEFAULT:
            default:
                return super.shouldOverrideUrlLoading(view, request);
        }
    }

    /**
     * This method does not call the Capacitor implementation. That implementation loads the error page for
     * each main-frame status of 400 or more. Then a 401, 403 or 404 page of the app never shows.
     * The web view listeners get no onReceivedHttpError call, because Capacitor keeps the listener list
     * private to its package. The shell listener (MainActivity.ShellListener) does not use that call.
     */
    @Override
    public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse errorResponse) {
        int status = errorResponse == null ? 0 : errorResponse.getStatusCode();
        if (!ShellRules.showsErrorPage(request.isForMainFrame(), status)) {
            return;
        }
        String errorUrl = bridge.getErrorUrl();
        if (errorUrl != null) {
            Log.w(MainActivity.TAG, "The server answered with HTTP status " + status + ". The shell shows the error page.");
            view.loadUrl(errorUrl);
        }
    }

    private void openExternal(Uri uri) {
        Intent intent = new Intent(Intent.ACTION_VIEW, uri);
        intent.addCategory(Intent.CATEGORY_BROWSABLE);
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        try {
            bridge.getContext().startActivity(intent);
        } catch (ActivityNotFoundException e) {
            Log.w(MainActivity.TAG, "No app on the phone can open this link.");
        }
    }
}

package net.scoutguide.app;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;

/**
 * Link policy of the Scout Android shell (MOB-03, PLAN.md section 7.5).
 *
 * <p>It uses the same rules as scout/mobile/src/links.ts and scout/mobile/ios/App/App/ScoutLinkPolicy.swift
 * (MOB-02). Keep the three files in agreement. Android adds two rules:
 *
 * <ul>
 *   <li>The local origin of Capacitor (the error page, for example https://localhost) keeps the default.
 *   <li>The schemes intent, file, content, javascript and android-app are blocked.
 * </ul>
 *
 * <p>This class uses java.net.URI and no Android type, so plain JUnit tests can run it.
 */
public final class LinkPolicy {

    public static final String APP_HOST = "app.scoutguide.net";
    public static final int MAX_PATH_LENGTH = 2048;

    private static final Set<String> EXTERNAL_SCHEMES = new HashSet<>(
        Arrays.asList("http", "https", "mailto", "tel", "sms", "maps", "facetime", "geo")
    );
    private static final Set<String> BLOCKED_SCHEMES = new HashSet<>(
        Arrays.asList("intent", "file", "content", "javascript", "android-app")
    );
    private static final Set<String> NOT_A_VIEW = new HashSet<>(
        Arrays.asList("api", "mcp", "oauth", "auth", ".well-known", "healthz", "img", "tiles")
    );

    /** What the shell does with a link. */
    public enum Kind {
        /** Let Capacitor decide. */
        USE_DEFAULT,
        /** Open the URL in a system app (browser, mail, phone, maps). */
        OPEN_EXTERNAL,
        /** Open the app path in the main frame (event "appLink" to scout/mobile/src/shell.ts). */
        OPEN_IN_APP,
        /** Do not load the URL. */
        BLOCK
    }

    /** One decision. path is set only for OPEN_IN_APP. */
    public static final class Decision {
        public final Kind kind;
        public final String path;

        private Decision(Kind kind, String path) {
            this.kind = kind;
            this.path = path;
        }

        static final Decision DEFAULT = new Decision(Kind.USE_DEFAULT, null);
        static final Decision EXTERNAL = new Decision(Kind.OPEN_EXTERNAL, null);
        static final Decision BLOCKED = new Decision(Kind.BLOCK, null);

        static Decision inApp(String path) {
            return new Decision(Kind.OPEN_IN_APP, path);
        }
    }

    private final String localScheme;
    private final String localHost;
    private final int localPort;

    /**
     * @param localOrigin the local origin of Capacitor (Bridge.getLocalUrl() with no server.url), for example
     *     "https://localhost". Null means no local origin.
     */
    public LinkPolicy(String localOrigin) {
        URI local = parse(localOrigin);
        if (local != null && local.getScheme() != null && local.getHost() != null) {
            localScheme = local.getScheme().toLowerCase(Locale.ROOT);
            localHost = local.getHost().toLowerCase(Locale.ROOT);
            localPort = local.getPort();
        } else {
            localScheme = null;
            localHost = null;
            localPort = -1;
        }
    }

    /** Decide what the shell does when the person taps a link. */
    public Decision decide(String url, boolean isMainFrame) {
        URI uri = parse(url);
        if (uri == null || uri.getScheme() == null) {
            return Decision.DEFAULT;
        }
        String scheme = uri.getScheme().toLowerCase(Locale.ROOT);
        if (BLOCKED_SCHEMES.contains(scheme)) {
            return Decision.BLOCKED;
        }
        if (!EXTERNAL_SCHEMES.contains(scheme)) {
            return Decision.DEFAULT;
        }
        String host = uri.getHost() == null ? null : uri.getHost().toLowerCase(Locale.ROOT);
        if (localHost != null && scheme.equals(localScheme) && localHost.equals(host) && uri.getPort() == localPort) {
            return Decision.DEFAULT;
        }
        if ("https".equals(scheme) && APP_HOST.equals(host) && uri.getPort() == -1) {
            if (isMainFrame) {
                return Decision.DEFAULT;
            }
            String path = appPath(uri);
            return path != null ? Decision.inApp(path) : Decision.EXTERNAL;
        }
        return Decision.EXTERNAL;
    }

    /** Return the path, query and fragment of a URL on the app origin, or null. */
    public static String appPath(String url) {
        URI uri = parse(url);
        return uri == null ? null : appPath(uri);
    }

    private static String appPath(URI uri) {
        if (uri.isOpaque() || uri.getScheme() == null || !"https".equalsIgnoreCase(uri.getScheme())) {
            return null;
        }
        if (uri.getHost() == null || !APP_HOST.equalsIgnoreCase(uri.getHost()) || uri.getPort() != -1) {
            return null;
        }
        if (uri.getRawUserInfo() != null) {
            return null;
        }
        String path = uri.getRawPath();
        if (path == null || path.isEmpty()) {
            path = "/";
        }
        StringBuilder out = new StringBuilder(path);
        if (uri.getRawQuery() != null) {
            out.append('?').append(uri.getRawQuery());
        }
        if (uri.getRawFragment() != null) {
            out.append('#').append(uri.getRawFragment());
        }
        String result = out.toString();
        return isSafeAppPath(result) ? result : null;
    }

    /** True if the text is a path in the app that the shell can open as a view. */
    public static boolean isSafeAppPath(String path) {
        if (path == null || path.isEmpty() || path.length() > MAX_PATH_LENGTH) {
            return false;
        }
        if (!path.startsWith("/") || path.startsWith("//")) {
            return false;
        }
        for (int i = 0; i < path.length(); i++) {
            char c = path.charAt(i);
            if (c < 0x20 || c == 0x7f || c == '\\') {
                return false;
            }
        }
        int end = path.length();
        int q = path.indexOf('?');
        int h = path.indexOf('#');
        if (q >= 0) {
            end = Math.min(end, q);
        }
        if (h >= 0) {
            end = Math.min(end, h);
        }
        String pathOnly = path.substring(0, end);
        String rest = pathOnly.substring(1);
        int slash = rest.indexOf('/');
        String first = slash >= 0 ? rest.substring(0, slash) : rest;
        if (NOT_A_VIEW.contains(first)) {
            return false;
        }
        // A dot segment can move the path out of the app. The shell refuses it.
        for (String segment : pathOnly.split("/")) {
            if (segment.equals("..") || segment.equals(".")) {
                return false;
            }
        }
        return true;
    }

    private static URI parse(String text) {
        if (text == null || text.isEmpty()) {
            return null;
        }
        try {
            return new URI(text);
        } catch (URISyntaxException e) {
            return null;
        }
    }
}

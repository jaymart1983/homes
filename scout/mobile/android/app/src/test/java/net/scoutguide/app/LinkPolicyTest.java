package net.scoutguide.app;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import net.scoutguide.app.LinkPolicy.Decision;
import net.scoutguide.app.LinkPolicy.Kind;
import org.junit.Test;

/**
 * Tests for LinkPolicy. The rules must agree with scout/mobile/src/links.ts and
 * scout/mobile/ios/App/App/ScoutLinkPolicy.swift (MOB-02). Android adds two rules:
 * the local error page origin keeps the default, and dangerous schemes are blocked.
 */
public class LinkPolicyTest {

    private final LinkPolicy policy = new LinkPolicy("https://localhost");

    private void assertKind(Kind expected, String url, boolean mainFrame) {
        assertEquals(url + " main=" + mainFrame, expected, policy.decide(url, mainFrame).kind);
    }

    private void assertInApp(String expectedPath, String url) {
        Decision d = policy.decide(url, false);
        assertEquals(url, Kind.OPEN_IN_APP, d.kind);
        assertEquals(url, expectedPath, d.path);
    }

    @Test
    public void appOriginInMainFrameKeepsDefault() {
        assertKind(Kind.USE_DEFAULT, "https://app.scoutguide.net/l/1", true);
        assertKind(Kind.USE_DEFAULT, "https://app.scoutguide.net/map?c=40.7,-111.9,14", true);
        assertKind(Kind.USE_DEFAULT, "https://APP.scoutguide.net/feed", true);
    }

    @Test
    public void appOriginInSubFrameOpensInMainFrame() {
        assertInApp("/l/1", "https://app.scoutguide.net/l/1");
        assertInApp("/p/abc_1?x=1#y", "https://app.scoutguide.net/p/abc_1?x=1#y");
        assertInApp("/", "https://app.scoutguide.net");
        assertInApp("/map?c=40.7,-111.9,14&layers=homes", "https://app.scoutguide.net/map?c=40.7,-111.9,14&layers=homes");
    }

    @Test
    public void serverPathsInSubFrameOpenExternally() {
        String[] paths = {"/api/x", "/mcp", "/oauth/authorize", "/auth/login", "/.well-known/assetlinks.json",
            "/healthz", "/img/1", "/tiles/1/2/3.pbf"};
        for (String p : paths) {
            assertKind(Kind.OPEN_EXTERNAL, "https://app.scoutguide.net" + p, false);
        }
    }

    @Test
    public void unsafeAppUrlsInSubFrameOpenExternally() {
        assertKind(Kind.OPEN_EXTERNAL, "https://user@app.scoutguide.net/l/1", false);
        assertKind(Kind.OPEN_EXTERNAL, "https://app.scoutguide.net/x/../l/1", false);
        assertKind(Kind.OPEN_EXTERNAL, "https://app.scoutguide.net/./l/1", false);
    }

    @Test
    public void otherPortIsNotTheAppOrigin() {
        assertKind(Kind.OPEN_EXTERNAL, "https://app.scoutguide.net:8443/l/1", true);
        assertKind(Kind.OPEN_EXTERNAL, "https://app.scoutguide.net:443/l/1", false);
    }

    @Test
    public void otherHostsOpenExternally() {
        assertKind(Kind.OPEN_EXTERNAL, "https://www.redfin.com/UT/home/1", true);
        assertKind(Kind.OPEN_EXTERNAL, "https://www.zillow.com/homedetails/1", false);
        assertKind(Kind.OPEN_EXTERNAL, "http://example.com/", true);
        assertKind(Kind.OPEN_EXTERNAL, "http://app.scoutguide.net/l/1", true);
        assertKind(Kind.OPEN_EXTERNAL, "https://app.scoutguide.net.evil.example/l/1", false);
    }

    @Test
    public void systemAppSchemesOpenExternally() {
        assertKind(Kind.OPEN_EXTERNAL, "mailto:someone@example.com", true);
        assertKind(Kind.OPEN_EXTERNAL, "tel:+18015550100", true);
        assertKind(Kind.OPEN_EXTERNAL, "sms:+18015550100", false);
        assertKind(Kind.OPEN_EXTERNAL, "geo:40.7,-111.9?q=40.7,-111.9", true);
        assertKind(Kind.OPEN_EXTERNAL, "maps:?q=x", true);
    }

    @Test
    public void localPagesKeepDefault() {
        assertKind(Kind.USE_DEFAULT, "https://localhost/offline.html", true);
        assertKind(Kind.USE_DEFAULT, "about:blank", false);
        assertKind(Kind.USE_DEFAULT, "data:text/plain,x", false);
        assertKind(Kind.USE_DEFAULT, "blob:https://app.scoutguide.net/1234", false);
    }

    @Test
    public void dangerousSchemesAreBlocked() {
        assertKind(Kind.BLOCK, "intent://scan/#Intent;scheme=zxing;package=com.example;end", true);
        assertKind(Kind.BLOCK, "file:///sdcard/x.html", false);
        assertKind(Kind.BLOCK, "content://net.scoutguide.app.provider/x", true);
        assertKind(Kind.BLOCK, "javascript:alert(1)", true);
        assertKind(Kind.BLOCK, "android-app://com.example/https/x", true);
    }

    @Test
    public void malformedUrlsKeepDefault() {
        assertKind(Kind.USE_DEFAULT, "", true);
        assertKind(Kind.USE_DEFAULT, null, true);
        assertKind(Kind.USE_DEFAULT, "https://[bad/l/1", false);
        assertKind(Kind.USE_DEFAULT, "/relative/path", false);
    }

    @Test
    public void safeAppPathRules() {
        assertTrue(LinkPolicy.isSafeAppPath("/l/1"));
        assertTrue(LinkPolicy.isSafeAppPath("/"));
        assertTrue(LinkPolicy.isSafeAppPath("/feed?tab=new#top"));
        assertTrue(LinkPolicy.isSafeAppPath("/apiary"));
        assertFalse(LinkPolicy.isSafeAppPath(""));
        assertFalse(LinkPolicy.isSafeAppPath(null));
        assertFalse(LinkPolicy.isSafeAppPath("l/1"));
        assertFalse(LinkPolicy.isSafeAppPath("//evil.example/x"));
        assertFalse(LinkPolicy.isSafeAppPath("/l/1\n"));
        assertFalse(LinkPolicy.isSafeAppPath("/l\\1"));
        assertFalse(LinkPolicy.isSafeAppPath("/api"));
        assertFalse(LinkPolicy.isSafeAppPath("/api?x=1"));
        assertFalse(LinkPolicy.isSafeAppPath("/a/../api"));
        StringBuilder longPath = new StringBuilder("/l/");
        while (longPath.length() <= LinkPolicy.MAX_PATH_LENGTH) {
            longPath.append('1');
        }
        assertFalse(LinkPolicy.isSafeAppPath(longPath.toString()));
    }

    @Test
    public void appPathOfOtherUrlIsNull() {
        assertNull(LinkPolicy.appPath("https://evil.example/l/1"));
        assertNull(LinkPolicy.appPath("http://app.scoutguide.net/l/1"));
        assertEquals("/l/1", LinkPolicy.appPath("https://app.scoutguide.net/l/1"));
    }
}

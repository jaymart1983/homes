import Foundation
import WebKit

// Navigation delegate of the Scout Guide iPhone shell (MOB-02).
//
// Capacitor shows the local error page (server.errorPath) only when a load fails at the network level.
// When the phone has a network but the home server or the tunnel is down, Cloudflare answers with an
// HTTP 5xx page. That page has no retry control. This proxy then shows the local error page.
//
// - The proxy checks the HTTP status of each main-frame answer of the app host (ScoutLinkPolicy.showsErrorPage).
// - Each other delegate call goes to the Capacitor handler without a change.
// - This file uses only Foundation and WebKit, so that scout/mobile/tests/swift/run.sh can check it on a Mac.
final class ScoutNavigationProxy: NSObject, WKNavigationDelegate {
    /// WebKit reports a load that a policy stopped with this error (WebKitErrorFrameLoadInterruptedByPolicyChange).
    static let policyStopDomain = "WebKitErrorDomain"
    static let policyStopCode = 102
    /// The failure report of a stopped load arrives in this time, in seconds.
    static let stopReportWindow: TimeInterval = 2.0

    private let inner: WKNavigationDelegate
    private let errorURL: URL
    private let appHost: String
    private let log: (String) -> Void
    private var stoppedAt: Date?
    private var errorNavigation: WKNavigation?

    /// - Parameters:
    ///   - inner: the Capacitor navigation delegate. The proxy keeps it and sends each other call to it.
    ///   - errorURL: the URL of the local error page (Capacitor: config.errorPathURL).
    ///   - appHost: the host of the app. Tests give a local host.
    init(inner: WKNavigationDelegate, errorURL: URL, appHost: String = ScoutLinkPolicy.appHost,
         log: @escaping (String) -> Void = { _ in }) {
        self.inner = inner
        self.errorURL = errorURL
        self.appHost = appHost
        self.log = log
        super.init()
    }

    // WebKit asks one time, when the delegate is set, which methods exist. Answer for both objects.
    override func responds(to aSelector: Selector!) -> Bool {
        return super.responds(to: aSelector) || inner.responds(to: aSelector)
    }

    // A method that this class does not have goes to the Capacitor handler.
    override func forwardingTarget(for aSelector: Selector!) -> Any? {
        return inner.responds(to: aSelector) ? inner : super.forwardingTarget(for: aSelector)
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let status = (navigationResponse.response as? HTTPURLResponse)?.statusCode ?? 0
        let host = navigationResponse.response.url?.host
        guard ScoutLinkPolicy.showsErrorPage(isMainFrame: navigationResponse.isForMainFrame, host: host,
                                             status: status, appHost: appHost) else {
            decisionHandler(.allow)
            return
        }
        log("Scout shell: the app server answered with status \(status). The shell shows the local error page.")
        // Stop the load of the server error page. Then load the local error page one time.
        stoppedAt = Date()
        errorNavigation = nil
        decisionHandler(.cancel)
        errorNavigation = webView.load(URLRequest(url: errorURL))
    }

    // The force unwrap is part of the protocol declaration.
    // swiftlint:disable:next implicitly_unwrapped_optional
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        // The load that this proxy stopped also reports a failure. Capacitor must not load the error page
        // a second time for it. A second load stops the first one, and that gives a new failure report.
        if let stopped = stoppedAt, navigation !== errorNavigation {
            stoppedAt = nil
            if Date().timeIntervalSince(stopped) < ScoutNavigationProxy.stopReportWindow {
                return
            }
        }
        let nsError = error as NSError
        if nsError.domain == ScoutNavigationProxy.policyStopDomain, nsError.code == ScoutNavigationProxy.policyStopCode,
           navigation !== errorNavigation {
            return
        }
        inner.webView?(webView, didFailProvisionalNavigation: navigation, withError: error)
    }
}

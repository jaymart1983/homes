import Foundation

// Link policy of the Scout Guide iPhone shell (MOB-02, PLAN.md section 7.5).
// It uses the same rules as scout/mobile/src/links.ts. Keep both in agreement.
// This file uses only Foundation, so that scout/mobile/tests/swift/run.sh can test it without Xcode.
enum ScoutLinkDecision: Equatable {
    /// Let Capacitor decide (default behavior).
    case useDefault
    /// Open the URL in the system app (Safari, Mail, Phone, Maps).
    case openExternal
    /// Open this app path in the main frame of the web view.
    case openInApp(path: String)
}

enum ScoutLinkPolicy {
    static let appHost = "app.scoutguide.net"
    static let maxPathLength = 2048

    private static let externalSchemes: Set<String> = ["http", "https", "mailto", "tel", "sms", "maps", "facetime"]
    private static let notAViewPrefixes = ["api", "mcp", "oauth", "auth", ".well-known", "healthz", "img", "tiles"]

    /// Decide what the shell does when the person taps a link.
    static func decide(url: URL, isMainFrame: Bool) -> ScoutLinkDecision {
        guard let scheme = url.scheme?.lowercased(), externalSchemes.contains(scheme) else {
            return .useDefault
        }
        if scheme == "https", url.host?.lowercased() == appHost, url.port == nil {
            if isMainFrame {
                return .useDefault
            }
            if let path = appPath(of: url) {
                return .openInApp(path: path)
            }
            return .openExternal
        }
        return .openExternal
    }

    /// Tell if the shell replaces the page with the local error page after an HTTP answer.
    /// - Only a main-frame answer of the app host counts. An image, an API call or a mail frame does not change the page.
    /// - A status below 500 (for example 401, 403 or 404) is an answer of the app. The server page stays.
    /// - A status of 500 or more means that the app server or the tunnel does not work.
    /// The Android shell uses the same rule (ShellRules.showsErrorPage).
    static func showsErrorPage(isMainFrame: Bool, host: String?, status: Int, appHost: String = ScoutLinkPolicy.appHost) -> Bool {
        return isMainFrame && host?.lowercased() == appHost.lowercased() && status >= 500 && status <= 599
    }

    /// Return the path, query and fragment of a URL on the app origin, or nil.
    static func appPath(of url: URL) -> String? {
        guard url.scheme?.lowercased() == "https", url.host?.lowercased() == appHost, url.port == nil,
              url.user == nil, url.password == nil else {
            return nil
        }
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return nil
        }
        var path = components.percentEncodedPath
        if path.isEmpty {
            path = "/"
        }
        if let query = components.percentEncodedQuery {
            path += "?" + query
        }
        if let fragment = components.percentEncodedFragment {
            path += "#" + fragment
        }
        return isSafeAppPath(path) ? path : nil
    }

    /// True if the text is a path in the app that the shell can open as a view.
    static func isSafeAppPath(_ path: String) -> Bool {
        if path.isEmpty || path.count > maxPathLength || !path.hasPrefix("/") || path.hasPrefix("//") {
            return false
        }
        for scalar in path.unicodeScalars where scalar.value < 0x20 || scalar.value == 0x7F || scalar == "\\" {
            return false
        }
        let firstSegment = path.dropFirst().split(separator: "/", maxSplits: 1, omittingEmptySubsequences: false)
            .first.map { String($0) } ?? ""
        let segmentName = firstSegment.split(whereSeparator: { $0 == "?" || $0 == "#" }).first.map { String($0) } ?? ""
        if notAViewPrefixes.contains(segmentName) {
            return false
        }
        // A dot segment can move the path out of the app. The browser removes it. The shell refuses it.
        let pathOnly = path.split(whereSeparator: { $0 == "?" || $0 == "#" }).first.map { String($0) } ?? path
        for segment in pathOnly.split(separator: "/") where segment == ".." || segment == "." {
            return false
        }
        return true
    }
}

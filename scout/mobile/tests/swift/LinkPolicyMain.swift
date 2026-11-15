import Foundation

// Tests of ScoutLinkPolicy.swift without Xcode. run.sh compiles this file with the policy file and runs it.
// The cases agree with scout/mobile/tests/links.test.ts.

var failures = 0

func check(_ condition: Bool, _ name: String) {
    if !condition {
        failures += 1
        print("FAIL: \(name)")
    }
}

func decide(_ text: String, main: Bool) -> ScoutLinkDecision {
    guard let url = URL(string: text) else {
        return .useDefault
    }
    return ScoutLinkPolicy.decide(url: url, isMainFrame: main)
}

// Other hosts and system schemes open in the system app.
check(decide("https://www.example.org/a", main: true) == .openExternal, "other host, main frame")
check(decide("https://www.example.org/a", main: false) == .openExternal, "other host, sub-frame")
check(decide("http://app.scoutguide.net/l/1", main: true) == .openExternal, "http app host")
check(decide("https://app.scoutguide.net.evil.example/l/1", main: true) == .openExternal, "look-alike host")
check(decide("https://app.scoutguide.net:8443/l/1", main: true) == .openExternal, "app host with a port")
check(decide("mailto:someone@example.org", main: false) == .openExternal, "mailto")
check(decide("tel:+18015550100", main: true) == .openExternal, "tel")

// App links stay in the app.
check(decide("https://app.scoutguide.net/l/1", main: true) == .useDefault, "app link, main frame")
check(decide("https://APP.scoutguide.net/l/1", main: true) == .useDefault, "app link, upper case host")
check(decide("https://app.scoutguide.net/l/1", main: false) == .openInApp(path: "/l/1"), "app link, sub-frame")
check(decide("https://app.scoutguide.net/map?c=40.7,-111.9,12#x", main: false)
      == .openInApp(path: "/map?c=40.7,-111.9,12#x"), "app link with query and fragment")
check(decide("https://app.scoutguide.net", main: false) == .openInApp(path: "/"), "app root")
check(decide("https://app.scoutguide.net/api/x", main: false) == .openExternal, "API link from a sub-frame")
check(decide("https://app.scoutguide.net/l/../api/x", main: false) == .openExternal, "dot segment")
check(decide("https://user:pw@app.scoutguide.net/l/1", main: false) == .openExternal, "user info")

// Local and inline schemes keep the default.
for text in ["capacitor://localhost/offline.html", "about:blank", "data:text/plain,x", "blob:https://app.scoutguide.net/1"] {
    check(decide(text, main: false) == .useDefault, "default for \(text)")
}

// Path rules.
check(ScoutLinkPolicy.isSafeAppPath("/l/123"), "safe path")
check(!ScoutLinkPolicy.isSafeAppPath("//evil.example"), "protocol-relative path")
check(!ScoutLinkPolicy.isSafeAppPath("/a\\b"), "backslash")
check(!ScoutLinkPolicy.isSafeAppPath("/l/1\n"), "control character")
check(!ScoutLinkPolicy.isSafeAppPath("/mcp"), "mcp")
check(!ScoutLinkPolicy.isSafeAppPath("/api?x=1"), "api with query")
check(!ScoutLinkPolicy.isSafeAppPath("/" + String(repeating: "a", count: 2048)), "too long")

// Error page after an HTTP answer (server stopped, network on).
let host = "app.scoutguide.net"
for status in [500, 502, 503, 504, 520, 523, 530, 599] {
    check(ScoutLinkPolicy.showsErrorPage(isMainFrame: true, host: host, status: status), "status \(status) shows the error page")
}
for status in [0, 200, 204, 301, 304, 401, 403, 404, 429, 499, 600] {
    check(!ScoutLinkPolicy.showsErrorPage(isMainFrame: true, host: host, status: status), "status \(status) keeps the page")
}
check(ScoutLinkPolicy.showsErrorPage(isMainFrame: true, host: "APP.scoutguide.net", status: 502), "upper case host")
check(!ScoutLinkPolicy.showsErrorPage(isMainFrame: false, host: host, status: 502), "a sub-frame keeps the page")
check(!ScoutLinkPolicy.showsErrorPage(isMainFrame: true, host: "www.example.org", status: 502), "an other host keeps the page")
check(!ScoutLinkPolicy.showsErrorPage(isMainFrame: true, host: "app.scoutguide.net.evil.example", status: 502), "a look-alike host keeps the page")
check(!ScoutLinkPolicy.showsErrorPage(isMainFrame: true, host: "localhost", status: 502), "the local error page keeps the page")
check(!ScoutLinkPolicy.showsErrorPage(isMainFrame: true, host: nil, status: 502), "no host keeps the page")

if failures > 0 {
    print("ScoutLinkPolicy: \(failures) check(s) failed.")
    exit(1)
}
print("ScoutLinkPolicy: all checks passed.")

import Foundation
import WebKit

// Test of ScoutNavigationProxy.swift with a real WKWebView on a Mac. run-webkit.sh compiles and runs it.
// A local test server (navigation_server.py) gives the HTTP answers. The test sends no request to another host.
// Arguments: <base URL of the test server> <URL with a closed port> <file URL of a local error page>

final class RecordingDelegate: NSObject, WKNavigationDelegate {
    var finished: [String] = []
    var failedProvisional = 0
    var onEvent: (() -> Void)?

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        finished.append(webView.url?.absoluteString ?? "")
        onEvent?()
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        failedProvisional += 1
        onEvent?()
    }
}

var failures = 0

func check(_ condition: Bool, _ name: String) {
    if !condition {
        failures += 1
        print("FAIL: \(name)")
    }
}

/// Run the main loop until the condition is true or the time ends.
func wait(_ seconds: TimeInterval, until done: () -> Bool) {
    let end = Date().addingTimeInterval(seconds)
    while !done() && Date() < end {
        RunLoop.main.run(mode: .default, before: Date().addingTimeInterval(0.05))
    }
}

let args = CommandLine.arguments
guard args.count == 4, let base = URL(string: args[1]), let closed = URL(string: args[2]),
      let errorURL = URL(string: args[3]), let host = base.host else {
    print("Usage: navigation-proxy-tests <server URL> <closed port URL> <error page URL>")
    exit(2)
}

let inner = RecordingDelegate()
var logs: [String] = []
let proxy = ScoutNavigationProxy(inner: inner, errorURL: errorURL, appHost: host) { logs.append($0) }
let webView = WKWebView(frame: CGRect(x: 0, y: 0, width: 320, height: 480), configuration: WKWebViewConfiguration())
webView.navigationDelegate = proxy

func load(_ url: URL, expectFinished count: Int) {
    let before = inner.finished.count + inner.failedProvisional
    webView.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData))
    wait(15) { inner.finished.count + inner.failedProvisional >= before + count }
    // Let a late second event arrive, if there is one.
    wait(0.5) { false }
}

// 1. A 200 answer of the app host stays.
load(base.appendingPathComponent("ok"), expectFinished: 1)
check(webView.url?.path == "/ok", "a 200 answer stays, URL is \(webView.url?.absoluteString ?? "nil")")
check(inner.finished.count == 1, "the Capacitor handler gets didFinish through the proxy")
check(inner.failedProvisional == 0, "no failure for a 200 answer")

// 2. A 404 answer is an answer of the app. It stays.
load(base.appendingPathComponent("missing"), expectFinished: 1)
check(webView.url?.path == "/missing", "a 404 answer stays")
check(logs.isEmpty, "no error page for a 404 answer")

// 3. A 503 answer in the main frame gives the local error page, one time.
for (index, path) in ["down", "bad-gateway"].enumerated() {
    let finishedBefore = inner.finished.count
    load(base.appendingPathComponent(path), expectFinished: 1)
    check(webView.url == errorURL, "/\(path) shows the local error page, URL is \(webView.url?.absoluteString ?? "nil")")
    check(inner.finished.count == finishedBefore + 1, "/\(path): the error page loads one time, not \(inner.finished.count - finishedBefore) times")
    check(inner.failedProvisional == 0, "/\(path): the Capacitor handler gets no failure for the stopped load")
    check(logs.count == index + 1, "/\(path): one log line")
}

// 4. A 503 answer in a sub-frame does not change the page.
let finishedBeforeFrame = inner.finished.count
load(base.appendingPathComponent("frame"), expectFinished: 1)
wait(1.5) { false }
check(webView.url?.path == "/frame", "a 5xx answer in a sub-frame keeps the page")
check(inner.finished.count == finishedBeforeFrame + 1, "the page with the frame loads one time")
check(logs.count == 2, "no log line for a sub-frame")

// 5. A network failure still goes to the Capacitor handler. Capacitor then shows the error page.
load(closed, expectFinished: 1)
check(inner.failedProvisional == 1, "a network failure goes to the Capacitor handler, count is \(inner.failedProvisional)")

if failures > 0 {
    print("ScoutNavigationProxy: \(failures) check(s) failed.")
    exit(1)
}
print("ScoutNavigationProxy: all checks passed.")

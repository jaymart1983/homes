import UIKit
import WebKit
import Capacitor

// Main view controller of the Scout Guide iPhone shell (MOB-02).
// - It adds the shell script public/scout-shell.js (built from scout/mobile/src/shell.ts) to each main-frame page.
//   The script runs only on https://app.scoutguide.net. It connects the native plugins to the web app.
// - It registers the local plugin ScoutShellPlugin (link policy and build information).
// - It puts ScoutNavigationProxy before the Capacitor navigation delegate. The proxy shows the local error
//   page when the app server answers the main frame with an HTTP status of 500 or more.
class ScoutBridgeViewController: CAPBridgeViewController {
    // WKWebView keeps its navigation delegate with a weak reference. This property keeps the proxy.
    private var navigationProxy: ScoutNavigationProxy?

    override func webViewConfiguration(for instanceConfiguration: InstanceConfiguration) -> WKWebViewConfiguration {
        let configuration = super.webViewConfiguration(for: instanceConfiguration)
        if let source = ScoutBridgeViewController.shellScript() {
            // Capacitor adds its bridge at document start. This script runs at document end, after the bridge.
            let script = WKUserScript(source: source, injectionTime: .atDocumentEnd, forMainFrameOnly: true)
            configuration.userContentController.addUserScript(script)
        } else {
            CAPLog.print("Scout shell: public/scout-shell.js is missing. Run npm run sync:ios in scout/mobile.")
        }
        return configuration
    }

    override func capacitorDidLoad() {
        super.capacitorDidLoad()
        bridge?.registerPluginInstance(ScoutShellPlugin())
        installNavigationProxy()
    }

    private func installNavigationProxy() {
        guard let webView = webView, let capacitorDelegate = webView.navigationDelegate,
              let errorURL = bridge?.config.errorPathURL else {
            CAPLog.print("Scout shell: no error page is set. The shell does not check the HTTP status.")
            return
        }
        let proxy = ScoutNavigationProxy(inner: capacitorDelegate, errorURL: errorURL) { message in
            CAPLog.print(message)
        }
        navigationProxy = proxy
        webView.navigationDelegate = proxy
    }

    private static func shellScript() -> String? {
        guard let url = Bundle.main.url(forResource: "scout-shell", withExtension: "js", subdirectory: "public") else {
            return nil
        }
        return try? String(contentsOf: url, encoding: .utf8)
    }
}

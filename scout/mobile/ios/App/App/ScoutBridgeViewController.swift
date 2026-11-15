import UIKit
import WebKit
import Capacitor

// Main view controller of the Scout Guide iPhone shell (MOB-02).
// - It adds the shell script public/scout-shell.js (built from scout/mobile/src/shell.ts) to each main-frame page.
//   The script runs only on https://app.scoutguide.net. It connects the native plugins to the web app.
// - It registers the local plugin ScoutShellPlugin (link policy and build information).
class ScoutBridgeViewController: CAPBridgeViewController {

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
    }

    private static func shellScript() -> String? {
        guard let url = Bundle.main.url(forResource: "scout-shell", withExtension: "js", subdirectory: "public") else {
            return nil
        }
        return try? String(contentsOf: url, encoding: .utf8)
    }
}

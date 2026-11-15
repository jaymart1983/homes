import UIKit
import WebKit
import Capacitor

// Local Capacitor plugin of the Scout Guide iPhone shell (MOB-02).
// - Link taps: a link to another host opens in the system app. A mail message link must not load in the
//   mail frame or in the main web view. A link to the app origin from a sub-frame opens the view in the
//   main frame (event "appLink" to scout/mobile/src/shell.ts).
// - info(): the build number and the version for the TestFlight reminder.
@objc(ScoutShellPlugin)
public class ScoutShellPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "ScoutShellPlugin"
    public let jsName = "ScoutShell"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "info", returnType: CAPPluginReturnPromise)
    ]

    @objc func info(_ call: CAPPluginCall) {
        let bundle = Bundle.main
        call.resolve([
            "build": bundle.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "",
            "version": bundle.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
        ])
    }

    // Capacitor asks each plugin first. Return true to cancel the load, nil to use the default rules.
    override public func shouldOverrideLoad(_ navigationAction: WKNavigationAction) -> NSNumber? {
        // Only a tap on a link. Script navigation and frame loads keep the default rules.
        guard navigationAction.navigationType == .linkActivated, let url = navigationAction.request.url else {
            return nil
        }
        let isMainFrame = navigationAction.targetFrame?.isMainFrame ?? true
        switch ScoutLinkPolicy.decide(url: url, isMainFrame: isMainFrame) {
        case .useDefault:
            return nil
        case .openExternal:
            DispatchQueue.main.async {
                UIApplication.shared.open(url, options: [:], completionHandler: nil)
            }
            return NSNumber(value: true)
        case .openInApp(let path):
            notifyListeners("appLink", data: ["path": path])
            return NSNumber(value: true)
        }
    }
}

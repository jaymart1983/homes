import UIKit
import UserNotifications
import WebKit
import Capacitor

// Local Capacitor plugin of the Scout Guide iPhone shell (MOB-02).
// - Link taps: a link to another host opens in the system app. A mail message link must not load in the
//   mail frame or in the main web view. A link to the app origin from a sub-frame opens the view in the
//   main frame (event "appLink" to scout/mobile/src/shell.ts).
// - info(): the build number and the version for the TestFlight reminder.
// - setBadge(count): the number on the app icon. It is the count of unread notifications (Profile button).
//   A push with a badge value also sets it (aps.badge). The count 0 also removes the delivered File and AiR notifications.
@objc(ScoutShellPlugin)
public class ScoutShellPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "ScoutShellPlugin"
    public let jsName = "ScoutShell"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "info", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "setBadge", returnType: CAPPluginReturnPromise)
    ]

    /// The largest badge number. The server uses the same limit (scout/scout/jobs/push.py, MAX_BADGE).
    static let maxBadge = 9999
    /// The server sets the APNs thread-id to the notification kind. File kinds start with "file.", AiR kinds with "air.".
    static let filesThreadPrefixes = ["file.", "air."]

    @objc func info(_ call: CAPPluginCall) {
        let bundle = Bundle.main
        call.resolve([
            "build": bundle.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "",
            "version": bundle.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
        ])
    }

    // Set the number on the app icon. The shell script (scout/mobile/src/push.ts) checks the count first.
    @objc func setBadge(_ call: CAPPluginCall) {
        guard let value = call.getInt("count"), value >= 0 else {
            call.reject("The count must be a whole number from 0.")
            return
        }
        let count = min(value, ScoutShellPlugin.maxBadge)
        let center = UNUserNotificationCenter.current()
        DispatchQueue.main.async {
            if #available(iOS 16.0, *) {
                center.setBadgeCount(count) { _ in }
            } else {
                UIApplication.shared.applicationIconBadgeNumber = count
            }
        }
        if count == 0 {
            // No unread notifications: remove the File and AiR notifications from the list. Other alerts stay.
            center.getDeliveredNotifications { delivered in
                let ids = delivered
                    .filter { n in ScoutShellPlugin.filesThreadPrefixes.contains { n.request.content.threadIdentifier.hasPrefix($0) } }
                    .map { $0.request.identifier }
                if !ids.isEmpty {
                    center.removeDeliveredNotifications(withIdentifiers: ids)
                }
            }
        }
        call.resolve(["count": count])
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

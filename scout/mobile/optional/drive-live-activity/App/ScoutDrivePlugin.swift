// Capacitor plugin "ScoutDrive" of the background drive mode (OPT-DRIVE). App target only.
// The web bridge is scout/web/src/lib/drive-background/bridge.ts.
//
// Switches (each one is off by default):
// 1. Info.plist key ScoutDriveBackgroundEnabled. When it is false or absent, each method except status rejects.
// 2. Info.plist key ScoutDriveNativeFallbackEnabled. When it is false or absent, the native fallback never runs.
//
// Work split:
// - The plugin starts the location session and sends each position to the web code as a "position" event.
// - The web code finds the nearest listings in the loaded GeoJSON and calls notify, updateActivity and ack.
// - iOS can suspend the JavaScript of the web view in the background. The sources do not agree (design 10.5).
//   When no ack comes for ackTimeout seconds in the background, the native fallback asks GET /api/near
//   and applies ScoutDriveRules. This needs the fallback switch and the near:read token of AA-01.
// - The plugin holds the one alert gate of the session (fallbackGate). A notice of the web code goes through it too.
//   Thus the web path and the fallback path never alert two times for one listing, and they share the count and the interval.
//
// Each method runs its work on the main queue. CLLocationManager and ActivityKit state stay on the main queue.

import ActivityKit
import Capacitor
import CoreLocation
import Foundation
import os
import UIKit
import UserNotifications

/// The plugin needs iOS 17 for CLBackgroundActivitySession. Register it only on iOS 17 or later.
@available(iOS 17.0, *)
@objc(ScoutDrivePlugin)
public class ScoutDrivePlugin: CAPPlugin, CAPBridgedPlugin, CLLocationManagerDelegate {
    public let identifier = "ScoutDrivePlugin"
    public let jsName = "ScoutDrive"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "status", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "start", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stop", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "notify", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "updateActivity", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "endActivity", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "ack", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "markSeen", returnType: CAPPluginReturnPromise),
    ]

    /// Seconds with no ack from the web code before the native fallback starts (estimate).
    static let ackTimeout: TimeInterval = 20
    /// Minimum movement between two fallback requests in meters (estimate). AA-01 gives 150 m to 300 m.
    static let fallbackMinMoveM: CLLocationDistance = 250
    /// A Live Activity state is stale after this time with no update.
    static let staleAfter: TimeInterval = 600

    private let log = Logger(subsystem: "net.scoutguide.app", category: "drive")
    private var manager: CLLocationManager?
    private var backgroundSession: CLBackgroundActivitySession?
    private var activity: Activity<ScoutDriveAttributes>?
    private var running = false
    private var lastAck = Date.distantPast
    private var fallbackGate = ScoutDriveAlertGate()
    private var lastFallbackLocation: CLLocation?
    private var fallbackTask: Task<Void, Never>?
    private var lastFallbackActivity = Date.distantPast
    private let nearClient = ScoutNearClient()

    static var switchOn: Bool { infoBool("ScoutDriveBackgroundEnabled") }
    static var fallbackOn: Bool { infoBool("ScoutDriveNativeFallbackEnabled") }

    private static func infoBool(_ key: String) -> Bool {
        (Bundle.main.object(forInfoDictionaryKey: key) as? Bool) ?? false
    }

    // MARK: Methods for the web code

    @objc func status(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            let location = Self.authorizationText((self.manager ?? CLLocationManager()).authorizationStatus)
            let activities = ActivityAuthorizationInfo().areActivitiesEnabled
            UNUserNotificationCenter.current().getNotificationSettings { settings in
                call.resolve([
                    "enabled": Self.switchOn,
                    "location": location,
                    "activitiesEnabled": activities,
                    "notificationsEnabled": settings.authorizationStatus == .authorized,
                ])
            }
        }
    }

    @objc func start(_ call: CAPPluginCall) {
        guard requireSwitch(call) else { return }
        let distanceFilter = call.getDouble("distanceFilterM") ?? 25
        let wantActivity = call.getBool("liveActivity") ?? false
        let initial = Self.decodeState(call.getObject("initialState").map { $0 as [String: Any] })
        let shownIds = Self.intList(call.getArray("shownIds"))
        DispatchQueue.main.async {
            guard UIApplication.shared.applicationState == .active else {
                call.reject("Start the drive mode while the app is visible.")
                return
            }
            let m = self.manager ?? CLLocationManager()
            self.manager = m
            m.delegate = self
            switch m.authorizationStatus {
            case .denied, .restricted:
                call.reject("Location permission is off. Turn it on in the iPhone settings.")
                return
            case .notDetermined:
                // Location updates start after the person gives permission.
                m.requestWhenInUseAuthorization()
            default:
                break
            }
            m.desiredAccuracy = kCLLocationAccuracyBest
            m.distanceFilter = max(5, distanceFilter)
            m.activityType = .automotiveNavigation
            m.pausesLocationUpdatesAutomatically = false
            // This line stops the app when Info.plist has no UIBackgroundModes "location".
            m.allowsBackgroundLocationUpdates = true
            m.showsBackgroundLocationIndicator = true
            self.backgroundSession = CLBackgroundActivitySession()
            m.startUpdatingLocation()
            self.running = true
            self.lastAck = Date()
            self.fallbackGate = ScoutDriveAlertGate()
            self.fallbackGate.markSeen(shownIds)
            self.lastFallbackLocation = nil
            UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, error in
                if let error { self.log.error("The notification permission request failed: \(error.localizedDescription, privacy: .public)") }
            }
            if wantActivity { self.startActivity(initial) }
            self.log.info("The background drive mode started.")
            call.resolve()
        }
    }

    @objc func stop(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            self.stopSession()
            call.resolve()
        }
    }

    @objc func notify(_ call: CAPPluginCall) {
        guard requireSwitch(call) else { return }
        guard let id = call.getInt("listingId"), let title = call.getString("title"),
              let body = call.getString("body"), let path = call.getString("path"), path.hasPrefix("/l/")
        else {
            call.reject("The notice has a missing or bad value.")
            return
        }
        DispatchQueue.main.async {
            // The shared gate stops a second alert for one listing, a short interval and too many alerts.
            // A stopped notice is not an error. The web code continues.
            guard self.running, self.fallbackGate.admit(id, now: Date()) else {
                call.resolve(["posted": false])
                return
            }
            self.postNotice(id: id, title: title, body: body, path: path) { error in
                if let error { call.reject("The notification was not added: \(error.localizedDescription)") } else { call.resolve(["posted": true]) }
            }
        }
    }

    @objc func markSeen(_ call: CAPPluginCall) {
        guard requireSwitch(call) else { return }
        let ids = Self.intList(call.getArray("ids"))
        DispatchQueue.main.async {
            self.fallbackGate.markSeen(ids)
            call.resolve()
        }
    }

    @objc func updateActivity(_ call: CAPPluginCall) {
        guard requireSwitch(call) else { return }
        guard let state = Self.decodeState(call.options as? [String: Any]) else {
            call.reject("The Live Activity state is not valid.")
            return
        }
        DispatchQueue.main.async {
            self.pushActivity(state)
            call.resolve()
        }
    }

    @objc func endActivity(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            self.endActivityNow()
            call.resolve()
        }
    }

    @objc func ack(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            self.lastAck = Date()
            call.resolve()
        }
    }

    // MARK: Location

    public func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard running, let loc = locations.last else { return }
        notifyListeners("position", data: [
            "lat": loc.coordinate.latitude,
            "lon": loc.coordinate.longitude,
            "accuracy": loc.horizontalAccuracy,
            "timestamp": (loc.timestamp.timeIntervalSince1970 * 1000).rounded(),
        ])
        runFallbackIfNeeded(loc)
    }

    public func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        log.error("The location session reported an error: \(error.localizedDescription, privacy: .public)")
    }

    public func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        if running, manager.authorizationStatus == .denied || manager.authorizationStatus == .restricted {
            log.info("The person turned off the location permission. The drive mode stops.")
            stopSession()
        }
    }

    // MARK: Native fallback

    private func runFallbackIfNeeded(_ loc: CLLocation) {
        guard Self.fallbackOn,
              UIApplication.shared.applicationState == .background,
              Date().timeIntervalSince(lastAck) > Self.ackTimeout,
              loc.horizontalAccuracy >= 0, loc.horizontalAccuracy <= ScoutDriveRules.maxAccuracyM,
              Date().timeIntervalSince(loc.timestamp) <= ScoutDriveRules.maxPositionAge,
              fallbackTask == nil
        else { return }
        if let last = lastFallbackLocation, loc.distance(from: last) < Self.fallbackMinMoveM { return }
        lastFallbackLocation = loc
        let lat = loc.coordinate.latitude
        let lon = loc.coordinate.longitude
        fallbackTask = Task { @MainActor in
            defer { self.fallbackTask = nil }
            do {
                let nearby = try await self.nearClient.nearest(lat: lat, lon: lon, limit: ScoutDriveRules.nearestLimit)
                let now = Date()
                if let pick = self.fallbackGate.consider(nearby, now: now) {
                    let n = ScoutDriveRules.notice(for: pick)
                    self.postNotice(id: pick.id, title: n.title, body: n.body, path: n.path) { _ in }
                }
                if self.activity != nil, now.timeIntervalSince(self.lastFallbackActivity) >= ScoutDriveRules.activityMinInterval {
                    self.lastFallbackActivity = now
                    self.pushActivity(ScoutDriveRules.activityState(nearby, now: now))
                }
            } catch {
                self.log.error("The native fallback failed: \(String(describing: error), privacy: .public)")
            }
        }
    }

    // MARK: Helpers

    private func requireSwitch(_ call: CAPPluginCall) -> Bool {
        if Self.switchOn { return true }
        call.reject("The background drive mode is off in this app build.")
        return false
    }

    private func stopSession() {
        manager?.stopUpdatingLocation()
        manager?.allowsBackgroundLocationUpdates = false
        backgroundSession?.invalidate()
        backgroundSession = nil
        fallbackTask?.cancel()
        fallbackTask = nil
        if running { log.info("The background drive mode stopped.") }
        running = false
        endActivityNow()
    }

    private func postNotice(id: Int, title: String, body: String, path: String, done: @escaping (Error?) -> Void) {
        let content = UNMutableNotificationContent()
        content.title = String(title.prefix(80))
        content.body = String(body.prefix(180))
        content.sound = .default
        content.threadIdentifier = "scout-drive"
        // MOB-02 opens this path in the web view when the person taps the notification.
        content.userInfo = ["scoutPath": path]
        let request = UNNotificationRequest(identifier: "scout-drive-\(id)", content: content, trigger: nil)
        UNUserNotificationCenter.current().add(request, withCompletionHandler: done)
    }

    private func startActivity(_ state: ScoutDriveAttributes.ContentState?) {
        guard ActivityAuthorizationInfo().areActivitiesEnabled else {
            log.info("Live Activities are off for this app. The drive mode continues with no Live Activity.")
            return
        }
        endActivityNow()
        let first = state ?? ScoutDriveAttributes.ContentState(
            updatedAt: Int(Date().timeIntervalSince1970), nearbyCount: 0, items: []
        )
        do {
            activity = try Activity.request(
                attributes: ScoutDriveAttributes(title: "Drive with me"),
                content: ActivityContent(state: first, staleDate: Date().addingTimeInterval(Self.staleAfter)),
                pushType: nil
            )
        } catch {
            log.error("The Live Activity did not start: \(error.localizedDescription, privacy: .public)")
        }
    }

    private func pushActivity(_ state: ScoutDriveAttributes.ContentState) {
        guard let activity else { return }
        let content = ActivityContent(state: state, staleDate: Date().addingTimeInterval(Self.staleAfter))
        Task { await activity.update(content) }
    }

    private func endActivityNow() {
        guard let current = activity else { return }
        activity = nil
        Task { await current.end(nil, dismissalPolicy: .immediate) }
    }

    private static func decodeState(_ object: [String: Any]?) -> ScoutDriveAttributes.ContentState? {
        guard let object, JSONSerialization.isValidJSONObject(object),
              let data = try? JSONSerialization.data(withJSONObject: object)
        else { return nil }
        guard let state = try? JSONDecoder().decode(ScoutDriveAttributes.ContentState.self, from: data),
              state.items.count <= ScoutDriveRules.activityItems
        else { return nil }
        return state
    }

    /// Read a list of listing IDs from the web code. Each value that is not a whole number is ignored.
    private static func intList(_ values: JSArray?) -> [Int] {
        (values ?? []).compactMap { v in
            if let n = v as? NSNumber { return n.intValue }
            return v as? Int
        }
    }

    private static func authorizationText(_ s: CLAuthorizationStatus) -> String {
        switch s {
        case .notDetermined: return "notDetermined"
        case .denied: return "denied"
        case .restricted: return "restricted"
        case .authorizedWhenInUse: return "whenInUse"
        case .authorizedAlways: return "always"
        @unknown default: return "unknown"
        }
    }
}

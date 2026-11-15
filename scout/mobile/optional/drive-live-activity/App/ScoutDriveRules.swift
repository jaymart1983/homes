// Alert rules and texts of the native fallback (OPT-DRIVE). App target only.
// This file is a copy of scout/web/src/lib/drive-background/rules.ts and activity.ts.
// Keep the values the same on both sides. The web unit tests are the reference.

import CoreLocation
import Foundation

enum ScoutDriveRules {
    static let nearestLimit = 4
    static let alertRadiusM = 800.0
    static let alertMinInterval: TimeInterval = 60
    static let maxAlertsPerSession = 30
    static let maxAccuracyM = 200.0
    static let activityMinInterval: TimeInterval = 15
    /// Ignore a position that is older than this time (estimate). The web value is maxPositionAgeMs.
    static let maxPositionAge: TimeInterval = 30
    /// Tolerance for the interval check of a web alert (estimate).
    /// The web gate keeps 60 seconds by its own clock. The bridge delay can make the native gap a little shorter.
    static let webAlertIntervalSlack: TimeInterval = 5
    static let activityItems = 3
    static let fieldMax = 24
    /// "marked": alert only for a listing with a mark. "any": alert for each eligible listing.
    static let alertOnMarkedOnly = true

    static func distanceText(_ m: Double) -> String {
        guard m.isFinite, m >= 0 else { return "" }
        let miles = m / 1609.344
        if miles < 0.1 {
            let feet = max(50, Int((m * 3.28084 / 50).rounded()) * 50)
            return "\(feet) ft"
        }
        if miles < 10 { return String(format: "%.1f mi", miles) }
        return "\(Int(miles.rounded())) mi"
    }

    static func priceShort(_ v: Double?) -> String {
        guard let v, v.isFinite, v > 0 else { return "Price unknown" }
        if v >= 1_000_000 {
            var s = String(format: "%.2f", v / 1_000_000)
            while s.hasSuffix("0") { s.removeLast() }
            if s.hasSuffix(".") { s.removeLast() }
            return "$\(s)M"
        }
        if v >= 1_000 { return "$\(Int((v / 1_000).rounded()))k" }
        return "$\(Int(v.rounded()))"
    }

    static func factsText(beds: Double?, baths: Double?, sqft: Double? = nil) -> String {
        var parts: [String] = []
        if let beds { parts.append("\(number(beds)) bd") }
        if let baths { parts.append("\(number(baths)) ba") }
        if let sqft, sqft.isFinite, let text = grouped.string(from: NSNumber(value: sqft.rounded())) {
            parts.append("\(text) sqft")
        }
        return parts.joined(separator: " ")
    }

    /// Full price text, for example "$625,000". The web code uses Intl.NumberFormat en-US.
    static func priceFull(_ v: Double?) -> String {
        guard let v, v.isFinite else { return "Price unknown" }
        return usd.string(from: NSNumber(value: v)) ?? "Price unknown"
    }

    private static let usd: NumberFormatter = {
        let f = NumberFormatter()
        f.locale = Locale(identifier: "en_US")
        f.numberStyle = .currency
        f.maximumFractionDigits = 0
        return f
    }()

    private static let grouped: NumberFormatter = {
        let f = NumberFormatter()
        f.locale = Locale(identifier: "en_US")
        f.numberStyle = .decimal
        f.maximumFractionDigits = 0
        return f
    }()

    private static func number(_ v: Double) -> String {
        v == v.rounded() ? String(Int(v)) : String(v)
    }

    private static func clip(_ s: String) -> String {
        s.count > fieldMax ? String(s.prefix(fieldMax)) : s
    }

    @available(iOS 16.1, *)
    static func activityState(_ nearby: [ScoutNearListing], now: Date) -> ScoutDriveAttributes.ContentState {
        let items = nearby.prefix(activityItems).map { n in
            ScoutDriveAttributes.Item(
                id: n.id,
                price: clip(priceShort(n.price)),
                facts: clip(factsText(beds: n.beds, baths: n.baths)),
                distance: clip(distanceText(n.distanceM)),
                mark: n.mark == "new" ? "new" : (n.mark == "price_change" ? "price" : "")
            )
        }
        return ScoutDriveAttributes.ContentState(
            updatedAt: Int(now.timeIntervalSince1970),
            nearbyCount: nearby.filter { $0.distanceM <= alertRadiusM }.count,
            items: Array(items)
        )
    }

    /// Notification title and body for one alert. The text is plain text.
    static func notice(for n: ScoutNearListing) -> (title: String, body: String, path: String) {
        let label = n.mark == "new" ? "New listing" : (n.mark == "price_change" ? "Price change" : "Listing")
        let title = "\(label) \(distanceText(n.distanceM)) away"
        let where_ = [n.address, n.city].compactMap { $0 }.joined(separator: ", ")
        let body = [priceFull(n.price), factsText(beds: n.beds, baths: n.baths, sqft: n.sqft), where_]
            .filter { !$0.isEmpty }
            .joined(separator: ". ")
        return (title, String(body.prefix(180)), "/l/\(n.id)")
    }
}

/// Alert gate of the native side. The rules are the same as AlertGate in rules.ts.
/// The plugin keeps one gate for each drive session. The gate records the alerts of the web code and of the fallback.
/// Thus the two paths share the seen set, the alert count and the time of the last alert.
final class ScoutDriveAlertGate {
    private var seen = Set<Int>()
    private var lastAlert: Date?
    private(set) var sent = 0

    func markSeen<S: Sequence>(_ ids: S) where S.Element == Int {
        seen.formUnion(ids)
    }

    /// Check an alert that the web code asks for, and record it.
    /// Return false when the shared rules stop it. The rules:
    /// 1. The session has fewer than maxAlertsPerSession alerts.
    /// 2. The listing is not seen. A listing is seen after an alert or when the screen showed it.
    /// 3. The last alert is alertMinInterval minus webAlertIntervalSlack or more before now.
    func admit(_ id: Int, now: Date) -> Bool {
        guard sent < ScoutDriveRules.maxAlertsPerSession, !seen.contains(id) else { return false }
        if let lastAlert,
           now.timeIntervalSince(lastAlert) < ScoutDriveRules.alertMinInterval - ScoutDriveRules.webAlertIntervalSlack {
            return false
        }
        seen.insert(id)
        lastAlert = now
        sent += 1
        return true
    }

    func consider(_ nearby: [ScoutNearListing], now: Date) -> ScoutNearListing? {
        guard sent < ScoutDriveRules.maxAlertsPerSession else { return nil }
        let candidates = nearby.filter {
            $0.distanceM <= ScoutDriveRules.alertRadiusM
                && !seen.contains($0.id)
                && (!ScoutDriveRules.alertOnMarkedOnly || $0.mark != nil)
        }
        guard !candidates.isEmpty else { return nil }
        if let lastAlert, now.timeIntervalSince(lastAlert) < ScoutDriveRules.alertMinInterval { return nil }
        let pick = candidates.sorted {
            let am = $0.mark != nil, bm = $1.mark != nil
            if am != bm { return am }
            if $0.distanceM != $1.distanceM { return $0.distanceM < $1.distanceM }
            return $0.id < $1.id
        }[0]
        seen.insert(pick.id)
        lastAlert = now
        sent += 1
        return pick
    }
}

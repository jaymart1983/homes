// Parity check of the Swift fallback rules against the web rules (OPT-DRIVE).
// check.sh compiles this file for macOS with a copy of ScoutDriveAttributes that has no ActivityKit.
// Each expected value comes from scout/web/unit/drive-background/rules.test.ts.

import Foundation

var failures = 0

func expect<T: Equatable>(_ actual: T, _ expected: T, _ what: String) {
    if actual != expected {
        failures += 1
        print("FAIL: \(what). Expected \(expected). Got \(actual).")
    }
}

expect(ScoutDriveRules.distanceText(10), "50 ft", "distance 10 m")
expect(ScoutDriveRules.distanceText(100), "350 ft", "distance 100 m")
expect(ScoutDriveRules.distanceText(1609.344 * 0.42), "0.4 mi", "distance 0.42 mi")
expect(ScoutDriveRules.distanceText(1609.344 * 12.4), "12 mi", "distance 12.4 mi")
expect(ScoutDriveRules.distanceText(.nan), "", "distance NaN")
expect(ScoutDriveRules.priceShort(625_000), "$625k", "price 625k")
expect(ScoutDriveRules.priceShort(1_250_000), "$1.25M", "price 1.25M")
expect(ScoutDriveRules.priceShort(2_000_000), "$2M", "price 2M")
expect(ScoutDriveRules.priceShort(nil), "Price unknown", "price nil")

func listing(_ id: Int, _ d: Double, _ mark: String? = nil) -> ScoutNearListing {
    ScoutNearListing(id: id, distanceM: d, price: 625_000, beds: 3, baths: 2, sqft: 1850,
                     address: "\(id) Main St", city: "Lehi", mark: mark)
}

let notice = ScoutDriveRules.notice(for: listing(42, 300, "new"))
expect(notice.title, "New listing 0.2 mi away", "notice title")
expect(notice.body, "$625,000. 3 bd 2 ba 1,850 sqft. 42 Main St, Lehi", "notice body")
expect(notice.path, "/l/42", "notice path")

let t0 = Date(timeIntervalSince1970: 1_794_700_000)
let gate = ScoutDriveAlertGate()
expect(gate.consider([listing(1, 100), listing(2, 1_000, "new")], now: t0)?.id, nil, "gate: unmarked or too far")
expect(gate.consider([listing(3, 700, "price_change")], now: t0)?.id, 3, "gate: marked inside radius")
expect(gate.consider([listing(4, 100, "new")], now: t0.addingTimeInterval(59.999))?.id, nil, "gate: interval")
expect(gate.consider([listing(4, 100, "new")], now: t0.addingTimeInterval(60))?.id, 4, "gate: after interval")
expect(gate.consider([listing(4, 100, "new")], now: t0.addingTimeInterval(200))?.id, nil, "gate: once for each listing")

// One gate state for the web path and the fallback path.
let shared = ScoutDriveAlertGate()
shared.markSeen([10])
expect(shared.consider([listing(10, 100, "new")], now: t0)?.id, nil, "shared: shown at the start")
expect(shared.admit(10, now: t0), false, "shared: web alert for a shown listing")
expect(shared.admit(11, now: t0), true, "shared: web alert")
expect(shared.sent, 1, "shared: web alert counts")
expect(shared.consider([listing(11, 100, "new")], now: t0.addingTimeInterval(120))?.id, nil, "shared: fallback after web alert")
expect(shared.consider([listing(12, 100, "new")], now: t0.addingTimeInterval(30))?.id, nil, "shared: fallback interval after web alert")
expect(shared.consider([listing(12, 100, "new")], now: t0.addingTimeInterval(60))?.id, 12, "shared: fallback alert")
expect(shared.admit(12, now: t0.addingTimeInterval(300)), false, "shared: web alert after fallback alert")
expect(shared.admit(13, now: t0.addingTimeInterval(90)), false, "shared: web alert inside the interval")
expect(shared.admit(13, now: t0.addingTimeInterval(115)), true, "shared: web alert with the bridge slack")
expect(shared.sent, 3, "shared: count of both paths")
let full = ScoutDriveAlertGate()
for i in 0..<ScoutDriveRules.maxAlertsPerSession {
    _ = full.admit(100 + i, now: t0.addingTimeInterval(Double(i) * 60))
}
expect(full.sent, ScoutDriveRules.maxAlertsPerSession, "shared: session maximum reached")
expect(full.admit(999, now: t0.addingTimeInterval(100_000)), false, "shared: session maximum")
expect(ScoutDriveRules.maxPositionAge, 30, "max position age (web maxPositionAgeMs 30000)")

let state = ScoutDriveRules.activityState(
    [listing(1, 100, "new"), listing(2, 500, "price_change"), listing(3, 900), listing(4, 1200)], now: t0)
expect(state.items.count, 3, "state: 3 items")
expect(state.nearbyCount, 2, "state: count inside radius")
expect(state.items[0], ScoutDriveAttributes.Item(id: 1, price: "$625k", facts: "3 bd 2 ba", distance: "350 ft", mark: "new"), "state: first item")
expect(state.items[1].mark, "price", "state: price mark")

let json = #"{"items":[{"id":7,"distance_m":12.5,"list_price":null,"beds":3,"baths":2,"address_line":"7 A St","city":null,"drive_mark":null}]}"#
struct Response: Decodable { let items: [ScoutNearListing] }
let decoded = try JSONDecoder().decode(Response.self, from: Data(json.utf8)).items
expect(decoded.first?.id, 7, "decode: id")
expect(decoded.first?.price, nil, "decode: null price")

if failures > 0 {
    print("\(failures) parity check(s) failed.")
    exit(1)
}
print("All parity checks passed.")

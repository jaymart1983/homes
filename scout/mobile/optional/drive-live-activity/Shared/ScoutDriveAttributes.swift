// Live Activity data of the background drive mode (OPT-DRIVE).
// Add this file to the App target and to the widget extension target.
// The web type DriveActivityState (scout/web/src/lib/drive-background/types.ts) has the same keys.
// Keep the two types the same. A key change needs a change on both sides.

import ActivityKit
import Foundation

@available(iOS 16.1, *)
struct ScoutDriveAttributes: ActivityAttributes {
    /// One listing row. Each text is 24 characters or fewer.
    struct Item: Codable, Hashable {
        var id: Int
        /// Short price text, for example "$625k".
        var price: String
        /// Short facts text, for example "3 bd 2 ba".
        var facts: String
        /// Distance text, for example "0.4 mi".
        var distance: String
        /// "new", "price" or an empty text.
        var mark: String
    }

    struct ContentState: Codable, Hashable {
        /// Time of the update in seconds since 1970-01-01 UTC.
        var updatedAt: Int
        /// Number of eligible listings inside the alert radius.
        var nearbyCount: Int
        /// The nearest listings, nearest first. Three items or fewer.
        var items: [Item]
    }

    /// Fixed title of the activity. The value does not change during one drive.
    var title: String
}

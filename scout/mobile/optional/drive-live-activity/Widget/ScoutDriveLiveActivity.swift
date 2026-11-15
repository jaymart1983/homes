// Live Activity views of the background drive mode (OPT-DRIVE). Widget extension target only.
// The Lock Screen and the Dynamic Island use the full views.
// The small family is the view for CarPlay Dashboard (iOS 26 and later) and for the Apple Watch Smart Stack.
// A Live Activity in CarPlay is not interactive. The views show text only. They show no photo.

import ActivityKit
import SwiftUI
import WidgetKit

struct ScoutDriveLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: ScoutDriveAttributes.self) { context in
            ScoutDriveFamilyView(state: context.state)
                .activityBackgroundTint(Color(.systemBackground))
        } dynamicIsland: { context in
            let first = context.state.items.first
            return DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Text(first?.price ?? "No listing")
                        .font(.headline)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    Text(first?.distance ?? "")
                        .font(.headline)
                        .monospacedDigit()
                }
                DynamicIslandExpandedRegion(.bottom) {
                    ScoutDriveRows(items: Array(context.state.items.dropFirst()), compact: true)
                }
            } compactLeading: {
                Image(systemName: "house.fill")
            } compactTrailing: {
                Text(first?.distance ?? "-")
                    .monospacedDigit()
            } minimal: {
                Text("\(context.state.nearbyCount)")
                    .monospacedDigit()
            }
            .widgetURL(first.flatMap { URL(string: "https://app.scoutguide.net/l/\($0.id)") })
        }
        // The small family is the CarPlay and watchOS view. The medium family is the Lock Screen view.
        .supplementalActivityFamilies([.small, .medium])
    }
}

/// Select the view for the activity family of the presentation.
struct ScoutDriveFamilyView: View {
    @Environment(\.activityFamily) private var family
    let state: ScoutDriveAttributes.ContentState

    var body: some View {
        switch family {
        case .small:
            ScoutDriveSmallView(state: state)
        default:
            ScoutDriveLockScreenView(state: state)
        }
    }
}

/// CarPlay Dashboard and watchOS view: the nearest listing only, in large text.
struct ScoutDriveSmallView: View {
    let state: ScoutDriveAttributes.ContentState

    var body: some View {
        if let first = state.items.first {
            VStack(alignment: .leading, spacing: 2) {
                HStack {
                    Text(first.price).font(.headline)
                    Spacer()
                    Text(first.distance).font(.headline).monospacedDigit()
                }
                Text(first.facts).font(.subheadline)
                if !first.mark.isEmpty {
                    Text(first.mark == "new" ? "New" : "Price change")
                        .font(.caption)
                        .foregroundStyle(.orange)
                }
            }
            .padding(8)
        } else {
            Text("No listing nearby")
                .font(.headline)
                .padding(8)
        }
    }
}

/// Lock Screen view: up to three rows and the number of listings inside the alert radius.
struct ScoutDriveLockScreenView: View {
    let state: ScoutDriveAttributes.ContentState

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Label("Drive with me", systemImage: "car.fill")
                    .font(.caption)
                Spacer()
                Text("\(state.nearbyCount) nearby")
                    .font(.caption)
                    .monospacedDigit()
            }
            if state.items.isEmpty {
                Text("No listing nearby").font(.subheadline)
            } else {
                ScoutDriveRows(items: state.items, compact: false)
            }
        }
        .padding(12)
    }
}

struct ScoutDriveRows: View {
    let items: [ScoutDriveAttributes.Item]
    let compact: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: compact ? 2 : 4) {
            ForEach(items, id: \.id) { item in
                HStack(spacing: 8) {
                    Text(item.price).font(compact ? .caption : .subheadline).bold()
                    Text(item.facts).font(compact ? .caption : .subheadline)
                    if !item.mark.isEmpty {
                        Text(item.mark == "new" ? "New" : "Price")
                            .font(.caption2)
                            .foregroundStyle(.orange)
                    }
                    Spacer()
                    Text(item.distance)
                        .font(compact ? .caption : .subheadline)
                        .monospacedDigit()
                }
            }
        }
    }
}

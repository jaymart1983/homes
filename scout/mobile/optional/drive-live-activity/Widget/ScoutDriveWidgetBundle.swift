// Entry point of the widget extension "ScoutDriveWidget" (OPT-DRIVE).
// The extension has only the Live Activity. A Home Screen widget is not in this package.

import SwiftUI
import WidgetKit

@main
struct ScoutDriveWidgetBundle: WidgetBundle {
    var body: some Widget {
        ScoutDriveLiveActivity()
    }
}

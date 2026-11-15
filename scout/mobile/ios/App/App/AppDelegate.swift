import UIKit
import Capacitor

// App delegate of the Scout Guide iPhone shell (MOB-02).
// - APNs: the delegate gives the device token to the Capacitor PushNotifications plugin.
//   The shell script (scout/mobile/src/push.ts) sends the token to the Scout API.
//   The worker sends mail notifications and the badge number through APNs (M8b, scout/scout/jobs/push_native.py).
//   aps.badge sets the number on the app icon also when the app is closed. ScoutShellPlugin.setBadge sets it
//   when the app is open.
// - Links: the scene delegate (SceneDelegate.swift) gives universal links to the Capacitor App plugin.
@UIApplicationMain
class AppDelegate: UIResponder, UIApplicationDelegate {

    var window: UIWindow?

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?) -> Bool {
        return true
    }

    func application(_ application: UIApplication,
                     configurationForConnecting connectingSceneSession: UISceneSession,
                     options: UIScene.ConnectionOptions) -> UISceneConfiguration {
        let config = UISceneConfiguration(name: "Default Configuration",
                                          sessionRole: connectingSceneSession.role)
        config.delegateClass = SceneDelegate.self
        return config
    }

    // APNs gives a device token. The PushNotifications plugin sends it to the web code as "registration".
    func application(_ application: UIApplication,
                     didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        NotificationCenter.default.post(name: .capacitorDidRegisterForRemoteNotifications, object: deviceToken)
    }

    // APNs refused the registration. The plugin sends "registrationError" to the web code.
    func application(_ application: UIApplication,
                     didFailToRegisterForRemoteNotificationsWithError error: Error) {
        NotificationCenter.default.post(name: .capacitorDidFailToRegisterForRemoteNotifications, object: error)
    }
}

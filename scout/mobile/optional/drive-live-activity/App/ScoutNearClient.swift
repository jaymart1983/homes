// Client of GET /api/near for the native fallback (OPT-DRIVE). App target only.
// AA-01 builds /api/near and the near:read device token (PLAN.md section 10 item 5).
// The response form below is an assumption. Align it with AA-01 before the fallback switch goes on.
// The request goes to the Scout app origin only. It never goes to a listing portal.

import Foundation
import Security

/// One listing of /api/near. The keys follow the listing GeoJSON properties.
struct ScoutNearListing: Decodable, Equatable {
    let id: Int
    let distanceM: Double
    let price: Double?
    let beds: Double?
    let baths: Double?
    let sqft: Double?
    let address: String?
    let city: String?
    /// "new", "price_change" or nil.
    let mark: String?

    enum CodingKeys: String, CodingKey {
        case id
        case distanceM = "distance_m"
        case price = "list_price"
        case beds, baths, sqft
        case address = "address_line"
        case city
        case mark = "drive_mark"
    }
}

private struct ScoutNearResponse: Decodable {
    let items: [ScoutNearListing]
}

enum ScoutNearError: Error, CustomStringConvertible {
    case noToken
    case badStatus(Int)

    var description: String {
        switch self {
        case .noToken: return "The device has no near:read token."
        case .badStatus(let code): return "The near request failed with status \(code)."
        }
    }
}

final class ScoutNearClient {
    /// Origin of the Scout app. The shell uses the same origin for server.url.
    static let origin = URL(string: "https://app.scoutguide.net")!
    /// Keychain item of the near:read device token. AA-01 or MOB-02 stores the token.
    static let keychainService = "net.scoutguide.app"
    static let keychainAccount = "near-read"

    private let session: URLSession

    init() {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 10
        config.waitsForConnectivity = false
        config.httpCookieStorage = nil
        config.urlCache = nil
        session = URLSession(configuration: config)
    }

    func nearest(lat: Double, lon: Double, limit: Int) async throws -> [ScoutNearListing] {
        guard let token = Self.readToken() else { throw ScoutNearError.noToken }
        var parts = URLComponents(url: Self.origin.appendingPathComponent("api/near"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [
            URLQueryItem(name: "lat", value: String(format: "%.6f", lat)),
            URLQueryItem(name: "lon", value: String(format: "%.6f", lon)),
            URLQueryItem(name: "layers", value: "listings"),
            URLQueryItem(name: "limit", value: String(limit)),
        ]
        var request = URLRequest(url: parts.url!)
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        let (data, response) = try await session.data(for: request)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200 else { throw ScoutNearError.badStatus(code) }
        return try JSONDecoder().decode(ScoutNearResponse.self, from: data).items
    }

    /// Read the token from the Keychain. Never write the token to a log.
    private static func readToken() -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: keychainAccount,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var item: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess,
              let data = item as? Data,
              let token = String(data: data, encoding: .utf8),
              !token.isEmpty
        else { return nil }
        return token
    }
}

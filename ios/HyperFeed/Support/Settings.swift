import Foundation
import Observation

/// Which feed this app is subscribed to.
///
/// ONE URL, not a host and a path. The feed's `<enclosure>` carries an
/// absolute audio URL, so once the feed is fetched the app never builds
/// another address — which is exactly why it works unchanged against a
/// hosted feed on a real domain.
@Observable
final class Settings {
    var feedURLText: String {
        didSet { defaults.set(feedURLText, forKey: Key.feed) }
    }

    /// Loopback, because the simulator shares the Mac's network stack.
    static let defaultFeedURL = "http://127.0.0.1:8321/tech.xml"

    private enum Key { static let feed = "feedURL" }
    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        feedURLText = defaults.string(forKey: Key.feed) ?? Self.defaultFeedURL
    }

    var feedURL: URL? {
        let trimmed = feedURLText.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : URL(string: trimmed)
    }

    func resetToDefault() { feedURLText = Self.defaultFeedURL }
}

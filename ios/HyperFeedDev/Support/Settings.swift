import Foundation
import Observation

/// Where the two servers live.
///
/// TWO addresses, not one. Prefect serves the run history on 4200 and
/// `publish/serve.py` serves the audio on 8321 — separate processes that are
/// started separately and can each be down while the other is up, so folding
/// them into one host field would misreport which one is missing.
///
/// The defaults are loopback because the SIMULATOR shares the Mac's network
/// stack, so 127.0.0.1 from the app is 127.0.0.1 on the Mac. On a physical
/// iPhone both need the Mac's LAN address, and `serve.py` additionally binds
/// loopback only — see ios/README.md.
@Observable
final class Settings {
    var prefectBaseURLText: String {
        didSet { defaults.set(prefectBaseURLText, forKey: Key.prefect) }
    }

    var episodeBaseURLText: String {
        didSet { defaults.set(episodeBaseURLText, forKey: Key.episodes) }
    }

    static let defaultPrefectURL = "http://127.0.0.1:4200/api"
    static let defaultEpisodeURL = "http://127.0.0.1:8321"

    private enum Key {
        static let prefect = "prefectBaseURL"
        static let episodes = "episodeBaseURL"
    }

    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        prefectBaseURLText = defaults.string(forKey: Key.prefect)
            ?? Self.defaultPrefectURL
        episodeBaseURLText = defaults.string(forKey: Key.episodes)
            ?? Self.defaultEpisodeURL
    }

    /// Trailing slash enforced: `URL(string:relativeTo:)` drops the last path
    /// component of a base that lacks one, so `.../api` + `health` resolves to
    /// `/health` and every call 404s.
    var prefectBaseURL: URL? {
        let trimmed = prefectBaseURLText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        return URL(string: trimmed.hasSuffix("/") ? trimmed : trimmed + "/")
    }

    var client: PrefectClient? {
        prefectBaseURL.map { PrefectClient(baseURL: $0) }
    }

    /// Where `publish/serve.py` would serve this episode. The shape is the one
    /// `publish/feed.py` already promises podcast clients — `/{niche}/{run}.mp3`
    /// — so the app is not inventing a second URL for the same file.
    func episodeURL(niche: String, runID: String) -> URL? {
        let base = episodeBaseURLText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !base.isEmpty else { return nil }
        return URL(string: "\(base.hasSuffix("/") ? String(base.dropLast()) : base)/\(niche)/\(runID).mp3")
    }

    func resetToDefaults() {
        prefectBaseURLText = Self.defaultPrefectURL
        episodeBaseURLText = Self.defaultEpisodeURL
    }
}

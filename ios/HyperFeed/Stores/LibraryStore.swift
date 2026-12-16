import Foundation
import Observation

/// The feed, fetched and kept.
@MainActor
@Observable
final class LibraryStore {
    private(set) var episodes: [Episode] = []
    private(set) var isLoading = false
    private(set) var errorMessage: String?
    private(set) var lastRefreshed: Date?
    private(set) var hasLoaded = false

    /// Today's briefing — the newest episode, and only if it is actually
    /// today's. A daily show that shows Tuesday's edition under "This
    /// morning" on Wednesday is lying about the one thing it is for.
    var todaysEpisode: Episode? {
        episodes.first.flatMap { $0.isFromToday ? $0 : nil }
    }

    /// What to lead with when today has not shipped: the most recent
    /// briefing, shown honestly as the date it is.
    var latestEpisode: Episode? { episodes.first }

    var archive: [Episode] {
        Array(episodes.dropFirst())
    }

    private let settings: Settings
    private let client = FeedClient()

    init(settings: Settings) {
        self.settings = settings
    }

    func refresh() async {
        guard let url = settings.feedURL else {
            errorMessage = FeedError.badURL(settings.feedURLText).localizedDescription
            hasLoaded = true
            return
        }
        isLoading = true
        defer { isLoading = false; hasLoaded = true }
        do {
            let fetched = try await client.episodes(at: url)
            episodes = fetched
            lastRefreshed = Date()
            errorMessage = fetched.isEmpty
                ? FeedError.empty.localizedDescription : nil
        } catch {
            // The last good feed stays on screen. A failed refresh on a train
            // should not blank a briefing that is already playing.
            errorMessage = error.localizedDescription
        }
    }
}

import Foundation

/// One morning's briefing, as the feed describes it.
///
/// Everything here comes from the RSS document and nothing from a private
/// endpoint — which is the point. Apple Podcasts reading this same feed sees
/// the same episode, so this app is one client among several rather than the
/// only way in.
struct Episode: Identifiable, Sendable, Hashable {
    /// The feed's `guid`, which is `{niche}/{run_id}` — also the name of the
    /// run directory that produced the audio.
    let id: String
    let title: String
    let summary: String
    let audioURL: URL
    let audioBytes: Int?
    let duration: TimeInterval
    let published: Date?
    let stories: [Story]

    /// `tech/run23` → `run23`.
    var runID: String {
        id.split(separator: "/").last.map(String.init) ?? id
    }

    /// True for the newest episode when it was published today. A briefing is
    /// a dated product: yesterday's, shown as if it were this morning's, is
    /// worse than saying plainly that today has not shipped yet.
    var isFromToday: Bool {
        guard let published else { return false }
        return Calendar.current.isDateInToday(published)
    }
}

/// One story in the running order, and where it came from.
struct Story: Identifiable, Sendable, Hashable {
    let title: String
    let url: URL?

    var id: String { title }
}

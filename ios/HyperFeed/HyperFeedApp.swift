import SwiftUI

/// HyperFeed — the morning briefing, on a phone.
///
/// It reads the podcast RSS feed and nothing else. That is the whole design:
/// the same document Apple Podcasts would take, so this app is one client
/// among several and never the only way to listen.
@main
struct HyperFeedApp: App {
    @State private var settings = Settings()
    @State private var player = AudioPlayer()

    var body: some Scene {
        WindowGroup {
            TodayView()
                .environment(settings)
                .environment(player)
        }
    }
}

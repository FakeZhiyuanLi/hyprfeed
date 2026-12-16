import SwiftUI

/// HyperFeed Dev — a phone-sized window onto the pipeline.
///
/// READ-ONLY BY DESIGN, except for starting and cancelling a run. Everything
/// it shows comes from Prefect's own REST API and the episode server that
/// already backs the podcast feed, so the pipeline gained no private endpoint
/// to serve this app — which is what CLAUDE.md's out-of-scope list asks for.
@main
struct HyperFeedDevApp: App {
    @State private var settings = Settings()

    var body: some Scene {
        WindowGroup {
            RunsListView()
                .environment(settings)
        }
    }
}

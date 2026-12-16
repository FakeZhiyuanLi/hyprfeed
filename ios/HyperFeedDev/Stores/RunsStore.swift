import Foundation
import Observation

/// The runs list, and the poll loop behind it.
///
/// Polls only while a run is ACTIVE. A finished history does not change on its
/// own, so a timer that keeps firing over it spends battery to re-fetch bytes
/// that are already correct — and this app's whole job is to be watched during
/// a run that takes minutes.
@MainActor
@Observable
final class RunsStore {
    private(set) var runs: [FlowRun] = []
    private(set) var isLoading = false
    private(set) var errorMessage: String?
    private(set) var deployment: Deployment?

    /// Set once a load has completed, so the empty state can tell "nothing yet"
    /// apart from "not asked yet" — they look identical and mean opposite things.
    private(set) var hasLoaded = false

    var canStartRun: Bool { deployment != nil }
    var hasActiveRun: Bool { runs.contains { $0.state.isActive } }

    private let settings: Settings
    private var pollTask: Task<Void, Never>?
    private static let pollInterval: Duration = .seconds(3)

    init(settings: Settings) {
        self.settings = settings
    }

    func refresh() async {
        guard let client = settings.client else {
            errorMessage = "Set a Prefect address in Settings."
            hasLoaded = true
            return
        }
        isLoading = true
        defer { isLoading = false; hasLoaded = true }
        do {
            runs = try await client.flowRuns()
            errorMessage = nil
        } catch {
            errorMessage = error.localizedDescription
        }
        // A missing deployment is not an error — it only means nothing is
        // serving right now — so its failure must not clear a good runs list.
        deployment = try? await client.devDeployment()
    }

    /// Returns the new run so the caller can navigate straight to it.
    func startRun(nicheSlug: String, narrate: Bool) async throws -> FlowRun {
        guard let client = settings.client, let deployment else {
            throw PrefectError.badURL("no deployment — run `make deploy` on your Mac")
        }
        let run = try await client.startRun(deploymentID: deployment.id,
                                            nicheSlug: nicheSlug, narrate: narrate)
        await refresh()
        startPollingIfNeeded()
        return run
    }

    func cancel(_ run: FlowRun) async {
        guard let client = settings.client else { return }
        do {
            try await client.cancelRun(flowRunID: run.id)
            await refresh()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    // MARK: - Polling

    func startPollingIfNeeded() {
        guard pollTask == nil else { return }
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: Self.pollInterval)
                guard let self, !Task.isCancelled else { return }
                guard self.hasActiveRun else { self.stopPolling(); return }
                await self.refresh()
            }
        }
    }

    func stopPolling() {
        pollTask?.cancel()
        pollTask = nil
    }
}

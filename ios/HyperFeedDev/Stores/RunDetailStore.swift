import Foundation
import Observation

/// One run: its stages, its logs, its artifacts.
///
/// Fetches the three concurrently. They are independent reads and the run is
/// usually in flight while this screen is open, so doing them in sequence adds
/// three round trips of staleness to every refresh for no reason.
@MainActor
@Observable
final class RunDetailStore {
    private(set) var run: FlowRun
    private(set) var taskRuns: [TaskRun] = []
    private(set) var logs: [LogEntry] = []
    private(set) var artifacts: [RunArtifact] = []
    private(set) var errorMessage: String?
    private(set) var isLoading = false

    private let settings: Settings
    private var pollTask: Task<Void, Never>?
    private static let pollInterval: Duration = .seconds(2)

    init(run: FlowRun, settings: Settings) {
        self.run = run
        self.settings = settings
    }

    /// The stage timeline, in pipeline order.
    ///
    /// Built from `Stage.allCases` rather than from the tasks that exist, so a
    /// run that died at `pick` still SHOWS segment and narrate as pending. A
    /// list of only what ran cannot answer "where did it stop", which is the
    /// question this screen exists for.
    var timeline: [StageProgress] {
        Stage.allCases.map { stage in
            StageProgress(stage: stage,
                          taskRuns: taskRuns.filter { $0.stage == stage })
        }
    }

    var audioURL: URL? {
        guard let niche = run.nicheSlug, let runID = run.hyperFeedRunID else { return nil }
        return settings.episodeURL(niche: niche, runID: runID)
    }

    /// What actually happened to the narration.
    ///
    /// The `narrate` parameter is a REQUEST, and reading it as the result says
    /// "narrated" about a run that died at segment and never reached the
    /// stage — run21 asked for narration, failed, and claimed to have it. The
    /// only honest source is whether the narrate task completed.
    var narration: NarrationOutcome {
        if run.parameters?.narrate == false { return .dryRun }
        let stage = timeline.first { $0.stage == .narrate }
        return stage?.state == .completed ? .narrated : .notReached
    }

    /// An episode file exists only if narration completed. Offering play
    /// otherwise builds a URL that 404s — a button that cannot work.
    var playableURL: URL? { narration == .narrated ? audioURL : nil }

    func refresh() async {
        guard let client = settings.client else { return }
        isLoading = true
        defer { isLoading = false }
        do {
            async let latestRun = client.flowRun(id: run.id)
            async let latestTasks = client.taskRuns(flowRunID: run.id)
            async let latestLogs = client.logs(flowRunID: run.id)
            async let latestArtifacts = client.artifacts(flowRunID: run.id)
            run = try await latestRun
            taskRuns = try await latestTasks
            logs = try await latestLogs
            artifacts = try await latestArtifacts
            errorMessage = nil
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func startPollingIfNeeded() {
        guard pollTask == nil, run.state.isActive else { return }
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: Self.pollInterval)
                guard let self, !Task.isCancelled else { return }
                await self.refresh()
                if !self.run.state.isActive { self.stopPolling(); return }
            }
        }
    }

    func stopPolling() {
        pollTask?.cancel()
        pollTask = nil
    }
}

/// One stage and whatever tasks represent it. `report` fans out, so this holds
/// a list rather than a single task — and the fan-out is exactly what a
/// per-task view would hide behind three identical-looking rows.
struct StageProgress: Identifiable {
    let stage: Stage
    let taskRuns: [TaskRun]

    var id: String { stage.id }
    var hasStarted: Bool { !taskRuns.isEmpty }

    /// The worst state present. A fan-out where one story failed and two
    /// succeeded is a FAILED stage — reporting the majority would hide it.
    var state: RunState {
        if taskRuns.isEmpty { return .pending }
        if taskRuns.contains(where: { $0.state.isFailure }) { return .failed }
        if taskRuns.contains(where: { $0.state == .running }) { return .running }
        if taskRuns.allSatisfy({ $0.state == .completed }) { return .completed }
        return taskRuns.first?.state ?? .pending
    }

    /// Wall clock for the stage: concurrent tasks overlap, so summing their
    /// durations would claim the three report tasks took 121s when they took
    /// 52s between them.
    var elapsed: TimeInterval? {
        let starts = taskRuns.compactMap(\.startTime)
        guard let first = starts.min() else { return nil }
        let ends = taskRuns.compactMap(\.endTime)
        let last = ends.count == taskRuns.count ? (ends.max() ?? Date()) : Date()
        return last.timeIntervalSince(first)
    }
}


/// Requested, and delivered — which are not the same fact.
enum NarrationOutcome {
    case dryRun, narrated, notReached

    var label: String {
        switch self {
        case .dryRun: return "dry run"
        case .narrated: return "narrated"
        case .notReached: return "narration not reached"
        }
    }

    var symbolName: String {
        switch self {
        case .dryRun: return "wind"
        case .narrated: return "waveform"
        case .notReached: return "waveform.slash"
        }
    }
}

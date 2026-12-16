import SwiftUI

/// One run, end to end: where it got to, what it produced, how it sounds.
struct RunDetailView: View {
    let run: FlowRun

    @Environment(Settings.self) private var settings
    @State private var store: RunDetailStore?
    @State private var player = EpisodePlayer()

    var body: some View {
        Group {
            if let store {
                content(store)
            } else {
                ProgressView()
            }
        }
        .navigationTitle(run.hyperFeedRunID ?? run.name)
        .navigationBarTitleDisplayMode(.inline)
        .task {
            if store == nil { store = RunDetailStore(run: run, settings: settings) }
            await store?.refresh()
            store?.startPollingIfNeeded()
        }
        .onDisappear {
            store?.stopPolling()
            player.stop()
        }
    }

    @ViewBuilder
    private func content(_ store: RunDetailStore) -> some View {
        List {
            Section { header(store) }

            Section("Pipeline") {
                StageTimelineView(timeline: store.timeline)
                    .padding(.vertical, 4)
            }

            if store.run.state.isActive {
                Section {
                    Button("Cancel run", role: .destructive) {
                        Task {
                            if let client = settings.client {
                                try? await client.cancelRun(flowRunID: store.run.id)
                                await store.refresh()
                            }
                        }
                    }
                }
            }

            Section("Episode") { episode(store) }

            Section {
                NavigationLink {
                    LogsView(logs: store.logs)
                } label: {
                    Label("Logs", systemImage: "text.alignleft")
                        .badge(store.logs.count)
                }
                NavigationLink {
                    ArtifactsView(artifacts: store.artifacts)
                } label: {
                    Label("Artifacts", systemImage: "shippingbox")
                        .badge(store.artifacts.count)
                }
            }

            if let message = store.errorMessage {
                Section { ErrorNotice(message: message) }
            }
        }
        .refreshable { await store.refresh() }
    }

    private func header(_ store: RunDetailStore) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                StatusBadge(state: store.run.state, name: store.run.stateName)
                Spacer()
                Text(Format.duration(store.run.elapsed))
                    .font(.subheadline.monospacedDigit())
            }
            // The Prefect name is kept alongside the HyperFeed id: they are two
            // identifiers for one morning, and a run triggered from here carries
            // only the Prefect one until the flow body adopts the other.
            Text(store.run.name)
                .font(.caption.monospaced())
                .foregroundStyle(.secondary)
            HStack(spacing: 12) {
                if let niche = store.run.nicheSlug {
                    Label(niche, systemImage: "tag")
                }
                Label(store.narration.label,
                      systemImage: store.narration.symbolName)
                Spacer()
            }
            .font(.caption)
            .foregroundStyle(.secondary)
        }
    }

    @ViewBuilder
    private func episode(_ store: RunDetailStore) -> some View {
        if let url = store.playableURL {
            Button {
                Task { await player.toggle(url: url) }
            } label: {
                HStack {
                    if player.isLoading {
                        ProgressView().frame(width: 22)
                    } else {
                        Image(systemName: player.isPlaying ? "pause.circle.fill"
                                                           : "play.circle.fill")
                            .font(.title2)
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text(player.isPlaying ? "Playing" : "Play episode")
                        if player.duration > 0 {
                            Text("\(Format.duration(player.position)) / \(Format.duration(player.duration))")
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                    }
                    Spacer()
                }
            }
            .disabled(player.isLoading)

            if player.duration > 0 {
                ProgressView(value: player.position, total: player.duration)
            }
            Text(url.absoluteString)
                .font(.caption2.monospaced())
                .foregroundStyle(.secondary)
                .textSelection(.enabled)

            if let message = player.errorMessage {
                ErrorNotice(message: message)
            }
        } else {
            // Names the actual reason. "No episode" covers three different
            // situations that want three different next actions, and a dev
            // tool that collapses them makes you go and look at the logs.
            Text(unavailableReason(store))
                .font(.footnote)
                .foregroundStyle(.secondary)
            if let url = store.audioURL {
                // Still shown, so the URL can be copied and tried by hand.
                Text(url.absoluteString)
                    .font(.caption2.monospaced())
                    .foregroundStyle(.tertiary)
                    .textSelection(.enabled)
            }
        }
    }

    private func unavailableReason(_ store: RunDetailStore) -> String {
        switch store.narration {
        case .dryRun:
            return "Dry run — no audio was produced, by request."
        case .notReached:
            return store.run.state.isActive
                ? "Narration hasn't run yet."
                : "This run stopped before narrate, so there is no episode."
        case .narrated:
            return store.run.hyperFeedRunID == nil
                ? "No run id yet — the flow adopts one a moment after it starts."
                : "No episode URL. Check the episode server in Settings."
        }
    }
}

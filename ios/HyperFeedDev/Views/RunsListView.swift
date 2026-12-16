import SwiftUI

/// Every briefing run, newest first — the app's front door.
struct RunsListView: View {
    @Environment(Settings.self) private var settings
    @State private var store: RunsStore?
    @State private var showingTrigger = false
    @State private var showingSettings = false

    var body: some View {
        NavigationStack {
            Group {
                if let store {
                    content(store)
                } else {
                    ProgressView()
                }
            }
            .navigationTitle("HyperFeed")
            .toolbar { toolbar }
            .sheet(isPresented: $showingTrigger) {
                if let store { TriggerSheet(store: store) }
            }
            .sheet(isPresented: $showingSettings) { SettingsView() }
        }
        .task {
            if store == nil { store = RunsStore(settings: settings) }
            await store?.refresh()
            store?.startPollingIfNeeded()
        }
        .onDisappear { store?.stopPolling() }
    }

    @ViewBuilder
    private func content(_ store: RunsStore) -> some View {
        List {
            if let message = store.errorMessage {
                Section { ErrorNotice(message: message) }
            }
            if !store.canStartRun {
                Section { DeploymentMissingNotice() }
            }
            Section {
                if store.runs.isEmpty && store.hasLoaded && store.errorMessage == nil {
                    ContentUnavailableView("No runs yet",
                                           systemImage: "tray",
                                           description: Text("Tap ▶ to start one."))
                }
                ForEach(store.runs) { run in
                    NavigationLink(value: run) {
                        RunRow(run: run)
                    }
                }
            } header: {
                if !store.runs.isEmpty { Text("\(store.runs.count) runs") }
            }
        }
        .refreshable { await store.refresh() }
        .navigationDestination(for: FlowRun.self) { run in
            RunDetailView(run: run)
        }
    }

    @ToolbarContentBuilder
    private var toolbar: some ToolbarContent {
        ToolbarItem(placement: .topBarLeading) {
            Button { showingSettings = true } label: {
                Image(systemName: "gearshape")
            }
        }
        ToolbarItem(placement: .topBarTrailing) {
            Button { showingTrigger = true } label: {
                Image(systemName: "play.circle.fill")
            }
            .disabled(store?.canStartRun != true)
        }
    }
}

/// One row: what ran, how it ended, how long it took.
struct RunRow: View {
    let run: FlowRun

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(run.hyperFeedRunID ?? run.name)
                    .font(.headline.monospaced())
                Spacer()
                StatusBadge(state: run.state, name: run.stateName)
            }
            HStack(spacing: 10) {
                if let niche = run.nicheSlug {
                    Label(niche, systemImage: "tag")
                }
                Label(Format.duration(run.elapsed), systemImage: "clock")
                if run.parameters?.narrate == false {
                    Label("dry", systemImage: "wind")
                }
                Spacer()
                Text(Format.relative(run.startTime))
            }
            .font(.caption)
            .foregroundStyle(.secondary)
            .labelStyle(.titleAndIcon)
        }
        .padding(.vertical, 2)
    }
}

struct ErrorNotice: View {
    let message: String

    var body: some View {
        Label {
            Text(message).font(.footnote)
        } icon: {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(.orange)
        }
    }
}

/// Says what is missing AND how to fix it. "Start run is disabled" without the
/// command is a dead end when the fix is one make target away.
struct DeploymentMissingNotice: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Label("Can't start runs", systemImage: "bolt.slash")
                .font(.footnote.weight(.semibold))
            Text("No `dev` deployment is registered. Run `make deploy` on your Mac; history below still works.")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }
}

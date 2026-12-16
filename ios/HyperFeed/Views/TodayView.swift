import SwiftUI

/// The daily digest — what this morning holds, and a button to hear it.
struct TodayView: View {
    @Environment(Settings.self) private var settings
    @Environment(AudioPlayer.self) private var player
    @State private var store: LibraryStore?
    @State private var showingSettings = false

    var body: some View {
        NavigationStack {
            Group {
                if let store { content(store) } else { ProgressView() }
            }
            .navigationTitle("HyperFeed")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showingSettings = true } label: {
                        Image(systemName: "gearshape")
                    }
                }
            }
            .sheet(isPresented: $showingSettings) { SettingsView() }
        }
        .task {
            if store == nil { store = LibraryStore(settings: settings) }
            await store?.refresh()
        }
    }

    @ViewBuilder
    private func content(_ store: LibraryStore) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                if let episode = store.latestEpisode {
                    DigestCard(episode: episode, isToday: episode.isFromToday)
                    RunningOrder(stories: episode.stories)
                } else if store.hasLoaded {
                    EmptyBriefing(message: store.errorMessage)
                        .padding(.top, 60)
                }

                if let message = store.errorMessage, store.latestEpisode != nil {
                    // The feed failed but a briefing is already on screen, so
                    // this is a footnote, not the headline.
                    Label(message, systemImage: "antenna.radiowaves.left.and.right.slash")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                if !store.archive.isEmpty {
                    NavigationLink {
                        ArchiveView(episodes: store.archive)
                    } label: {
                        Label("Earlier briefings", systemImage: "clock.arrow.circlepath")
                            .font(.subheadline.weight(.medium))
                    }
                }
            }
            .padding(.horizontal, 20)
            .padding(.bottom, player.episode == nil ? 24 : 96)
        }
        .refreshable { await store.refresh() }
        .safeAreaInset(edge: .bottom) { MiniPlayer() }
    }
}

/// The hero: date, title, length, and the one button that matters.
private struct DigestCard: View {
    let episode: Episode
    let isToday: Bool

    @Environment(AudioPlayer.self) private var player

    private var isCurrent: Bool { player.episode?.id == episode.id }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                Text(Format.editionLabel(episode.published).uppercased())
                    .font(.caption.weight(.bold))
                    .foregroundStyle(.tint)
                if !isToday {
                    // Said plainly rather than dressed up as this morning's.
                    Text("· no briefing today yet")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            Text(episode.title)
                .font(.title2.bold())
                .fixedSize(horizontal: false, vertical: true)

            HStack(spacing: 12) {
                Label(Format.minutes(episode.duration), systemImage: "clock")
                Label("\(episode.stories.count) stories", systemImage: "list.bullet")
            }
            .font(.caption)
            .foregroundStyle(.secondary)

            Text(episode.summary)
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            Button {
                player.toggle(episode)
            } label: {
                HStack {
                    Image(systemName: isCurrent && player.isPlaying
                          ? "pause.fill" : "play.fill")
                    Text(isCurrent && player.isPlaying ? "Pause"
                         : isCurrent ? "Resume" : "Play briefing")
                        .fontWeight(.semibold)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 12)
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)

            if let message = player.errorMessage, isCurrent {
                Text(message).font(.caption).foregroundStyle(.red)
            }
        }
        .padding(20)
        .background(.background.secondary, in: RoundedRectangle(cornerRadius: 20))
    }
}

/// The stories, in the order they are spoken, each linked to its source.
private struct RunningOrder: View {
    let stories: [Story]

    var body: some View {
        if !stories.isEmpty {
            VStack(alignment: .leading, spacing: 0) {
                Text("In this briefing")
                    .font(.headline)
                    .padding(.bottom, 10)
                ForEach(Array(stories.enumerated()), id: \.element.id) { index, story in
                    StoryRow(number: index + 1, story: story)
                    if index < stories.count - 1 { Divider() }
                }
            }
        }
    }
}

private struct StoryRow: View {
    let number: Int
    let story: Story

    var body: some View {
        Group {
            if let url = story.url {
                Link(destination: url) { row(chevron: true) }
                    .buttonStyle(.plain)
            } else {
                row(chevron: false)
            }
        }
    }

    private func row(chevron: Bool) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Text("\(number)")
                .font(.caption.monospacedDigit().weight(.bold))
                .foregroundStyle(.tint)
                .frame(width: 18, alignment: .trailing)
            Text(story.title)
                .font(.subheadline)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
            if chevron {
                Image(systemName: "arrow.up.right")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(.vertical, 11)
        .contentShape(Rectangle())
    }
}

private struct EmptyBriefing: View {
    let message: String?

    var body: some View {
        ContentUnavailableView {
            Label("No briefing yet", systemImage: "waveform.slash")
        } description: {
            Text(message ?? "Run `make briefing` on your Mac to make one.")
        }
    }
}

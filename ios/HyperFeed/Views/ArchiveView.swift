import SwiftUI

/// Every earlier briefing the feed still carries.
struct ArchiveView: View {
    let episodes: [Episode]

    @Environment(AudioPlayer.self) private var player

    var body: some View {
        List(episodes) { episode in
            NavigationLink {
                EpisodeDetailView(episode: episode)
            } label: {
                VStack(alignment: .leading, spacing: 5) {
                    Text(Format.shortDate(episode.published))
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.tint)
                    Text(episode.title)
                        .font(.subheadline)
                        .lineLimit(2)
                    HStack(spacing: 10) {
                        Label(Format.minutes(episode.duration), systemImage: "clock")
                        Label("\(episode.stories.count)", systemImage: "list.bullet")
                        if player.episode?.id == episode.id {
                            Label("playing", systemImage: "waveform")
                                .foregroundStyle(.tint)
                        }
                    }
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                }
                .padding(.vertical, 3)
            }
        }
        .navigationTitle("Earlier")
        .navigationBarTitleDisplayMode(.inline)
        .safeAreaInset(edge: .bottom) { MiniPlayer() }
    }
}

/// One earlier briefing, with the same running order the digest shows.
struct EpisodeDetailView: View {
    let episode: Episode

    @Environment(AudioPlayer.self) private var player

    private var isCurrent: Bool { player.episode?.id == episode.id }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                Text(Format.shortDate(episode.published).uppercased())
                    .font(.caption.weight(.bold))
                    .foregroundStyle(.tint)
                Text(episode.title)
                    .font(.title3.bold())
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: 12) {
                    Label(Format.minutes(episode.duration), systemImage: "clock")
                    Label("\(episode.stories.count) stories", systemImage: "list.bullet")
                }
                .font(.caption)
                .foregroundStyle(.secondary)

                Button {
                    player.toggle(episode)
                } label: {
                    HStack {
                        Image(systemName: isCurrent && player.isPlaying
                              ? "pause.fill" : "play.fill")
                        Text(isCurrent && player.isPlaying ? "Pause" : "Play")
                            .fontWeight(.semibold)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 10)
                }
                .buttonStyle(.borderedProminent)

                Text(episode.summary)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)

                if !episode.stories.isEmpty {
                    Divider()
                    Text("In this briefing").font(.headline)
                    ForEach(Array(episode.stories.enumerated()), id: \.element.id) { index, story in
                        if let url = story.url {
                            Link(destination: url) { storyRow(index + 1, story, linked: true) }
                                .buttonStyle(.plain)
                        } else {
                            storyRow(index + 1, story, linked: false)
                        }
                    }
                }
            }
            .padding(20)
            .padding(.bottom, 80)
        }
        .navigationBarTitleDisplayMode(.inline)
        .safeAreaInset(edge: .bottom) { MiniPlayer() }
    }

    private func storyRow(_ number: Int, _ story: Story, linked: Bool) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Text("\(number)")
                .font(.caption.monospacedDigit().weight(.bold))
                .foregroundStyle(.tint)
                .frame(width: 18, alignment: .trailing)
            Text(story.title)
                .font(.subheadline)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
            if linked {
                Image(systemName: "arrow.up.right")
                    .font(.caption2).foregroundStyle(.secondary)
            }
        }
        .padding(.vertical, 8)
        .contentShape(Rectangle())
    }
}

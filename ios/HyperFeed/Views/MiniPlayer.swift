import SwiftUI

/// The bar that stays put while you read the running order.
///
/// Present only once something is loaded, so it never occupies the bottom of
/// a screen that has nothing to play.
struct MiniPlayer: View {
    @Environment(AudioPlayer.self) private var player
    @State private var showingFullPlayer = false

    var body: some View {
        if let episode = player.episode {
            Button { showingFullPlayer = true } label: {
                VStack(spacing: 0) {
                    ProgressView(value: player.progress)
                        .progressViewStyle(.linear)
                        .tint(.accentColor)
                    HStack(spacing: 12) {
                        Image(systemName: "waveform")
                            .foregroundStyle(.tint)
                            .symbolEffect(.variableColor, isActive: player.isPlaying)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(episode.title)
                                .font(.footnote.weight(.medium))
                                .lineLimit(1)
                            Text("\(Format.time(player.position)) / \(Format.time(player.duration))")
                                .font(.caption2.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button {
                            player.toggle(episode)
                        } label: {
                            Image(systemName: player.isPlaying ? "pause.fill" : "play.fill")
                                .font(.title3)
                                .frame(width: 40, height: 40)
                        }
                        .buttonStyle(.plain)
                    }
                    .padding(.horizontal, 16)
                    .padding(.vertical, 10)
                }
                .background(.bar)
            }
            .buttonStyle(.plain)
            .sheet(isPresented: $showingFullPlayer) { NowPlayingView() }
        }
    }
}

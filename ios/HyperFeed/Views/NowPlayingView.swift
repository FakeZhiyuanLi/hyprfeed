import SwiftUI

/// The full player: scrub, skip, speed.
struct NowPlayingView: View {
    @Environment(AudioPlayer.self) private var player
    @Environment(\.dismiss) private var dismiss
    @State private var scrubPosition: Double = 0

    var body: some View {
        NavigationStack {
            VStack(spacing: 28) {
                Spacer()
                artwork
                if let episode = player.episode {
                    VStack(spacing: 6) {
                        Text(episode.title)
                            .font(.title3.bold())
                            .multilineTextAlignment(.center)
                        Text(Format.shortDate(episode.published))
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                    }
                    .padding(.horizontal, 24)
                }
                scrubber
                transport
                speedPicker
                Spacer()
            }
            .padding(.bottom, 20)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button { dismiss() } label: {
                        Image(systemName: "chevron.down")
                    }
                }
            }
        }
        .presentationDragIndicator(.visible)
    }

    private var artwork: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 24)
                .fill(LinearGradient(colors: [.accentColor.opacity(0.8),
                                              .accentColor.opacity(0.3)],
                                     startPoint: .topLeading,
                                     endPoint: .bottomTrailing))
            Image(systemName: "waveform")
                .font(.system(size: 76, weight: .light))
                .foregroundStyle(.white)
                .symbolEffect(.variableColor, isActive: player.isPlaying)
        }
        .frame(width: 220, height: 220)
    }

    /// Bound to a local value while dragging. Bound straight to `position`,
    /// the periodic time observer overwrites the thumb between frames and it
    /// snaps back under the user's finger.
    private var scrubber: some View {
        VStack(spacing: 4) {
            Slider(
                value: Binding(
                    get: { player.isScrubbing ? scrubPosition : player.position },
                    set: { scrubPosition = $0 }
                ),
                in: 0...max(player.duration, 1),
                onEditingChanged: { editing in
                    if editing {
                        scrubPosition = player.position
                        player.isScrubbing = true
                    } else {
                        player.seek(to: scrubPosition)
                        player.isScrubbing = false
                    }
                }
            )
            HStack {
                Text(Format.time(player.isScrubbing ? scrubPosition : player.position))
                Spacer()
                Text("-" + Format.time(max(0, player.duration - (player.isScrubbing ? scrubPosition : player.position))))
            }
            .font(.caption.monospacedDigit())
            .foregroundStyle(.secondary)
        }
        .padding(.horizontal, 28)
    }

    private var transport: some View {
        HStack(spacing: 40) {
            Button { player.skip(by: -AudioPlayer.skipBackSeconds) } label: {
                Image(systemName: "gobackward.15").font(.title)
            }
            Button {
                if let episode = player.episode { player.toggle(episode) }
            } label: {
                if player.isLoading {
                    ProgressView().frame(width: 64, height: 64)
                } else {
                    Image(systemName: player.isPlaying
                          ? "pause.circle.fill" : "play.circle.fill")
                        .font(.system(size: 64))
                }
            }
            Button { player.skip(by: AudioPlayer.skipForwardSeconds) } label: {
                Image(systemName: "goforward.30").font(.title)
            }
        }
        .buttonStyle(.plain)
        .foregroundStyle(.primary)
    }

    private var speedPicker: some View {
        Menu {
            ForEach(AudioPlayer.speeds, id: \.self) { speed in
                Button {
                    player.speed = speed
                } label: {
                    if player.speed == speed { Label(label(speed), systemImage: "checkmark") }
                    else { Text(label(speed)) }
                }
            }
        } label: {
            Label(label(player.speed), systemImage: "speedometer")
                .font(.subheadline.weight(.medium))
        }
    }

    private func label(_ speed: Float) -> String {
        speed == speed.rounded() ? "\(Int(speed))×" : String(format: "%g×", speed)
    }
}

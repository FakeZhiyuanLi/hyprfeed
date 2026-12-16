import AVFoundation
import Combine
import Foundation
import MediaPlayer
import Observation

/// Plays a briefing, including when the phone is locked.
///
/// AVPlayer, not AVAudioPlayer: this streams. `publish/serve.py` now answers
/// byte ranges, which is what lets playback start before the whole episode
/// has arrived and lets a scrub land without re-downloading — a 15-minute
/// episode is ~14 MB and waiting for all of it before the first word is not
/// a morning briefing.
@MainActor
@Observable
final class AudioPlayer {
    private(set) var episode: Episode?
    private(set) var isPlaying = false
    private(set) var isLoading = false
    private(set) var position: TimeInterval = 0
    private(set) var duration: TimeInterval = 0
    private(set) var errorMessage: String?

    /// Set while the user drags, so the ticking clock does not fight the
    /// thumb and snap it back under their finger.
    var isScrubbing = false

    static let skipBackSeconds: TimeInterval = 15
    static let skipForwardSeconds: TimeInterval = 30
    static let speeds: [Float] = [0.8, 1.0, 1.25, 1.5, 1.75, 2.0]

    var speed: Float = 1.0 {
        didSet {
            // Only touch `rate` while playing: setting it on a paused player
            // is what STARTS it, so changing speed would resume the episode.
            if isPlaying { player?.rate = speed }
            updateNowPlaying()
        }
    }

    var progress: Double {
        duration > 0 ? min(1, max(0, position / duration)) : 0
    }

    private var player: AVPlayer?
    private var timeObserver: Any?
    private var endObserver: NSObjectProtocol?

    init() {
        configureRemoteCommands()
    }

    // MARK: - Transport

    func play(_ episode: Episode) {
        if self.episode?.id == episode.id, player != nil {
            resume()
            return
        }
        load(episode)
    }

    func toggle(_ episode: Episode) {
        if self.episode?.id == episode.id, isPlaying { pause() }
        else { play(episode) }
    }

    func pause() {
        player?.pause()
        isPlaying = false
        updateNowPlaying()
    }

    func resume() {
        guard player != nil else { return }
        activateSession()
        player?.rate = speed
        isPlaying = true
        updateNowPlaying()
    }

    func skip(by seconds: TimeInterval) {
        seek(to: position + seconds)
    }

    func seek(to seconds: TimeInterval) {
        guard let player, duration > 0 else { return }
        let target = min(max(0, seconds), duration)
        position = target
        // Exact: the default tolerance snaps to the nearest keyframe, which
        // in a spoken briefing can be seconds away and lands mid-word.
        player.seek(to: CMTime(seconds: target, preferredTimescale: 600),
                    toleranceBefore: .zero, toleranceAfter: .zero)
        updateNowPlaying()
    }

    // MARK: - Loading

    private func load(_ episode: Episode) {
        teardown()
        self.episode = episode
        // From the feed, so the scrubber has a length before a single byte
        // has been fetched.
        duration = episode.duration
        position = 0
        isLoading = true
        errorMessage = nil

        activateSession()
        let item = AVPlayerItem(url: episode.audioURL)
        let player = AVPlayer(playerItem: item)
        player.actionAtItemEnd = .pause
        self.player = player
        observe(item: item, player: player)
        player.rate = speed
        isPlaying = true
        updateNowPlaying()
    }

    private func observe(item: AVPlayerItem, player: AVPlayer) {
        timeObserver = player.addPeriodicTimeObserver(
            forInterval: CMTime(seconds: 0.25, preferredTimescale: 600),
            queue: .main
        ) { [weak self] time in
            MainActor.assumeIsolated {
                guard let self else { return }
                if item.status == .failed {
                    self.fail(item.error)
                    return
                }
                if item.status == .readyToPlay {
                    self.isLoading = false
                    // The measured length wins over the feed's, which is
                    // rounded to whole seconds and can be a beat short.
                    let measured = item.duration.seconds
                    if measured.isFinite, measured > 0 { self.duration = measured }
                }
                if !self.isScrubbing { self.position = time.seconds }
                self.updateNowPlaying()
            }
        }

        endObserver = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemDidPlayToEndTime, object: item, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.isPlaying = false
                self.position = self.duration
                self.updateNowPlaying()
            }
        }
    }

    private func fail(_ error: Error?) {
        isLoading = false
        isPlaying = false
        errorMessage = """
        Couldn't play this episode.
        Is `make serve` running on your Mac?
        """
        teardown(keepEpisode: true)
    }

    private func teardown(keepEpisode: Bool = false) {
        if let timeObserver { player?.removeTimeObserver(timeObserver) }
        timeObserver = nil
        if let endObserver { NotificationCenter.default.removeObserver(endObserver) }
        endObserver = nil
        player?.pause()
        player = nil
        if !keepEpisode { episode = nil }
    }

    /// `.playback`, so the silent switch does not mute a briefing the user
    /// deliberately started, and so audio continues once the screen locks.
    private func activateSession() {
        do {
            try AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio)
            try AVAudioSession.sharedInstance().setActive(true)
        } catch {
            errorMessage = "This device wouldn't start audio playback."
        }
    }

    // MARK: - Lock screen

    private func configureRemoteCommands() {
        let centre = MPRemoteCommandCenter.shared()
        centre.playCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.resume() }
            return .success
        }
        centre.pauseCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.pause() }
            return .success
        }
        centre.skipBackwardCommand.preferredIntervals = [NSNumber(value: Self.skipBackSeconds)]
        centre.skipBackwardCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.skip(by: -Self.skipBackSeconds) }
            return .success
        }
        centre.skipForwardCommand.preferredIntervals = [NSNumber(value: Self.skipForwardSeconds)]
        centre.skipForwardCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.skip(by: Self.skipForwardSeconds) }
            return .success
        }
        centre.changePlaybackPositionCommand.addTarget { [weak self] event in
            guard let event = event as? MPChangePlaybackPositionCommandEvent
            else { return .commandFailed }
            MainActor.assumeIsolated { self?.seek(to: event.positionTime) }
            return .success
        }
    }

    private func updateNowPlaying() {
        guard let episode else {
            MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
            return
        }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = [
            MPMediaItemPropertyTitle: episode.title,
            MPMediaItemPropertyAlbumTitle: "HyperFeed",
            MPMediaItemPropertyPlaybackDuration: duration,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: position,
            MPNowPlayingInfoPropertyPlaybackRate: isPlaying ? Double(speed) : 0.0,
            MPNowPlayingInfoPropertyIsLiveStream: false,
        ]
    }
}

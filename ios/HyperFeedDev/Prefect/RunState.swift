import SwiftUI

/// A Prefect state type, plus how it should read on screen.
///
/// Prefect reports a state TYPE and a state NAME, and for HyperFeed the name
/// is the interesting half. `flows/daily.py` turns an `EpisodeRefused` into
/// `Failed(name: "ThinNewsDay")` precisely so a recurring, correct outcome —
/// a thin news day, nothing new since yesterday — is not read as a bug. The
/// type is still FAILED, so anything keying only on the type shows a red
/// square and loses the distinction that was the point of naming it.
enum RunState: String, Sendable {
    case scheduled = "SCHEDULED"
    case pending = "PENDING"
    case running = "RUNNING"
    case completed = "COMPLETED"
    case failed = "FAILED"
    case cancelled = "CANCELLED"
    case cancelling = "CANCELLING"
    case crashed = "CRASHED"
    case paused = "PAUSED"
    case unknown = "UNKNOWN"

    /// Never fails. A Prefect version that adds a state must not blank the UI.
    static func from(_ raw: String?) -> RunState {
        guard let raw else { return .unknown }
        return RunState(rawValue: raw.uppercased()) ?? .unknown
    }

    /// Still moving — the poll loop keeps running while this is true.
    var isActive: Bool {
        switch self {
        case .scheduled, .pending, .running, .cancelling, .paused: return true
        default: return false
        }
    }

    var isFailure: Bool {
        switch self {
        case .failed, .crashed: return true
        default: return false
        }
    }

    var tint: Color {
        switch self {
        case .completed: return .green
        case .running: return .blue
        case .failed, .crashed: return .red
        case .cancelled, .cancelling: return .orange
        case .scheduled, .pending: return .secondary
        case .paused: return .yellow
        case .unknown: return .secondary
        }
    }

    var symbolName: String {
        switch self {
        case .completed: return "checkmark.circle.fill"
        case .running: return "arrow.triangle.2.circlepath"
        case .failed, .crashed: return "xmark.octagon.fill"
        case .cancelled, .cancelling: return "slash.circle.fill"
        case .scheduled, .pending: return "clock"
        case .paused: return "pause.circle.fill"
        case .unknown: return "questionmark.circle"
        }
    }
}

import Foundation

/// What the app reads out of Prefect's payloads.
///
/// Every type here decodes a SUBSET. Prefect's flow-run object carries about
/// thirty-five fields; decoding the eight that matter means a server upgrade
/// that adds a field cannot break the client, and one that removes a field we
/// never read cannot either.

// MARK: - Flow runs

struct FlowRun: Codable, Identifiable, Sendable, Hashable {
    let id: String
    let name: String
    let stateType: String?
    let stateName: String?
    let startTime: Date?
    let endTime: Date?
    let totalRunTime: Double?
    let parameters: RunParameters?

    var state: RunState { .from(stateType) }

    /// The HyperFeed run id — `tech-run23` gives `run23`.
    ///
    /// Absent until `_adopt_run_id` renames the flow run, which happens INSIDE
    /// the flow body. A run triggered from this app is called something like
    /// `overjoyed-starling` for its first seconds, so this being nil is a
    /// normal early state and not an error to report.
    var hyperFeedRunID: String? {
        guard let range = name.range(of: #"run\d+$"#, options: .regularExpression)
        else { return nil }
        return String(name[range])
    }

    /// The niche the run was started for. The parameter is authoritative; the
    /// name prefix is only a mirror of it and is missing before adoption.
    var nicheSlug: String? {
        parameters?.nicheSlug ?? name.split(separator: "-").first.map(String.init)
    }

    /// Wall clock. Prefect reports `total_run_time` as 0 while a run is still
    /// going, so a running run has to be measured from its start instead —
    /// otherwise every in-flight run reads "0.0s" for its whole life.
    var elapsed: TimeInterval? {
        if let totalRunTime, totalRunTime > 0 { return totalRunTime }
        guard let startTime else { return nil }
        return (endTime ?? Date()).timeIntervalSince(startTime)
    }
}

/// NO explicit CodingKeys. The decoder converts every incoming key from
/// snake_case first, so `niche_slug` is already `nicheSlug` by the time
/// matching happens — spelling the wire name here would miss it.
struct RunParameters: Codable, Sendable, Hashable {
    let nicheSlug: String?
    let narrate: Bool?
}

// MARK: - Task runs

struct TaskRun: Codable, Identifiable, Sendable, Hashable {
    let id: String
    let name: String
    let stateType: String?
    let stateName: String?
    let startTime: Date?
    let endTime: Date?
    let totalRunTime: Double?

    var state: RunState { .from(stateType) }
    var stage: Stage? { Stage.from(taskName: name) }

    var elapsed: TimeInterval? {
        if let totalRunTime, totalRunTime > 0 { return totalRunTime }
        guard let startTime else { return nil }
        return (endTime ?? Date()).timeIntervalSince(startTime)
    }
}

// MARK: - Logs

struct LogEntry: Codable, Identifiable, Sendable, Hashable {
    let id: String
    let name: String
    let level: Int
    let message: String
    let timestamp: Date

    /// Python's numeric levels, which is what Prefect stores.
    var levelLabel: String {
        switch level {
        case ..<20: return "DEBUG"
        case ..<30: return "INFO"
        case ..<40: return "WARN"
        case ..<50: return "ERROR"
        default: return "CRIT"
        }
    }

    var isProblem: Bool { level >= 30 }

    /// `stages.narrate` reads better than `prefect.task_runs` in a tight row,
    /// and the domain loggers are the ones worth scanning for.
    var shortSource: String {
        name.hasPrefix("prefect.") ? String(name.dropFirst("prefect.".count)) : name
    }
}

// MARK: - Artifacts

struct RunArtifact: Codable, Identifiable, Sendable, Hashable {
    let id: String
    let key: String?
    let type: String?
    let description: String?
    let data: ArtifactData?
}

/// An artifact's payload is a markdown string for `markdown`/`link` artifacts
/// and an array of row objects for `table`, so it cannot be one Swift type.
/// Decoded as either, and rendered by whichever case arrived.
enum ArtifactData: Codable, Sendable, Hashable {
    case text(String)
    case rows([[String: String]])
    case other

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if let string = try? container.decode(String.self) {
            // A table artifact arrives as a JSON string holding an array.
            if let data = string.data(using: .utf8),
               let parsed = try? JSONDecoder().decode([[String: JSONValue]].self, from: data) {
                self = .rows(parsed.map { $0.mapValues(\.displayText) })
            } else {
                self = .text(string)
            }
            return
        }
        if let parsed = try? container.decode([[String: JSONValue]].self) {
            self = .rows(parsed.map { $0.mapValues(\.displayText) })
            return
        }
        self = .other
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .text(let string): try container.encode(string)
        case .rows(let rows): try container.encode(rows)
        case .other: try container.encodeNil()
        }
    }
}

/// A table cell is a string, a number or null depending on the column, and a
/// dev tool only ever prints it. Decoding to display text at the boundary
/// keeps that untyped-ness out of every view downstream.
enum JSONValue: Codable, Sendable, Hashable {
    case string(String), number(Double), bool(Bool), null

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() { self = .null; return }
        if let value = try? container.decode(String.self) { self = .string(value); return }
        if let value = try? container.decode(Bool.self) { self = .bool(value); return }
        if let value = try? container.decode(Double.self) { self = .number(value); return }
        self = .null
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .string(let value): try container.encode(value)
        case .number(let value): try container.encode(value)
        case .bool(let value): try container.encode(value)
        case .null: try container.encodeNil()
        }
    }

    var displayText: String {
        switch self {
        case .string(let value): return value
        case .bool(let value): return value ? "yes" : "no"
        case .null: return "—"
        case .number(let value):
            return value == value.rounded()
                ? String(Int(value))
                : String(format: "%g", value)
        }
    }
}

// MARK: - Deployments

struct Deployment: Codable, Identifiable, Sendable, Hashable {
    let id: String
    let name: String
    let flowId: String
}

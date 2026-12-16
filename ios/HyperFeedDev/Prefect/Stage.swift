import Foundation

/// The pipeline's stages, in the order `flows/daily.py` runs them.
///
/// Prefect names a task run `<task name>-<dynamic key>` — `find-677`,
/// `report-story-8ed` — so the name on the wire is never the stage. The
/// dynamic key is what makes three concurrent report tasks distinct, and it
/// is exactly what has to come off before two runs can be compared.
enum Stage: String, CaseIterable, Identifiable, Sendable {
    case find = "find"
    case pick = "pick"
    case report = "report-story"
    case segment = "segment"
    case narrate = "narrate"

    var id: String { rawValue }

    /// What the stage produces, in the words the pipeline itself uses.
    var summary: String {
        switch self {
        case .find: return "fetch feeds, collect candidates"
        case .pick: return "rank and choose the stories"
        case .report: return "extract facts, one task per story"
        case .segment: return "write the script, gate it"
        case .narrate: return "ElevenLabs — the only step that spends money"
        }
    }

    /// The stage a Prefect task run belongs to, or nil if it is not one of
    /// ours. Drops the LAST hyphenated component: `report-story-8ed` has two
    /// hyphens and only the final one separates the dynamic key.
    static func from(taskName: String) -> Stage? {
        guard let cut = taskName.lastIndex(of: "-") else {
            return Stage(rawValue: taskName)
        }
        return Stage(rawValue: String(taskName[taskName.startIndex..<cut]))
    }
}

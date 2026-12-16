import SwiftUI

/// A run's state, as a pill.
///
/// Shows the state NAME when it differs from the type. `flows/daily.py`
/// returns `Failed(name: "ThinNewsDay")` for a refusal — the pipeline working
/// correctly and declining to publish — and a badge reading only "Failed"
/// throws away the one word that says so.
struct StatusBadge: View {
    let state: RunState
    var name: String?
    var compact = false

    private var label: String {
        guard let name, !name.isEmpty else { return state.rawValue.capitalized }
        // "Completed"/"Failed" restate the type; anything else is the refusal
        // reason and is the more informative of the two.
        return name.caseInsensitiveCompare(state.rawValue) == .orderedSame
            ? state.rawValue.capitalized
            : name
    }

    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: state.symbolName)
                .symbolEffect(.rotate, isActive: state == .running)
            if !compact { Text(label) }
        }
        .font(.caption.weight(.semibold))
        .foregroundStyle(state.tint)
        .padding(.horizontal, compact ? 4 : 8)
        .padding(.vertical, 4)
        .background(state.tint.opacity(0.12), in: Capsule())
    }
}

import SwiftUI

/// The pipeline as a vertical timeline — the screen that answers
/// "did this morning's episode ship, and if not where did it stop".
struct StageTimelineView: View {
    let timeline: [StageProgress]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(timeline.enumerated()), id: \.element.id) { index, progress in
                StageRow(progress: progress,
                         isLast: index == timeline.count - 1)
            }
        }
    }
}

private struct StageRow: View {
    let progress: StageProgress
    let isLast: Bool

    private var state: RunState { progress.state }

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            rail
            details
        }
    }

    /// The connector is drawn dim for a stage that never started, so the eye
    /// lands on the boundary between what ran and what did not.
    private var rail: some View {
        VStack(spacing: 0) {
            Image(systemName: state.symbolName)
                .font(.system(size: 18))
                .foregroundStyle(progress.hasStarted ? state.tint : Color.secondary.opacity(0.4))
                .symbolEffect(.pulse, isActive: state == .running)
                .frame(width: 24, height: 24)
            if !isLast {
                Rectangle()
                    .fill(progress.hasStarted ? state.tint.opacity(0.35)
                                              : Color.secondary.opacity(0.15))
                    .frame(width: 2)
                    .frame(minHeight: 22)
            }
        }
    }

    private var details: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack {
                Text(progress.stage.rawValue)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(progress.hasStarted ? .primary : .secondary)
                // The fan-out made visible. Three report tasks are the run's
                // only parallelism and most of its wall clock.
                if progress.taskRuns.count > 1 {
                    Text("×\(progress.taskRuns.count)")
                        .font(.caption2.weight(.bold))
                        .padding(.horizontal, 5).padding(.vertical, 1)
                        .background(.tint.opacity(0.15), in: Capsule())
                }
                Spacer()
                if progress.hasStarted {
                    Text(Format.duration(progress.elapsed))
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
            }
            Text(progress.stage.summary)
                .font(.caption)
                .foregroundStyle(.secondary)
            if progress.taskRuns.count > 1 {
                fanOut
            }
        }
        .padding(.bottom, isLast ? 0 : 10)
    }

    private var fanOut: some View {
        HStack(spacing: 4) {
            ForEach(progress.taskRuns) { task in
                StatusBadge(state: task.state, name: task.stateName, compact: true)
            }
        }
        .padding(.top, 2)
    }
}

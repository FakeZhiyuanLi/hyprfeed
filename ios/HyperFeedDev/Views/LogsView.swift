import SwiftUI

/// The run's log tail, newest first.
struct LogsView: View {
    let logs: [LogEntry]
    @State private var problemsOnly = false

    private var visible: [LogEntry] {
        problemsOnly ? logs.filter(\.isProblem) : logs
    }

    var body: some View {
        List {
            Section {
                Toggle("Warnings and errors only", isOn: $problemsOnly)
                    .font(.subheadline)
            }
            Section {
                if visible.isEmpty {
                    Text(problemsOnly ? "No warnings or errors." : "No log lines yet.")
                        .foregroundStyle(.secondary)
                }
                ForEach(visible) { entry in
                    LogRow(entry: entry)
                }
            } header: {
                Text("\(visible.count) lines")
            }
        }
        .navigationTitle("Logs")
        .navigationBarTitleDisplayMode(.inline)
    }
}

private struct LogRow: View {
    let entry: LogEntry

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 6) {
                Text(entry.levelLabel)
                    .font(.caption2.weight(.bold))
                    .foregroundStyle(tint)
                Text(entry.shortSource)
                    .font(.caption2.monospaced())
                    .foregroundStyle(.secondary)
                Spacer()
                Text(Format.clock(entry.timestamp))
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            Text(entry.message)
                .font(.caption.monospaced())
                .textSelection(.enabled)
        }
        .padding(.vertical, 1)
    }

    private var tint: Color {
        switch entry.level {
        case 40...: return .red
        case 30..<40: return .orange
        default: return .secondary
        }
    }
}

import SwiftUI

/// The provenance `_publish_provenance` attaches to every run — the files it
/// wrote and the model calls that produced them. Published from a `finally`
/// on the Python side, so a FAILED run has these too, which is when they are
/// worth the most.
struct ArtifactsView: View {
    let artifacts: [RunArtifact]

    var body: some View {
        List {
            if artifacts.isEmpty {
                ContentUnavailableView("No artifacts",
                                       systemImage: "doc.text.magnifyingglass",
                                       description: Text("Prefect records these when the flow finishes a stage."))
            }
            ForEach(artifacts) { artifact in
                Section {
                    ArtifactBody(artifact: artifact)
                } header: {
                    Text(artifact.key ?? "artifact")
                } footer: {
                    if let description = artifact.description {
                        Text(description).font(.caption)
                    }
                }
            }
        }
        .navigationTitle("Artifacts")
        .navigationBarTitleDisplayMode(.inline)
    }
}

private struct ArtifactBody: View {
    let artifact: RunArtifact

    var body: some View {
        switch artifact.data {
        case .text(let markdown):
            // Rendered as monospaced source rather than formatted markdown:
            // the run-outputs artifact is a file table whose columns only line
            // up in a fixed pitch, and proportional text turns it to mush.
            Text(markdown)
                .font(.caption.monospaced())
                .textSelection(.enabled)
        case .rows(let rows):
            ArtifactTable(rows: rows)
        case .other, .none:
            Text("Nothing to show.").foregroundStyle(.secondary)
        }
    }
}

/// The model-calls table. Scrolls horizontally — eight columns will never fit
/// a phone, and wrapping them makes the row heights meaningless.
private struct ArtifactTable: View {
    let rows: [[String: String]]

    /// Column order comes from the first row's key order being lost in a
    /// dictionary, so sort for stability: a table whose columns reshuffle on
    /// every refresh is unreadable.
    private var columns: [String] {
        Array(Set(rows.flatMap(\.keys))).sorted()
    }

    var body: some View {
        ScrollView(.horizontal, showsIndicators: true) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 12) {
                    ForEach(columns, id: \.self) { column in
                        Text(column)
                            .font(.caption2.weight(.bold))
                            .frame(width: 78, alignment: .leading)
                    }
                }
                Divider()
                ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                    HStack(spacing: 12) {
                        ForEach(columns, id: \.self) { column in
                            Text(row[column] ?? "—")
                                .font(.caption2.monospaced())
                                .lineLimit(1)
                                .frame(width: 78, alignment: .leading)
                        }
                    }
                }
            }
            .padding(.vertical, 4)
        }
    }
}

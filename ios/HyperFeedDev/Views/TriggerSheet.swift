import SwiftUI

/// Start a run.
///
/// Narration DEFAULTS OFF. It is the only step that spends real money — every
/// model call upstream runs on a free endpoint — so the destructive-to-the-
/// wallet option is the one you have to reach for, not the one you get by
/// tapping through.
struct TriggerSheet: View {
    let store: RunsStore

    @Environment(\.dismiss) private var dismiss
    @State private var nicheSlug = "tech"
    @State private var narrate = false
    @State private var isStarting = false
    @State private var errorMessage: String?

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    // Typed, not picked: niches.py is the registry and the app
                    // has no way to read it. A wrong slug fails fast in `find`
                    // rather than silently briefing the wrong subject.
                    TextField("Niche slug", text: $nicheSlug)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                } header: {
                    Text("Niche")
                } footer: {
                    Text("Must match a slug in niches.py. `tech` is the only one registered.")
                }

                Section {
                    Toggle("Narrate", isOn: $narrate)
                } footer: {
                    Text(narrate
                         ? "Spends ElevenLabs credit — about one per character."
                         : "Dry run: stops at the finished script and spends nothing.")
                }

                if let errorMessage {
                    Section { ErrorNotice(message: errorMessage) }
                }

                Section {
                    Button {
                        Task { await start() }
                    } label: {
                        HStack {
                            Spacer()
                            if isStarting {
                                ProgressView()
                            } else {
                                Label(narrate ? "Start and narrate" : "Start dry run",
                                      systemImage: "play.fill")
                            }
                            Spacer()
                        }
                    }
                    .disabled(isStarting || nicheSlug.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
            .navigationTitle("New run")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
    }

    private func start() async {
        isStarting = true
        defer { isStarting = false }
        do {
            _ = try await store.startRun(
                nicheSlug: nicheSlug.trimmingCharacters(in: .whitespaces),
                narrate: narrate)
            dismiss()
        } catch {
            errorMessage = error.localizedDescription
        }
    }
}

import SwiftUI

struct SettingsView: View {
    @Environment(Settings.self) private var settings
    @Environment(\.dismiss) private var dismiss
    @State private var checkResult: String?
    @State private var isChecking = false

    var body: some View {
        @Bindable var settings = settings
        NavigationStack {
            Form {
                Section {
                    TextField("Prefect API", text: $settings.prefectBaseURLText)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                } header: {
                    Text("Prefect")
                } footer: {
                    Text("Started by `make run`. Include the /api suffix.")
                }

                Section {
                    TextField("Episode server", text: $settings.episodeBaseURLText)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                } header: {
                    Text("Episodes")
                } footer: {
                    Text("Started by `make serve`. Serves the audio this app plays.")
                }

                Section {
                    Button {
                        Task { await check() }
                    } label: {
                        HStack {
                            Text("Test connection")
                            Spacer()
                            if isChecking { ProgressView() }
                        }
                    }
                    if let checkResult {
                        Text(checkResult).font(.footnote).foregroundStyle(.secondary)
                    }
                    Button("Reset to defaults", role: .destructive) {
                        settings.resetToDefaults()
                        checkResult = nil
                    }
                } footer: {
                    Text("The simulator shares your Mac's network, so 127.0.0.1 reaches your Mac. A physical iPhone needs its LAN address instead.")
                }
            }
            .navigationTitle("Settings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
    }

    private func check() async {
        isChecking = true
        defer { isChecking = false }
        guard let client = settings.client else {
            checkResult = "That Prefect address isn't a valid URL."
            return
        }
        do {
            try await client.health()
            let deployment = try await client.devDeployment()
            checkResult = deployment == nil
                ? "Prefect is up. No `dev` deployment — run `make deploy` to start runs."
                : "Prefect is up and the `dev` deployment is serving."
        } catch {
            checkResult = error.localizedDescription
        }
    }
}

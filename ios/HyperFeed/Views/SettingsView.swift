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
                    TextField("Feed URL", text: $settings.feedURLText)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                } header: {
                    Text("Podcast feed")
                } footer: {
                    Text("The RSS feed served by `make serve`. This is the same feed Apple Podcasts or Overcast would subscribe to — this app is one client, not the only one.")
                }

                Section {
                    Button {
                        Task { await check() }
                    } label: {
                        HStack {
                            Text("Test feed")
                            Spacer()
                            if isChecking { ProgressView() }
                        }
                    }
                    if let checkResult {
                        Text(checkResult).font(.footnote).foregroundStyle(.secondary)
                    }
                    Button("Reset to default", role: .destructive) {
                        settings.resetToDefault()
                        checkResult = nil
                    }
                } footer: {
                    Text("The simulator shares your Mac's network, so 127.0.0.1 reaches it. A physical iPhone needs the Mac's LAN address, and `publish/serve.py` binds loopback only.")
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
        guard let url = settings.feedURL else {
            checkResult = "That isn't a valid URL."
            return
        }
        do {
            let episodes = try await FeedClient().episodes(at: url)
            checkResult = episodes.isEmpty
                ? "Feed reached, but it carries no episodes yet."
                : "Feed reached — \(episodes.count) episode(s), newest \(Format.shortDate(episodes[0].published))."
        } catch {
            checkResult = error.localizedDescription
        }
    }
}

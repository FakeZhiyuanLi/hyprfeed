import Foundation

enum Format {
    /// `15:02`, `1:02:11`. Hours only when there are hours — a briefing runs
    /// about fifteen minutes and a permanent `00:` column is dead width.
    static func time(_ seconds: TimeInterval) -> String {
        guard seconds.isFinite, seconds >= 0 else { return "0:00" }
        let total = Int(seconds.rounded())
        let (hours, minutes, secs) = (total / 3600, total % 3600 / 60, total % 60)
        return hours > 0
            ? String(format: "%d:%02d:%02d", hours, minutes, secs)
            : String(format: "%d:%02d", minutes, secs)
    }

    /// `15 min` — for a duration badge, where seconds are noise.
    static func minutes(_ seconds: TimeInterval) -> String {
        let mins = max(1, Int((seconds / 60).rounded()))
        return "\(mins) min"
    }

    /// "This morning" for today, "Yesterday", then a date. A daily show is
    /// read by WHEN, and a listener checking at 7am wants confirmation that
    /// this is today's, not a timestamp to decode.
    static func editionLabel(_ date: Date?) -> String {
        guard let date else { return "Undated" }
        let calendar = Calendar.current
        if calendar.isDateInToday(date) {
            return calendar.component(.hour, from: Date()) < 12
                ? "This morning" : "Today"
        }
        if calendar.isDateInYesterday(date) { return "Yesterday" }
        return dayFormatter.string(from: date)
    }

    static func shortDate(_ date: Date?) -> String {
        guard let date else { return "—" }
        return dayFormatter.string(from: date)
    }

    private static let dayFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.setLocalizedDateFormatFromTemplate("EEEEdMMMM")
        return formatter
    }()
}

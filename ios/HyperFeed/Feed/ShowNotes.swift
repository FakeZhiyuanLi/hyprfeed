import Foundation

/// Pulls the running order out of an item's show notes.
///
/// `publish/feed.py` writes `content:encoded` as `<p>summary</p><ol><li><a
/// href="...">title</a></li>...</ol>`, so the links are there to be read. The
/// plain `itunes:summary` carries the same titles WITHOUT urls, and is the
/// fallback — a story list with no links still beats no story list.
enum ShowNotes {
    /// Anchors first, then bare list items, in document order.
    private static let listItem = try! NSRegularExpression(
        pattern: #"<li>\s*(?:<a\s+href="([^"]*)"\s*>)?(.*?)(?:</a>)?\s*</li>"#,
        options: [.dotMatchesLineSeparators, .caseInsensitive])

    static func stories(html: String?, fallback: String?) -> [Story] {
        if let html, case let parsed = fromHTML(html), !parsed.isEmpty {
            return parsed
        }
        return fromPlainText(fallback)
    }

    private static func fromHTML(_ html: String) -> [Story] {
        let range = NSRange(html.startIndex..., in: html)
        return listItem.matches(in: html, range: range).compactMap { match in
            guard let titleRange = Range(match.range(at: 2), in: html) else {
                return nil
            }
            let title = decodeEntities(String(html[titleRange]))
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !title.isEmpty else { return nil }
            let href = Range(match.range(at: 1), in: html)
                .map { decodeEntities(String(html[$0])) }
            return Story(title: title, url: href.flatMap(URL.init(string:)))
        }
    }

    /// `- First story\n- Second story`, which is what itunes:summary holds.
    private static func fromPlainText(_ text: String?) -> [Story] {
        (text ?? "").split(separator: "\n").compactMap { line in
            let title = line.trimmingCharacters(in: .whitespaces)
                .trimmingPrefix("- ")
            let trimmed = String(title).trimmingCharacters(in: .whitespaces)
            return trimmed.isEmpty ? nil : Story(title: trimmed, url: nil)
        }
    }

    /// XMLParser resolves the five predefined entities and leaves the rest.
    /// A title carrying `&amp;` inside escaped HTML arrives double-escaped,
    /// so the inner layer has to come off here.
    private static func decodeEntities(_ text: String) -> String {
        text
            .replacingOccurrences(of: "&lt;", with: "<")
            .replacingOccurrences(of: "&gt;", with: ">")
            .replacingOccurrences(of: "&quot;", with: "\"")
            .replacingOccurrences(of: "&#39;", with: "'")
            .replacingOccurrences(of: "&apos;", with: "'")
            .replacingOccurrences(of: "&amp;", with: "&")
    }
}

import Foundation

/// Parses a podcast RSS document into episodes.
///
/// `XMLParser` with namespace processing ON, because the fields that matter
/// live in three namespaces at once: `enclosure` and `guid` are plain RSS,
/// `duration` is iTunes, and the linked running order is
/// `content:encoded`. Matching on the local name alone would confuse
/// `itunes:summary` with the channel's `description`.
final class FeedParser: NSObject {
    private var episodes: [Episode] = []
    private var element = ""
    private var text = ""

    // Only fields inside <item> are collected; the channel has a <title> and
    // a <description> too, and a parser that does not know where it is
    // attributes the show's blurb to the first episode.
    private var inItem = false
    private var itemTitle = ""
    private var itemSummary = ""
    private var itemGUID = ""
    private var itemNotes = ""
    private var itemPlainStories = ""
    private var itemDuration = ""
    private var itemDate = ""
    private var itemAudioURL: URL?
    private var itemAudioBytes: Int?

    private static let itunesNS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
    private static let contentNS = "http://purl.org/rss/1.0/modules/content/"

    func parse(_ data: Data) throws -> [Episode] {
        episodes = []
        let parser = XMLParser(data: data)
        parser.shouldProcessNamespaces = true
        parser.delegate = self
        guard parser.parse() else {
            throw FeedError.malformed(parser.parserError?.localizedDescription
                                      ?? "the document could not be read")
        }
        return episodes
    }
}

extension FeedParser: XMLParserDelegate {
    func parser(_ parser: XMLParser, didStartElement name: String,
                namespaceURI: String?, qualifiedName: String?,
                attributes: [String: String]) {
        element = name
        text = ""
        switch name {
        case "item":
            inItem = true
            resetItem()
        case "enclosure" where inItem:
            itemAudioURL = attributes["url"].flatMap(URL.init(string:))
            itemAudioBytes = attributes["length"].flatMap(Int.init)
        default:
            break
        }
    }

    func parser(_ parser: XMLParser, foundCharacters string: String) {
        text += string
    }

    /// CDATA reaches here as bytes rather than characters. Show notes written
    /// as CDATA by another generator would otherwise arrive empty, and the
    /// running order would silently fall back to unlinked titles.
    func parser(_ parser: XMLParser, foundCDATA CDATABlock: Data) {
        text += String(data: CDATABlock, encoding: .utf8) ?? ""
    }

    func parser(_ parser: XMLParser, didEndElement name: String,
                namespaceURI: String?, qualifiedName: String?) {
        defer { text = "" }
        guard inItem else { return }
        let value = text.trimmingCharacters(in: .whitespacesAndNewlines)

        switch (name, namespaceURI) {
        case ("item", _):
            inItem = false
            appendItem()
        case ("title", nil), ("title", ""):
            itemTitle = value
        case ("description", nil), ("description", ""):
            itemSummary = value
        case ("guid", nil), ("guid", ""):
            itemGUID = value
        case ("pubDate", nil), ("pubDate", ""):
            itemDate = value
        case ("encoded", Self.contentNS):
            itemNotes = value
        case ("duration", Self.itunesNS):
            itemDuration = value
        case ("summary", Self.itunesNS):
            itemPlainStories = value
        default:
            break
        }
    }

    private func resetItem() {
        itemTitle = ""; itemSummary = ""; itemGUID = ""; itemNotes = ""
        itemPlainStories = ""; itemDuration = ""; itemDate = ""
        itemAudioURL = nil; itemAudioBytes = nil
    }

    /// An item with no enclosure is not an episode. Dropping it beats
    /// showing a row whose play button cannot do anything.
    private func appendItem() {
        guard let audioURL = itemAudioURL, !itemTitle.isEmpty else { return }
        episodes.append(Episode(
            id: itemGUID.isEmpty ? audioURL.absoluteString : itemGUID,
            title: itemTitle,
            summary: itemSummary,
            audioURL: audioURL,
            audioBytes: itemAudioBytes,
            duration: FeedParser.seconds(from: itemDuration),
            published: FeedParser.date(from: itemDate),
            stories: ShowNotes.stories(html: itemNotes.isEmpty ? nil : itemNotes,
                                       fallback: itemPlainStories)))
    }

    /// `HH:MM:SS`, `MM:SS`, or plain seconds — all three are legal in a
    /// podcast feed and clients are expected to take whichever arrives.
    static func seconds(from text: String) -> TimeInterval {
        let parts = text.split(separator: ":").compactMap { Double($0) }
        guard !parts.isEmpty else { return 0 }
        return parts.reduce(0) { $0 * 60 + $1 }
    }

    /// RFC 2822. Fixed to POSIX and GMT: the month abbreviation is English in
    /// the document regardless of the phone's locale, and a device set to
    /// another language parses every date to nil otherwise — which sorts
    /// every episode as undated.
    static func date(from text: String) -> Date? {
        guard !text.isEmpty else { return nil }
        return rfc2822.date(from: text)
    }

    private static let rfc2822: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        formatter.dateFormat = "EEE, dd MMM yyyy HH:mm:ss Z"
        return formatter
    }()
}

enum FeedError: LocalizedError {
    case badURL(String)
    case unreachable(String)
    case http(Int)
    case malformed(String)
    case empty

    var errorDescription: String? {
        switch self {
        case .badURL(let text):
            return "That feed address isn't a valid URL: \(text)"
        case .unreachable(let host):
            return """
            Can't reach \(host).
            Start the episode server with `make serve` on your Mac.
            """
        case .http(let status):
            return "The feed server returned HTTP \(status)."
        case .malformed(let detail):
            return "That feed isn't valid RSS — \(detail)."
        case .empty:
            return "The feed has no episodes yet. Run `make briefing` to make one."
        }
    }
}

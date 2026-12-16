import Foundation

/// Fetches and parses the podcast feed. That is the whole network layer.
struct FeedClient: Sendable {
    var session: URLSession = .shared

    func episodes(at url: URL) async throws -> [Episode] {
        var request = URLRequest(url: url)
        request.timeoutInterval = 15
        // The feed is rebuilt from the runs directory on every request, so a
        // cached copy can be a morning out of date.
        request.cachePolicy = .reloadIgnoringLocalCacheData

        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch {
            throw FeedError.unreachable(url.host() ?? url.absoluteString)
        }
        if let http = response as? HTTPURLResponse,
           !(200..<300).contains(http.statusCode) {
            throw FeedError.http(http.statusCode)
        }
        let parsed = try FeedParser().parse(data)
        // Newest first. The feed is already ordered, but a client that
        // depends on the server's ordering breaks against any other host.
        return parsed.sorted {
            ($0.published ?? .distantPast) > ($1.published ?? .distantPast)
        }
    }
}

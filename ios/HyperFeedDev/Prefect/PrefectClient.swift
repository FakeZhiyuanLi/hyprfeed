import Foundation

/// Everything the app knows how to ask Prefect.
///
/// Prefect's read API is uniform: almost every list is a POST to
/// `<resource>/filter` with a JSON body, which is why these read as posts
/// rather than gets. Nothing here is HyperFeed-specific except the flow name
/// and the deployment name — this is a Prefect client that happens to be
/// pointed at one flow.
struct PrefectClient: Sendable {
    /// e.g. `http://127.0.0.1:4200/api`
    let baseURL: URL
    var session: URLSession = .shared

    static let flowName = "morning-briefing"
    /// Matches `DEPLOYMENT_NAME` in flows/daily.py.
    static let deploymentName = "dev"

    // MARK: - Reads

    func health() async throws {
        _ = try await send(path: "health", method: "GET", body: nil)
    }

    /// The briefing's runs, newest first.
    func flowRuns(limit: Int = 40) async throws -> [FlowRun] {
        try await decode(path: "flow_runs/filter", body: [
            "flows": ["name": ["any_": [.string(Self.flowName)]]],
            "limit": .int(limit),
            "sort": "START_TIME_DESC",
        ])
    }

    func flowRun(id: String) async throws -> FlowRun {
        try await decode(path: "flow_runs/\(id)", method: "GET", body: nil)
    }

    /// Ordered the way the pipeline ran them, so the timeline needs no sort.
    func taskRuns(flowRunID: String) async throws -> [TaskRun] {
        try await decode(path: "task_runs/filter", body: [
            "flow_runs": ["id": ["any_": [.string(flowRunID)]]],
            "limit": .int(200),
            "sort": "EXPECTED_START_TIME_ASC",
        ])
    }

    /// Newest first, because a tail is what anybody wants from a live run.
    func logs(flowRunID: String, limit: Int = 200) async throws -> [LogEntry] {
        try await decode(path: "logs/filter", body: [
            "logs": ["flow_run_id": ["any_": [.string(flowRunID)]]],
            "limit": .int(limit),
            "sort": "TIMESTAMP_DESC",
        ])
    }

    func artifacts(flowRunID: String) async throws -> [RunArtifact] {
        try await decode(path: "artifacts/filter", body: [
            "flow_runs": ["id": ["any_": [.string(flowRunID)]]],
            "limit": .int(50),
        ])
    }

    // MARK: - Writes

    /// The `dev` deployment, or nil when nothing is serving it.
    ///
    /// Nil is the ordinary case rather than a fault: the deployment only
    /// exists while `make deploy` runs, so the app has to be able to say
    /// "start this" is unavailable and still show every past run.
    func devDeployment() async throws -> Deployment? {
        let found: [Deployment] = try await decode(path: "deployments/filter", body: [
            "deployments": ["name": ["any_": [.string(Self.deploymentName)]]],
            "limit": .int(1),
        ])
        return found.first
    }

    /// Schedule a run. Returns immediately — the process running
    /// `flows.daily --serve` is what picks it up and executes it.
    func startRun(deploymentID: String, nicheSlug: String,
                  narrate: Bool) async throws -> FlowRun {
        try await decode(path: "deployments/\(deploymentID)/create_flow_run", body: [
            "parameters": ["niche_slug": .string(nicheSlug), "narrate": .bool(narrate)],
            "state": ["type": "SCHEDULED"],
        ])
    }

    /// `force` because a run that never reached a worker has no worker to ask.
    func cancelRun(flowRunID: String) async throws {
        _ = try await send(path: "flow_runs/\(flowRunID)/set_state", method: "POST", body: [
            "state": ["type": "CANCELLED", "name": "Cancelled"],
            "force": true,
        ])
    }

    // MARK: - Transport

    private func decode<T: Decodable>(path: String, method: String = "POST",
                                      body: JSON?) async throws -> T {
        let data = try await send(path: path, method: method, body: body)
        do {
            return try Self.decoder.decode(T.self, from: data)
        } catch {
            throw PrefectError.decoding(path: path, underlying: error)
        }
    }

    private func send(path: String, method: String,
                      body: JSON?) async throws -> Data {
        guard let url = URL(string: path, relativeTo: baseURL) else {
            throw PrefectError.badURL(baseURL.absoluteString + "/" + path)
        }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = 15
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONEncoder().encode(body)
        }

        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch {
            throw PrefectError.unreachable(baseURL: baseURL, underlying: error)
        }
        guard let http = response as? HTTPURLResponse else {
            throw PrefectError.unreachable(baseURL: baseURL, underlying: nil)
        }
        guard (200..<300).contains(http.statusCode) else {
            throw PrefectError.http(status: http.statusCode, path: path,
                                    body: String(data: data, encoding: .utf8) ?? "")
        }
        return data
    }

    /// Prefect stamps microseconds — `2026-08-20T07:53:54.115616Z` — which the
    /// plain internet-date format rejects, and it drops the fraction entirely
    /// on whole-second timestamps. Both spellings appear in one response, so
    /// the strategy has to try each rather than pick one.
    static let decoder: JSONDecoder = {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let withFraction = ISO8601DateFormatter()
        withFraction.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        let plain = ISO8601DateFormatter()
        plain.formatOptions = [.withInternetDateTime]
        decoder.dateDecodingStrategy = .custom { decoder in
            let text = try decoder.singleValueContainer().decode(String.self)
            if let date = withFraction.date(from: text) { return date }
            if let date = plain.date(from: text) { return date }
            throw PrefectError.badDate(text)
        }
        return decoder
    }()
}

/// Failures the UI can explain rather than just show.
enum PrefectError: LocalizedError {
    case badURL(String)
    case unreachable(baseURL: URL, underlying: Error?)
    case http(status: Int, path: String, body: String)
    case decoding(path: String, underlying: Error)
    case badDate(String)

    var errorDescription: String? {
        switch self {
        case .badURL(let text):
            return "That server address isn't a valid URL: \(text)"
        case .unreachable(let baseURL, _):
            return """
            Can't reach Prefect at \(baseURL.absoluteString).
            Start it with `make run` on your Mac.
            """
        case .http(let status, let path, _):
            return "Prefect returned HTTP \(status) for \(path)."
        case .decoding(let path, _):
            return "Couldn't read Prefect's response for \(path)."
        case .badDate(let text):
            return "Unrecognised timestamp from Prefect: \(text)"
        }
    }
}

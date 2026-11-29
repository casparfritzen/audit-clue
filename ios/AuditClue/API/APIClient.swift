// APIClient.swift
// async/await client for the frozen FastAPI contract (CONTRACT.md §4), ported from
// `frontend/src/api/client.ts`.
// Rules this file enforces:
// - It never invents documents, unit counts or receipts. A timeout or network failure on a
//   metered or write call becomes `APIError.deliveryUnknown`, so the UI asks the operator to
//   reconcile instead of retrying silently.
// - It calls only contract routes. Deleted routes (graph, copilot, demo-mode) do not exist here.
// - Image pages load only from server paths under `/api/`.

import Foundation
import os

/// Typed errors for every request the client makes.
nonisolated enum APIError: Error, Sendable, Equatable {
    /// The server answered with a non-2xx status. `code` is the contract error code when present.
    case http(status: Int, code: String?, message: String, body: Data?)
    /// The request did not complete in time.
    case timeout(seconds: Int)
    /// The backend is unreachable (connection refused, no route, DNS).
    case network(String)
    /// A metered or write request may have reached Cortea, but no answer came back.
    case deliveryUnknown(String)
    /// The answer was not the JSON shape of the contract.
    case malformed(String)
    /// The configured backend URL cannot form a request URL.
    case invalidURL(String)

    /// Short operator-facing text, matching `describeError()` in `client.ts`.
    var message: String {
        switch self {
        // Server messages lose a trailing period so callers can append their own sentence.
        case .http(_, _, let message, _): message.hasSuffix(".") ? String(message.dropLast()) : message
        case .timeout(let seconds): "No answer within \(seconds) s"
        case .network(let reason): "Backend unreachable (\(reason))"
        case .deliveryUnknown(let message): message
        case .malformed(let message): "Malformed response: \(message)"
        case .invalidURL(let url): "Invalid backend URL: \(url)"
        }
    }

    /// HTTP status, or nil when the request never got an answer.
    var status: Int? {
        if case .http(let status, _, _, _) = self { return status }
        return nil
    }

    /// True when the backend could not be reached at all (timeout or network failure).
    var isTransport: Bool {
        switch self {
        case .timeout, .network: true
        default: false
        }
    }
}

/// Stateless HTTP client bound to one backend origin.
nonisolated struct APIClient: Sendable {
    /// Backend origin, e.g. `http://127.0.0.1:8010`. No trailing slash.
    let baseURL: String
    private let session: URLSession
    private static let log = Logger(subsystem: "dev.auditclue.workbench", category: "api")

    /// Creates a client for one backend origin.
    init(baseURL: String, session: URLSession = .shared) {
        var trimmed = baseURL.trimmingCharacters(in: .whitespacesAndNewlines)
        while trimmed.hasSuffix("/") { trimmed.removeLast() }
        self.baseURL = trimmed
        self.session = session
    }

    // MARK: Transport

    private func makeURL(_ path: String) throws(APIError) -> URL {
        guard let url = URL(string: baseURL + path),
              let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https",
              url.host != nil
        else { throw .invalidURL(baseURL) }
        return url
    }

    /// Sends one request and returns the raw status and body.
    private func send(method: String, path: String, body: Data?, timeout: TimeInterval) async throws(APIError) -> (Int, Data) {
        var request = URLRequest(url: try makeURL(path), timeoutInterval: timeout)
        request.httpMethod = method
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        Self.log.debug("\(method, privacy: .public) \(path, privacy: .public)")
        do {
            let (data, response) = try await session.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            Self.log.debug("\(status) \(method, privacy: .public) \(path, privacy: .public)")
            return (status, data)
        } catch let error as URLError where error.code == .timedOut {
            throw .timeout(seconds: Int(timeout))
        } catch let error as URLError {
            throw .network(error.localizedDescription)
        } catch {
            throw .network(error.localizedDescription)
        }
    }

    private static let decoder = JSONDecoder()
    private static let encoder = JSONEncoder()

    /// Sends a request and decodes a 2xx JSON body as `T`. Non-2xx answers throw `.http`.
    private func request<T: Decodable>(_ type: T.Type, method: String, path: String,
                                       body: (some Encodable)?, timeout: TimeInterval) async throws(APIError) -> T {
        var payload: Data?
        if let body {
            do { payload = try Self.encoder.encode(body) } catch { throw .malformed("could not encode body") }
        }
        let (status, data) = try await send(method: method, path: path, body: payload, timeout: timeout)
        guard (200..<300).contains(status) else {
            let (code, message) = Self.errorFields(data, status: status)
            throw .http(status: status, code: code, message: message, body: data)
        }
        do {
            return try Self.decoder.decode(T.self, from: data)
        } catch {
            Self.log.error("decode \(path, privacy: .public): \(String(describing: error), privacy: .public)")
            throw .malformed(Self.describeDecoding(error))
        }
    }

    private func get<T: Decodable>(_ type: T.Type, _ path: String, timeout: TimeInterval) async throws(APIError) -> T {
        try await request(type, method: "GET", path: path, body: Optional<Int>.none, timeout: timeout)
    }

    // MARK: Error parsing

    /// Reads `{ error }`, `{ detail }`, or `{ detail: { error, message } }` from an error body.
    static func errorFields(_ data: Data, status: Int) -> (code: String?, message: String) {
        guard let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            return (nil, "HTTP \(status)")
        }
        var code: String?
        var message: String?
        if let error = object["error"] as? String { code = error }
        if let text = object["message"] as? String { message = text }
        if let detail = object["detail"] as? String {
            code = code ?? detail
        } else if let detail = object["detail"] as? [String: Any] {
            if let error = detail["error"] as? String { code = code ?? error }
            if let text = detail["message"] as? String { message = message ?? text }
        }
        if let message { return (code, message) }
        return (code, code.map { "HTTP \(status) · \($0)" } ?? "HTTP \(status)")
    }

    /// Reads per-draft 422 errors: the contract shape `{ errors: [...] }` (also under `detail`)
    /// or the FastAPI default `{ detail: [{ loc, msg }] }`.
    static func fieldErrors(_ data: Data?) -> [DraftFieldError] {
        guard let data, let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return [] }
        let direct = (object["errors"] as? [[String: Any]])
            ?? ((object["detail"] as? [String: Any])?["errors"] as? [[String: Any]])
        if let direct {
            return direct.map {
                DraftFieldError(index: $0["index"] as? Int ?? -1,
                                field: $0["field"] as? String ?? "draft",
                                message: $0["message"] as? String ?? "Invalid value")
            }
        }
        if let detail = object["detail"] as? [[String: Any]] {
            return detail.map { item in
                let loc = item["loc"] as? [Any] ?? []
                let index = loc.compactMap { $0 as? Int }.first ?? -1
                let field = loc.compactMap { $0 as? String }.last ?? "draft"
                return DraftFieldError(index: index, field: field, message: item["msg"] as? String ?? "Invalid value")
            }
        }
        return []
    }

    private static func describeDecoding(_ error: any Error) -> String {
        guard let decoding = error as? DecodingError else { return String(describing: error) }
        switch decoding {
        case .keyNotFound(let key, let context):
            return "missing \(key.stringValue) at \(context.codingPath.map(\.stringValue).joined(separator: "."))"
        case .typeMismatch(_, let context), .valueNotFound(_, let context), .dataCorrupted(let context):
            return "\(context.debugDescription) at \(context.codingPath.map(\.stringValue).joined(separator: "."))"
        @unknown default:
            return String(describing: error)
        }
    }

    private static func datasetPath(_ dataset: DatasetKey, _ suffix: String) -> String {
        "/api/datasets/\(dataset.rawValue)\(suffix)"
    }

    private static func encodeSegment(_ value: String) -> String {
        var allowed = CharacterSet.urlPathAllowed
        allowed.remove(charactersIn: "/?#")
        return value.addingPercentEncoding(withAllowedCharacters: allowed) ?? value
    }

    // MARK: Contract routes

    /// `GET /api/health`: engine, Gemini, Cortea token and read-only lock status.
    func health() async throws(APIError) -> HealthResponse {
        try await get(HealthResponse.self, "/api/health", timeout: Config.Timeout.health)
    }

    /// `GET /overview`: authoritative Cortea meter and standing claims.
    func overview(_ dataset: DatasetKey) async throws(APIError) -> OverviewResponse {
        try await get(OverviewResponse.self, Self.datasetPath(dataset, "/overview"), timeout: Config.Timeout.read)
    }

    /// `GET /leads`: server-ordered schemes plus cleared look-alikes.
    func leads(_ dataset: DatasetKey) async throws(APIError) -> LeadsResponse {
        try await get(LeadsResponse.self, Self.datasetPath(dataset, "/leads"), timeout: Config.Timeout.read)
    }

    /// `GET /leads/{lead_id}`: full investigation bundle for one scheme.
    func leadDetail(_ dataset: DatasetKey, leadId: String) async throws(APIError) -> LeadDetail {
        try await get(LeadDetail.self, Self.datasetPath(dataset, "/leads/\(Self.encodeSegment(leadId))"),
                      timeout: Config.Timeout.read)
    }

    /// `GET /entries/{entry_number}`: all journal lines of one Entry number from ClickHouse.
    func entry(_ dataset: DatasetKey, entryNumber: String) async throws(APIError) -> EntryLookupResponse {
        try await get(EntryLookupResponse.self,
                      Self.datasetPath(dataset, "/entries/\(Self.encodeSegment(entryNumber))"),
                      timeout: Config.Timeout.read)
    }

    /// `POST /pbc/request`: pulls or replays PBC documents for exactly one Entry number.
    /// A timeout, network failure or `504` becomes `.deliveryUnknown`.
    func requestPbc(_ dataset: DatasetKey, body: PbcRequestBody) async throws(APIError) -> PbcRequestResponse {
        do {
            return try await request(PbcRequestResponse.self, method: "POST",
                                     path: Self.datasetPath(dataset, "/pbc/request"),
                                     body: body, timeout: Config.Timeout.pbcRequest)
        } catch {
            if error.isTransport || error.status == 504 {
                throw .deliveryUnknown(
                    "The PBC request for \(body.transactionId) got no answer. Cortea may have charged 1 unit.")
            }
            throw error
        }
    }

    /// `GET /pbc/documents/{doc_id}`: cache-only safe view (table, text blocks or raster pages).
    func documentView(_ dataset: DatasetKey, documentId: String) async throws(APIError) -> DocViewResponse {
        try await get(DocViewResponse.self,
                      Self.datasetPath(dataset, "/pbc/documents/\(Self.encodeSegment(documentId))"),
                      timeout: Config.Timeout.read)
    }

    /// `POST /leads/{lead_id}/reading`: Gemini reading plus nine checks. Costs 0 PBC units.
    func reading(_ dataset: DatasetKey, leadId: String, force: Bool) async throws(APIError) -> Reading {
        try await request(Reading.self, method: "POST",
                          path: Self.datasetPath(dataset, "/leads/\(Self.encodeSegment(leadId))/reading"),
                          body: ReadingRequestBody(force: force ? true : nil), timeout: Config.Timeout.reading)
    }

    /// `POST /accuse/start-2fa`: validates and freezes 1..10 drafts, then sends one Vonage OTP.
    func start2fa(_ dataset: DatasetKey, body: Start2faRequest) async throws(APIError) -> Start2faResponse {
        try await request(Start2faResponse.self, method: "POST",
                          path: Self.datasetPath(dataset, "/accuse/start-2fa"),
                          body: body, timeout: Config.Timeout.start2fa)
    }

    /// `POST /accuse/confirm`: verifies the OTP and submits the frozen batch.
    /// A timeout, network failure or `504` becomes `.deliveryUnknown`; no receipt is invented.
    func confirm(_ dataset: DatasetKey, body: ConfirmRequest) async throws(APIError) -> ConfirmResponse {
        do {
            return try await request(ConfirmResponse.self, method: "POST",
                                     path: Self.datasetPath(dataset, "/accuse/confirm"),
                                     body: body, timeout: Config.Timeout.confirm)
        } catch {
            if error.isTransport || error.status == 504 {
                throw .deliveryUnknown("The submission got no answer. Cortea may have recorded some or all accusations.")
            }
            throw error
        }
    }

    /// `GET /accusations`: live standing claims from Cortea.
    func accusations(_ dataset: DatasetKey) async throws(APIError) -> AccusationsResponse {
        try await get(AccusationsResponse.self, Self.datasetPath(dataset, "/accusations"), timeout: Config.Timeout.read)
    }

    /// True when a page reference is a server path this client may load.
    static func isLoadableImagePath(_ page: String) -> Bool {
        page.hasPrefix("/api/") && !page.contains("..")
    }

    /// Loads the bytes of one raster page (`/api/datasets/{ds}/pbc/documents/{doc_id}/image/{page}`).
    func imageData(path: String) async throws(APIError) -> Data {
        guard Self.isLoadableImagePath(path) else { throw .invalidURL(path) }
        let (status, data) = try await send(method: "GET", path: path, body: nil, timeout: Config.Timeout.image)
        guard (200..<300).contains(status) else {
            let (code, message) = Self.errorFields(data, status: status)
            throw .http(status: status, code: code, message: message, body: data)
        }
        return data
    }
}

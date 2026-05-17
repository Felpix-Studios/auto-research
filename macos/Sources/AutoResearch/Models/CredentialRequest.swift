import Foundation

struct CredentialRequest: Identifiable, Codable, Equatable {
    let id: String
    let provider: String
    let displayName: String
    let envVar: String
    let purpose: String
    let docsURL: String
    let stage: String
    let status: String
    let createdAt: String

    enum CodingKeys: String, CodingKey {
        case id
        case provider
        case displayName = "display_name"
        case envVar = "env_var"
        case purpose
        case docsURL = "docs_url"
        case stage
        case status
        case createdAt = "created_at"
    }

    static func latestPending(in workspaceURL: URL) -> CredentialRequest? {
        let root = workspaceURL.appendingPathComponent("control/credential_requests", isDirectory: true)
        let fm = FileManager.default
        guard let urls = try? fm.contentsOfDirectory(
            at: root,
            includingPropertiesForKeys: [.contentModificationDateKey],
            options: [.skipsHiddenFiles]
        ) else {
            return nil
        }
        let requests = urls
            .filter { $0.pathExtension == "json" }
            .compactMap { url -> (CredentialRequest, Date)? in
                guard let data = try? Data(contentsOf: url),
                      let request = try? JSONDecoder().decode(CredentialRequest.self, from: data),
                      request.status == "requested"
                else {
                    return nil
                }
                let date = (try? url.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate)
                    ?? .distantPast
                return (request, date)
            }
        return requests.sorted { $0.1 < $1.1 }.last?.0
    }
}

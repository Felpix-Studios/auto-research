import Foundation

struct CostForecastDisk: Decodable, Equatable {
    let schemaVersion: Int?
    let actualCostUSD: Double
    let projectedRemainingUSDLow: Double
    let projectedRemainingUSDMid: Double
    let projectedRemainingUSDHigh: Double
    let projectedTotalUSDLow: Double
    let projectedTotalUSDMid: Double
    let projectedTotalUSDHigh: Double
    let currentStage: String?
    let activeCallStage: String?
    let estimatedInflightUSDMid: Double?
    let displaySpendUSDMid: Double?
    let confidence: String?
    let basis: String?
    let modelMix: [String: Double]
    let priceSource: String?
    let priceSourceURL: String?
    let priceCheckedAt: String?
    let pricingStale: Bool?
    let costKind: String?
    let billingMode: String?
    let apiRateEstimateUSD: Double?
    let providerReportedCostUSD: Double?

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case actualCostUSD = "actual_cost_usd"
        case projectedRemainingUSDLow = "projected_remaining_usd_low"
        case projectedRemainingUSDMid = "projected_remaining_usd_mid"
        case projectedRemainingUSDHigh = "projected_remaining_usd_high"
        case projectedTotalUSDLow = "projected_total_usd_low"
        case projectedTotalUSDMid = "projected_total_usd_mid"
        case projectedTotalUSDHigh = "projected_total_usd_high"
        case currentStage = "current_stage"
        case activeCallStage = "active_call_stage"
        case estimatedInflightUSDMid = "estimated_inflight_usd_mid"
        case displaySpendUSDMid = "display_spend_usd_mid"
        case confidence
        case basis
        case modelMix = "model_mix"
        case priceSource = "price_source"
        case priceSourceURL = "price_source_url"
        case priceCheckedAt = "price_checked_at"
        case pricingStale = "pricing_stale"
        case costKind = "cost_kind"
        case billingMode = "billing_mode"
        case apiRateEstimateUSD = "api_rate_estimate_usd"
        case providerReportedCostUSD = "provider_reported_cost_usd"
    }

    static func load(from workspaceURL: URL) -> CostForecastDisk? {
        let url = workspaceURL.appendingPathComponent("control/cost_forecast.json")
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(CostForecastDisk.self, from: data)
    }

    var valueText: String {
        Self.costLabel(displaySpendUSDMid ?? actualCostUSD, kind: costKind)
    }

    var actualText: String {
        Self.costLabel(actualCostUSD, kind: costKind)
    }

    var remainingText: String {
        "~\(Self.money(projectedRemainingUSDMid)) remaining"
    }

    var tooltipText: String {
        let range = "\(Self.money(projectedTotalUSDLow)) - \(Self.money(projectedTotalUSDHigh))"
        let mix = modelMixCaption.isEmpty ? "Model mix unavailable" : modelMixCaption
        var parts = ["Forecast total range: \(range)."]
        if let estimatedInflightUSDMid, estimatedInflightUSDMid > 0 {
            let stage = activeCallStage.map { " in \($0)" } ?? ""
            parts.append("In-flight estimate\(stage): \(Self.money(estimatedInflightUSDMid)).")
        }
        if let confidence {
            parts.append("Confidence: \(confidence).")
        }
        if costKind == "api_rate_estimate" {
            parts.append("Costs are API-rate estimates for subscription-authenticated CLI usage.")
        }
        if let billingMode {
            parts.append("Billing mode: \(billingMode).")
        }
        if let providerReportedCostUSD, providerReportedCostUSD > 0 {
            parts.append("Provider-reported cost: \(Self.money(providerReportedCostUSD)).")
        }
        if let basis, !basis.isEmpty {
            parts.append("Basis: \(basis).")
        }
        parts.append(mix + ".")
        if let priceCheckedAt {
            let stale = pricingStale == true ? " stale" : ""
            parts.append("Pricing checked \(priceCheckedAt)\(stale).")
        }
        parts.append(priceSource ?? "Pricing overrideable.")
        if let priceSourceURL, !priceSourceURL.isEmpty {
            parts.append(priceSourceURL)
        }
        return parts.joined(separator: " ")
    }

    var modelMixCaption: String {
        modelMix
            .sorted { $0.value > $1.value }
            .map { model, share in "\(Int(round(share * 100)))% \(Self.modelLabel(model))" }
            .joined(separator: " · ")
    }

    private static func money(_ value: Double) -> String {
        String(format: "$%.2f", value)
    }

    private static func costLabel(_ value: Double, kind: String?) -> String {
        let money = Self.money(value)
        if kind == "api_rate_estimate" {
            return "~\(money) API-rate"
        }
        return money
    }

    private static func modelLabel(_ model: String) -> String {
        if model.contains("sonnet-4-6") { return "Sonnet 4.6" }
        if model.contains("opus-4-8") { return "Opus 4.8" }
        if model.contains("opus-4-7") { return "Opus 4.7" }
        return model
    }
}

struct LiveActivityDisk: Decodable, Equatable {
    let schemaVersion: Int?
    let active: Bool?
    let runID: String?
    let stage: String?
    let startedAt: String?
    let elapsedSeconds: Double?
    let toolCalls: Int?
    let lastToolName: String?
    let lastToolPreview: String?
    let lastTextExcerpt: String?
    let attempt: Int?
    let tracePath: String?

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case active
        case runID = "run_id"
        case stage
        case startedAt = "started_at"
        case elapsedSeconds = "elapsed_s"
        case toolCalls = "tool_calls"
        case lastToolName = "last_tool_name"
        case lastToolPreview = "last_tool_preview"
        case lastTextExcerpt = "last_text_excerpt"
        case attempt
        case tracePath = "trace_path"
    }

    static func load(from workspaceURL: URL) -> LiveActivityDisk? {
        let url = workspaceURL.appendingPathComponent("control/live_activity.json")
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(LiveActivityDisk.self, from: data)
    }

    var startedAtDate: Date? {
        guard let startedAt else { return nil }
        return ISO8601DateFormatter.autoResearch.date(fromAutoResearch: startedAt)
    }
}

struct LiveArtifactFile: Decodable, Equatable, Identifiable {
    let path: String
    let change: String?
    let sizeBytes: Int?
    let extensionName: String?

    var id: String { "\(change ?? "changed"):\(path)" }

    enum CodingKeys: String, CodingKey {
        case path
        case change
        case sizeBytes = "size_bytes"
        case extensionName = "extension"
    }
}

struct LiveArtifactDisk: Decodable, Equatable {
    let schemaVersion: Int?
    let active: Bool?
    let stage: String?
    let updatedAt: String?
    let createdCount: Int
    let modifiedCount: Int
    let latestPath: String?
    let latestChange: String?
    let recentFiles: [LiveArtifactFile]

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case active
        case stage
        case updatedAt = "updated_at"
        case createdCount = "created_count"
        case modifiedCount = "modified_count"
        case latestPath = "latest_path"
        case latestChange = "latest_change"
        case recentFiles = "recent_files"
    }

    static func load(from workspaceURL: URL) -> LiveArtifactDisk? {
        let url = workspaceURL.appendingPathComponent("control/live_artifacts.json")
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(LiveArtifactDisk.self, from: data)
    }

    var updatedAtDate: Date? {
        guard let updatedAt else { return nil }
        return ISO8601DateFormatter.autoResearch.date(fromAutoResearch: updatedAt)
    }

    func isStale(referenceDate: Date = Date()) -> Bool {
        guard let updatedAtDate else { return true }
        return referenceDate.timeIntervalSince(updatedAtDate) > 15
    }
}

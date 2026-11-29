// PreviewSupport.swift
// SwiftUI previews fed by the JSON that `scripts/dump-mock-fixtures.ts` dumps from the web dev
// mock adapter. Debug builds only. The JSON is excluded from the app target (project.yml), so no
// build of the app bundles it; previews read it from the source tree.

#if DEBUG
import SwiftUI

/// Decodes preview fixtures from the source tree (debug builds only).
enum PreviewFixtures {
    /// Fixture folder next to this source file. The JSON is not copied into the app bundle;
    /// previews read it from the source tree on the Mac that renders them.
    private static let folder = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("Fixtures", isDirectory: true)

    /// Decodes one fixture, or nil when it is missing.
    static func load<T: Decodable>(_ type: T.Type, _ name: String) -> T? {
        let url = folder.appendingPathComponent("\(name).json")
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(T.self, from: data)
    }

    /// A store filled with the attributed Northwood scheme (or another lead fixture).
    @MainActor
    static func store(lead name: String = "lead-L-a91c4e02", offline: Bool = false) -> WorkbenchStore {
        let store = WorkbenchStore(defaults: UserDefaults(suiteName: "preview") ?? .standard)
        if offline {
            store.loadForPreview(health: nil, overview: nil, leads: nil, lead: nil)
        } else {
            store.loadForPreview(
                health: load(HealthResponse.self, "health"),
                overview: load(OverviewResponse.self, "overview-practice"),
                leads: load(LeadsResponse.self, "leads-practice"),
                lead: load(LeadDetail.self, name))
        }
        return store
    }
}

/// Wraps a preview in the environment every workbench view expects.
private struct PreviewHost<Content: View>: View {
    let store: WorkbenchStore
    @ViewBuilder var content: () -> Content
    @State private var tray = TrayStore()
    @State private var ui = WorkbenchUIState()
    @State private var auth = AuthService()
    @State private var workspace = EvidenceWorkspace()

    var body: some View {
        content()
            .environment(store)
            .environment(tray)
            .environment(ui)
            .environment(auth)
            .environment(workspace)
            .preferredColorScheme(.dark)
            .tint(Theme.ink)
    }
}

#Preview("Workbench · attributed scheme") {
    PreviewHost(store: PreviewFixtures.store()) { WorkbenchView() }
}

#Preview("Workbench · backend offline") {
    PreviewHost(store: PreviewFixtures.store(offline: true)) { WorkbenchView() }
}

#Preview("Case stage · failed blocking check") {
    PreviewHost(store: PreviewFixtures.store(lead: "lead-L-c82e7a11")) {
        NavigationStack { CaseStageView() }
    }
}

#Preview("Case stage · no documents") {
    PreviewHost(store: PreviewFixtures.store(lead: "lead-L-b40f19d3")) {
        NavigationStack { CaseStageView() }
    }
}

#Preview("Text exhibit · mail thread") {
    let store = PreviewFixtures.store()
    if let lead = store.lead,
       let doc = PreviewFixtures.load(DocViewResponse.self, "doc-text-pbc-402333fbbd"),
       case .text(let blocks) = doc.view {
        PreviewHost(store: store) {
            ScrollView {
                TextDocView(blocks: blocks, lead: lead, quotes: Highlight.indexQuotes(lead.reading),
                            activeQuoteIndex: nil, zoom: 1)
                    .padding()
            }
        }
    } else {
        Text("Fixture missing")
    }
}

#Preview("Table exhibit · change history") {
    let store = PreviewFixtures.store()
    if let lead = store.lead,
       let doc = PreviewFixtures.load(DocViewResponse.self, "doc-table-pbc-c7f3a74fa3"),
       case .table(let view) = doc.view {
        PreviewHost(store: store) {
            ScrollView {
                TableDocView(view: view, lead: lead, quotes: Highlight.indexQuotes(lead.reading),
                             activeQuoteIndex: nil, zoom: 1)
                    .padding()
            }
        }
    } else {
        Text("Fixture missing")
    }
}
#endif

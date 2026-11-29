// HeaderBar.swift
// Workbench header (ui-spec.md §2 wireframe): dataset switch [Practice | Final], ClickHouse
// location and scan time, Cortea PBC units (from `/overview` only), Gemini model and reachability,
// and the Final safety locks from `/api/health`. Every value has an explicit unknown state.

import SwiftUI

/// Header block shown at the top of the scheme queue.
struct HeaderBar: View {
    @Environment(WorkbenchStore.self) private var store
    @Environment(WorkbenchUIState.self) private var ui

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                RoundedRectangle(cornerRadius: 3).fill(Theme.roseInk).frame(width: 10, height: 10)
                    .accessibilityHidden(true)
                Text("Audit Clue").font(.system(size: 17, weight: .semibold)).foregroundStyle(Theme.ink)
                Spacer()
                Button {
                    ui.sheet = .settings
                } label: {
                    Image(systemName: "gearshape").font(.system(size: 17)).frame(width: 44, height: 44)
                }
                .accessibilityLabel("Settings")
            }

            Picker("Dataset", selection: Binding(get: { store.dataset }, set: { store.switchDataset($0) })) {
                ForEach(store.availableDatasets) { dataset in
                    Text(dataset.label).tag(dataset)
                }
            }
            .pickerStyle(.segmented)

            Text("\(store.dataset.company) · \(entriesText)")
                .font(.system(size: 13)).foregroundStyle(Theme.ink3)

            VStack(alignment: .leading, spacing: 5) {
                statusRow(symbol: "cylinder.split.1x2", text: engineText, tone: engineTone)
                statusRow(symbol: "gauge.with.dots.needle.33percent", text: unitsText, tone: unitsTone)
                statusRow(symbol: "text.viewfinder", text: geminiText, tone: geminiTone)
                statusRow(symbol: "network", text: "API \(apiHost)", tone: store.health.isError ? .bad : .mute)
            }
            locksRow
        }
    }

    private var apiHost: String {
        guard let url = URL(string: store.backendURL), let host = url.host() else { return store.backendURL }
        return url.port.map { "\(host):\($0)" } ?? host
    }

    private var entriesText: String {
        guard let overview = store.overview.value else { return "entries unknown" }
        return "\(Format.count(overview.uniqueEntries)) entries"
    }

    private var engineText: String {
        guard let health = store.liveHealth else {
            return store.health.isLoading ? "ClickHouse · checking…" : "ClickHouse status unknown"
        }
        let location: String = switch health.engine.location {
        case .local: "Local Docker"
        case .cloud: "Cloud"
        case .unknown: "location unknown"
        }
        return "ClickHouse \(location) · scan \(Format.seconds(health.engine.scanSeconds))"
    }

    private var engineTone: Tone {
        store.liveHealth == nil ? (store.health.isError ? .bad : .mute) : .ok
    }

    private var unitsText: String {
        guard let overview = store.overview.value else { return "PBC units unknown" }
        guard let units = overview.usage?.meteredUnits else { return "PBC usage unavailable" }
        let time = overview.usageFetchedAt.map { " · \(Format.clock($0))" } ?? ""
        return "\(Format.count(units)) PBC units used\(time)"
    }

    private var unitsTone: Tone {
        store.overview.value?.usage?.meteredUnits == nil ? .warn : .ok
    }

    private var geminiText: String {
        guard let health = store.liveHealth else { return "Gemini status unknown" }
        let state: String = switch health.gemini.reachable {
        case .some(true): "online"
        case .some(false): "offline"
        case .none: "status unknown"
        }
        return "Gemini \(health.gemini.model) · \(state)"
    }

    private var geminiTone: Tone {
        switch store.liveHealth?.gemini.reachable {
        case .some(true): .ok
        case .some(false): .bad
        case .none: .mute
        }
    }

    private func statusRow(symbol: String, text: String, tone: Tone) -> some View {
        HStack(spacing: 7) {
            Circle().fill(Theme.color(tone)).frame(width: 7, height: 7).accessibilityHidden(true)
            Image(systemName: symbol).font(.system(size: 12)).foregroundStyle(Theme.ink3).frame(width: 16)
                .accessibilityHidden(true)
            Text(text).font(.system(size: 13)).foregroundStyle(Theme.inkBody).lineLimit(2)
        }
    }

    /// Final write locks, always visible. Unknown until `/api/health` answers.
    private var locksRow: some View {
        VStack(alignment: .leading, spacing: 5) {
            Label("Final safety locks (/api/health)", systemImage: "lock")
                .font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.ink2)
            HStack(spacing: 6) {
                lockPill(name: "PBC", locked: store.liveHealth?.locks.finalPbc)
                lockPill(name: "Accuse", locked: store.liveHealth?.locks.finalAccuse)
            }
        }
        .accessibilityElement(children: .combine)
    }

    private func lockPill(name: String, locked: Bool?) -> some View {
        let semantic: Semantic = switch locked {
        case .some(true): Semantic(tone: .warn, symbol: "lock.fill", label: "\(name) locked")
        case .some(false): Semantic(tone: .bad, symbol: "lock.open", label: "\(name) open")
        case .none: Semantic(tone: .mute, symbol: "questionmark.circle", label: "\(name) unknown")
        }
        return StatusBadge(semantic: semantic)
            .fixedSize()
            .accessibilityLabel("Final \(semantic.label)")
    }
}

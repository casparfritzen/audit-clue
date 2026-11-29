// Components.swift
// Small shared building blocks, ported from `frontend/src/components/ui/`: StatusBadge (glyph +
// label pill), StateMessage (honest empty / loading / error block), Banner (tone strip with an
// optional action), and the primary / secondary button styles (44 pt touch targets).

import SwiftUI

/// Soft pill with glyph and label, so color never carries meaning alone.
struct StatusBadge: View {
    let semantic: Semantic

    var body: some View {
        Label(semantic.label, systemImage: semantic.symbol)
            .labelStyle(.titleAndIcon)
            .font(Theme.ui(12, weight: .medium))
            .foregroundStyle(Theme.color(semantic.tone))
            .padding(.horizontal, 7)
            .padding(.vertical, 3)
            .background(Theme.background(semantic.tone), in: RoundedRectangle(cornerRadius: 5))
            .accessibilityElement(children: .combine)
    }
}

/// Centered message for empty, loading, unavailable and offline states.
struct StateMessage<Actions: View>: View {
    let title: String
    let detail: String?
    var busy = false
    @ViewBuilder var actions: () -> Actions

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                if busy { ProgressView().controlSize(.small) }
                Text(title).font(Theme.ui(17, weight: .semibold)).foregroundStyle(Theme.ink)
            }
            if let detail {
                Text(detail).font(Theme.ui(14)).foregroundStyle(Theme.ink3)
                    .fixedSize(horizontal: false, vertical: true)
            }
            actions()
        }
        .frame(maxWidth: 440, alignment: .leading)
        .padding(24)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

extension StateMessage where Actions == EmptyView {
    /// A message without actions.
    init(title: String, detail: String?, busy: Bool = false) {
        self.init(title: title, detail: detail, busy: busy) { EmptyView() }
    }
}

/// Tone strip with title, detail and an optional action.
struct Banner: View {
    let tone: Tone
    let title: String
    var detail: String?
    var actionLabel: String?
    var action: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(Theme.ui(14, weight: .semibold)).foregroundStyle(Theme.color(tone))
            if let detail {
                Text(detail).font(Theme.ui(13)).foregroundStyle(Theme.inkBody)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let actionLabel, let action {
                Button(actionLabel, action: action)
                    .font(Theme.ui(13, weight: .medium))
                    .foregroundStyle(Theme.ink)
                    .underline()
                    .padding(.top, 2)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(Theme.background(tone).opacity(0.7))
        .overlay(alignment: .leading) { Rectangle().fill(Theme.color(tone)).frame(width: 3) }
        .accessibilityElement(children: .contain)
    }
}

/// Dark filled button for the one primary action of a surface.
struct PrimaryButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled

    /// Adapts the filled action to the current appearance, pressed state and availability.
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(Theme.ui(15, weight: .semibold))
            .foregroundStyle(isEnabled ? Theme.onInk : Theme.mute)
            .padding(.horizontal, 16)
            .frame(minHeight: 50)
            .background((isEnabled ? Theme.ink : Theme.buttonSecondary).opacity(configuration.isPressed ? 0.8 : 1),
                        in: RoundedRectangle(cornerRadius: 14))
    }
}

/// Quiet grey button for secondary actions.
struct SecondaryButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled

    /// Keeps secondary actions legible in both appearances and marks unavailable actions.
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(Theme.ui(15, weight: .medium))
            .foregroundStyle(Theme.ink.opacity(isEnabled ? 1 : 0.4))
            .padding(.horizontal, 14)
            .frame(minHeight: 44)
            .background(Theme.buttonSecondary.opacity(configuration.isPressed ? 0.7 : 1),
                        in: RoundedRectangle(cornerRadius: 14))
    }
}

/// Small uppercase section caption.
struct SectionCaption: View {
    let text: String

    var body: some View {
        Text(text.uppercased())
            .font(Theme.ui(12, weight: .semibold))
            .tracking(0.4)
            .foregroundStyle(Theme.ink3)
    }
}

/// A white card with a hairline border.
struct Card<Content: View>: View {
    @ViewBuilder var content: () -> Content

    var body: some View {
        content()
            .background(Theme.paper, in: RoundedRectangle(cornerRadius: 14))
            .overlay(RoundedRectangle(cornerRadius: 14).stroke(Theme.cardBorder))
    }
}

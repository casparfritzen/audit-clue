// Theme.swift
// Visual tokens of the light editorial theme (ui-spec.md §2, v7 web palette in
// `frontend/src/index.css`): warm canvas, white paper cards, near-black ink, hairline borders,
// restrained semantic color, and rose evidence highlights. No gradients.

import SwiftUI

/// Color and type tokens shared by every view.
enum Theme {
    static let canvas = Color(hex: 0xF6F6F4)
    static let paper = Color.white
    static let surfaceSubtle = Color(hex: 0xFAFAF8)
    static let selected = Color(hex: 0xF2F2EF)
    static let buttonSecondary = Color(hex: 0xEAEAE7)

    static let ink = Color(hex: 0x191917)
    static let inkBody = Color(hex: 0x3E3E3A)
    static let ink2 = Color(hex: 0x55554F)
    static let ink3 = Color(hex: 0x6A6A65)

    static let line = Color(hex: 0xECECE9)
    static let cardBorder = Color(hex: 0xE6E6E3)

    static let ok = Color(hex: 0x1D7A43)
    static let okBg = Color(hex: 0xE6F4EA)
    static let bad = Color(hex: 0xC8312F)
    static let badBg = Color(hex: 0xFCE8E8)
    static let badBanner = Color(hex: 0xFCF1F1)
    static let warn = Color(hex: 0x93590A)
    static let warnBg = Color(hex: 0xFAF0DA)
    static let mute = Color(hex: 0x5D5D58)
    static let muteBg = Color(hex: 0xEFEFEC)

    static let roseInk = Color(hex: 0x9F1239)
    static let roseRow = Color(hex: 0xFBEFF1)
    static let roseBg = Color(hex: 0xF7DDE2)
    static let roseActive = Color(hex: 0xF0B9C3)

    /// Foreground color for a tone.
    static func color(_ tone: Tone) -> Color {
        switch tone {
        case .ok: ok
        case .bad: bad
        case .warn: warn
        case .mute: mute
        }
    }

    /// Soft background color for a tone.
    static func background(_ tone: Tone) -> Color {
        switch tone {
        case .ok: okBg
        case .bad: badBg
        case .warn: warnBg
        case .mute: muteBg
        }
    }

    /// Monospaced font for Entry numbers, IDs and amounts (never below 12 pt).
    static func mono(_ size: CGFloat = 13, weight: Font.Weight = .regular) -> Font {
        .system(size: size, weight: weight, design: .monospaced)
    }
}

extension Color {
    /// Creates an opaque color from a 0xRRGGBB literal.
    init(hex: UInt32) {
        self.init(
            red: Double((hex >> 16) & 0xFF) / 255,
            green: Double((hex >> 8) & 0xFF) / 255,
            blue: Double(hex & 0xFF) / 255)
    }
}

// Appearance-aware editorial colors and typography shared by the iPhone and iPad workbench.
import SwiftUI

/// The handoff palette resolves against the current window or sheet appearance.
enum Theme {
    static let appearanceKey = "auditclue.appearance"
    static let canvas = adaptive(0x0A0A0B, 0xF6F6F4)
    static let paper = adaptive(0x161618, 0xFFFFFF)
    static let documentPaper = adaptive(0x1C1C1F, 0xFDFBF6)
    static let surfaceSubtle = adaptive(0x202023, 0xF7F7F5)
    static let buttonSecondary = adaptive(0x2A2A2E, 0xEFEFEC)
    static let selected = buttonSecondary

    static let ink = adaptive(0xFAFAFA, 0x191917)
    static let onInk = adaptive(0x0A0A0B, 0xFFFFFF)
    static let inkBody = adaptive(0xDADADF, 0x3E3E3A)
    static let ink2 = adaptive(0xB4B4BC, 0x6A6A65)
    static let ink3 = ink2
    static let mute = adaptive(0x8E8E97, 0x7A7A75)
    static let muteBg = buttonSecondary
    static let cardBorder = adaptive(0x2C2C31, 0xE6E6E3)
    static let strongBorder = adaptive(0x3A3A40, 0xD6D6D2)
    static let line = cardBorder

    static let ok = adaptive(0x6BDB94, 0x1D7A43)
    static let okBg = adaptive(0x0F2A1A, 0xE6F4EA)
    static let bad = adaptive(0xFF8078, 0xB42A28)
    static let badBg = adaptive(0x331618, 0xFCF1F1)
    static let badBanner = badBg
    static let warn = adaptive(0xFFC266, 0x93590A)
    static let warnBg = adaptive(0x33260A, 0xFAF0DA)
    static let roseInk = adaptive(0xFF7A93, 0x9F1239)
    static let roseRow = adaptive(0x3A1520, 0xFBEFF1)
    static let roseBg = adaptive(0x55202F, 0xF7DDE2)
    static let roseActive = adaptive(0x742B40, 0xF0B9C3)

    /// Dynamic UIKit colors continue resolving inside native controls and presentations.
    private static func adaptive(_ dark: UInt32, _ light: UInt32) -> Color {
        Color(uiColor: UIColor { traits in
            let hex = traits.userInterfaceStyle == .dark ? dark : light
            return UIColor(red: CGFloat((hex >> 16) & 255) / 255,
                           green: CGFloat((hex >> 8) & 255) / 255,
                           blue: CGFloat(hex & 255) / 255, alpha: 1)
        })
    }

    /// Foreground for one evidence status.
    static func color(_ tone: Tone) -> Color {
        switch tone { case .ok: ok; case .bad: bad; case .warn: warn; case .mute: mute }
    }

    /// Tinted background for one evidence status.
    static func background(_ tone: Tone) -> Color {
        switch tone { case .ok: okBg; case .bad: badBg; case .warn: warnBg; case .mute: muteBg }
    }

    /// Newsreader is reserved for page and sheet titles.
    static func title(_ size: CGFloat = 34) -> Font {
        .custom("Newsreader16pt-Regular", size: size, relativeTo: .largeTitle)
    }

    /// Proportional Geist for controls, headings and copy.
    static func ui(_ size: CGFloat = 15, weight: Font.Weight = .regular) -> Font {
        .custom("Geist-Regular", size: size, relativeTo: .body).weight(weight)
    }

    /// Monospaced Geist for entry numbers, amounts and filenames.
    static func mono(_ size: CGFloat = 13, weight: Font.Weight = .regular) -> Font {
        .custom("GeistMono-Regular", size: size, relativeTo: .body).weight(weight)
    }
}

extension Color {
    /// Creates an opaque color from a numeric RGB literal.
    init(hex: UInt32) {
        self.init(red: Double((hex >> 16) & 255) / 255,
                  green: Double((hex >> 8) & 255) / 255,
                  blue: Double(hex & 255) / 255)
    }
}

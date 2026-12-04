import Foundation
import SwiftUI

public extension Color {
    /// Creates an sRGB color from `RRGGBB` or `RRGGBBAA`, with an optional leading `#`.
    init(hex rawValue: String) {
        let value = rawValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let digits = value.hasPrefix("#") ? String(value.dropFirst()) : value

        guard (digits.count == 6 || digits.count == 8),
              let packed = UInt64(digits, radix: 16)
        else {
            self = .clear
            return
        }

        let red: Double
        let green: Double
        let blue: Double
        let alpha: Double

        if digits.count == 8 {
            red = Double((packed >> 24) & 0xFF) / 255.0
            green = Double((packed >> 16) & 0xFF) / 255.0
            blue = Double((packed >> 8) & 0xFF) / 255.0
            alpha = Double(packed & 0xFF) / 255.0
        } else {
            red = Double((packed >> 16) & 0xFF) / 255.0
            green = Double((packed >> 8) & 0xFF) / 255.0
            blue = Double(packed & 0xFF) / 255.0
            alpha = 1.0
        }

        self.init(.sRGB, red: red, green: green, blue: blue, opacity: alpha)
    }
}

public struct EditorTheme: Codable, Identifiable, Hashable, Sendable {
    public let id: String
    public let name: String
    public let description: String
    public let dark: Bool
    public let colors: [String: String]
    public let syntax: [String: String]

    public init(
        id: String,
        name: String,
        description: String,
        dark: Bool,
        colors: [String: String],
        syntax: [String: String]
    ) {
        self.id = id
        self.name = name
        self.description = description
        self.dark = dark
        self.colors = colors
        self.syntax = syntax
    }

    public func color(_ key: String) -> Color {
        Color(hex: colors[key] ?? "#00000000")
    }

    public func syntaxColor(_ token: String) -> Color {
        Color(hex: syntax[token] ?? syntax["default"] ?? "#00000000")
    }

    public static let ionGrid = EditorTheme(
        id: "ion-grid",
        name: "ION GRID",
        description: "Deep-space cyan, signal green and volt-yellow tuned for long coding sessions.",
        dark: true,
        colors: [
            "window": "#03070B",
            "preview": "#04070C",
            "preview_label": "#6F9098",
            "panel": "#061018",
            "toolbar": "#081620",
            "files": "#050D14",
            "files_header": "#0A1822",
            "console": "#030A0F",
            "editor": "#040B11",
            "gutter": "#02080D",
            "assistant_panel": "#07131B",
            "assistant_history": "#030A10",
            "assistant_input": "#081822",
            "border": "#163844",
            "border_strong": "#245A68",
            "text": "#DCF8FF",
            "text_soft": "#A9CBD3",
            "text_muted": "#6F9098",
            "line_number": "#587982",
            "caret": "#E8FF4F",
            "selection": "#19D9FF42",
            "row_idle": "#0B182020",
            "row_selected": "#06313ACC",
            "row_selected_text": "#E7FFFF",
            "button": "#0B1A22",
            "button_hover": "#102B35",
            "accent": "#19D9FF",
            "accent_alt": "#4DFF9A",
            "accent_hot": "#E8FF4F",
            "accent_text": "#001217",
            "danger": "#FF5C7C",
            "danger_text": "#001217",
            "warning": "#FFD257",
            "assistant_label": "#C875FF",
            "user_label": "#19D9FF",
            "scroll_track": "#1638446B",
            "scroll_thumb": "#2EA3B89E",
        ],
        syntax: [
            "default": "#D8F6FC",
            "keyword": "#52DCFF",
            "definition": "#E8FF61",
            "decorator": "#72FFB1",
            "builtin": "#6CF4CF",
            "api": "#24E2F3",
            "string": "#A9F66D",
            "number": "#FFD166",
            "comment": "#6F939B",
            "operator": "#B4EDFA",
        ]
    )

    public static let voidBlack = EditorTheme(
        id: "void-black",
        name: "VOID BLACK",
        description: "True OLED-black chrome with crisp monochrome structure and restrained spectral syntax accents.",
        dark: true,
        colors: [
            "window": "#000000",
            "preview": "#000000",
            "preview_label": "#9CA3AF",
            "panel": "#000000",
            "toolbar": "#000000",
            "files": "#000000",
            "files_header": "#000000",
            "console": "#000000",
            "editor": "#000000",
            "gutter": "#000000",
            "assistant_panel": "#000000",
            "assistant_history": "#000000",
            "assistant_input": "#000000",
            "border": "#242424",
            "border_strong": "#525252",
            "text": "#FFFFFF",
            "text_soft": "#D4D4D8",
            "text_muted": "#A3A3A3",
            "line_number": "#737373",
            "caret": "#FFFFFF",
            "selection": "#FFFFFF33",
            "row_idle": "#00000000",
            "row_selected": "#262626FF",
            "row_selected_text": "#FFFFFF",
            "button": "#141414",
            "button_hover": "#262626",
            "accent": "#767676",
            "accent_alt": "#27855E",
            "accent_hot": "#907124",
            "accent_text": "#FFFFFF",
            "danger": "#D23E5C",
            "danger_text": "#FFFFFF",
            "warning": "#907124",
            "assistant_label": "#D8B4FE",
            "user_label": "#7DD3FC",
            "scroll_track": "#FFFFFF1F",
            "scroll_thumb": "#FFFFFF70",
        ],
        syntax: [
            "default": "#F4F4F5",
            "keyword": "#C4B5FD",
            "definition": "#FDE68A",
            "decorator": "#FDA4AF",
            "builtin": "#86EFAC",
            "api": "#7DD3FC",
            "string": "#A7F3D0",
            "number": "#FCD34D",
            "comment": "#767676",
            "operator": "#D4D4D8",
        ]
    )

    public static let auroraPulse = EditorTheme(
        id: "aurora-pulse",
        name: "Aurora Pulse",
        description: "A nocturnal violet-and-teal spectrum with a softer cinematic glow.",
        dark: true,
        colors: [
            "window": "#070713",
            "preview": "#070814",
            "preview_label": "#8781A9",
            "panel": "#10102A",
            "toolbar": "#151238",
            "files": "#0C0D22",
            "files_header": "#171640",
            "console": "#080918",
            "editor": "#080817",
            "gutter": "#0B0B1D",
            "assistant_panel": "#11102B",
            "assistant_history": "#080918",
            "assistant_input": "#17163A",
            "border": "#343365",
            "border_strong": "#5A4E9A",
            "text": "#F2F0FF",
            "text_soft": "#CAC5E8",
            "text_muted": "#8781A9",
            "line_number": "#77729A",
            "caret": "#5BF2E0",
            "selection": "#9A7CFF55",
            "row_idle": "#17173535",
            "row_selected": "#433C7699",
            "row_selected_text": "#FFFFFF",
            "button": "#211F42",
            "button_hover": "#302A5B",
            "accent": "#A98BFF",
            "accent_alt": "#5BF2E0",
            "accent_hot": "#FF83C9",
            "accent_text": "#0A0716",
            "danger": "#FF5B82",
            "danger_text": "#0A0716",
            "warning": "#FFD166",
            "assistant_label": "#FF83C9",
            "user_label": "#69D4FF",
            "scroll_track": "#25224C70",
            "scroll_thumb": "#8E7BCECC",
        ],
        syntax: [
            "default": "#F2F0FF",
            "keyword": "#A98BFF",
            "definition": "#5BF2E0",
            "decorator": "#FF83C9",
            "builtin": "#80E6B3",
            "api": "#69D4FF",
            "string": "#B9E77D",
            "number": "#FFC875",
            "comment": "#7777A0",
            "operator": "#D9D5FF",
        ]
    )

    public static let emberCore = EditorTheme(
        id: "ember-core",
        name: "Ember Core",
        description: "Warm amber, copper and coral on a dense near-black terminal surface.",
        dark: true,
        colors: [
            "window": "#0B0705",
            "preview": "#0A0705",
            "preview_label": "#A98A73",
            "panel": "#17100B",
            "toolbar": "#20150D",
            "files": "#120C08",
            "files_header": "#25170D",
            "console": "#0B0705",
            "editor": "#0D0906",
            "gutter": "#090603",
            "assistant_panel": "#17100B",
            "assistant_history": "#0B0705",
            "assistant_input": "#1B110A",
            "border": "#54351F",
            "border_strong": "#8B572D",
            "text": "#FFF5E9",
            "text_soft": "#E7D1BC",
            "text_muted": "#A98A73",
            "line_number": "#98785F",
            "caret": "#FFE16A",
            "selection": "#FF9D3D4D",
            "row_idle": "#2B1B1133",
            "row_selected": "#7A431C88",
            "row_selected_text": "#FFF7DF",
            "button": "#2A1B11",
            "button_hover": "#3D2717",
            "accent": "#FF9D3D",
            "accent_alt": "#7FD6C2",
            "accent_hot": "#FFE16A",
            "accent_text": "#190B02",
            "danger": "#FF6F61",
            "danger_text": "#190B02",
            "warning": "#FFBE6B",
            "assistant_label": "#FF7A76",
            "user_label": "#64C9E8",
            "scroll_track": "#3B261870",
            "scroll_thumb": "#B87339CC",
        ],
        syntax: [
            "default": "#FFF5E9",
            "keyword": "#FF9D3D",
            "definition": "#FFE16A",
            "decorator": "#FF6F61",
            "builtin": "#7FD6C2",
            "api": "#64C9E8",
            "string": "#A9DF74",
            "number": "#FFBE6B",
            "comment": "#9B7F6D",
            "operator": "#E8C7A5",
        ]
    )

    public static let graphiteAtelier = EditorTheme(
        id: "graphite-atelier",
        name: "Graphite Atelier",
        description: "A restrained premium graphite theme for low-distraction concentration.",
        dark: true,
        colors: [
            "window": "#0B0D10",
            "preview": "#090B0E",
            "preview_label": "#858C98",
            "panel": "#111318",
            "toolbar": "#171A20",
            "files": "#0E1014",
            "files_header": "#191C22",
            "console": "#090B0E",
            "editor": "#101217",
            "gutter": "#0C0E12",
            "assistant_panel": "#111318",
            "assistant_history": "#090B0E",
            "assistant_input": "#151820",
            "border": "#303640",
            "border_strong": "#59616E",
            "text": "#E7E9EE",
            "text_soft": "#BDC2CB",
            "text_muted": "#858C98",
            "line_number": "#7F8792",
            "caret": "#D7B97B",
            "selection": "#4B679078",
            "row_idle": "#24283122",
            "row_selected": "#4B679060",
            "row_selected_text": "#F4F6FA",
            "button": "#242933",
            "button_hover": "#303745",
            "accent": "#7893BC",
            "accent_alt": "#88B7AE",
            "accent_hot": "#D7B97B",
            "accent_text": "#0E1218",
            "danger": "#D46F78",
            "danger_text": "#0E1218",
            "warning": "#D5A27F",
            "assistant_label": "#C6A1C9",
            "user_label": "#8FB8C7",
            "scroll_track": "#30364070",
            "scroll_thumb": "#7893BCCC",
        ],
        syntax: [
            "default": "#D8DCE3",
            "keyword": "#A9BFE8",
            "definition": "#D7B97B",
            "decorator": "#C6A1C9",
            "builtin": "#88B7AE",
            "api": "#8FB8C7",
            "string": "#A8BE8B",
            "number": "#D5A27F",
            "comment": "#7F8792",
            "operator": "#B7BDC8",
        ]
    )

    public static let ivoryDraft = EditorTheme(
        id: "ivory-draft",
        name: "Ivory Draft",
        description: "A calm daylight workspace with ink-like contrast and desaturated accents.",
        dark: false,
        colors: [
            "window": "#E8E4DC",
            "preview": "#E4E0D8",
            "preview_label": "#596068",
            "panel": "#F4F1EA",
            "toolbar": "#EDE8DF",
            "files": "#F0ECE4",
            "files_header": "#E8E2D8",
            "console": "#F6F3ED",
            "editor": "#FBF9F5",
            "gutter": "#F0ECE4",
            "assistant_panel": "#F4F1EA",
            "assistant_history": "#FBF9F5",
            "assistant_input": "#FFFFFF",
            "border": "#C8C1B5",
            "border_strong": "#9E9689",
            "text": "#25272C",
            "text_soft": "#50545C",
            "text_muted": "#62656C",
            "line_number": "#747067",
            "caret": "#4F739C",
            "selection": "#9BB8DD99",
            "row_idle": "#D7D0C422",
            "row_selected": "#B7CBE799",
            "row_selected_text": "#18253A",
            "button": "#E1DCD2",
            "button_hover": "#D2C9BC",
            "accent": "#3F638B",
            "accent_alt": "#26756A",
            "accent_hot": "#85651D",
            "accent_text": "#FFFFFF",
            "danger": "#A84350",
            "danger_text": "#FFFFFF",
            "warning": "#9A6A20",
            "assistant_label": "#884A73",
            "user_label": "#3F5E93",
            "scroll_track": "#C8C1B570",
            "scroll_thumb": "#7A8798CC",
        ],
        syntax: [
            "default": "#2B2D32",
            "keyword": "#3F5E93",
            "definition": "#85651D",
            "decorator": "#884A73",
            "builtin": "#26756A",
            "api": "#286B7A",
            "string": "#4F762E",
            "number": "#9A5329",
            "comment": "#747067",
            "operator": "#474B53",
        ]
    )

    public static let all: [EditorTheme] = [
        ionGrid,
        voidBlack,
        auroraPulse,
        emberCore,
        graphiteAtelier,
        ivoryDraft,
    ]

    public static let `default`: EditorTheme = ionGrid

    private static let byID = Dictionary(uniqueKeysWithValues: all.map { ($0.id, $0) })

    private static let aliases: [String: String] = [
        "ion": "ion-grid",
        "neon": "ion-grid",
        "neon-grid": "ion-grid",
        "black": "void-black",
        "void": "void-black",
        "oled": "void-black",
        "true-black": "void-black",
        "aurora": "aurora-pulse",
        "ember": "ember-core",
        "graphite": "graphite-atelier",
        "ivory": "ivory-draft",
        "light": "ivory-draft",
    ]

    public static func lookup(_ value: String?) -> EditorTheme {
        guard let value else { return `default` }
        let normalized = value
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .replacingOccurrences(of: "_", with: "-")
            .replacingOccurrences(of: " ", with: "-")
        let canonicalID = aliases[normalized] ?? normalized
        return byID[canonicalID] ?? `default`
    }
}

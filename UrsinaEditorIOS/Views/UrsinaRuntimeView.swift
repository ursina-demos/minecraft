import SwiftUI
import UIKit
import WebKit

@MainActor
private final class RuntimeWebViewContainer: UIView {
    private weak var installedWebView: WKWebView?
    private var focusOnAttach = false
    private var focusPending = false
    private var restoreFocusOnForeground = false

    override init(frame: CGRect) {
        super.init(frame: frame)
        observeApplicationFocus()
    }

    required init?(coder: NSCoder) {
        super.init(coder: coder)
        observeApplicationFocus()
    }

    deinit {
        NotificationCenter.default.removeObserver(self)
    }

    private func observeApplicationFocus() {
        NotificationCenter.default.addObserver(self, selector: #selector(willResignActive),
            name: UIApplication.willResignActiveNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(didBecomeActive),
            name: UIApplication.didBecomeActiveNotification, object: nil)
    }

    @objc private func willResignActive() {
        // Restore only a page that owned keyboard focus before backgrounding.
        restoreFocusOnForeground = focusOnAttach && containsFirstResponder(installedWebView)
    }

    @objc private func didBecomeActive() {
        if restoreFocusOnForeground { focusPending = true }
        restoreFocusOnForeground = false
        focusIfReady()
    }

    override func didMoveToWindow() {
        super.didMoveToWindow()
        focusIfReady()
    }

    private func containsFirstResponder(_ view: UIView?) -> Bool {
        guard let view else { return false }
        return view.isFirstResponder || view.subviews.contains { containsFirstResponder($0) }
    }

    private func focusIfReady() {
        guard focusPending, focusOnAttach, let webView = installedWebView,
              webView.window != nil, UIApplication.shared.applicationState == .active else { return }
        // Keep an existing DOM text field or WKContentView responder intact.
        if containsFirstResponder(webView) || webView.becomeFirstResponder() {
            focusPending = false
        }
    }

    func install(_ webView: WKWebView?, focusOnAttach: Bool = false) {
        if self.focusOnAttach != focusOnAttach {
            self.focusOnAttach = focusOnAttach
            focusPending = focusOnAttach
            if !focusOnAttach { restoreFocusOnForeground = false }
        }
        if installedWebView === webView {
            focusIfReady()
            return
        }
        installedWebView?.removeFromSuperview()
        installedWebView = webView
        focusPending = focusOnAttach && webView != nil
        guard let webView else { return }
        webView.translatesAutoresizingMaskIntoConstraints = false
        addSubview(webView)
        NSLayoutConstraint.activate([
            webView.leadingAnchor.constraint(equalTo: leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: trailingAnchor),
            webView.topAnchor.constraint(equalTo: topAnchor),
            webView.bottomAnchor.constraint(equalTo: bottomAnchor),
        ])
        webView.accessibilityLabel = "Ursina scene preview"
        focusIfReady()
    }
}

/// SwiftUI surface for the coordinator-owned, replaceable WKWebView.
@MainActor
public struct UrsinaRuntimeView: UIViewRepresentable {
    @ObservedObject private var coordinator: RuntimeCoordinator
    private let focusOnAttach: Bool

    public init(coordinator: RuntimeCoordinator, focusOnAttach: Bool = false) {
        self.coordinator = coordinator
        self.focusOnAttach = focusOnAttach
    }

    public func makeUIView(context: Context) -> UIView {
        let container = RuntimeWebViewContainer()
        container.backgroundColor = .clear
        container.install(coordinator.webView, focusOnAttach: focusOnAttach)
        Task { @MainActor in
            await coordinator.start()
        }
        return container
    }

    public func updateUIView(_ uiView: UIView, context: Context) {
        (uiView as? RuntimeWebViewContainer)?.install(coordinator.webView, focusOnAttach: focusOnAttach)
    }

    public static func dismantleUIView(_ uiView: UIView, coordinator: ()) {
        (uiView as? RuntimeWebViewContainer)?.install(nil)
    }
}

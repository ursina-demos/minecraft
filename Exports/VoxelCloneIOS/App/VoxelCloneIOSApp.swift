import SwiftUI

@main
struct VoxelCloneIOSApp: App {
    @StateObject private var host = VoxelGameHost()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            VoxelGameView(host: host)
                .task { await host.start() }
                .onChange(of: scenePhase) { _, phase in
                    if phase == .active {
                        Task {
                            await host.runtime.resumeIfNeeded()
                            await host.start()
                        }
                    } else if phase == .inactive {
                        host.checkpointForInactivity()
                    }
                }
        }
    }
}

private struct VoxelGameView: View {
    @ObservedObject var host: VoxelGameHost
    @State private var showDiagnostics = false

    var body: some View {
        ZStack(alignment: .topLeading) {
            Color.black.ignoresSafeArea()
            UrsinaRuntimeView(coordinator: host.runtime, focusOnAttach: !showDiagnostics)
                .ignoresSafeArea()
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Button { showDiagnostics.toggle() } label: {
                        Image(systemName: "info.circle")
                            .padding(10)
                            .background(.black.opacity(0.6), in: Circle())
                    }
                    if !host.isRunning {
                        Text(host.status).font(.caption).lineLimit(2)
                        Button("Start / Retry") { Task { await host.restart() } }
                    }
                    Spacer()
                }
                if let error = host.errorMessage, !host.isRunning {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(error).font(.caption).lineLimit(8)
                        Button("Retry game") { Task { await host.restart() } }
                    }
                    .padding(12)
                    .background(.black.opacity(0.85), in: RoundedRectangle(cornerRadius: 12))
                }
                if showDiagnostics {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(host.status).font(.headline)
                        if let error = host.errorMessage { Text(error).foregroundStyle(.orange) }
                        ScrollView {
                            Text(host.runtime.logs.suffix(18).map(\.message).joined(separator: "\n") + "\n" + host.runtimeOutput)
                                .font(.system(size: 11, design: .monospaced))
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .frame(maxHeight: 160)
                        Button("Restart game") { Task { await host.restart() } }
                        Text("World saves stay on this device.").font(.caption2)
                    }
                    .padding(12)
                    .background(.black.opacity(0.85), in: RoundedRectangle(cornerRadius: 12))
                }
            }
            .padding(12)
            .foregroundStyle(.white)
        }
        .statusBarHidden()
    }
}

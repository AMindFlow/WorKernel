import AppKit
import Foundation
import LocalAuthentication
import SwiftUI

// MARK: - CLI Launch Options

struct LaunchOptions: Sendable {
    let cocoHome: String
    let workspaceHomeOverride: String?

    static func parse(arguments: [String] = CommandLine.arguments) -> LaunchOptions {
        var cocoHome = ProcessInfo.processInfo.environment["COCO_HOME"]?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        var workspaceHome: String?
        var idx = 1
        while idx < arguments.count {
            let arg = arguments[idx]
            if arg == "--coco-home", idx + 1 < arguments.count {
                cocoHome = arguments[idx + 1]
                idx += 2
            } else if arg == "--workspace-home", idx + 1 < arguments.count {
                workspaceHome = arguments[idx + 1]
                idx += 2
            } else {
                idx += 1
            }
        }
        if cocoHome.isEmpty {
            cocoHome = (NSHomeDirectory() as NSString).appendingPathComponent(".agents/.coco")
        } else {
            cocoHome = (cocoHome as NSString).expandingTildeInPath
        }
        if let rawWorkspace = workspaceHome, !rawWorkspace.isEmpty {
            workspaceHome = (rawWorkspace as NSString).expandingTildeInPath
        }
        return LaunchOptions(cocoHome: cocoHome, workspaceHomeOverride: workspaceHome)
    }
}

// MARK: - JSON Models

struct SetupStatusResponse: Decodable, Sendable {
    let cocoHome: CocoHomeStatus
    let workspace: WorkspaceStatus
    let reviewerRouting: [String: String]
    let approverKey: ApproverKeyStatus
    let prerequisites: [String: ToolPrerequisite]
    let mcpRegistration: [String: HostMcpStatus]?
    let shellPath: ShellPathStatus
    let guiApp: GuiAppStatus
    let macosPermissions: MacosPermissionsStatus

    enum CodingKeys: String, CodingKey {
        case cocoHome = "coco_home"
        case workspace
        case reviewerRouting = "reviewer_routing"
        case approverKey = "approver_key"
        case prerequisites
        case mcpRegistration = "mcp_registration"
        case shellPath = "shell_path"
        case guiApp = "gui_app"
        case macosPermissions = "macos_permissions"
    }
}

struct CocoHomeStatus: Decodable, Sendable {
    let path: String
    let exists: Bool
    let modeOctal: String?
    let is0700: Bool
    let symlinkSafe: Bool
    let configExists: Bool

    enum CodingKeys: String, CodingKey {
        case path, exists
        case modeOctal = "mode_octal"
        case is0700 = "is_0700"
        case symlinkSafe = "symlink_safe"
        case configExists = "config_exists"
    }
}

struct WorkspaceStatus: Decodable, Sendable {
    let workspaceHome: String
    let vaultPath: String
    let localPrivateVaultPath: String
    let codesktopDir: String
    let cleanroomDir: String
    let exists: [String: Bool]
    let customized: [String: Bool]
    let configValid: Bool
    let configError: String?

    enum CodingKeys: String, CodingKey {
        case workspaceHome = "workspace_home"
        case vaultPath = "vault_path"
        case localPrivateVaultPath = "local_private_vault_path"
        case codesktopDir = "codesktop_dir"
        case cleanroomDir = "cleanroom_dir"
        case exists, customized
        case configValid = "config_valid"
        case configError = "config_error"
    }
}

struct ApproverKeyStatus: Decodable, Sendable {
    let provisioned: Bool
    let keyExists: Bool
    let pubkeyExists: Bool
    let keyModeOk: Bool
    let pubkeyPath: String
    let pubkeySha256: String?
    let signerTier: String

    enum CodingKeys: String, CodingKey {
        case provisioned
        case keyExists = "key_exists"
        case pubkeyExists = "pubkey_exists"
        case keyModeOk = "key_mode_ok"
        case pubkeyPath = "pubkey_path"
        case pubkeySha256 = "pubkey_sha256"
        case signerTier = "signer_tier"
    }
}

struct ToolPrerequisite: Decodable, Sendable {
    let available: Bool
    let path: String?
    let version: String?
    let ok: Bool
}

struct HostMcpStatus: Decodable, Sendable {
    let path: String
    let exists: Bool?
    let configured: Bool
    let command: String?
    let error: String?
}

struct ShellPathStatus: Decodable, Sendable {
    let localBin: String
    let inPath: Bool
    let recommendedExport: String

    enum CodingKeys: String, CodingKey {
        case localBin = "local_bin"
        case inPath = "in_path"
        case recommendedExport = "recommended_export"
    }
}

struct GuiAppStatus: Decodable, Sendable {
    let bundlePath: String
    let installed: Bool
    let swiftcAvailable: Bool

    enum CodingKeys: String, CodingKey {
        case bundlePath = "bundle_path"
        case installed
        case swiftcAvailable = "swiftc_available"
    }
}

struct MacosPermissionsStatus: Decodable, Sendable {
    let documentsPath: String
    let documentsReadable: Bool
    let cloudStoragePath: String
    let cloudStorageExists: Bool
    let cloudStorageReadable: Bool
    let configuredVaultExists: Bool
    let configuredVaultReadable: Bool

    enum CodingKeys: String, CodingKey {
        case documentsPath = "documents_path"
        case documentsReadable = "documents_readable"
        case cloudStoragePath = "cloud_storage_path"
        case cloudStorageExists = "cloud_storage_exists"
        case cloudStorageReadable = "cloud_storage_readable"
        case configuredVaultExists = "configured_vault_exists"
        case configuredVaultReadable = "configured_vault_readable"
    }
}

struct ErrorEnvelope: Decodable, Sendable {
    let ok: Bool?
    let errorCode: String?
    let message: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case errorCode = "error_code"
        case message
    }
}

struct CommandResult: Sendable {
    let exitCode: Int32
    let stdout: String
    let stderr: String
}

// MARK: - Subprocess Bridge

enum ToolRunner {
    static func resolveExecutable(_ name: String, cocoHome: String) -> String? {
        let fm = FileManager.default
        let home = NSHomeDirectory()
        var candidates: [String] = [
            (cocoHome as NSString).appendingPathComponent("bin/\(name)"),
            (home as NSString).appendingPathComponent(".local/bin/\(name)"),
            (cocoHome as NSString).appendingPathComponent("venv/bin/\(name)"),
            "/opt/homebrew/bin/\(name)",
            "/usr/local/bin/\(name)",
        ]
        if let envPath = ProcessInfo.processInfo.environment["PATH"] {
            for entry in envPath.split(separator: ":") {
                candidates.append((String(entry) as NSString).appendingPathComponent(name))
            }
        }
        for path in candidates where fm.isExecutableFile(atPath: path) {
            return path
        }
        return nil
    }

    static func run(executable: String, arguments: [String], cocoHome: String, cwd: String? = nil) -> CommandResult {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        if let cwd = cwd {
            process.currentDirectoryURL = URL(fileURLWithPath: cwd)
        }
        var env = ProcessInfo.processInfo.environment
        let home = NSHomeDirectory()
        let extraPaths = [
            (cocoHome as NSString).appendingPathComponent("bin"),
            (home as NSString).appendingPathComponent(".local/bin"),
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            env["PATH"] ?? "",
        ].filter { !$0.isEmpty }
        env["PATH"] = extraPaths.joined(separator: ":")
        env["COCO_HOME"] = cocoHome
        process.environment = env

        let outPipe = Pipe()
        let errPipe = Pipe()
        process.standardOutput = outPipe
        process.standardError = errPipe

        do {
            try process.run()
        } catch {
            return CommandResult(exitCode: 127, stdout: "", stderr: error.localizedDescription)
        }

        let group = DispatchGroup()
        var outData = Data()
        var errData = Data()
        group.enter()
        DispatchQueue.global(qos: .utility).async {
            outData = outPipe.fileHandleForReading.readDataToEndOfFile()
            group.leave()
        }
        group.enter()
        DispatchQueue.global(qos: .utility).async {
            errData = errPipe.fileHandleForReading.readDataToEndOfFile()
            group.leave()
        }
        process.waitUntilExit()
        group.wait()

        return CommandResult(
            exitCode: process.terminationStatus,
            stdout: String(data: outData, encoding: .utf8) ?? "",
            stderr: String(data: errData, encoding: .utf8) ?? ""
        )
    }

    static func extractErrorMessage(_ result: CommandResult) -> String {
        if let data = result.stdout.data(using: .utf8),
           let env = try? JSONDecoder().decode(ErrorEnvelope.self, from: data),
           let message = env.message, !message.isEmpty
        {
            if let code = env.errorCode, !code.isEmpty {
                return "\(code): \(message)"
            }
            return message
        }
        let combined = [result.stderr, result.stdout]
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .first { !$0.isEmpty }
        return combined ?? "Command failed with exit code \(result.exitCode)"
    }
}

// MARK: - View Model

enum SetupTab: String, CaseIterable, Identifiable {
    case workspace = "工作空间与配置"
    case permissions = "权限、接入与体检"
    case onboarding = "首次项目接入"

    var id: String { rawValue }

    var symbol: String {
        switch self {
        case .workspace: return "folder.badge.gearshape"
        case .permissions: return "touchid"
        case .onboarding: return "rocket"
        }
    }
}

@MainActor
final class SetupViewModel: ObservableObject {
    let options: LaunchOptions

    @Published var selectedTab: SetupTab = .workspace
    @Published var status: SetupStatusResponse?
    @Published var rawStatusJSON: String = ""
    @Published var busy: Bool = false
    @Published var bannerText: String = ""
    @Published var bannerIsError: Bool = false

    // Workspace config form fields
    @Published var workspaceHome: String = ""
    @Published var vaultPath: String = ""
    @Published var localPrivateVaultPath: String = ""
    @Published var codesktopDir: String = ""
    @Published var cleanroomDir: String = ""
    @Published var gptReviewer: String = "gemini-4-neon-high"
    @Published var geminiReviewer: String = "gpt-6-astra"
    @Published var validationMessage: String = ""
    @Published var validationPassed: Bool? = nil

    // Onboarding fields
    @Published var targetRepoPath: String = ""
    @Published var projectSlug: String = ""
    @Published var privacyTier: String = "cloud-ok"
    @Published var targetHost: String = "all"
    @Published var onboardingLog: String = ""

    private var lastSyncedWorkspaceHome: String = ""
    private var hasLoadedForm: Bool = false

    let gptReviewerChoices = ["gemini-4-neon-high", "gemini-4-neon-xhigh"]
    let geminiReviewerChoices = ["gpt-6-astra", "gpt-6.2-sol"]
    let orderedToolNames = [
        "git", "python3", "swiftc", "cargo", "manakit",
        "workernel", "workernel-mcp", "workernel-setup", "codex", "agy",
    ]

    init(options: LaunchOptions) {
        self.options = options
        refreshStatus(withDoctor: false, forceFormSync: true)
    }

    var defaultWorkspaceHome: String {
        (NSHomeDirectory() as NSString).appendingPathComponent("Documents/CoCo")
    }

    func updateWorkspaceHome(_ newRoot: String) {
        let oldRoot = lastSyncedWorkspaceHome.isEmpty ? workspaceHome : lastSyncedWorkspaceHome
        let trimmed = newRoot.trimmingCharacters(in: .whitespacesAndNewlines)
        workspaceHome = newRoot
        guard !trimmed.isEmpty else { return }
        if vaultPath.isEmpty || vaultPath == (oldRoot as NSString).appendingPathComponent("Cloud") {
            vaultPath = (trimmed as NSString).appendingPathComponent("Cloud")
        }
        if localPrivateVaultPath.isEmpty || localPrivateVaultPath == (oldRoot as NSString).appendingPathComponent("Vault") {
            localPrivateVaultPath = (trimmed as NSString).appendingPathComponent("Vault")
        }
        if codesktopDir.isEmpty || codesktopDir == (oldRoot as NSString).appendingPathComponent("Codesktop") {
            codesktopDir = (trimmed as NSString).appendingPathComponent("Codesktop")
        }
        if cleanroomDir.isEmpty || cleanroomDir == (oldRoot as NSString).appendingPathComponent("Cleanroom") {
            cleanroomDir = (trimmed as NSString).appendingPathComponent("Cleanroom")
        }
        lastSyncedWorkspaceHome = trimmed
    }

    func resetToDefaultWorkspace() {
        let root = defaultWorkspaceHome
        workspaceHome = root
        vaultPath = (root as NSString).appendingPathComponent("Cloud")
        localPrivateVaultPath = (root as NSString).appendingPathComponent("Vault")
        codesktopDir = (root as NSString).appendingPathComponent("Codesktop")
        cleanroomDir = (root as NSString).appendingPathComponent("Cleanroom")
        lastSyncedWorkspaceHome = root
        validationPassed = nil
        validationMessage = ""
    }

    func pickDirectory(title: String, initialPath: String?) -> String? {
        let panel = NSOpenPanel()
        panel.title = title
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = true
        if let path = initialPath, !path.isEmpty {
            let expanded = (path as NSString).expandingTildeInPath
            if FileManager.default.fileExists(atPath: expanded) {
                panel.directoryURL = URL(fileURLWithPath: expanded)
            }
        }
        return panel.runModal() == .OK ? panel.url?.path : nil
    }

    func refreshStatus(withDoctor: Bool, forceFormSync: Bool = false) {
        guard let workernelBin = ToolRunner.resolveExecutable("workernel", cocoHome: options.cocoHome) else {
            showBanner("未找到 workernel 可执行文件，请先运行冷启动安装脚本。", isError: true)
            return
        }
        busy = true
        var args = ["setup", "status", "--coco-home", options.cocoHome, "--json"]
        if let ws = options.workspaceHomeOverride {
            args += ["--workspace-home", ws]
        }
        if withDoctor {
            args.append("--with-doctor")
        }
        let cocoHome = options.cocoHome
        DispatchQueue.global(qos: .userInitiated).async {
            let result = ToolRunner.run(executable: workernelBin, arguments: args, cocoHome: cocoHome)
            DispatchQueue.main.async {
                self.busy = false
                guard result.exitCode == 0,
                      let data = result.stdout.data(using: .utf8),
                      let decoded = try? JSONDecoder().decode(SetupStatusResponse.self, from: data)
                else {
                    self.showBanner("加载状态失败：\(ToolRunner.extractErrorMessage(result))", isError: true)
                    return
                }
                self.status = decoded
                self.rawStatusJSON = result.stdout
                if forceFormSync || !self.hasLoadedForm {
                    self.applyStatusToForm(decoded)
                    self.hasLoadedForm = true
                }
                if withDoctor {
                    self.showBanner("已完成全量系统体检（Doctor）。", isError: false)
                }
            }
        }
    }

    private func applyStatusToForm(_ decoded: SetupStatusResponse) {
        workspaceHome = decoded.workspace.workspaceHome
        vaultPath = decoded.workspace.vaultPath
        localPrivateVaultPath = decoded.workspace.localPrivateVaultPath
        codesktopDir = decoded.workspace.codesktopDir
        cleanroomDir = decoded.workspace.cleanroomDir
        lastSyncedWorkspaceHome = decoded.workspace.workspaceHome
        if let r = decoded.reviewerRouting["gpt"], gptReviewerChoices.contains(r) {
            gptReviewer = r
        }
        if let r = decoded.reviewerRouting["gemini"], geminiReviewerChoices.contains(r) {
            geminiReviewer = r
        }
    }

    private func encodedConfigPayload() -> String? {
        let obj: [String: Any] = [
            "workspace_home": workspaceHome.trimmingCharacters(in: .whitespacesAndNewlines),
            "vault_path": vaultPath.trimmingCharacters(in: .whitespacesAndNewlines),
            "local_private_vault_path": localPrivateVaultPath.trimmingCharacters(in: .whitespacesAndNewlines),
            "codesktop_dir": codesktopDir.trimmingCharacters(in: .whitespacesAndNewlines),
            "cleanroom_dir": cleanroomDir.trimmingCharacters(in: .whitespacesAndNewlines),
            "reviewer_routing": [
                "gpt": gptReviewer,
                "gemini": geminiReviewer,
            ],
        ]
        guard let data = try? JSONSerialization.data(withJSONObject: obj, options: []),
              let text = String(data: data, encoding: .utf8)
        else {
            return nil
        }
        return text
    }

    func validateConfig() {
        guard let workernelBin = ToolRunner.resolveExecutable("workernel", cocoHome: options.cocoHome),
              let payload = encodedConfigPayload()
        else {
            showBanner("无法编码配置参数或未找到 workernel。", isError: true)
            return
        }
        busy = true
        let cocoHome = options.cocoHome
        DispatchQueue.global(qos: .userInitiated).async {
            let result = ToolRunner.run(
                executable: workernelBin,
                arguments: ["setup", "validate", "--coco-home", cocoHome, "--payload", payload, "--json"],
                cocoHome: cocoHome
            )
            DispatchQueue.main.async {
                self.busy = false
                if result.exitCode == 0 {
                    self.validationPassed = true
                    self.validationMessage = "配置合法：路径边界、隐私隔离与 MITNC-1.0 跨家审阅路由均校验通过（不会预建空目录）。"
                    self.showBanner("配置校验通过。", isError: false)
                } else {
                    self.validationPassed = false
                    self.validationMessage = ToolRunner.extractErrorMessage(result)
                    self.showBanner("配置校验未通过：\(self.validationMessage)", isError: true)
                }
            }
        }
    }

    func applyConfig() {
        guard let workernelBin = ToolRunner.resolveExecutable("workernel", cocoHome: options.cocoHome),
              let payload = encodedConfigPayload()
        else {
            showBanner("无法编码配置参数或未找到 workernel。", isError: true)
            return
        }
        busy = true
        let cocoHome = options.cocoHome
        DispatchQueue.global(qos: .userInitiated).async {
            let result = ToolRunner.run(
                executable: workernelBin,
                arguments: ["setup", "apply", "--coco-home", cocoHome, "--payload", payload, "--json"],
                cocoHome: cocoHome
            )
            DispatchQueue.main.async {
                self.busy = false
                if result.exitCode == 0 {
                    self.validationPassed = true
                    self.validationMessage = "已原子写入 \(cocoHome)/config.json（0600），工作区子目录保持按需惰性创建。"
                    self.showBanner("配置已保存。", isError: false)
                    self.refreshStatus(withDoctor: false, forceFormSync: true)
                } else {
                    self.validationPassed = false
                    self.validationMessage = ToolRunner.extractErrorMessage(result)
                    self.showBanner("保存失败：\(self.validationMessage)", isError: true)
                }
            }
        }
    }

    func provisionApproverKey(rotate: Bool) {
        guard let workernelBin = ToolRunner.resolveExecutable("workernel", cocoHome: options.cocoHome) else {
            showBanner("未找到 workernel 可执行文件。", isError: true)
            return
        }
        busy = true
        showBanner("请在弹出的 macOS Touch ID / 系统密码对话框中完成物理核验…", isError: false)
        var args = ["setup", "provision-approver-key", "--coco-home", options.cocoHome, "--json"]
        if rotate {
            args.append("--rotate")
        }
        let cocoHome = options.cocoHome
        DispatchQueue.global(qos: .userInitiated).async {
            let result = ToolRunner.run(executable: workernelBin, arguments: args, cocoHome: cocoHome)
            DispatchQueue.main.async {
                self.busy = false
                if result.exitCode == 0 {
                    self.showBanner(rotate ? "已通过 Touch ID 核验并轮换审批密钥。" : "已通过 Touch ID 核验并就绪人类审批密钥。", isError: false)
                    self.refreshStatus(withDoctor: false)
                } else {
                    self.showBanner("审批密钥授权未完成：\(ToolRunner.extractErrorMessage(result))", isError: true)
                }
            }
        }
    }

    func registerHostMcp(host: String) {
        guard let workernelBin = ToolRunner.resolveExecutable("workernel", cocoHome: options.cocoHome) else {
            showBanner("未找到 workernel 可执行文件。", isError: true)
            return
        }
        busy = true
        let cocoHome = options.cocoHome
        DispatchQueue.global(qos: .userInitiated).async {
            let result = ToolRunner.run(
                executable: workernelBin,
                arguments: ["setup", "register-mcp", "--coco-home", cocoHome, "--host", host, "--json"],
                cocoHome: cocoHome
            )
            DispatchQueue.main.async {
                self.busy = false
                if result.exitCode == 0 {
                    self.showBanner("已注册 \(host) 全局 workernel MCP（Codex CLI / Codex Desktop / AGY CLI 可直接只读访问知识库）。", isError: false)
                    self.refreshStatus(withDoctor: false)
                } else {
                    self.showBanner("注册 MCP 失败：\(ToolRunner.extractErrorMessage(result))", isError: true)
                }
            }
        }
    }

    func openSystemSettings(_ urlString: String) {
        if let url = URL(string: urlString) {
            NSWorkspace.shared.open(url)
        }
    }

    func grantFolderAccess() {
        if let picked = pickDirectory(title: "选择要授予可读权限的目录（如 Documents 或云盘 Vault）", initialPath: vaultPath) {
            let readable = FileManager.default.isReadableFile(atPath: picked)
            showBanner(readable ? "已确认可读取目录：\(picked)" : "仍无法读取目录：\(picked)，请在系统设置中检查权限。", isError: !readable)
            refreshStatus(withDoctor: false)
        }
    }

    func runManakitStep(label: String, arguments: [String]) {
        guard let manakitBin = ToolRunner.resolveExecutable("manakit", cocoHome: options.cocoHome) else {
            showBanner("未找到 manakit 可执行文件，请先完成冷启动安装。", isError: true)
            return
        }
        busy = true
        appendLog("$ manakit \(arguments.joined(separator: " "))")
        let cocoHome = options.cocoHome
        DispatchQueue.global(qos: .userInitiated).async {
            let result = ToolRunner.run(executable: manakitBin, arguments: arguments, cocoHome: cocoHome)
            DispatchQueue.main.async {
                self.busy = false
                let body = [result.stdout, result.stderr]
                    .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                    .filter { !$0.isEmpty }
                    .joined(separator: "\n")
                if !body.isEmpty {
                    self.appendLog(body)
                }
                if result.exitCode == 0 {
                    self.showBanner("\(label) 完成。", isError: false)
                    self.refreshStatus(withDoctor: false)
                } else {
                    self.showBanner("\(label) 失败（exit \(result.exitCode)）。", isError: true)
                }
            }
        }
    }

    func initVaultForProject() {
        let slug = projectSlug.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !slug.isEmpty else {
            showBanner("请先填写项目 Slug（例如 demo-app）。", isError: true)
            return
        }
        let ws = workspaceHome.trimmingCharacters(in: .whitespacesAndNewlines)
        let cloud = vaultPath.trimmingCharacters(in: .whitespacesAndNewlines)
        let priv = localPrivateVaultPath.trimmingCharacters(in: .whitespacesAndNewlines)
        var args = ["vault", "init"]
        if !ws.isEmpty {
            args += ["--workspace-home", ws]
        }
        if privacyTier == "LOCAL_ONLY" {
            args += ["--new-private-project", slug]
            if !priv.isEmpty {
                args += ["--private-vault", priv]
            }
        } else {
            args += ["--new-project", slug]
            if !cloud.isEmpty {
                args += ["--vault", cloud]
            }
        }
        let repo = targetRepoPath.trimmingCharacters(in: .whitespacesAndNewlines)
        if !repo.isEmpty {
            args += ["--code-path", repo]
        }
        runManakitStep(label: "初始化 Vault 项目空间", arguments: args)
    }

    func attachProjectRepo() {
        let repo = targetRepoPath.trimmingCharacters(in: .whitespacesAndNewlines)
        let slug = projectSlug.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !repo.isEmpty, !slug.isEmpty else {
            showBanner("请先选择目标代码仓库并填写项目 Slug。", isError: true)
            return
        }
        let ws = workspaceHome.trimmingCharacters(in: .whitespacesAndNewlines)
        let cloud = vaultPath.trimmingCharacters(in: .whitespacesAndNewlines)
        let priv = localPrivateVaultPath.trimmingCharacters(in: .whitespacesAndNewlines)
        var args = [
            "attach", "--repo", repo, "--project-slug", slug,
            "--privacy-tier", privacyTier,
            "--specs-authority", "repo",
        ]
        if !ws.isEmpty {
            args += ["--workspace-home", ws]
        }
        if !cloud.isEmpty {
            args += ["--vault", cloud]
        }
        if privacyTier == "LOCAL_ONLY", !priv.isEmpty {
            args += ["--private-vault", priv]
        }
        runManakitStep(label: "挂载仓库并同步 .coco-context", arguments: args)
    }

    func installProjectAdapters() {
        let repo = targetRepoPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !repo.isEmpty else {
            showBanner("请先选择目标代码仓库。", isError: true)
            return
        }
        let manakitBin = ToolRunner.resolveExecutable("manakit", cocoHome: options.cocoHome) ?? "manakit"
        let mcpBin = ToolRunner.resolveExecutable("workernel-mcp", cocoHome: options.cocoHome) ?? "workernel-mcp"
        runManakitStep(
            label: "安装宿主适配器（Codex + AGY）",
            arguments: [
                "adapter", "install",
                "--host", targetHost,
                "--target", repo,
                "--manakit-bin", manakitBin,
                "--workernel-mcp-bin", mcpBin,
                "--force",
            ]
        )
    }

    func runProjectAdapterDoctor() {
        let repo = targetRepoPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !repo.isEmpty else {
            showBanner("请先选择目标代码仓库。", isError: true)
            return
        }
        runManakitStep(
            label: "校验宿主接入与知识库可读性",
            arguments: [
                "adapter", "doctor",
                "--target", repo,
                "--host", targetHost,
                "--workspace-home", workspaceHome,
                "--json",
            ]
        )
    }

    func copyToPasteboard(_ text: String, confirmation: String) {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(text, forType: .string)
        showBanner(confirmation, isError: false)
    }

    var firstTrialPrompt: String {
        let repo = targetRepoPath.isEmpty ? "<你的项目目录>" : targetRepoPath
        return """
        请先检查本仓库的 manakit.toml，并通过 workernel MCP 调用 vault.read(action="index", repo_root="\(repo)") 读取活跃项目知识库（如 MCP 未就绪则读取 .coco-context/INDEX.md）；接着运行 workernel doctor 确认环境正常，再向我汇报项目当前状态与下一步计划。
        """
    }

    private func appendLog(_ text: String) {
        if !onboardingLog.isEmpty {
            onboardingLog += "\n"
        }
        onboardingLog += text
    }

    func showBanner(_ text: String, isError: Bool) {
        bannerText = text
        bannerIsError = isError
    }
}

// MARK: - Views

struct StatusBadge: View {
    let text: String
    let color: Color

    var body: some View {
        Text(text)
            .font(.caption.weight(.medium))
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(color.opacity(0.14))
            .foregroundStyle(color)
            .clipShape(Capsule())
    }
}

struct SectionCard<Content: View>: View {
    let title: String
    let subtitle: String?
    @ViewBuilder let content: Content

    init(title: String, subtitle: String? = nil, @ViewBuilder content: () -> Content) {
        self.title = title
        self.subtitle = subtitle
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.headline)
                if let subtitle = subtitle {
                    Text(subtitle).font(.caption).foregroundStyle(.secondary)
                }
            }
            content
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor))
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .stroke(Color(nsColor: .separatorColor).opacity(0.6), lineWidth: 1)
        )
        .clipShape(RoundedRectangle(cornerRadius: 10))
    }
}

struct CoCoSetupRootView: View {
    @ObservedObject var vm: SetupViewModel

    var body: some View {
        VStack(spacing: 0) {
            headerBar
            Divider()
            if !vm.bannerText.isEmpty {
                HStack(spacing: 8) {
                    Image(systemName: vm.bannerIsError ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                        .foregroundStyle(vm.bannerIsError ? .orange : .green)
                    Text(vm.bannerText)
                        .font(.callout)
                        .textSelection(.enabled)
                    Spacer()
                    Button("关闭") { vm.bannerText = "" }
                        .buttonStyle(.borderless)
                        .font(.caption)
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 8)
                .background((vm.bannerIsError ? Color.orange : Color.green).opacity(0.10))
                Divider()
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    switch vm.selectedTab {
                    case .workspace:
                        WorkspaceTabView(vm: vm)
                    case .permissions:
                        PermissionsTabView(vm: vm)
                    case .onboarding:
                        OnboardingTabView(vm: vm)
                    }
                }
                .padding(18)
            }
        }
        .frame(minWidth: 880, minHeight: 640)
    }

    private var headerBar: some View {
        HStack(spacing: 14) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 8) {
                    Text("CoCo Setup")
                        .font(.title2.weight(.semibold))
                    StatusBadge(text: "MITNC-1.0 · GPT + Gemini", color: .blue)
                }
                Text("WorKernel + ManaKit 原生 macOS 配置与授权向导")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Picker("", selection: $vm.selectedTab) {
                ForEach(SetupTab.allCases) { tab in
                    Label(tab.rawValue, systemImage: tab.symbol).tag(tab)
                }
            }
            .pickerStyle(.segmented)
            .frame(maxWidth: 420)

            Button {
                vm.refreshStatus(withDoctor: false, forceFormSync: true)
            } label: {
                if vm.busy {
                    ProgressView().controlSize(.small)
                } else {
                    Label("刷新", systemImage: "arrow.clockwise")
                }
            }
            .disabled(vm.busy)
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 12)
        .background(Color(nsColor: .windowBackgroundColor))
    }
}

struct WorkspaceTabView: View {
    @ObservedObject var vm: SetupViewModel

    var body: some View {
        SectionCard(
            title: "内部控制面（COCO_HOME）",
            subtitle: "隐藏运行时控制面（0700，承载 SQLite、密钥、venv 与可执行入口），与用户可见工作空间解耦。"
        ) {
            if let ctrl = vm.status?.cocoHome {
                HStack(spacing: 10) {
                    Text(ctrl.path)
                        .font(.system(.callout, design: .monospaced))
                        .textSelection(.enabled)
                    Spacer()
                    StatusBadge(
                        text: ctrl.exists ? (ctrl.is0700 ? "0700 就绪" : "权限 \(ctrl.modeOctal ?? "?")") : "待初始化",
                        color: ctrl.is0700 ? .green : .orange
                    )
                    StatusBadge(
                        text: ctrl.configExists ? "config.json 已存在" : "使用默认配置",
                        color: ctrl.configExists ? .blue : .secondary
                    )
                }
            } else {
                Text(vm.options.cocoHome).font(.system(.callout, design: .monospaced))
            }
        }

        SectionCard(
            title: "用户工作空间根目录（workspace_home）",
            subtitle: "统一派生 Cloud / Vault / Codesktop / Cleanroom；全部严格遵循按需惰性创建，保存配置绝不预建空目录。"
        ) {
            HStack(spacing: 8) {
                TextField(
                    "~/Documents/CoCo",
                    text: Binding(
                        get: { vm.workspaceHome },
                        set: { vm.updateWorkspaceHome($0) }
                    )
                )
                .textFieldStyle(.roundedBorder)
                .font(.system(.body, design: .monospaced))

                Button("选择目录…") {
                    if let picked = vm.pickDirectory(title: "选择 CoCo 工作空间总根", initialPath: vm.workspaceHome) {
                        vm.updateWorkspaceHome(picked)
                    }
                }
                Button("恢复默认") {
                    vm.resetToDefaultWorkspace()
                }
            }

            Divider().padding(.vertical, 4)

            derivedRow(
                label: "Cloud 主知识库",
                hint: "云同步 Obsidian Vault（如 Google Drive / iCloud 或默认 Cloud）",
                key: "vault_path",
                value: $vm.vaultPath,
                leaf: "Cloud"
            )
            derivedRow(
                label: "Vault 本地隐私库",
                hint: "仅 LOCAL_ONLY 项目按需创建；严禁指向云盘或 ~/Vault-Local-Private",
                key: "local_private_vault_path",
                value: $vm.localPrivateVaultPath,
                leaf: "Vault"
            )
            derivedRow(
                label: "Codesktop 代码区",
                hint: "新项目默认代码路径根目录",
                key: "codesktop_dir",
                value: $vm.codesktopDir,
                leaf: "Codesktop"
            )
            derivedRow(
                label: "Cleanroom 洁净室",
                hint: "Box-1 / 2A / 2B 一次性构建与裁判隔离目录（可用 workernel cleanroom prune 清理）",
                key: "cleanroom_dir",
                value: $vm.cleanroomDir,
                leaf: "Cleanroom"
            )
        }

        SectionCard(
            title: "MITNC-1.0 跨家族盲审路由",
            subtitle: "严格隔离作者与审阅模型家族（仅支持 OpenAI GPT 与 Google Gemini）。"
        ) {
            Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 8) {
                GridRow {
                    Text("GPT 产出 -> 跨家审阅模型").foregroundStyle(.secondary)
                    Picker("", selection: $vm.gptReviewer) {
                        ForEach(vm.gptReviewerChoices, id: \.self) { Text($0).tag($0) }
                    }
                    .labelsHidden()
                    .frame(width: 240)
                }
                GridRow {
                    Text("Gemini 产出 -> 跨家审阅模型").foregroundStyle(.secondary)
                    Picker("", selection: $vm.geminiReviewer) {
                        ForEach(vm.geminiReviewerChoices, id: \.self) { Text($0).tag($0) }
                    }
                    .labelsHidden()
                    .frame(width: 240)
                }
            }
        }

        HStack(spacing: 10) {
            Button("校验配置") { vm.validateConfig() }
                .disabled(vm.busy)
            Button("保存配置（不预建目录）") { vm.applyConfig() }
                .buttonStyle(.borderedProminent)
                .disabled(vm.busy)
            if let ok = vm.validationPassed {
                Label(vm.validationMessage, systemImage: ok ? "checkmark.seal.fill" : "xmark.octagon.fill")
                    .font(.caption)
                    .foregroundStyle(ok ? .green : .red)
                    .lineLimit(2)
            }
            Spacer()
        }
    }

    private func derivedRow(label: String, hint: String, key: String, value: Binding<String>, leaf: String) -> some View {
        let exists = vm.status?.workspace.exists[key] ?? false
        return VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(label).font(.subheadline.weight(.medium))
                StatusBadge(
                    text: exists ? "已存在" : "惰性 · 未预建",
                    color: exists ? .green : .secondary
                )
                Spacer()
                Text(hint).font(.caption).foregroundStyle(.secondary)
            }
            HStack(spacing: 8) {
                TextField("", text: value)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.callout, design: .monospaced))
                Button("选择…") {
                    if let picked = vm.pickDirectory(title: "选择 \(label)", initialPath: value.wrappedValue) {
                        value.wrappedValue = picked
                    }
                }
                Button("重置") {
                    value.wrappedValue = (vm.workspaceHome as NSString).appendingPathComponent(leaf)
                }
            }
        }
    }
}

struct PermissionsTabView: View {
    @ObservedObject var vm: SetupViewModel

    var body: some View {
        SectionCard(
            title: "1. 人类审批密钥（Touch ID / 系统密码物理核验）",
            subtitle: "仅通过本机交互授权生成或轮换 P-256 审批密钥；Agent 经 MCP 无法触发签发。"
        ) {
            if let key = vm.status?.approverKey {
                HStack {
                    StatusBadge(
                        text: key.provisioned ? "已授权就绪 (\(key.signerTier))" : "尚未初始化",
                        color: key.provisioned ? .green : .orange
                    )
                    if let sha = key.pubkeySha256 {
                        Text("公钥 SHA-256: \(String(sha.prefix(16)))…")
                            .font(.system(.caption, design: .monospaced))
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("复制公钥路径") {
                        vm.copyToPasteboard(key.pubkeyPath, confirmation: "已复制公钥路径。")
                    }
                    .disabled(!key.pubkeyExists)
                }
            }
            HStack(spacing: 10) {
                Button("使用 Touch ID 授权并初始化密钥") {
                    vm.provisionApproverKey(rotate: false)
                }
                .buttonStyle(.borderedProminent)
                .disabled(vm.busy)

                Button("轮换审批密钥") {
                    vm.provisionApproverKey(rotate: true)
                }
                .disabled(vm.busy)
            }
        }

        SectionCard(
            title: "2. 宿主全局 MCP 注册（Codex CLI / Codex Desktop / AGY CLI 默认读取知识库）",
            subtitle: "显式注册 workernel-mcp 后，Codex CLI、Codex Desktop 与 AGY CLI 在任意项目内均可直接经 vault.read 跨沙箱只读访问 Cloud / LOCAL_ONLY 项目知识库。"
        ) {
            let codexMcp = vm.status?.mcpRegistration?["codex"]
            let agyMcp = vm.status?.mcpRegistration?["agy"]
            Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 8) {
                GridRow {
                    Text("Codex CLI & Codex Desktop").font(.subheadline.weight(.medium))
                    Text(codexMcp?.path ?? "~/.codex/config.toml")
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)
                    StatusBadge(
                        text: (codexMcp?.configured ?? false) ? "已注册" : "未注册",
                        color: (codexMcp?.configured ?? false) ? .green : .orange
                    )
                    Button("注册 Codex") { vm.registerHostMcp(host: "codex") }
                        .disabled(vm.busy)
                }
                GridRow {
                    Text("Antigravity (AGY CLI)").font(.subheadline.weight(.medium))
                    Text(agyMcp?.path ?? "~/.gemini/config/mcp_config.json")
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)
                    StatusBadge(
                        text: (agyMcp?.configured ?? false) ? "已注册" : "未注册",
                        color: (agyMcp?.configured ?? false) ? .green : .orange
                    )
                    Button("注册 AGY") { vm.registerHostMcp(host: "agy") }
                        .disabled(vm.busy)
                }
            }
            HStack {
                Button("一键注册 Codex + AGY") { vm.registerHostMcp(host: "all") }
                    .buttonStyle(.borderedProminent)
                    .disabled(vm.busy)
            }
        }

        SectionCard(
            title: "3. macOS 系统隐私权限（TCC）",
            subtitle: "如主知识库位于 ~/Documents 或云盘挂载目录，请确认终端与宿主拥有可读权限。"
        ) {
            if let perm = vm.status?.macosPermissions {
                HStack(spacing: 12) {
                    StatusBadge(
                        text: perm.documentsReadable ? "Documents 可读" : "Documents 受限",
                        color: perm.documentsReadable ? .green : .orange
                    )
                    StatusBadge(
                        text: perm.cloudStorageExists
                            ? (perm.cloudStorageReadable ? "CloudStorage 可读" : "CloudStorage 受限")
                            : "无 CloudStorage",
                        color: perm.cloudStorageReadable ? .green : .secondary
                    )
                    StatusBadge(
                        text: perm.configuredVaultExists
                            ? (perm.configuredVaultReadable ? "主 Vault 可读" : "主 Vault 受限")
                            : "主 Vault 惰性未建",
                        color: perm.configuredVaultReadable ? .green : .secondary
                    )
                }
            }
            HStack(spacing: 8) {
                Button("通过 Finder 授予目录访问…") { vm.grantFolderAccess() }
                Button("打开“文件和文件夹”设置") {
                    vm.openSystemSettings("x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders")
                }
                Button("打开“完全磁盘访问权限”") {
                    vm.openSystemSettings("x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles")
                }
                Button("打开“触控 ID 与密码”") {
                    vm.openSystemSettings("x-apple.systempreferences:com.apple.Touch-ID-Settings.extension")
                }
            }
        }

        SectionCard(
            title: "4. 本机依赖与全量体检（Doctor）",
            subtitle: "检查可执行工具、Shell PATH 与 WorKernel 平台探针。"
        ) {
            if let shell = vm.status?.shellPath {
                HStack {
                    StatusBadge(
                        text: shell.inPath ? "~/.local/bin 已在 PATH" : "~/.local/bin 未加入 PATH",
                        color: shell.inPath ? .green : .orange
                    )
                    Text(shell.recommendedExport)
                        .font(.system(.caption, design: .monospaced))
                        .textSelection(.enabled)
                    Spacer()
                    Button("复制 PATH 命令") {
                        vm.copyToPasteboard(shell.recommendedExport, confirmation: "已复制 PATH 导出命令。")
                    }
                }
            }
            if let prereqs = vm.status?.prerequisites {
                LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 6) {
                    ForEach(vm.orderedToolNames, id: \.self) { name in
                        let tool = prereqs[name]
                        HStack(spacing: 6) {
                            Circle()
                                .fill((tool?.ok ?? false) ? Color.green : ((tool?.available ?? false) ? Color.orange : Color.gray))
                                .frame(width: 8, height: 8)
                            Text(name).font(.system(.caption, design: .monospaced)).frame(width: 118, alignment: .leading)
                            Text(tool?.version ?? (tool?.available == true ? "available" : "未安装"))
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                            Spacer()
                        }
                    }
                }
            }
            HStack(spacing: 10) {
                Button("运行全量 Doctor 体检") { vm.refreshStatus(withDoctor: true) }
                    .disabled(vm.busy)
                Button("复制诊断 JSON") {
                    vm.copyToPasteboard(vm.rawStatusJSON, confirmation: "已复制完整诊断 JSON 报告。")
                }
                .disabled(vm.rawStatusJSON.isEmpty)
            }
        }
    }
}

struct OnboardingTabView: View {
    @ObservedObject var vm: SetupViewModel

    var body: some View {
        SectionCard(
            title: "为首个业务仓库接入 Vault 与双宿主适配器",
            subtitle: "完成以下 4 步后，在 Codex CLI、Codex Desktop 或 AGY CLI 中打开该仓库，即可默认读取 Cloud / LOCAL_ONLY 项目知识库并受控协作。"
        ) {
            Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 10) {
                GridRow {
                    Text("代码仓库路径").foregroundStyle(.secondary)
                    HStack(spacing: 8) {
                        TextField("/path/to/your-project", text: $vm.targetRepoPath)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(.callout, design: .monospaced))
                        Button("选择仓库…") {
                            if let picked = vm.pickDirectory(title: "选择要接入 CoCo 的代码仓库", initialPath: vm.codesktopDir) {
                                vm.targetRepoPath = picked
                                if vm.projectSlug.isEmpty {
                                    vm.projectSlug = (picked as NSString).lastPathComponent
                                }
                            }
                        }
                    }
                }
                GridRow {
                    Text("项目 Slug").foregroundStyle(.secondary)
                    TextField("例如 my-first-app", text: $vm.projectSlug)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(.callout, design: .monospaced))
                        .frame(maxWidth: 320)
                }
                GridRow {
                    Text("隐私等级").foregroundStyle(.secondary)
                    Picker("", selection: $vm.privacyTier) {
                        Text("cloud-ok（云同步主 Vault）").tag("cloud-ok")
                        Text("LOCAL_ONLY（本地隐私 Vault）").tag("LOCAL_ONLY")
                    }
                    .labelsHidden()
                    .pickerStyle(.segmented)
                    .frame(maxWidth: 380)
                }
                GridRow {
                    Text("目标宿主").foregroundStyle(.secondary)
                    Picker("", selection: $vm.targetHost) {
                        Text("全部（Codex + AGY）").tag("all")
                        Text("仅 Codex").tag("codex")
                        Text("仅 AGY").tag("agy")
                    }
                    .labelsHidden()
                    .pickerStyle(.segmented)
                    .frame(maxWidth: 340)
                }
            }

            HStack(spacing: 8) {
                Button("1. 初始化 Vault") { vm.initVaultForProject() }.disabled(vm.busy)
                Button("2. 挂载并同步 .coco-context") { vm.attachProjectRepo() }.disabled(vm.busy)
                Button("3. 安装宿主适配器") { vm.installProjectAdapters() }.disabled(vm.busy)
                Button("4. 体检验证") { vm.runProjectAdapterDoctor() }
                    .buttonStyle(.borderedProminent)
                    .disabled(vm.busy)
            }
            .padding(.top, 4)
        }

        SectionCard(
            title: "首次试用提示词（可直接复制到 Codex CLI / Codex Desktop / AGY CLI）",
            subtitle: "启动会话后发送此提示词，验证 Agent 自动发现并读取项目知识库与 WorKernel 环境。"
        ) {
            Text(vm.firstTrialPrompt)
                .font(.system(.caption, design: .monospaced))
                .textSelection(.enabled)
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color(nsColor: .textBackgroundColor))
                .clipShape(RoundedRectangle(cornerRadius: 6))

            Button("复制首次试用提示词") {
                vm.copyToPasteboard(vm.firstTrialPrompt, confirmation: "已复制首次试用提示词。")
            }
        }

        SectionCard(title: "执行输出日志", subtitle: nil) {
            ScrollView {
                Text(vm.onboardingLog.isEmpty ? "尚未执行操作。" : vm.onboardingLog)
                    .font(.system(.caption, design: .monospaced))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(6)
            }
            .frame(minHeight: 110, maxHeight: 180)
            .background(Color(nsColor: .textBackgroundColor))
            .clipShape(RoundedRectangle(cornerRadius: 6))
        }
    }
}

// MARK: - App Entrypoint

final class CoCoSetupDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApplication.shared.setActivationPolicy(.regular)
        NSApplication.shared.activate(ignoringOtherApps: true)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }
}

@main
struct CoCoSetupApp: App {
    @NSApplicationDelegateAdaptor(CoCoSetupDelegate.self) var appDelegate
    @StateObject private var vm = SetupViewModel(options: LaunchOptions.parse())

    var body: some Scene {
        WindowGroup("CoCo Setup") {
            CoCoSetupRootView(vm: vm)
        }
        .defaultSize(width: 920, height: 680)
        .commands {
            CommandGroup(replacing: .newItem) {}
        }
    }
}

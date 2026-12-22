import CryptoKit
import Foundation
import LocalAuthentication
import Security

func unattendedContext() -> LAContext {
    let context = LAContext()
    context.interactionNotAllowed = true
    context.touchIDAuthenticationAllowableReuseDuration = 0
    return context
}

func errorDetails(_ error: CFError?) -> [String: Any] {
    guard let error else { return ["osstatus": 0] }
    let ns = error as Error as NSError
    return ["osstatus": ns.domain == NSOSStatusErrorDomain ? ns.code as Any : NSNull(),
            "domain": ns.domain, "code": ns.code]
}

func interactionDenied(_ details: [String: Any]) -> Bool {
    let domain = details["domain"] as? String
    let code = details["code"] as? Int
    return (domain == NSOSStatusErrorDomain && code == Int(errSecInteractionNotAllowed))
        || (domain == LAErrorDomain && code == LAError.Code.notInteractive.rawValue)
}

func probeKey(secureEnclave: Bool) -> [String: Any] {
    let context = unattendedContext()
    defer { context.invalidate() }
    let tag = Data("com.coco.workernel.m0probe.\(UUID().uuidString)".utf8)
    var error: Unmanaged<CFError>?
    let flags: SecAccessControlCreateFlags = secureEnclave ? [.privateKeyUsage, .userPresence] : [.userPresence]
    guard let control = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
                                                        flags, &error) else {
        return ["status": "fail", "stage": "access_control", "create": errorDetails(error?.takeRetainedValue())]
    }
    // Data-protection Keychain operations use the explicitly non-interactive context.
    let query: [String: Any] = [
        kSecClass as String: kSecClassKey,
        kSecAttrKeyClass as String: kSecAttrKeyClassPrivate,
        kSecAttrApplicationTag as String: tag,
        kSecUseDataProtectionKeychain as String: true,
        kSecUseAuthenticationContext as String: context
    ]
    var attributes: [String: Any] = [
        kSecAttrKeyType as String: kSecAttrKeyTypeECSECPrimeRandom,
        kSecAttrKeySizeInBits as String: 256,
        kSecUseDataProtectionKeychain as String: true,
        kSecUseAuthenticationContext as String: context,
        kSecPrivateKeyAttrs as String: [
            kSecAttrIsPermanent as String: true,
            kSecAttrApplicationTag as String: tag,
            kSecAttrIsExtractable as String: false,
            kSecAttrAccessControl as String: control
        ]
    ]
    if secureEnclave {
        attributes[kSecAttrTokenID as String] = kSecAttrTokenIDSecureEnclave
    }
    var result: [String: Any] = ["status": "unavailable", "created": false]
    do {
        defer {
            let status = SecItemDelete(query as CFDictionary)
            result["cleanup_osstatus"] = Int(status)
            if result["created"] as? Bool == true && status != errSecSuccess {
                result["status"] = "cleanup_failed"
            }
        }
        let created = SecKeyCreateRandomKey(attributes as CFDictionary, &error)
        result["create"] = errorDetails(error?.takeRetainedValue())
        result["created"] = created != nil
        if created != nil {
            // Retrieve a key reference bound to the non-interactive context before signing.
            var lookup = query
            lookup[kSecReturnRef as String] = true
            var item: CFTypeRef?
            let lookupStatus = SecItemCopyMatching(lookup as CFDictionary, &item)
            result["lookup_osstatus"] = Int(lookupStatus)
            result["unattended_denied"] = false
            if lookupStatus == errSecSuccess, let item {
                let key = item as! SecKey
                var signError: Unmanaged<CFError>?
                let signature = SecKeyCreateSignature(key, .ecdsaSignatureMessageX962SHA256,
                                                      Data("unattended signing probe".utf8) as CFData, &signError)
                let details = errorDetails(signError?.takeRetainedValue())
                let denied = signature == nil && interactionDenied(details)
                var exportError: Unmanaged<CFError>?
                let exportable = SecKeyCopyExternalRepresentation(key, &exportError) != nil
                result["export"] = errorDetails(exportError?.takeRetainedValue())
                result["non_exportable"] = !exportable
                result["sign"] = details
                result["signature_created"] = signature != nil
                result["unattended_denied"] = denied
                result["status"] = denied && !exportable ? "pass" : "fail"
            } else {
                result["status"] = "fail"
            }
        } else {
            result["unattended_denied"] = false
        }
    }
    return result
}

func cryptoPipeline() throws -> [String: Any] {
    // Canonical fixture in lexical key order with fixed synthetic identifiers.
    let jcs = #"{"action":"candidate.verify","candidate_oid":"0123456789abcdef0123456789abcdef01234567","project_slug":"probe","public_evidence_sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"}"#
    let canonical = Data(jcs.utf8)
    let digest = SHA256.hash(data: canonical)
    let key = P256.Signing.PrivateKey()
    let signature = try key.signature(for: digest)
    let pem = key.publicKey.pemRepresentation
    let offline = try P256.Signing.PublicKey(pemRepresentation: pem)
    let decodedSignature = try P256.Signing.ECDSASignature(derRepresentation: signature.derRepresentation)
    var tampered = canonical
    tampered[0] ^= 1
    let verified = offline.isValidSignature(decodedSignature, for: digest)
    let tamperRejected = !offline.isValidSignature(decodedSignature, for: SHA256.hash(data: tampered))
    return ["status": verified && tamperRejected ? "pass" : "fail", "jcs": jcs,
            "digest_sha256": digest.map { String(format: "%02x", $0) }.joined(),
            "signature_der_base64": signature.derRepresentation.base64EncodedString(),
            "public_key_spki_pem": pem, "verified": verified, "tamper_rejected": tamperRejected]
}

func probeLocalAuthenticationUnattended() -> [String: Any] {
    let context = unattendedContext()
    defer { context.invalidate() }
    var canEvalError: NSError?
    let canEval = context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &canEvalError)
    let semaphore = DispatchSemaphore(value: 0)
    var evaluated = false
    var evalErrorDetails: [String: Any] = ["code": 0, "domain": ""]
    context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: "WorKernel M0 unattended fail-closed probe") { success, err in
        evaluated = success
        if let ns = err as NSError? {
            evalErrorDetails = ["domain": ns.domain, "code": ns.code]
        }
        semaphore.signal()
    }
    let waited = semaphore.wait(timeout: .now() + 5.0)
    let timedOut = waited == .timedOut
    let denied = !timedOut && !evaluated && interactionDenied(evalErrorDetails)
    return [
        "status": denied ? "pass" : (evaluated || timedOut ? "fail" : "unavailable"),
        "can_evaluate_device_owner_auth": canEval,
        "can_evaluate_error": canEvalError.map { ["domain": $0.domain, "code": $0.code] } ?? NSNull(),
        "interaction_not_allowed": true,
        "reuse_duration_seconds": 0,
        "timed_out": timedOut,
        "evaluated": evaluated,
        "unattended_denied": denied,
        "error": evalErrorDetails
    ]
}

func verifyHumanPresence(reason: String) throws -> Bool {
    let context = LAContext()
    context.interactionNotAllowed = false
    context.touchIDAuthenticationAllowableReuseDuration = 0
    defer { context.invalidate() }
    let semaphore = DispatchSemaphore(value: 0)
    var authenticated = false
    var details: [String: Any] = [:]
    context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { success, error in
        authenticated = success
        if let error = error as NSError? {
            details = ["domain": error.domain, "code": error.code]
        }
        semaphore.signal()
    }
    semaphore.wait()
    var output: [String: Any] = ["authenticated": authenticated,
        "policy": "deviceOwnerAuthentication", "reuse_duration_seconds": 0]
    if !authenticated { output["error"] = details }
    let json = try JSONSerialization.data(withJSONObject: output, options: [.sortedKeys])
    print(String(decoding: json, as: UTF8.self))
    return authenticated
}

if CommandLine.arguments.count == 3 && CommandLine.arguments[1] == "verify-human-presence" {
    do {
        exit(try verifyHumanPresence(reason: CommandLine.arguments[2]) ? 0 : 1)
    } catch {
        print("{\"authenticated\":false,\"error\":\"serialization_failed\"}")
        exit(1)
    }
}

if CommandLine.arguments.dropFirst() != ["probe-enclave"] {
    fputs("usage: enclave_bridge probe-enclave\n", stderr)
    exit(2)
}
do {
    let output: [String: Any] = ["secure_enclave": probeKey(secureEnclave: true), "keychain": probeKey(secureEnclave: false),
                                 "local_authentication_unattended": probeLocalAuthenticationUnattended(),
                                 "crypto_pipeline": try cryptoPipeline()]
    let json = try JSONSerialization.data(withJSONObject: output, options: [.sortedKeys])
    print(String(decoding: json, as: UTF8.self))
} catch {
    fputs("probe-enclave: \(error)\n", stderr)
    exit(1)
}

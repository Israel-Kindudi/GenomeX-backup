# Windows code signing

Windows release builds require a trusted code-signing certificate. The build is
configured to fail rather than emit an unsigned installer.

## Provisioning

Obtain a publicly trusted Authenticode code-signing certificate for the
publisher's verified legal entity (`Vortech Markets`), or use an approved
managed signing service. Confirm the exact registered name with the certificate
authority before issuance.
Keep the certificate private key outside the source tree and provide signing
credentials to the build only through a protected CI secret store or a
restricted local environment:

- `CSC_LINK`: secure path or supported encoded value for the certificate.
- `CSC_KEY_PASSWORD`: certificate password, when required.

Never commit a certificate, password, or signing secret to the repository or
paste it into a command that will be saved in shell history. Do not use a
self-signed certificate for public distribution; it does not establish a
trusted publisher identity.

## Build and verify

Run `npm run dist:win` after the signing credentials have been provisioned.
Electron Builder's `forceCodeSigning` setting blocks the build if signing
cannot be completed.

Before distributing the installer, verify its Authenticode signature and
publisher identity:

```powershell
Get-AuthenticodeSignature .\release-genx-v108\Genx-1.0.8.exe |
  Format-List Status, StatusMessage, SignerCertificate, TimeStamperCertificate
```

Only distribute the installer when the signature status is `Valid`, the signer
matches the verified publisher, and a trusted timestamp is present. A valid
signature identifies the publisher and protects file integrity; it does not
guarantee that SmartScreen reputation warnings disappear immediately.

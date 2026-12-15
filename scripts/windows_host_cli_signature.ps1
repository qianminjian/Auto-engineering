param([Parameter(Mandatory=$true)][string]$Target)

$ErrorActionPreference = 'Stop'
$signature = Get-AuthenticodeSignature -LiteralPath $Target
$digest = Get-FileHash -LiteralPath $Target -Algorithm SHA256
$publisher = ''
$subject = ''
$thumbprint = ''
if ($null -ne $signature.SignerCertificate) {
    $publisher = $signature.SignerCertificate.GetNameInfo(
        [System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName,
        $false
    )
    $subject = $signature.SignerCertificate.Subject
    $thumbprint = $signature.SignerCertificate.Thumbprint
}
[pscustomobject]@{
    status = [string]$signature.Status
    publisher = $publisher
    subject = $subject
    thumbprint = $thumbprint
    sha256 = $digest.Hash
} | ConvertTo-Json -Compress

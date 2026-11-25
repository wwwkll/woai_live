$ErrorActionPreference = 'Stop'

function Get-Path {
    param([string[]]$Parts)
    $p = 'C:\woai_live'
    foreach ($x in $Parts) { $p = Join-Path $p $x }
    return $p
}

$dirParts = @('doc', ([char]0x7248 + [char]0x672C), 'v1.6', ([char]0x63D0 + [char]0x793A + [char]0x8BCD), ([char]0x5BFC + [char]0x6F14))
$docDir = Get-Path $dirParts

$createName = ([char]0x5267 + [char]0x672C + [char]0x8F6C + [char]0x5BFC + [char]0x6F14 + [char]0x8BBE + [char]0x8BA1) + '.md'
$reviewName = ([char]0x5BFC + [char]0x6F14 + [char]0x8BBE + [char]0x8BA1 + [char]0x89C4 + [char]0x5219 + [char]0x5BA1 + [char]0x6838) + '.md'
$suggName = ([char]0x5BFC + [char]0x6F14 + [char]0x63D0 + [char]0x5347 + [char]0x5EFA + [char]0x8BAE + [char]0x5BA1 + [char]0x6838) + '.md'

$createPath = Join-Path $docDir $createName
$reviewPath = Join-Path $docDir $reviewName
$suggPath = Join-Path $docDir $suggName

$sects = @{}
$inFence = $false
foreach ($line in (Get-Content -LiteralPath $createPath -Encoding UTF8)) {
    if ($line -match '^\s*(`{3})') { $inFence = -not $inFence; continue }
    if ($inFence) { continue }
    if ($line -match '^#{2,4} ([0-9]+(?:\.[0-9]+)*)\s') {
        $sects[$Matches[1]] = $true
    }
}
Write-Output ('create doc sections: ' + $sects.Count)
Write-Output ('sections: ' + (($sects.Keys | Sort-Object) -join ' '))

$clauseMark = ([char]0x521B) + ([char]0x4F5C) + ([char]0x6761) + ([char]0x6B3E) + ([char]0xFF1A)
$sep = [char]0x3001

foreach ($path in @($reviewPath, $suggPath)) {
    Write-Output ('=== ' + [System.IO.Path]::GetFileName($path) + ' ===')
    $bad = @()
    $idx = 0
    foreach ($line in (Get-Content -LiteralPath $path -Encoding UTF8)) {
        $idx++
        if (-not $line.StartsWith($clauseMark)) { continue }
        foreach ($n in $line.Substring($clauseMark.Length).Split($sep)) {
            $t = $n.Trim()
            if ($t -match '^[0-9]+(\.[0-9]+)*$' -and -not $sects.ContainsKey($t)) {
                $bad += ('line ' + $idx + ' -> ' + $t)
            }
        }
    }
    if ($bad.Count -eq 0) { Write-Output 'all clause refs valid' } else { $bad | ForEach-Object { Write-Output $_ } }
}

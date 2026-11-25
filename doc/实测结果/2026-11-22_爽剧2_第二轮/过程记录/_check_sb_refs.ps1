$ErrorActionPreference = 'Stop'
function P { param([string[]]$Parts)
    $p = 'C:\woai_live'
    foreach ($x in $Parts) { $p = Join-Path $p $x }
    return $p
}
$d = 'doc'
$bn = (@([char]0x7248 + [char]0x672C), 'v1.6', ([char]0x63D0 + [char]0x793A + [char]0x8BCD), ([char]0x5206 + [char]0x955C))
$createPath = P (@($d) + $bn + @(([char]0x5BFC + [char]0x6F14 + [char]0x8BBE + [char]0x8BA1 + [char]0x8F6C + [char]0x5206 + [char]0x955C) + '.md'))
$reviewPath = P (@($d) + $bn + @(([char]0x5206 + [char]0x955C + [char]0x7A3F + [char]0x6700 + [char]0x540E + [char]0x68C0 + [char]0x67E5) + '.md'))
$sects = @{}
$inFence = $false
foreach ($line in (Get-Content -LiteralPath $createPath -Encoding UTF8)) {
    if ($line -match '^\s*(`{3})') { $inFence = -not $inFence; continue }
    if ($inFence) { continue }
    if ($line -match '^#{2,4} ([0-9]+(?:\.[0-9]+)*)\s') { $sects[$Matches[1]] = $true }
}
Write-Output ('storyboard create sections: ' + (($sects.Keys | Sort-Object) -join ' '))
$mark = ([char]0x521B + [char]0x4F5C)
$bad = @(); $idx = 0
foreach ($line in (Get-Content -LiteralPath $reviewPath -Encoding UTF8)) {
    $idx++
    foreach ($m in [regex]::Matches($line, '(?<=' + $mark + ')([0-9]+(?:\.[0-9]+)*(?:[—\-][0-9]+(?:\.[0-9]+)*)?)')) {
        foreach ($seg in ($m.Value -split [char]0x2014)) {
            $t = $seg.Trim()
            if ($t -match '^[0-9]+(\.[0-9]+)*$' -and -not $sects.ContainsKey($t)) { $bad += ('line ' + $idx + ' -> ' + $t) }
        }
    }
}
if ($bad.Count -eq 0) { Write-Output 'storyboard review refs: all valid' } else { $bad | ForEach-Object { Write-Output $_ } }

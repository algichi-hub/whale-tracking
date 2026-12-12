param([switch]$Pilot,[switch]$ApproveRanking,[int]$EstimatedCredits=0,[string]$RankingFile,[switch]$Run)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $python = Join-Path (Get-Location) '.venv/Scripts/python.exe'
    if (!(Test-Path $python)) { throw 'Virtual environment missing' }
    if (!$Run) { & $python -m unittest discover -s tests -v; if ($LASTEXITCODE) { throw 'Tests failed' }; return }
    $arguments = @('-m','whale_tracking.snapshot','--allow-network')
    if ($Pilot) { $arguments += '--pilot' }
    if ($ApproveRanking) { $arguments += @('--approve-ranking','--estimated-credits',"$EstimatedCredits") }
    if ($RankingFile) { $arguments += @('--ranking-file',$RankingFile) }
    & $python @arguments
    if ($LASTEXITCODE) { throw 'Snapshot failed' }
} finally { Pop-Location }

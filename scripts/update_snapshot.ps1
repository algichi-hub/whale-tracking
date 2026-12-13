param([switch]$FullRiskBatch,[ValidateRange(1,86400)][int]$FullRiskMaxAge=3600,[switch]$FullPortfolioBatch,[ValidateRange(1,86400)][int]$FullPortfolioMaxAge=3600,[switch]$FullPnlBatch,[switch]$FullTradesBatch,[switch]$FullAllowTradeSplit,[switch]$FullEquityBatch,[switch]$FullRecoverEquity,[string[]]$FullRecoveryWallets,[ValidateRange(1,50)][int]$FullRecoveryBatchSize=1,[int]$FullRecoveryCap=0,[int]$FullDatasetCap=0,[switch]$FullPilotValidation,[switch]$FullVerbosePlan,[switch]$FullDiagnose,[string[]]$FullDatasets,[ValidateRange(1,90)][int]$FullDepth=88,[ValidateRange(1,90)][int]$FullSegment=90,[switch]$FullEnrichment,[switch]$FullDifferential,[switch]$ApproveFullEnrichment,[switch]$FullQuote,[int]$FullSnapshotId=0,[int]$FullMonthlyCap=0,[int]$FullMaxPages=5,[switch]$AV2,[switch]$AV2AssignAliases,[switch]$Consolidation,[switch]$ThreeContracts,[switch]$ApproveThreeContracts,[ValidateSet('all','l1_updateLeverage','l1_updateIsolatedMargin','account_portfolio')][string]$LeverageContractDataset='all',[switch]$FourContracts,[switch]$ApproveFourContracts,[ValidateSet('all','official_cts','market_catalog','risk','completed_trades')][string]$ContractDataset='all',[switch]$QuoteEnrichment,[switch]$QuoteOffline,[int]$QuoteBudget=466,[switch]$DisciplinePilot,[ValidateSet('open_orders','order_history','risk')][string]$DisciplineDataset='open_orders',[string]$DisciplineEvidenceFile,[switch]$ImportDisciplineEvidence,[switch]$CtsPilot,[string]$CtsScoreFile,[switch]$ImportCtsScore,[switch]$CatalogPilot,[string]$CatalogMappingFile,[switch]$ImportCatalogMapping,[switch]$LeveragePilot,[switch]$ApproveLeverage,[int]$LeverageCreditsPerPage=0,[int]$LeverageMaxRequests=1,[ValidateSet('updateLeverage','updateIsolatedMargin','portfolio')][string]$LeverageDataset='updateLeverage',[switch]$PnlPilot,[switch]$ApprovePnl,[int]$PnlCreditsPerPage=0,[int]$PnlMaxRequests=1,[switch]$TradesPilot,[switch]$ApproveTrades,[int]$TradesCreditsPerPage=0,[int]$TradesMaxRequests=1,[switch]$EquityPilot,[switch]$ApproveEquity,[int]$EquityCreditsPerPage=0,[int]$EquityMaxRequests=1,[switch]$PlanEnrichment,[int]$MaxRequests=60,[switch]$Pilot,[switch]$ApproveRanking,[int]$EstimatedCredits=0,[string]$RankingFile,[switch]$Run,[int]$MaxOrders7D,[int]$MaxOrders30D,[int]$MaxOrders60D,[int]$MaxOrders90D,[int]$MinOrders90D)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $python = Join-Path (Get-Location) '.venv/Scripts/python.exe'
    if (!(Test-Path $python)) { throw 'Virtual environment missing' }
    if (($FullRecoverEquity -or $FullEquityBatch) -and !$FullEnrichment) { throw "FullRecoverEquity requires FullEnrichment" }
    if ($FullTradesBatch -and (!$FullEnrichment -or $FullSnapshotId -le 0 -or $FullEquityBatch -or $FullRecoverEquity -or $FullPilotValidation -or $FullDiagnose)) { throw 'Trades batch requires separate FullEnrichment mode and snapshot' }
    if ($FullPnlBatch -and (!$FullEnrichment -or $FullSnapshotId -le 0 -or $FullTradesBatch -or $FullEquityBatch -or $FullRecoverEquity -or $FullPilotValidation -or $FullDiagnose)) { throw 'PnL batch requires separate FullEnrichment mode and snapshot' }
    if ($FullPortfolioBatch -and (!$FullEnrichment -or $FullSnapshotId -le 0 -or $FullPnlBatch -or $FullTradesBatch -or $FullEquityBatch -or $FullRecoverEquity -or $FullPilotValidation -or $FullDiagnose)) { throw 'Portfolio batch requires separate FullEnrichment mode and snapshot' }
    if ($FullRiskBatch -and (!$FullEnrichment -or $FullSnapshotId -le 0 -or $FullPortfolioBatch -or $FullPnlBatch -or $FullTradesBatch -or $FullEquityBatch -or $FullRecoverEquity -or $FullPilotValidation -or $FullDiagnose)) { throw 'Risk batch requires separate FullEnrichment mode and snapshot' }
    if ($AV2) {
        if ($FullSnapshotId -le 0 -or $FullEnrichment -or $ApproveFullEnrichment -or $FullQuote) { throw 'AV2 requires explicit manifest and separate offline mode' }
        $av2Args = @('-m','whale_tracking.av2','--manifest-id',"$FullSnapshotId")
        if ($AV2AssignAliases) { $av2Args += '--assign-aliases' }
        & $python @av2Args
        if ($LASTEXITCODE) { throw 'AV2 validation failed' }
        return
    }
    if ($FullDifferential) {
        if (!$FullEnrichment -or $FullSnapshotId -le 0) { throw 'FullDifferential requires FullEnrichment and explicit manifest ID in FullSnapshotId' }
        if ($FullRiskBatch -or $FullPortfolioBatch -or $FullPnlBatch -or $FullTradesBatch -or $FullEquityBatch -or $FullRecoverEquity -or $FullPilotValidation -or $FullDiagnose -or $Pilot -or $ApproveRanking -or $RankingFile) { throw 'Use FullDatasets to select the differential dataset; do not combine acquisition modes' }
        if ($FullDatasets.Count -gt 1) { throw 'One differential dataset per invocation' }
        if (($FullQuote -or $ApproveFullEnrichment) -and $FullDatasets.Count -ne 1) { throw 'Select exactly one differential dataset' }
        if ($FullQuote -and $ApproveFullEnrichment) { throw 'Quote and acquisition must be separate' }
        if ($PSBoundParameters.ContainsKey('FullDepth') -or $PSBoundParameters.ContainsKey('FullSegment')) { throw 'Differential history is pinned by the manifest' }
        $dArgs = @('-m','whale_tracking.differential_enrichment','--manifest-id',"$FullSnapshotId",'--batch-size',"$FullRecoveryBatchSize",'--max-pages',"$FullMaxPages")
        if ($FullDatasets.Count -eq 1) { $dArgs += @('--dataset',$FullDatasets[0]) }
        if ($FullRecoveryWallets) { $dArgs += @('--wallets') + $FullRecoveryWallets }
        if ($FullAllowTradeSplit) { $dArgs += '--allow-trade-split' }
        if ($FullQuote) { $dArgs += '--quote' }
        if ($ApproveFullEnrichment) {
            if ($FullMonthlyCap -le 0 -or $FullDatasetCap -le 0 -or $FullRecoveryCap -le 0) { throw 'Explicit monthly, dataset and batch ceilings required' }
            $dArgs += @('--execute','--monthly-cap',"$FullMonthlyCap",'--dataset-cap',"$FullDatasetCap",'--batch-cap',"$FullRecoveryCap")
        }
        & $python @dArgs
        if ($LASTEXITCODE) { throw 'Differential FullEnrichment failed' }
        return
    }
    if ($FullEnrichment) {
        if ($FullEquityBatch -and ($FullRecoverEquity -or $FullPilotValidation -or $FullDiagnose -or $FullSnapshotId -le 0)) { throw "Equity batch requires existing snapshot and separate mode" }
        if (($FullRecoverEquity -or $FullEquityBatch) -and ($FullSnapshotId -le 0 -or $FullDiagnose -or $FullPilotValidation)) { throw "Recovery requires existing snapshot and separate mode" }
        if (($FullRecoverEquity -or $FullEquityBatch) -and $ApproveFullEnrichment -and ($FullRecoveryCap -le 0 -or $FullDatasetCap -le 0)) { throw "Explicit recovery and dataset ceilings required" }
        if ($FullPilotValidation -and (!$ApproveFullEnrichment -or $FullSnapshotId -le 0)) { throw 'FullPilotValidation requires explicit execution approval and snapshot ID' }
        if ($FullDiagnose -and ($ApproveFullEnrichment -or $FullSnapshotId -le 0)) { throw "FullDiagnose requires existing snapshot and no execution approval" }
        if ($Pilot -or $ApproveRanking -or $RankingFile) { throw 'FullEnrichment uses strict Top100 and existing ranking' }
        if ($ApproveFullEnrichment -and ($FullSnapshotId -le 0 -or $FullMonthlyCap -le 0)) { throw 'Explicit FullSnapshotId and FullMonthlyCap required' }
        if ($FullSnapshotId -le 0) {
            $strictArgs = @('-m','whale_tracking.snapshot','--allow-network','--strict-prefilter')
            foreach ($pair in @(@("MaxOrders7D","--max-orders-7d"),@("MaxOrders30D","--max-orders-30d"),@("MaxOrders60D","--max-orders-60d"),@("MaxOrders90D","--max-orders-90d"),@("MinOrders90D","--min-orders-90d"))) {
                if ($PSBoundParameters.ContainsKey($pair[0])) { $strictArgs += @($pair[1],[string]$PSBoundParameters[$pair[0]]) }
            }
            & $python @strictArgs
            if ($LASTEXITCODE) { throw 'Strict Top100 snapshot failed' }
        }
        $fullArgs = @('-m','whale_tracking.full_enrichment','--max-pages',"$FullMaxPages")
        if ($FullSnapshotId -gt 0) { $fullArgs += @('--snapshot-id',"$FullSnapshotId") }
        if ($FullRecoverEquity -or $FullEquityBatch -or ($FullDatasets.Count -eq 1 -and $FullDatasets[0] -eq "equity_history" -and !$FullPilotValidation -and !$FullDiagnose)) {
            if ($FullRecoverEquity) { $fullArgs += "--recover-equity" }
            if ($FullEquityBatch) { $fullArgs += "--equity-batch" }
            $fullArgs += @('--recovery-batch-size',"$FullRecoveryBatchSize",'--recovery-cap',"$FullRecoveryCap",'--dataset-cap',"$FullDatasetCap")
            if ($FullRecoveryWallets) { $fullArgs += @('--recovery-wallets') + $FullRecoveryWallets }
        }
        if ($FullRiskBatch) {
            $fullArgs += @('--risk-batch','--risk-max-age',"$FullRiskMaxAge",'--recovery-batch-size',"$FullRecoveryBatchSize",'--recovery-cap',"$FullRecoveryCap",'--dataset-cap',"$FullDatasetCap")
            if ($FullRecoveryWallets) { $fullArgs += @('--recovery-wallets') + $FullRecoveryWallets }
        }
        if ($FullPortfolioBatch) {
            $fullArgs += @('--portfolio-batch','--portfolio-max-age',"$FullPortfolioMaxAge",'--recovery-batch-size',"$FullRecoveryBatchSize",'--recovery-cap',"$FullRecoveryCap",'--dataset-cap',"$FullDatasetCap")
            if ($FullRecoveryWallets) { $fullArgs += @('--recovery-wallets') + $FullRecoveryWallets }
        }
        if ($FullPnlBatch) {
            $fullArgs += @('--pnl-batch','--recovery-batch-size',"$FullRecoveryBatchSize",'--recovery-cap',"$FullRecoveryCap",'--dataset-cap',"$FullDatasetCap")
            if ($FullRecoveryWallets) { $fullArgs += @('--recovery-wallets') + $FullRecoveryWallets }
        }
        if ($FullTradesBatch) {
            $fullArgs += @('--trades-batch','--recovery-batch-size',"$FullRecoveryBatchSize",'--recovery-cap',"$FullRecoveryCap",'--dataset-cap',"$FullDatasetCap")
            if ($FullRecoveryWallets) { $fullArgs += @('--recovery-wallets') + $FullRecoveryWallets }
            if ($FullAllowTradeSplit) { $fullArgs += '--allow-trade-split' }
        }
        if ($FullQuote) { $fullArgs += '--quote' }
        if ($FullDiagnose) { $fullArgs += '--diagnose' }
        if ($FullPilotValidation) { $fullArgs += '--pilot-validation' }
        if ($FullVerbosePlan) { $fullArgs += '--verbose-plan' }
        $fullArgs += @('--depth',"$FullDepth",'--segment',"$FullSegment")
        if ($FullDatasets) { $fullArgs += @('--datasets') + $FullDatasets }
        if ($ApproveFullEnrichment) { $fullArgs += @('--execute','--monthly-cap',"$FullMonthlyCap") }
        & $python @fullArgs
        if ($LASTEXITCODE) { throw 'Full enrichment failed' }
        return
    }
    if ($ApproveFullEnrichment -or $FullQuote -or $FullDiagnose -or $FullPilotValidation -or $FullVerbosePlan) { throw 'FullEnrichment required' }
    if ($Consolidation) {
        & $python -m whale_tracking.consolidation
        if ($LASTEXITCODE) { throw 'Consolidation report failed' }
        return
    }
    if ($ThreeContracts) {
        $threeArgs = @('-m','whale_tracking.three_contracts','--dataset',$LeverageContractDataset)
        if ($ApproveThreeContracts) { $threeArgs += '--execute' }
        & $python @threeArgs
        if ($LASTEXITCODE) { throw 'Three contract pilots failed' }
        return
    }
    if ($ApproveThreeContracts) { throw 'ApproveThreeContracts requires ThreeContracts' }
    if ($FourContracts) {
        $contractArgs = @('-m','whale_tracking.four_contracts','--dataset',$ContractDataset)
        if ($ApproveFourContracts) { $contractArgs += '--execute' }
        & $python @contractArgs
        if ($LASTEXITCODE) { throw 'Four contract pilots failed' }
        return
    }
    if ($ApproveFourContracts) { throw 'ApproveFourContracts requires FourContracts' }
    if ($QuoteEnrichment) {
        $quoteArgs = @('-m','whale_tracking.global_quotes','--budget',"$QuoteBudget")
        if (!$QuoteOffline) { $quoteArgs += '--quote' }
        & $python @quoteArgs
        if ($LASTEXITCODE) { throw 'Quote enrichment failed' }
        return
    }
    if ($QuoteOffline) { throw 'QuoteOffline requires QuoteEnrichment' }
    if ($DisciplinePilot) {
        $disciplineArgs = @('-m','whale_tracking.discipline_pilot','--dataset',$DisciplineDataset)
        if ($DisciplineEvidenceFile) { $disciplineArgs += @('--evidence-file',$DisciplineEvidenceFile) }
        if ($ImportDisciplineEvidence) { $disciplineArgs += '--import-evidence' }
        & $python @disciplineArgs
        if ($LASTEXITCODE) { throw 'Discipline pilot failed' }
        return
    }
    if ($ImportDisciplineEvidence) { throw 'ImportDisciplineEvidence requires DisciplinePilot' }
    if ($CtsPilot) {
        $ctsArgs = @('-m','whale_tracking.hyperdash_cts_pilot')
        if ($CtsScoreFile) { $ctsArgs += @('--score-file',$CtsScoreFile) }
        if ($ImportCtsScore) { $ctsArgs += '--import-score' }
        & $python @ctsArgs
        if ($LASTEXITCODE) { throw 'CTS pilot failed' }
        return
    }
    if ($ImportCtsScore) { throw 'ImportCtsScore requires CtsPilot' }
    if ($CatalogPilot) {
        $catalogArgs = @('-m','whale_tracking.market_catalog_pilot')
        if ($CatalogMappingFile) { $catalogArgs += @('--mapping-file',$CatalogMappingFile) }
        if ($ImportCatalogMapping) { $catalogArgs += '--import-mapping' }
        & $python @catalogArgs
        if ($LASTEXITCODE) { throw 'Catalog pilot failed' }
        return
    }
    if ($ImportCatalogMapping) { throw 'ImportCatalogMapping requires CatalogPilot' }
    if ($LeveragePilot) {
        $levArgs = @('-m','whale_tracking.hyperdash_leverage_pilot','--max-requests',"$LeverageMaxRequests",'--dataset',$LeverageDataset)
        if ($ApproveLeverage) { $levArgs += @('--execute','--estimated-credits',"$LeverageCreditsPerPage") }
        & $python @levArgs
        if ($LASTEXITCODE) { throw 'Leverage pilot failed' }
        return
    }
    if ($ApproveLeverage) { throw 'ApproveLeverage requires LeveragePilot' }
    if ($PnlPilot) {
        $pnlArgs = @('-m','whale_tracking.hyperdash_pnl_pilot','--max-requests',"$PnlMaxRequests")
        if ($ApprovePnl) { $pnlArgs += @('--execute','--estimated-credits',"$PnlCreditsPerPage") }
        & $python @pnlArgs
        if ($LASTEXITCODE) { throw 'PnL pilot failed' }
        return
    }
    if ($ApprovePnl) { throw 'ApprovePnl requires PnlPilot' }
    if ($TradesPilot) {
        $tradeArgs = @('-m','whale_tracking.hyperdash_trades_pilot','--max-requests',"$TradesMaxRequests")
        if ($ApproveTrades) { $tradeArgs += @('--execute','--estimated-credits',"$TradesCreditsPerPage") }
        & $python @tradeArgs
        if ($LASTEXITCODE) { throw 'Trades pilot failed' }
        return
    }
    if ($ApproveTrades) { throw 'ApproveTrades requires TradesPilot' }
    if ($EquityPilot) {
        $equityArgs = @('-m','whale_tracking.hyperdash_equity_pilot','--max-requests',"$EquityMaxRequests")
        if ($ApproveEquity) { $equityArgs += @('--execute','--estimated-credits',"$EquityCreditsPerPage") }
        & $python @equityArgs
        if ($LASTEXITCODE) { throw 'Equity pilot failed' }
        return
    }
    if ($ApproveEquity) { throw 'ApproveEquity requires EquityPilot' }
    if ($PlanEnrichment) { & $python -m whale_tracking.hyperdash_plan --max-requests $MaxRequests; if ($LASTEXITCODE) { throw 'Enrichment plan failed' }; return }
    if (!$Run) { & $python -m unittest discover -s tests -v; if ($LASTEXITCODE) { throw 'Tests failed' }; return }
    $arguments = @('-m','whale_tracking.snapshot','--allow-network')
    if ($Pilot) { $arguments += '--pilot' }
    if ($ApproveRanking) { $arguments += @('--approve-ranking','--estimated-credits',"$EstimatedCredits") }
    if ($RankingFile) { $arguments += @('--ranking-file',$RankingFile) }
    foreach ($pair in @(@("MaxOrders7D","--max-orders-7d"),@("MaxOrders30D","--max-orders-30d"),@("MaxOrders60D","--max-orders-60d"),@("MaxOrders90D","--max-orders-90d"),@("MinOrders90D","--min-orders-90d"))) {
        if ($PSBoundParameters.ContainsKey($pair[0])) { $arguments += @($pair[1], [string]$PSBoundParameters[$pair[0]]) }
    }
    & $python @arguments
    if ($LASTEXITCODE) { throw 'Snapshot failed' }
} finally { Pop-Location }

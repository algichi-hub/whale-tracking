# Differential FullEnrichment

A differential manifest pins the completed combined admission and the original
strict snapshot at an identical historical cutoff. A completed manifest means
membership is frozen, not that data acquisition or KPIs are certified.

Current manifest: **10**, source snapshot 8, screening 2, prefilter 9.
91 eligible wallets: 50 original, 41 newly admitted. Only the new partition
is eligible for differential acquisition. Original coverage checkpoints,
quarantines and live observation timestamps remain in snapshot 8.

Inventory (offline, no Hyperdash requests):

```powershell
.\scripts\update_snapshot.ps1 -FullEnrichment -FullDifferential -FullSnapshotId 10
```

Quote one dataset, selecting up to 50 wallets (41 new in this manifest):

```powershell
.\scripts\update_snapshot.ps1 -FullEnrichment -FullDifferential -FullSnapshotId 10 -FullDatasets pnl_calendar -FullRecoveryBatchSize 50 -FullQuote
```

Use the same command for equity_history, completed_trades, account_portfolio
and risk. The first-wave quote is not a full historical acquisition ceiling.
Never interpret a missing quote as zero cost.

Execution requires explicit -ApproveFullEnrichment and positive
-FullMonthlyCap, -FullDatasetCap and -FullRecoveryCap (batch ceiling).
Monthly and dataset ceilings include previous spending in the month.
Acquire account_portfolio before risk. Re-run the same approved command to
resume retained receipts; automatic resend of unresolved requests is blocked.
Historical depth is pinned at 88 days, calendar at 87 days including a separate
baseline. Rolling-access guards can block old ranges; no automatic date shift.

For direct Python invocation, use
`python -m whale_tracking.differential_enrichment --manifest-id 10 --dataset pnl_calendar --quote --batch-size 50`.
Use `--reprocess` for offline replay of retained new-wallet receipts.
Existing legacy FullEnrichment modes retain their original semantics.

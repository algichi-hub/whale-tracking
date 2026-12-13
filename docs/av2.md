# AV2 consolidation

Apply migrations 017, 018 and 019 in order if not already present. Migration 019 is idempotent and contains the derived views, simulation and alias assignment. No provider requests. Run:

```powershell
.\scripts\update_snapshot.ps1 -AV2 -FullSnapshotId 10
```

Optional -AV2AssignAliases assigns only missing aliases of new members; existing names are preserved. Policy is versioned in whale.av2_policy (SQL migration). Change weights or scenario assumptions through a reviewed migration; direct simulation arguments allow different capital, minimum, costs and stress count. Validation expects the six default scenarios.

Research score is not official CTS. Ranking requires minimum evidence; unscored members remain visible. Equity change/drawdown are raw, not adjusted for transfers. Entry equity is latest prior sample within two hours and at least 100 USD. RPP uses post-fill nominal at execution price; ROP uses observed orders; RMP uses timestamped margin; CMR/POR refer to valid observed orders only, not certified full order history. Portfolio and risk may differ in time or scope; no exact liquidation inference.

Simulation uses observed completed trades, nonoverlapping positions, nominal cap 2x, minimum 10 USD and extra cost 10 bps. Stress removes up to three positive best relative trades. No intratrade liquidation or latency model. Not a portfolio allocation simulation. All coverage and approval flags remain false. Terminal acquisition is not proof of completeness.

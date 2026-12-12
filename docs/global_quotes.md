# Global quote-only validation
Run from the repository root with WHALE_DATABASE_URL and HYPERDASH_API_KEY configured.

```powershell
.\scripts\update_snapshot.ps1
.\scripts\update_snapshot.ps1 -QuoteEnrichment -QuoteOffline
.\scripts\update_snapshot.ps1 -QuoteEnrichment
```

The offline command reads Neon only. The online command sends only GET /v1/quote with X-Max-Credits: 0. No data calls, no database writes, no automatic approval. -QuoteBudget optionally reduces the budget; the database remaining budget is always the upper bound. Output contains candidate route, exact quote parameters, response, status, maximum credits, and an advisory knapsack solution.

Candidate routes are not certified until the actual quote succeeds. A successful quote verifies the route and quoted pricing parameters, not the data schema, full pagination, or actual billing. A failed quote is excluded from optimization. The optimization is for one-page pilot candidates, not complete history; the weights express validation priorities, not investment value. Requote and check actual remaining budget before each future acquisition. A planned or ambiguous ledger request must be resolved before execution. Do not copy candidate routes into production adapters before verifying their response contracts.

No paid acquisition commands are generated or executed by this module. Only the existing fixed equity pilot has an independently confirmed real data contract and durable replay test.

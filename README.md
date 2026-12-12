# App Intel

A repeatable evidence engine for a global consumer app studio. We discover problems people actually experience, challenge them against competitors, and prototype the strongest solo-founder and startup opportunities. Free sources only.

## Current phase: collection

Keep the 12 countries, 50 search terms, 20 results per query and 50 valid written reviews per discovered app/storefront. A smaller set may be accepted only with a clean, nonempty source-reported terminal page, not an inferred short website response, empty payload, HTTP 404, malformed data or rate limit. Storefront is not reviewer residence. Existing discovery checkpoints establish completed searches, not historical result counts for every query.

`research_config.py` defines the scope. `collect.py` performs live collection. `run_shard.py` restores validated snapshots automatically and invokes bounded slices. `verify_collection.py` independently computes coverage from the actual database. `merge.py` combines raw observations, with deduplicated views rather than duplicated tables. The final collection gate fails if any shard or review task is unresolved; a successful shard job means its data was safely collected and audited, not that the market is fully covered.

The PR workflow tests the code, pilots US iOS, then runs the remaining iOS storefronts serially. Android runs independently. Original evidence is never deleted during recovery. Invalid legacy rows remain for provenance but do not count toward the target. Unsupported completion checkpoints are archived and reopened. The latest three available run snapshots, restored cache, and retained run 58 baseline are reconciled; the latest valid snapshot supplies recovery state. No silent restart if no valid prior data exists.

Run locally: `python -m unittest discover -p 'test_*.py'`. For a recovered shard: `python run_shard.py report us ios`. On GitHub the workflow automatically restores artifacts and saves each collection slice. Raw artifact retention remains 14 days; retain a separate copy of verified data outside Actions if needed. Do not publish credentials or reviewer identities. No new paid APIs or subscriptions.

## After collection

Only after the collection gate passes: discover problems using multilingual semantic analysis and source-linked evidence; examine competing solutions and pricing; produce 50 opportunities and a differentiated shortlist of 10; research and prototype the strongest. Review keywords alone do not prove demand or willingness to pay. Do not claim a complete census of a store or commercial viability from reviews.

## Retrieval diagnostic (run 62 follow-up)
The previous full workflow spent nearly 13 hours recovering only 29 additional iOS review-country records and resolved no iOS tasks. PR updates now run a single bounded diagnostic, not 24 collection jobs. It samples 100 unresolved iOS app/storefront pairs across all 12 markets, adds four positive controls, and measures one RSS and one website page where eligible. No paid data, no rate-limit avoidance, no cooldown sleeps, no automatic scaling. A 429 or access denial stops that source for the experiment; previous cooldowns and missing website URLs are respected. The 25-minute budget is for this diagnostic only, not a production request cap. Source candidates require at least ten attempted sample tasks, three apps with genuinely new global review IDs, a 10% observed new-ID yield and no new source block. This is a screening rule, not proof of broad availability. All baseline shards remain unchanged; new valid rows are exported separately as a SQLite delta with source URLs for subsequent verified import. The existing reusable collection workflow remains available in the repository but is not invoked automatically. Strict collection completion remains required before opportunity analysis.

Run 63: 100 sampled unresolved tasks, 65 valid RSS pages, 35 empty, one globally new review from an unresolved app and 37 from controls. Website source deferred until its persisted cooldown. The next PR run tests the 65 advertised second pages using fresh first-page metadata and explicit, repeated matching empty-page evidence. It preserves the previous delta, records links, and reports source-terminal observations separately from actual new IDs. No completion checkpoints are modified and no full-scale collection runs automatically.

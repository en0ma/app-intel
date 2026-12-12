# App Intel

A repeatable evidence engine for a global consumer app studio. We discover problems people actually experience, challenge them against competitors, and prototype the strongest solo-founder and startup opportunities. Free sources only.

## Current phase: collection

Keep the 12 countries, 50 search terms, 20 results per query and 50 valid written reviews per discovered app/storefront. A smaller set may be accepted only with a clean, nonempty source-reported terminal page, not an inferred short website response, empty payload, HTTP 404, malformed data or rate limit. Storefront is not reviewer residence. Existing discovery checkpoints establish completed searches, not historical result counts for every query.

`research_config.py` defines the scope. `collect.py` performs live collection. `run_shard.py` restores validated snapshots automatically and invokes bounded slices. `verify_collection.py` independently computes coverage from the actual database. `merge.py` combines raw observations, with deduplicated views rather than duplicated tables. The final collection gate fails if any shard or review task is unresolved; a successful shard job means its data was safely collected and audited, not that the market is fully covered.

The PR workflow tests the code, pilots US iOS, then runs the remaining iOS storefronts serially. Android runs independently. Original evidence is never deleted during recovery. Invalid legacy rows remain for provenance but do not count toward the target. Unsupported completion checkpoints are archived and reopened. The latest three available run snapshots, restored cache, and retained run 58 baseline are reconciled; the latest valid snapshot supplies recovery state. No silent restart if no valid prior data exists.

Run locally: `python -m unittest discover -p 'test_*.py'`. For a recovered shard: `python run_shard.py report us ios`. On GitHub the workflow automatically restores artifacts and saves each collection slice. Raw artifact retention remains 14 days; retain a separate copy of verified data outside Actions if needed. Do not publish credentials or reviewer identities. No new paid APIs or subscriptions.

## After collection

Only after the collection gate passes: discover problems using multilingual semantic analysis and source-linked evidence; examine competing solutions and pricing; produce 50 opportunities and a differentiated shortlist of 10; research and prototype the strongest. Review keywords alone do not prove demand or willingness to pay. Do not claim a complete census of a store or commercial viability from reviews.

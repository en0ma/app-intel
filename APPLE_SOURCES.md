# Apple review sources and remaining coverage

Run 58 retained the original review records but many public RSS responses were empty, and the undocumented website endpoint returned 404 and 429. A 404 is not exhaustion. A 429 or access denial must not be bypassed using another identity, and persisted limits now prevent subsequent slices from restarting the same requests. Existing public review records remain intact.

The official App Store Connect customer reviews API is for apps managed by the authenticated developer account, not arbitrary competitors: https://developer.apple.com/documentation/appstoreconnectapi/customer-reviews

Commercial public-data alternatives include Appfigures (requires Public Data API add-on; https://docs.appfigures.com/api/reference/v2/reviews) and AppTweak (tracked app coverage; https://developers.apptweak.com/reference/app-reviews). Integration requires explicit account access and appropriate licensing, including permission to redistribute raw review text before using the public workflow artifacts. No paid requests or credentials are configured in this repository.

Coverage remains partial until the actual review target or supported terminal evidence is met. Do not infer zero reviews from empty feeds, access denial, or rate limiting.

Run 59 showed repeated 429 responses despite durable limits. The next scheduler serializes iOS country jobs, allows cooldown expiry within the same workflow, caps website requests at 30 per country per run attempt (including retries), spaces requests by at least 12 seconds, and caches missing website URLs. The cap is a conservative local policy, not an Apple-published quota. Rate-limited or budget-deferred work remains partial. A paid source is not configured.

Run 60's US shard deferred 196 tasks under the request cap. The fixed cap has now been removed. Website requests remain serialized, start at 12-second spacing, decrease by 10% per ten valid nonempty responses to a 5-second minimum, and slow down on access denial or rate limiting. Retry-After and durable cooldowns still take precedence. Collection is limited by elapsed-time budgets and legitimate source availability. Historical request counters remain for audit purposes; old budget-deferred tasks resume at their stored cursor.

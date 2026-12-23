# Acceptance criteria for the downloader

1. Scope each run to a confirmed account and a dedicated archive folder. Compare the live totals with the counts the account reports. Fail closed on drift. Inspect every album and the entire timeline, including photos with no date. Record empty albums, repeated filenames and unmatched memberships. Never infer identity from filename alone.
2. Retain raw card labels, source filenames, displayed dates and resolution separately from EXIF. Treat 1970 dates and offsets as discrepancies. Never rewrite JPEG data.
3. Use separate occurrence records and provisional thumbnail keys. Require unique timeline keys and reconcile all album occurrences to the timeline before transfer. Reject ambiguous keys.
4. Offline tests must cover incomplete inventories, interrupted runs, duplicate keys, two albums per photo, filename collisions, identical content, truncated responses, dimension mismatch, changed local bytes, interrupted publication, retry exhaustion, secret redaction and gate enforcement.
5. Live tests must verify pagination, stable keys across sessions, album associations, session expiry and a bounded transfer against known hashes. Use only the single-photo Download control.
6. A complete extraction requires a fresh independent count, no unmatched records or failures, and a SHA-256 reread of every file.
7. Backup and restore are verified separately. Follow the 3-2-1 rule described in `README.md`. Archive Guard does not protect against loss of the whole drive.

Archive Guard has its own criteria in `docs/guard/ACCEPTANCE.md`.

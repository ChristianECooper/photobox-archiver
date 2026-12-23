# Acceptance criteria

Production provisioning (writing to the real archive drive) does not start until every row marked "required before
production" shows a pass. Evidence is in TEST-REPORT.md. Tests use synthetic images and disposable copies; no test
modifies original archive images.

| # | Criterion | Evidence | Required before production |
|---|-----------|----------|----------------------------|
| A1 | Originals are never modified, moved, renamed or deleted by encode or validate | `test_encode_protects_every_image_and_nothing_else`, `test_validate_reports_and_does_not_modify` | yes |
| A2 | Recovery replaces an original only after SHA-256 verification, keeps the damaged file in quarantine, restores timestamps, logs, and asks for confirmation | `test_recover_single_bit_flip_preserves_timestamps_and_quarantines`, `test_recover_many_damage_shapes` | yes |
| A3 | Unsafe or unverifiable recovery is refused, never reported as success | `test_unrecoverable_damage_is_refused_and_untouched`, `test_poisoned_recovery_data_never_reports_false_success`, `test_wrong_repair_is_never_reported_as_success` | yes |
| A4 | PAR2 files interoperate in both directions with an independent implementation, with byte-identical results | `test_reference_*`, `test_we_*` in `test_guard_par2.py` | yes |
| A5 | Single-bit, multi-bit, sector-sized, multi-block, truncation, loss | `test_single_bit_and_multi_block_repair`, `test_truncation_and_loss`, `test_recover_many_damage_shapes` | yes |
| A6 | Damaged recovery packets and missing volumes are detected and reduce reported capacity | `test_corrupt_recovery_packets_reduce_capacity`, `test_index_survives_one_damaged_copy` | yes |
| A7 | Corrupted or missing manifests are detected and rebuilt from redundant records; masters vote | `test_damaged_and_missing_manifests_rebuild_from_masters`, `test_damaged_master_copies_are_detected_and_rebuilt`, manifest round-trip test | yes |
| A8 | Established checksums are never replaced | `test_modified_image_is_never_rebaselined`, `BaselineConflict` test | yes |
| A9 | Pre-existing corruption is distinguished from later corruption | `test_pre_existing_corruption_is_distinguished` | yes |
| A10 | Interrupted encode and provisioning resume safely; repeated runs change nothing | `test_interrupted_encode_resumes`, `test_repeat_run_changes_nothing`, `test_interrupted_provisioning_resumes_without_creating_everything_together` | yes |
| A11 | Conflicting concurrent operations are refused; stale locks recovered | `test_concurrent_operations_are_refused`, `test_stale_lock_from_dead_process_is_taken_over` | yes |
| A12 | Unicode filenames, long paths, insufficient disk space | `test_unicode_name_and_small_file`, `test_encode_protects_every_image_and_nothing_else` (Unicode name), `test_long_paths`, `test_insufficient_space_stops_before_writing` | yes |
| A13 | Incremental additions protect only what is new | `test_incremental_addition` | yes |
| A14 | Three installations work offline, without admin rights or system Python, and after a drive-letter change or move | `test_works_after_drive_letter_change_and_offline` (subst drive, stripped PATH, dead proxy) | yes |
| A15 | Root batch files fall back between installations; each installation runs alone; `repair-tools` heals; unverified installations are never copied | provision tests | yes |
| A16 | Provisioning is staged by bytes written and persists progress | `test_staged_provisioning_installs_three_copies_apart`, interrupted-provisioning test | yes |
| A17 | Output is readable: no red or magenta except for failures; Europe/London `YYYY-MM-DD HH:MM:SS TZ` timestamps | `test_london_timestamp_format`; colours in `guard/cli.py` | yes |
| A18 | Benchmark on representative images before full deployment | TEST-REPORT.md, "Benchmark" | yes |
| A19 | Owner approval for production writes, full protection run, and any commit/publish beyond the agreed repository commits | project register | yes |
| A20 | Full validation of the production archive after provisioning | to be run after A19 | after production |

Known limitations accepted for version 0.1 are listed in ARCHITECTURE.md ("Limits") and PROJECT-STATUS.md (R1–R5).

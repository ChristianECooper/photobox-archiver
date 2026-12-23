# Test report — Archive Guard 0.1.0

Run on 2026-12-22, Windows 11 Pro 10.0.26200, Python 3.11 (tests) and the bundled Python 3.11.9 embeddable runtime
(installations). Reference implementation: par2cmdline-turbo 1.5.0.

## Result

| Suite | Passed | Notes |
|---|---|---|
| `test_guard_par2.py` | 15 | field arithmetic, rounding, repair shapes, packet damage, interoperability in both directions |
| `test_guard_engine.py` | 25 | encode/validate/recover, manifests and masters, interruption, locks, space, long paths |
| `test_guard_provision.py` | 9 | installations, staging, fallback, repair, relocation, offline, recovery through the batch files |
| Photobox Archiver suites (`test_app`, `test_archive`, `test_browser`) | 41 (+2 window tests in the Tk environment, passing: 15 of 15 in `test_app.py`) | unchanged behaviour of the downloader |
| **Total, main environment** | **90 passed, 2 skipped** (the two skips need Tk, which the main Python lacks; they pass in the build environment) | 549 s |

No test modifies original archive images. All use synthetic images or disposable copies.

## Corruption and failure matrix

| Scenario | Test |
|---|---|
| Single-bit corruption | `test_single_bit_and_multi_block_repair`, `test_recover_single_bit_flip_preserves_timestamps_and_quarantines` |
| Multi-bit and multiple damaged blocks | `test_single_bit_and_multi_block_repair` (four separate blocks) |
| Contiguous sector-sized (4 KiB) damage | `test_recover_many_damage_shapes` |
| Truncation, complete file loss | `test_truncation_and_loss`, `test_recover_many_damage_shapes`, reference-tool tests |
| Corrupted recovery packets | `test_corrupt_recovery_packets_reduce_capacity`, `test_index_survives_one_damaged_copy` |
| Missing or damaged recovery files | `test_damaged_and_missing_protection_is_reported_then_rebuilt` |
| Corrupted or missing manifests | `test_damaged_and_missing_manifests_rebuild_from_masters`, `test_manifest_format_round_trip_and_tamper_detection` |
| Damaged or missing master copies | `test_damaged_master_copies_are_detected_and_rebuilt` |
| Damage beyond recovery capacity | `test_too_much_damage_is_refused`, `test_unrecoverable_damage_is_refused_and_untouched` |
| False success refused | `test_poisoned_recovery_data_never_reports_false_success`, `test_wrong_repair_is_never_reported_as_success` |
| Interrupted encode | `test_interrupted_encode_resumes` |
| Interrupted recovery (power loss at the final rename) | `test_interrupted_recovery_leaves_the_file_recoverable` |
| Interrupted provisioning | `test_interrupted_provisioning_resumes_without_creating_everything_together` |
| Corrupted installations, root launcher loss, unverified copy source | `test_batch_files_fall_back_and_repair_tools_heals`, `test_each_installation_runs_without_the_root_batch_files`, `test_copying_refuses_an_unverified_installation`, `test_repair_when_no_installation_is_healthy` |
| Drive-letter change, move, offline | `test_works_after_drive_letter_change_and_offline` (a `subst` drive, a stripped PATH with no Python, a dead proxy, then a copy to a different folder) |
| Unicode names, long paths | `test_unicode_name_and_small_file`, encode test (Unicode file name), `test_long_paths` (paths over 260 characters) |
| Insufficient disk space | `test_insufficient_space_stops_before_writing` |
| Transient drive write errors | `test_transient_write_errors_are_retried_then_reported` |
| Incremental additions, repeated runs | `test_incremental_addition`, `test_repeat_run_changes_nothing` |
| Concurrent operations, stale lock | `test_concurrent_operations_are_refused`, `test_stale_lock_from_dead_process_is_taken_over` |
| Original photos unchanged by encode/validate | `test_encode_protects_every_image_and_nothing_else`, `test_validate_reports_and_does_not_modify` |

## PAR2 interoperability

Both directions, byte-for-byte, verified with SHA-256 equality:

1. **Python creates, par2cmdline repairs** — `test_reference_verifies_and_repairs_our_file` (verify passes; after a
   damaged region, verify fails and repair restores identical bytes) and
   `test_reference_repairs_truncated_and_missing_from_our_file` (truncated and deleted file).
2. **par2cmdline creates, Python repairs** — `test_we_repair_with_reference_recovery_data` (damaged regions) and
   `test_we_recover_a_missing_file_from_reference_data` (deleted file), using the reference tool's multi-file set
   (index plus volume file), which `par2.load_all` reads.

Our single-file layout (all packets in one `.par2`, critical packets repeated at the end) is accepted by
par2cmdline for `verify` and `repair`.

## Benchmark (real images, read-only)

200 images sampled evenly across `D:\PhotoArchive\Photos` (external USB drive, exFAT), processed in five
disjoint sets of 40 so that the drive cache did not help. Each worker reads a file, hashes it, decodes it, builds
10% PAR2 data and verifies that against the file; nothing was written.

| Workers | Files/s | MB/s of images |
|---|---|---|
| 1 | 3.3 | 7.3 |
| 2 | 7.0 | 19.3 |
| 3 | 9.9 | 24.9 |
| 4 | 10.7 | 30.5 |

Gains flatten after three workers, which is why 3 is the default. Recovery data measured **11.2–11.6%** of image
bytes (10% redundancy plus packet overhead and the repeated index). For the production archive
(about 23,900 images, 62.5 GB): about 7 GB of recovery data (estimate 6.4 GB; `estimate_protection` is a lower bound),
about 9.4 GB on disk after 128 KiB cluster rounding, and roughly 40–45 minutes to protect at 3–4 workers.
Full deep validation re-reads all images, about 35 minutes at the measured throughput.

## Known gaps and limits

- Repair is block-positional: no search for data shifted by inserted or removed bytes (documented).
- A whole missing file cannot be rebuilt from 10% PAR2 alone; an identical copy under `Albums` is used when present.
- An installation verifies itself with its own code (trust model in ARCHITECTURE.md).
- Not yet exercised: protection of the real production archive (needs owner approval), and a real unplugged-drive event
  during an Archive Guard write (the retry and error paths are covered by injected failures).
- The window itself has been tested programmatically (state changes, event handling), not by a person clicking through
  the new Protect options.

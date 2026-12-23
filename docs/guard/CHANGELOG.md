# Changelog

## 0.1.0 — development

- Native PAR2 2.0 encoder, verifier and repairer (GF(2^16), Reed–Solomon, packet parser with damage detection);
  single-file recovery sets; tested against par2cmdline-turbo in both directions.
- Directory manifests (`photobox-guard-manifest 1`) and three archive-level master manifests; append-only baselines.
- `encode`, `validate`, `recover` with staging, quarantine, confirmation, read-back verification and logging.
- Relocatable installations (embeddable Python, offline wheels, integrity manifests); `repair-tools`.
- Staged provisioning with allocation reporting; root launchers with fallback between installations.
- Verification of backups against a manifest (shared with Photobox Archiver).

## Unreleased

- Protection while downloading (`guard/live.py`, `Guard.protect_new`, `Archive.on_saved`): recovery data is made as each
  photo arrives; the final pass is a quick catch-up. Progress counter counts only the current run's files.
- Window: "Include the album folders" option has an info icon with a tooltip explaining why it is not normally needed.
- The command-line downloader takes `--photos` and `--albums` instead of assuming an account's totals.

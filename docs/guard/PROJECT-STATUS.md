# Archive Guard — project status register

Archive Guard is the protection extension of Photobox Archiver: per-month SHA-256 manifests, native PAR2
recovery data, redundant offline tool installations and recovery commands.

## Decisions (agreed with the owner, 2026-12-22)

| # | Decision |
|---|----------|
| D1 | Lives in this repository as the `guard/` package. Commits are allowed at appropriate points; publishing/pushing is not without approval. |
| D2 | PNG files are protected as well as JPEG. Protected extensions are configurable (default `jpg jpeg png`). |
| D3 | Protecting `Albums\` is a user option in the UI (default off; album copies are rebuildable and serve as a recovery source). |
| D4 | One manifest per directory (per month folder), plus archive-level manifests. One PAR2 file per image holding all packets. |
| D5 | Parallel tree named `_protection` inside the archive folder the user chooses. |
| D6 | Tool installations use embeddable Python plus a site-packages folder and offline wheels, not venvs. |
| D7 | Licence: MIT, with a NOTICE file crediting third parties. |
| D8 | Protection is made while downloading (background thread, one photo at a time); the final pass is a quick incremental catch-up. Albums stay off by default. |

## Environment (read-only discovery, 2026-12-22)

- Windows 11 Pro 10.0.26200, time zone GMT Standard Time (Europe/London).
- Archive: `D:\PhotoArchive`; exFAT, **128 KiB clusters**, 2.0 TB, 1.77 TiB free, volume healthy. USB bridge, media type unreported.
- Reference archive: about 23,900 images in `Photos\` (JPEG plus a few PNG, about 62 GB) and JPEG copies in `Albums\`. `_metadata\` holds `inventory.sqlite` and `manifest.sha256` (download-time hashes).
- Python 3.11 (venv, no Tk) and 3.10 (build venv, Tk). numpy and tzdata installed in both.
- Reference PAR2: par2cmdline-turbo 1.5.0 (GPL-2.0), in git-ignored `vendor/par2`.

## Open issues and risks

| Id | Item | Status |
|----|------|--------|
| R1 | Same-drive redundancy cannot protect against drive failure, theft, severe filesystem damage. | Documented; off-drive copy still required. |
| R2 | The reference drive had I/O retries (disk event 153) and, on 20-22 December, bursts of hardware errors (event 154) after hours of heavy use. | Reseating and a reboot cleared them; a read-only SHA-256 check of every photo passed afterwards. Treat the drive as suspect; keep 3-2-1 copies. |
| R3 | Tiny files waste space on 128 KiB clusters. | Mitigated by per-month manifests and single-file PAR2. Overhead to be measured. |
| R4 | par2cmdline is GPL-2.0; its binary may only be shipped with a source offer. | Optional emergency tool, fetched by hash-pinned script, not stored in git. |
| R5 | PAR2 repair here is block-positional (damage, truncation, loss). Byte insertion/shift search is not implemented. | Documented limitation. |

## Stage log

| Stage | Status |
|-------|--------|
| 1 Environment discovery and archive inventory | Done. Production writes: none. Read-only dry run of `encode` on `D:\PhotoArchive`: about 23,900 images found in the reference archive (JPEG and a few PNG), `Albums` excluded, nothing created. |
| 2 Specification and architecture | Done (`ARCHITECTURE.md`). |
| 3 PAR2 specification review and design | Done: single-file sets, block-positional repair, independent verification against par2cmdline-turbo. |
| 4 Implementation | Done for version 0.1: PAR2, manifests, encode/validate/recover, installations, staged provisioning, launchers, app integration. |
| 5 Automated testing and interoperability | Done: see TEST-REPORT.md. |
| 6 Performance benchmarking | Done on 200 real images, read-only (TEST-REPORT.md). |
| 7 Disposable test archive deployment | Covered by the provisioning tests (synthetic archives, subst drive, relocation). |
| 8 Acceptance review | Done: owner reviewed ACCEPTANCE.md on 2026-12-23. |
| 9 Production provisioning | Done 2026-12-23 with owner approval (Albums excluded, originals untouched). Three installations installed; the run was interrupted twice (low-memory stop of the background task, then drive hardware errors) and resumed safely each time. |
| 10 Full validation | Done: final deep validation and a later `validate.bat --quick` from the archive root both reported every image healthy; 7.10 GB of recovery data for 62.45 GB of images. |
| 11 Release packaging and publication | Pending: repository clean-up done; owner publishes. |

## Pre-publication checklist (owner publishes; nothing has been pushed)

- P1: done. The repository `README.md` and `ACCEPTANCE.md` are generalised, and the hard-coded account totals are gone from `photobox.py` (the command line now takes `--photos` and `--albums`).
- P2: `credentials.txt` is git-ignored; confirm it is absent from history (`git log -- credentials.txt`).
- P3: fill in the repository URL in `release-inputs.json` once it exists, and publish `release.sha256` with each release.

## Approvals required before

Writing generated data to the production drive; modifying any original photograph; starting full protection
generation; changing agreed architecture; publishing the repository.

## Lessons from the production run

- Run `provision` as a normal background task on a machine with spare memory (close browsers and games). Two stops came from the host being short of memory and drive errors, and each resume was safe.
- Stop at once on disk events 153/154; do not keep writing to a drive that is reporting hardware errors.
- The progress counter now counts only the files in the current run (it used to include files finished in earlier runs).

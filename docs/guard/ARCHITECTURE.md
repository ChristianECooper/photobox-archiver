# Archive Guard — architecture

Archive Guard protects a folder of images that has already been downloaded. It never modifies, moves, renames or
deletes an original, except in one case: **recovery** replaces a damaged original with a verified reconstruction and
keeps the damaged file in quarantine.

## Layout

```
<archive>\                              the folder the user chose (for example D:\PhotoArchive)
    Photos\ ...                         originals, untouched
    Albums\ ...                         copies; protected only if the user option is on, otherwise a recovery source
    _metadata\                          Photobox Archiver's inventory (ignored by Archive Guard)
    _protection\
        data\<mirrored folders>\        <image>.par2 per image; _directory.manifest (+ .par2) per folder
        archive\                        master-1/2/3.manifest (+ .par2): archive-level manifests
        state\                          config.json, checkpoint.json, provision.json, operation.lock
        quarantine\                     damaged originals set aside by recovery; _staging\ for reconstruction
        logs\                           guard.log, recovery.jsonl
        tools\Primary\ Backup1\ Backup2\
    encode.bat  validate.bat  recover.bat  repair-tools.bat
```

All paths inside the application are relative to the archive folder, and the tool installations are relocatable,
so a different drive letter changes nothing. Folders whose names begin with `_` or `.`, `$RECYCLE.BIN`,
`System Volume Information` and `Albums` (unless enabled) are never scanned.

## Components

| Module | Role |
|--------|------|
| `guard/gf16.py` | GF(2^16) arithmetic (generator 2, polynomial 0x1100B) with numpy log/antilog tables |
| `guard/par2.py` | PAR2 2.0: packets, Reed–Solomon encode, verify, repair; single-file recovery sets |
| `guard/manifest.py` | Directory manifest and master manifest formats (documented below) |
| `guard/engine.py` | `encode`, `validate`, `recover`; reports; masters; recovery planning |
| `guard/worker.py` | per-image work in worker processes: read, SHA-256, decode check, PAR2 build and self-check |
| `guard/fsutil.py` | staged atomic writes with read-back, temporary-file cleanup, operation lock, London timestamps |
| `guard/layout.py` | configuration, paths, deterministic traversal and exclusions |
| `guard/install.py` | relocatable installations, integrity manifests, copy/verify/repair |
| `guard/provision.py` | staged provisioning, launchers, allocation report |
| `guard/allocation.py` | read-only file extent inspection (FSCTL_GET_RETRIEVAL_POINTERS) |
| `guard/cli.py` | the command line behind the batch files |

## Integrity model

1. **Baseline.** The first time an image is seen its SHA-256, size and modified time are recorded in its folder's
   manifest after a full decode check. An image that does not decode is recorded with flag `undecodable` so
   damage that pre-dates protection is never confused with later damage.
2. **Never rebaseline.** An established entry is never replaced. A changed or damaged image is reported and left
   alone; adding images only appends entries.
3. **Redundant records.** The same facts are held three ways: each folder manifest (itself carrying a checksum
   footer and its own PAR2 file), three archive-level master manifests (each also with PAR2), and the recovery data.
   A damaged folder manifest is rebuilt byte for byte from a master; a damaged master is rebuilt from a good copy.
   Masters vote: the content most valid copies agree on wins.
4. **Trust.** A manifest is trusted only if its footer verifies and it contains every fact the masters hold
   (append-only rule). Otherwise validation reports it and validates against the masters instead.

## Manifest formats

Directory manifest (`photobox-guard-manifest 1`, UTF-8, LF):

```
#photobox-guard-manifest 1
#directory Photos/2019/08 August
#created 2026-12-22 14:03:11 GMT
#columns sha256 size mtime_ns flag name
<64 hex sha256> <size> <mtime ns> <ok|undecodable> <file name, to end of line>
#entries <n>
#manifest-sha256 <sha256 of every byte above>
```

Master manifest (`photobox-guard-master 1`): tab-separated `D` lines (folder manifest checksum, entry count,
created time, folder) and `F` lines (sha256, size, mtime, flag, relative path), then counts and a final
`#master-sha256` line. Both can be read and checked with any text tool and `sha256sum`/`Get-FileHash`.

## PAR2

Implemented from the public PAR2 2.0 specification, with no external executable needed:

- Packets: Main, FileDesc, IFSC (per-block MD5 and CRC32), RecvSlic, Creator. Every packet carries an MD5 over its
  own contents; damaged packets are detected, counted and skipped, and the parser re-synchronises on the magic.
- One recovery set per image, stored in **one file**: Main/FileDesc/IFSC, Creator, the recovery blocks, then a
  second copy of Main/FileDesc/IFSC, so the index survives damage to either copy.
- Source blocks default to 64 KiB; redundancy defaults to 10% rounded **up**, never below one recovery block. The
  actual capacity is reported per image. Input block constants are 2^n for n with gcd(n, 65535) = 1, as specified.
- Repair builds the recovery matrix from the intact recovery blocks, inverts it in GF(2^16) and solves for the
  missing blocks. The result is accepted only if it matches the recorded whole-file MD5 and, above that, the
  trusted SHA-256 from the manifest.
- Interoperability is tested in both directions against par2cmdline-turbo (see TEST-REPORT.md).

Limits: repair is block-positional. It handles damaged blocks, truncation and loss; it does not search for data
shifted by inserted or deleted bytes (par2cmdline does). With 10% redundancy, losing a whole file cannot be
repaired from PAR2 alone; an identical copy elsewhere (for example under `Albums`) is used instead if one exists.

## Operations

- **encode**: discover images deterministically; classify each as already protected, new, or changed; process new
  work in a bounded pool of workers; write each result staged, flushed, read back and renamed; flush manifests
  every 25 images and at folder end; write masters when their content changes. Resumable and idempotent; repeated
  runs change nothing. A checkpoint file records progress. A free-space check precedes any writing.
- **validate**: read only. Classifies every image as healthy, unprotected, corrupted, missing, recoverable or
  unrecoverable, and separately reports damaged or missing protection data, untrusted manifests, orphans and
  pre-existing corruption. It never regenerates protection.
- **recover**: plans without changing anything, asks for confirmation, reconstructs into staging, verifies against
  the trusted SHA-256, writes beside the target, moves the damaged original to `quarantine\<time>\`, renames the
  verified file into place, restores the modified time, and logs the action in `logs\recovery.jsonl`. If any check
  fails nothing is changed. Also rebuilds damaged protection data (only from an original proven healthy), folder
  manifests and master copies.
- **repair-tools**: verifies all three installations, trusts the integrity manifest most of them share, and
  rebuilds damaged or missing ones from a verified copy, keeping the old one until the new one verifies.

## exFAT resilience

exFAT has no journal, hard links, permissions or transactions. Every write is: temporary file in the destination
folder, write, flush, `fsync`, read back and compare, then rename. A crash leaves the old file or the complete new
one plus a `.guard-*.tmp` leftover that the next run removes. Operations are idempotent, an operation lock stops
conflicting runs (a lock left by a dead process is taken over), and cancellation happens between images.
Originals are only read, apart from recovery.

## Installations and the trust model

Three independent installations each hold the source, an embeddable Python runtime, the dependencies (unpacked and
as offline wheels), launchers and an integrity manifest. The embeddable runtime has no virtual environment to
relocate; site-packages is rebuilt from the wheels offline if damaged. Root launchers pick the first installation
that verifies and fall back to the next; each installation also runs by itself with its own `run.bat`.

An installation verifies itself with its own code, so it cannot prove it has not been tampered with. The defences
are redundancy and comparison (`repair-tools`), and comparing `integrity.manifest` with the checksum published
with the release. Nothing here defends against an attacker who controls all copies and the release.

## Physical separation

Provisioning installs Primary first, Backup1 when about half of the protection data (measured in bytes written)
is on disk, and Backup2 after it is complete, so the copies are written at different times. `allocation.py` then
reports each group's logical position on the volume, read-only. Logical distance is not physical distance: drive
firmware can remap sectors and a USB bridge hides geometry. Nothing manipulates raw structures or defragments.

## What this does not protect against

Same-drive redundancy cannot survive drive failure, severe filesystem damage, theft, fire or deletion of the whole
folder. It supplements independent backups and does not replace them: keep at least one copy on another drive and
one off-site, and use *Verify a backup* with the manifest to check them.

## Protection while downloading (`guard/live.py`)

When the Photobox Archiver is asked to protect the photos, a `LiveProtector` runs on a background thread beside the
downloader. The downloader reports each photo it has saved and verified (`Archive.on_saved`); the thread builds the
recovery data with `Guard.protect_new`, which uses the same worker code, write path (`store_protection`: staged
write, read-back) and manifests as `encode`. Downloading takes about four seconds a photo and protecting one takes a
fraction of that, so protection fits into the waiting time.

- A photo is held back until 25 newer ones have been saved, because the downloader re-checks its latest files and may
  set one aside.
- Failures are contained: a photo that cannot be protected now is counted as deferred and the final pass (the normal
  incremental `provision`/`encode`) protects it. Nothing in this thread can stop or slow a download.
- Primary is installed before the first photo and Backup1 when half of the photos are protected. Backup2, the master
  manifests and a quick validation are done by the final pass. The installations still land at different times.
- The thread holds the archive's operation lock for the whole download, so no other Archive Guard operation can run.
- After the download, every photo has just been verified and protected, so the final validation is the quick one
  (`validate --quick`); `validate --deep` re-reads everything whenever you want it.

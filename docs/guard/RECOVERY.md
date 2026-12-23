# Recovery guide

Everything below can be done from the archive folder with the four batch files, or, if those are gone, from any
installation's own `run.bat`. Nothing needs internet access, administrator rights or a system Python.

First, always: **`validate.bat`**. It changes nothing and tells you which of these cases you are in.

| Validate says | What it means | What to do |
|---|---|---|
| corrupted images / missing images + recoverable | Enough intact recovery data (or an identical copy) exists | `recover.bat` |
| UNRECOVERABLE | More damage than the recovery data can repair and no identical copy | restore from your independent backup; see below |
| damaged / missing protection data | Recovery files or manifests are damaged but the images are fine | `recover.bat` rebuilds them |
| untrusted or inconsistent manifests | A folder manifest fails its own checksum or disagrees with the archive-level manifests | `recover.bat` rebuilds it from the masters |
| unprotected images | New images with no baseline | `encode.bat` |
| already damaged when first recorded | The image did not decode when it was first protected | nothing to restore; it was already damaged |

## One damaged photograph

1. `validate.bat` names it and says "recoverable".
2. `recover.bat` lists what it will do and asks for confirmation. It rebuilds the file in
   `_protection\quarantine\_staging`, checks it against the trusted SHA-256, writes it next to the original,
   moves the damaged file to `_protection\quarantine\<date>\<same path>` and renames the repaired file into place.
   The modified time is restored. Every step is logged in `_protection\logs\recovery.jsonl`.
3. `validate.bat` again: clean.

## Several damaged photographs

Same procedure; each file is repaired and verified separately and one failure does not stop the others. Files
that cannot be repaired are listed and left exactly as they are.

## Missing photographs

A missing image needs enough recovery data to rebuild the whole file. With the default 10% that is **not**
possible from PAR2 alone, so recovery looks for a byte-identical copy (it searches `Albums`) and uses it if the
checksum matches. Otherwise restore the file from your backup, then run `validate.bat`.

## Damaged protection files

`_protection\data\...\<name>.par2` damaged or missing: `recover.bat` rebuilds it, but only after confirming the
original image still matches its trusted checksum. If the image is also damaged, recovery is attempted with
whatever intact recovery blocks remain.

## Damaged manifests

A damaged or missing `_directory.manifest` is rebuilt byte for byte from the archive-level masters
(`_protection\archive\master-*.manifest`). Damaged master copies are rebuilt from a good copy. The masters vote:
the content most copies agree on is trusted. If every copy of a fact is lost or disagrees, validation says so and
does nothing silently.

## One or more damaged installations

Run `repair-tools.bat`. It verifies Primary, Backup1 and Backup2 against their integrity manifests, picks a
healthy one that matches the majority, and rebuilds the others from it, keeping the old folder until the new one
passes verification. It never copies from an installation that fails verification.

## All installations lost

1. Get the release package (`archive-guard-<version>.zip`) from the project's GitHub release page and compare
   its SHA-256 with the value on that page (`Get-FileHash` in PowerShell).
2. Unzip it. The `template` folder is a complete installation: run
   `template\run.bat provision --root <archive folder> --template template` to install the three copies, or just
   copy `template` to `_protection\tools\Primary` and use it.
3. If GitHub is unavailable, any copy of the project folder works the same way: `python release.py` builds the
   release from the source and the pinned inputs listed in `release-inputs.json` (checksums included).

## Recovering with standard PAR2 tools, without this application

Each recovery file is an ordinary PAR2 2.0 file. With par2cmdline, MultiPar, QuickPar or similar:

```
copy the damaged photo and its .par2 file into one empty folder
par2 verify  IMG_1234.jpg.par2
par2 repair  IMG_1234.jpg.par2
```

(par2cmdline-turbo 1.5.0 was used for the interoperability tests.) Check the result against the SHA-256 in the
folder manifest (`#columns sha256 size mtime_ns flag name`), for example with `Get-FileHash -Algorithm SHA256`.
Manifests are plain text.

## Rebuilding from GitHub

Clone the repository, then `python release.py` (requires the pinned inputs in `vendor\`, whose SHA-256 values are in
`release-inputs.json`). The result is `dist\guard-release\template`. The repository holds no photographs,
recovery data, manifests, logs or personal paths.

## When recovery is not possible

Same-drive protection has limits (see ARCHITECTURE.md): it cannot help after drive failure, severe filesystem
damage, theft or deleting the folder. Restore from your independent backup, then `validate.bat`. Use
**Verify a backup** in Photobox Archiver (or `verify.py`) to prove a backup is complete against
`_metadata\manifest.sha256`.

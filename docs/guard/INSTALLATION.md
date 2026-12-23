# Installation

## What you need

Windows 10 or 11. Nothing else: no Python, no internet and no administrator rights are needed to run Archive Guard.
Disk space: about 100 MB per installation (three installations) plus recovery data of about 11–12% of the images'
size. On exFAT with 128 KiB clusters, expect up to a further 1–2% in cluster slack for a 24,000-image archive.

## Normal route: from Photobox Archiver

Tick **Protect this archive** after a download, or use *Protect an existing archive…* and choose the folder.
Options: include the Albums folder (default off), recovery percentage (default 10%), workers.
The app runs the staged provisioning described below and shows progress.

## Command line route

```
python release.py                                              build the release (developer machine)
python -m guard provision --root D:\PhotoArchive --template dist\guard-release\template
```

Provisioning is staged and resumable:

1. install and validate **Primary**;
2. generate protection data; at about half of it, measured in bytes written, flush, then install and validate **Backup1**;
3. generate the rest, flush;
4. install and validate **Backup2**;
5. validate the whole archive and record where each group of files sits on the volume.

Interrupt it at any point and run the same command again: only the missing pieces are done, and Backup1 is not
created together with Backup2. Before the first write it checks free space and asks nothing else.

## What gets created

See ARCHITECTURE.md for the folder layout. Four batch files appear in the archive folder:

| File | Does |
|------|------|
| `encode.bat` | protect new images; resumable; never rebaselines anything |
| `validate.bat` | read-only check of everything |
| `recover.bat` | repair, with confirmation |
| `repair-tools.bat` | verify and rebuild the three installations |

Each tries Primary, then Backup1, then Backup2, using the first whose files all match its integrity manifest.
If a batch file is lost, run `_protection\tools\<name>\run.bat <command>` directly.

## Options on the command line

`--workers N`, `--dry-run`, `--deep` (re-read every image on encode), `--quick` (validate sizes only), `--yes`
(recover without prompting), `--albums`, `--redundancy 10`, `--limit N`.

## Moving the archive

The folder can be copied to another drive or mapped to a different letter; every path is relative and the
embeddable Python uses relative search paths. The integrity check of the copy proves nothing changed.

## Uninstalling

Delete `_protection` and the four batch files. Originals are not touched by installation.

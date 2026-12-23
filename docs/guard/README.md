# Archive Guard

Protection for a photo archive that has already been downloaded (for example by Photobox Archiver):

- a **SHA-256 manifest** for every folder, with redundant archive-level manifests, so changed, missing, new and
  damaged images are detected, and damage that existed before protection is told apart from later damage;
- **PAR2 recovery data** for every image, written by a native Python implementation of the PAR2 2.0 specification
  that interoperates with par2cmdline, MultiPar and other tools;
- **three self-contained installations** of the application, each with its own Python runtime, that work
  offline, without administrator rights, and after the drive letter changes;
- four batch files: `encode.bat`, `validate.bat`, `recover.bat`, `repair-tools.bat`.

Photographs are only read. The one operation that touches an original is recovery, which replaces a damaged
file with a verified reconstruction and keeps the damaged file in quarantine.

## Quick start

From Photobox Archiver choose **Protect this archive**, or on the command line:

```
python -m guard provision --root D:\PhotoArchive --template <template folder>
```

Then, in the archive folder: `validate.bat` any time; `encode.bat` after adding images; `recover.bat` if validation
reports damage; `repair-tools.bat` if an installation is damaged.

## Documents

| Document | Contents |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | design, formats, trust model, limits |
| [INSTALLATION.md](INSTALLATION.md) | requirements, provisioning, options |
| [RECOVERY.md](RECOVERY.md) | every recovery scenario, including without this application |
| [ACCEPTANCE.md](ACCEPTANCE.md) | acceptance criteria and evidence |
| [TEST-REPORT.md](TEST-REPORT.md) | tests, interoperability and benchmark results |
| [PROJECT-STATUS.md](PROJECT-STATUS.md) | decisions, risks, stage log |
| [CHANGELOG.md](CHANGELOG.md) | versions |

## What this does not do

It does **not** protect against loss of the whole drive, severe filesystem damage, theft, fire or deleting the
folder: everything it keeps is on the same drive. Follow the **3-2-1 rule**: at least **3** copies, on **2** different
kinds of media, with **1** off-site (for example an external drive plus a cloud service). Copy the whole archive
folder including `_metadata` and `_protection`, and prove each copy is complete with `validate.bat`.

Licence: MIT, with third-party attributions in `NOTICE`.

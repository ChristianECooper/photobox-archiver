# Photobox Archiver and Archive Guard

Two tools for people who want to keep their photos safe when a photo-hosting service is going away:

- **Photobox Archiver** is a small Windows app. It signs in to your own Photobox account (English UK site), saves every original photo into year and month folders, copies each album into its own folder, and writes a SHA-256 fingerprint of every file.
- **Archive Guard** adds protection to the saved photos. It detects silent corruption and repairs damaged JPEG and PNG files from PAR2 recovery data stored beside them. It is written in Python and needs no outside tools.

Archive Guard is part of the app (a tick box and a button), and also works from the command line on any folder of photos.

## Why this exists

A photo service announced that it was closing, and the account holder had tens of thousands of photos on it, many of them the only copy of family events. The service offered no complete export. Downloading by hand would have taken weeks, so the first tool automates what a patient person would do: open each photo, press the single-photo Download button, and file the result.

Having the files on a disk is not the same as keeping them. Drives fail quietly. A flipped bit or a failing sector does not announce itself: the JPEG may still open, with a stripe of wrong colour, and by the time you notice, every backup has copied the damage. Copying files around cannot tell you that a copy is bad. So the second tool does two jobs:

1. **Detect.** A fingerprint of every file is stored separately, so any change is noticed and named.
2. **Repair.** Each photo gets PAR2 recovery data (the same Reed-Solomon scheme long used for Usenet and archives). A damaged region can be rebuilt from it, and the result is only accepted if it matches the stored fingerprint again.

The protection tools are kept in three self-contained copies beside the photos, so that a damaged tool, a changed drive letter, or a computer with no Python installed does not stand in the way of a repair years from now.

Everything here is designed to be boring, careful and honest about its limits. The limits matter most, so they come next.

## What this does not protect you from

**Archive Guard does not protect against the loss of the whole drive.** The recovery data lives on the same drive as the photos. If that drive is dropped, stolen, burned, flooded, encrypted by ransomware, or simply stops working, the photos and their protection are lost together. Recovery data repairs *damage inside files on a working drive*. It is not a backup.

The only defence against complete media failure is more copies, kept apart. Please follow the **3-2-1 rule**:

| | Meaning | For your photos |
|---|---|---|
| **3** | Keep at least three copies of the data | The working copy, plus two more |
| **2** | On at least two different kinds of media | For example an external drive and a cloud service, or a drive and a NAS |
| **1** | With at least one copy off-site | Cloud storage, or a drive at a relative's house |

Practical advice:

- Copy the **whole archive folder**, including `_metadata` and `_protection`, to each backup. The copies remain individually repairable, and each can be checked on its own with `validate.bat`.
- Do not keep all copies in the same room, on the same account, or all plugged in all the time.
- Check the copies now and then. A backup you have never opened is a hope, not a backup.
- Archive Guard's recovery data is sized for damaged *parts* of files (10% by default). A file that is entirely missing cannot be rebuilt from it alone. It can be restored from an identical album copy if one exists, or from a backup.
- Your Photobox account is a copy too, but only until the service closes. Archive before the expiry date.

## Quick usage guide

### Saving your photos (Photobox Archiver)

1. Unzip `Photobox-Archiver.zip` anywhere. Windows 10 or 11 with Google Chrome or Microsoft Edge is needed.
2. Run `Photobox Archiver.exe`.
3. Enter your email address and password (or tick the box to type the password into the website yourself), and choose the folder to save into. Allow about 3 MB per photo.
4. Optionally tick **Protect the photos as they download**. Recovery data is made for each photo in the gaps while the next one downloads, so there is no long second phase. Albums can be protected too (hover the ⓘ for why it is off by default): album folders are copies of photos already protected in `Photos`.
5. Press **Start archiving** and leave it running. A large account takes many hours. The app keeps its browser window out of sight; do not minimise that window, because a minimised page stops loading. You can pause, stop, or close the app and carry on later.

The result:

```
<your folder>\Photos\<year>\<month>\...      every original
<your folder>\Albums\<album name>\...        a copy for each album
<your folder>\_metadata\                     photo list and SHA-256 manifest
<your folder>\_protection\                   recovery data and the three tool copies
<your folder>\encode.bat, validate.bat, recover.bat, repair-tools.bat
```

See `USER-GUIDE.txt` for more.

### Protecting and checking an existing folder

Use **Protect an existing archive...** in the app, or double-click the batch files in the archive folder:

| File | What it does |
|---|---|
| `encode.bat` | Creates recovery data for new or changed images. Safe to repeat. |
| `validate.bat` | Checks every image and its recovery data and reports problems. Changes nothing. Add `--deep` for a full re-read. |
| `recover.bat` | Repairs damaged images. Originals are quarantined, never overwritten blindly. |
| `repair-tools.bat` | Restores a damaged copy of the tools from the healthy ones. |

Run `validate.bat` every few months, and after copying the archive anywhere.

From a source checkout the same commands are `python -m guard encode|validate|recover|repair-tools|provision --root <folder>`. See `docs/guard/README.md`.

## Documentation

- `docs/guard/README.md` — Archive Guard overview and commands
- `docs/guard/ARCHITECTURE.md` — layout, formats, trust model
- `docs/guard/INSTALLATION.md` — the three installations and staged provisioning
- `docs/guard/RECOVERY.md` — step-by-step recovery, including by hand
- `docs/guard/ACCEPTANCE.md`, `TEST-REPORT.md` — acceptance criteria and evidence
- `ACCEPTANCE.md` — acceptance criteria for the downloader
- `NOTICE` — third-party components and their licences

## Building and testing

```
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python build.py        # builds dist\Photobox-Archiver.zip
```

The tests use synthetic images and disposable folders and never touch a real archive.

## Notes

- Works with the English UK Photobox site only. If the page layout is not recognised the app stops with a message rather than guessing.
- Use it only with an account you are entitled to use, and keep the service's terms of use in mind.
- The app reads your account and writes only to the folder you choose. Credentials are used for sign-in and are not stored. `credentials.txt` (optional, for unattended development runs) is Git-ignored: never commit it.
- Licence: MIT, see `LICENSE`. Third-party attributions are in `NOTICE`.

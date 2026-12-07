# photo-app

Personal photography app. Module 1: import and organize. Culling and editing come next.

## What it does

- **Card / camera import.** Insert an SD card or plug in the Sony A7C II (USB Connection set to *Mass Storage*). Any removable drive with a `DCIM` folder is imported automatically: photos from `DCIM`, Sony video from `PRIVATE\M4ROOT\CLIP`.
- **Google Drive import.** New files in the folders listed under `drive_folders` (via Google Drive for desktop) are pulled in once they've finished syncing.
- **Library layout.** `X:\Media\Photos\Library\YYYY\YYYY-MM-DD\<original filename>`, RAW and JPEG side by side. Date comes from EXIF capture time.
- **Index in place.** `python -m photoapp index` adds existing folders (`index_roots`) to the index without moving, renaming or writing anything there, so LightCraft/Lightroom catalogs keep working.
- **Browse.** Web UI at http://localhost:8765, grouped by day, RAW+JPEG shown as one shot.

## Safety

- Never deletes or changes anything on the card, in Drive, or in indexed folders.
- Never overwrites in the library: name clashes get `_1`, `_2`.
- Every copy goes to a `.part` file, is verified by SHA-256, then renamed.
- Duplicates are detected by content hash, so re-inserting a card only copies new shots.

## Setup (Windows)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
python -m photoapp index      # optional: index existing photos
python -m photoapp run        # tray icon + browser
```

Settings: `%LOCALAPPDATA%\PhotoApp\config.toml`. Database, thumbnails and log live in the same folder.

## Layout for later modules

`photos` table already has `rating`, `flag` (pick/reject) and `color_label` for culling, and an `edits` table for non-destructive edit stacks. `shot_key` groups RAW+JPEG of one exposure.

## Tests

```
python -m pytest
```

# Hero portrait downloader

The supplied avatar archive contains a 55-character roster manifest and this downloader, not image binaries.

Run from this directory with Python and the dependencies below:

```powershell
py -m pip install requests beautifulsoup4
py download_avatars.py
```

The script reads the Rivals.GS hero-head-icon catalog and saves the discovered default portrait files to `../../static/hero-avatars/`, where the website can serve them. The frontend tries WebP, PNG, then JPG before falling back to initials.

The catalog may change, and some images may not be discoverable if its markup changes. Check the source site's terms and image rights before redistributing downloaded artwork.

## Live artwork sources

The frontend now loads hero portraits directly from the public Rivalskins asset catalog:

- `https://rivalskins.com/wp-content/uploads/marvel-assets/assets/hero-icons-avatars/<hero-slug>_avatar.png`
- `https://rivalskins.com/wp-content/uploads/marvel-assets/assets/hero-story-images/<Hero Name> Story.png`

Story artwork is only displayed when that specific image exists. Ability icons and full ability details are linked to each hero's Rivalskins profile, which exposes the per-hero ability images and current descriptions. These are remote images, not bundled copies; users need an internet connection and the source host must allow hotlinking. Check Rivalskins' terms and the underlying Marvel/NetEase rights before redistributing or self-hosting any artwork.

# Hero portrait downloader

The supplied avatar archive contains a 55-character roster manifest and this downloader, not image binaries.

Run from this directory with Python and the dependencies below:

```powershell
py -m pip install requests beautifulsoup4
py download_avatars.py
```

The script reads the Rivals.GS hero-head-icon catalog and saves the discovered default portrait files to `../../static/hero-avatars/`, where the website can serve them. The frontend tries WebP, PNG, then JPG before falling back to initials.

The catalog may change, and some images may not be discoverable if its markup changes. Check the source site's terms and image rights before redistributing downloaded artwork.

#!/usr/bin/env python3
"""
Download one default Marvel Rivals hero avatar per playable character,
from the launch roster through Nightcrawler.

Requirements:
    python -m pip install requests beautifulsoup4

Run:
    python download_avatars.py

Images are downloaded into ./avatars/ as <hero-slug>.webp (or the
original format supplied by the asset site).
"""
from pathlib import Path
from urllib.parse import urljoin, urlparse
import re
import requests
from bs4 import BeautifulSoup

PAGE = "https://rivals.gs/cosmetics/hero-head-icon/"
PROJECT = Path(__file__).resolve().parents[2]
OUT = PROJECT / "static" / "hero-avatars"

# Current roster, in release order through Nightcrawler.
HEROES = [
    "Adam Warlock", "Black Panther", "Black Widow", "Captain America",
    "Cloak & Dagger", "Doctor Strange", "Groot", "Hawkeye", "Hela", "Hulk",
    "Iron Fist", "Iron Man", "Jeff the Land Shark", "Loki", "Luna Snow",
    "Magik", "Magneto", "Mantis", "Moon Knight", "Namor", "Peni Parker",
    "Psylocke", "The Punisher", "Rocket Raccoon", "Scarlet Witch",
    "Spider-Man", "Squirrel Girl", "Star-Lord", "Storm", "Thor", "Venom",
    "Winter Soldier", "Wolverine", "Mister Fantastic", "Invisible Woman",
    "Human Torch", "The Thing", "Emma Frost", "Ultron", "Phoenix", "Blade",
    "Angela", "Daredevil", "Gambit", "Rogue", "Deadpool", "Elsa Bloodstone",
    "White Fox", "Black Cat", "Devil Dinosaur", "Cyclops", "Jubilee",
    "The Hood", "Gorr The God Butcher", "Nightcrawler",
]

def slug(name):
    s = name.lower().replace("&", "and")
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (compatible; AvatarPackDownloader/1.0)"
    response = session.get(PAGE, timeout=30)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")

    # The catalog labels its entries with hero name + rarity/type.
    # Select only the default avatar entry for each hero.
    found = {}
    for node in soup.find_all(["a", "img"]):
        label = " ".join([
            node.get_text(" ", strip=True),
            node.get("alt", ""),
            node.get("title", ""),
            node.get("aria-label", ""),
        ]).strip()
        if not label:
            continue
        for hero in HEROES:
            if hero.casefold() in label.casefold() and "default avatar" in label.casefold():
                candidates = []
                if node.name == "img":
                    candidates.append(node.get("src") or node.get("data-src"))
                    parent = node.find_parent("a")
                    if parent:
                        candidates.append(parent.get("href"))
                else:
                    candidates.append(node.get("href"))
                    img = node.find("img")
                    if img:
                        candidates.append(img.get("src") or img.get("data-src"))
                for candidate in candidates:
                    if candidate and re.search(r"\.(png|webp|jpe?g)(?:\?|$)", candidate, re.I):
                        found[hero] = urljoin(PAGE, candidate)
                        break

    missing = [h for h in HEROES if h not in found]
    if missing:
        print("Could not identify these default avatars from the page markup:")
        for hero in missing:
            print(" -", hero)
        print("The catalog may have changed; inspect", PAGE)

    downloaded = 0
    for hero in HEROES:
        url = found.get(hero)
        if not url:
            continue
        try:
            r = session.get(url, timeout=30)
            r.raise_for_status()
            suffix = Path(urlparse(url).path).suffix.lower() or ".webp"
            if suffix == ".jpeg":
                suffix = ".jpg"
            dest = OUT / f"{slug(hero)}{suffix}"
            dest.write_bytes(r.content)
            downloaded += 1
            print(f"[{downloaded:02d}/{len(HEROES)}] {hero}")
        except Exception as exc:
            print(f"FAILED: {hero}: {exc}")

    print(f"\nDownloaded {downloaded}/{len(HEROES)} avatars to: {OUT}")
    print("Source: rivals.gs avatar catalog. Check source terms before redistributing.")

if __name__ == "__main__":
    main()

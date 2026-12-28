#!/usr/bin/env python3
import shutil
import hashlib
from pathlib import Path

def get_file_hash(filepath, chunk_size=8192):
    """Bereken SHA256 hash van bestand"""
    sha256 = hashlib.sha256()
    with open(filepath, 'rb') as f:
        while chunk := f.read(chunk_size):
            sha256.update(chunk)
    return sha256.hexdigest()

src = Path('/mnt/data/fotos_sorted')
dst = Path('/mnt/data/fotos')

# Bouw index van bestaande bestanden in dst (bestandsnaam + hash)
existing = {}
for item in dst.rglob('*'):
    if item.is_file():
        try:
            file_hash = get_file_hash(item)
            existing[file_hash] = item
        except Exception as e:
            print(f"Error hashing {item}: {e}")

print(f"Found {len(existing)} existing files in destination")

# Verplaats unieke bestanden
moved = 0
skipped = 0

for item in sorted(src.rglob('*')):
    if item.is_file():
        try:
            file_hash = get_file_hash(item)
            
            if file_hash in existing:
                print(f"Duplicate skipped: {item.relative_to(src)}")
                skipped += 1
            else:
                # Behoud relatieve mappenstructuur
                rel_path = item.relative_to(src)
                dst_file = dst / rel_path
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                
                shutil.move(str(item), str(dst_file))
                existing[file_hash] = dst_file
                moved += 1
                print(f"Moved: {rel_path}")
                
        except Exception as e:
            print(f"Error processing {item}: {e}")

# Opruimen lege directories
for item in src.rglob('*'):
    if item.is_dir() and not list(item.iterdir()):
        item.rmdir()
        print(f"Removed empty dir: {item}")

print(f"\nSummary: {moved} moved, {skipped} duplicates skipped")
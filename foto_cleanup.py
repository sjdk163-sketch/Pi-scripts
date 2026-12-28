#!/usr/bin/env python3
"""
Foto cleanup met hash caching - verwijdert duplicaten in originele foto's
SKIP Immich folders (thumbs/, .cache/) voor veiligheid
"""

import hashlib
import shutil
import json
import os
from pathlib import Path
from collections import defaultdict
from datetime import datetime
import sys

HASH_CACHE_FILE = '.foto_cleanup_cache.json'

def get_file_hash(filepath, chunk_size=65536):
    """Bereken SHA256 hash van bestand"""
    sha256 = hashlib.sha256()
    try:
        with open(filepath, 'rb') as f:
            while chunk := f.read(chunk_size):
                sha256.update(chunk)
        return sha256.hexdigest()
    except (IOError, OSError) as e:
        print(f"Error reading {filepath}: {e}", file=sys.stderr)
        return None

def format_size(bytes):
    """Format bestandsgrootte leesbaar"""
    for unit in ['B', 'KB', 'MB', 'GB']:
        if bytes < 1024:
            return f"{bytes:.1f}{unit}"
        bytes /= 1024
    return f"{bytes:.1f}TB"

def should_skip_folder(path):
    """Check of folder geskipped moet worden (Immich cache)"""
    skip_folders = {'thumbs', '.cache', '.immich', 'cache'}
    return any(part in skip_folders for part in path.parts)

def load_hash_cache(cache_file):
    """Laad cached hashes"""
    if Path(cache_file).exists():
        try:
            with open(cache_file, 'r') as f:
                return json.load(f)
        except:
            return {}
    return {}

def save_hash_cache(hash_map, cache_file):
    """Slaag hashes op in JSON"""
    data = {}
    for file_hash, files in hash_map.items():
        data[file_hash] = [str(f) for f in files]
    
    with open(cache_file, 'w') as f:
        json.dump(data, f, indent=2)
    print(f"Cache saved: {cache_file}\n")

def find_and_cleanup_duplicates(directory, backup_dir=None, use_cache=True):
    """Vind en verwijder duplicates met optionele caching - SKIP Immich folders"""
    
    path = Path(directory)
    if not path.exists():
        print(f"Error: Directory {directory} not found", file=sys.stderr)
        sys.exit(1)
    
    # Maak backup folder aan
    if backup_dir is None:
        backup_dir = path.parent / f"{path.name}_duplicates_backup"
    else:
        backup_dir = Path(backup_dir)
    
    backup_dir.mkdir(parents=True, exist_ok=True)
    
    cache_file = path / HASH_CACHE_FILE
    
    print(f"Directory: {path}")
    print(f"Backup dir: {backup_dir}")
    print(f"Cache file: {cache_file}")
    print(f"Skip folders: thumbs/, .cache/, .immich/, cache/")
    print()
    
    # Verzamel foto's met hashes
    hash_map = defaultdict(list)
    extensions = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff', '.webp', '.raw', '.heic', '.mov', '.mp4', '.avi', '.mkv'}
    
    # Laad cache
    cached_hashes = {}
    if use_cache:
        cached_hashes = load_hash_cache(cache_file)
        if cached_hashes:
            print(f"Loaded {len(cached_hashes)} cached hashes\n")
    
    print("Scanning files (excluding Immich cache folders)...")
    total_files = 0
    skipped_folders = 0
    from_cache = 0
    newly_hashed = 0
    
    for item in sorted(path.rglob('*')):
        # Skip Immich folders
        if should_skip_folder(item):
            if item.is_dir() and 'thumbs' in item.parts:
                skipped_folders += 1
            continue
        
        if item.is_file() and item.suffix.lower() in extensions:
            total_files += 1
            
            # Check cache eerst
            file_key = str(item)
            file_hash = None
            
            if use_cache and file_key in cached_hashes:
                file_hash = cached_hashes[file_key]
                from_cache += 1
            else:
                # Herbereken hash
                file_hash = get_file_hash(item)
                if file_hash:
                    newly_hashed += 1
            
            if file_hash:
                hash_map[file_hash].append(item)
            
            if total_files % 100 == 0:
                print(f"  Processed {total_files} files ({from_cache} from cache, {newly_hashed} newly hashed)...")
    
    print(f"Total files: {total_files} ({from_cache} from cache, {newly_hashed} newly hashed)")
    print(f"Skipped Immich folders: {skipped_folders}\n")
    
    # Slaag cache op
    if newly_hashed > 0:
        save_hash_cache(hash_map, cache_file)
    
    # Filter duplicates
    duplicates = {h: files for h, files in hash_map.items() if len(files) > 1}
    
    if not duplicates:
        print("✓ Geen duplicates in originele foto's gevonden!")
        return 0, 0
    
    print(f"Found {len(duplicates)} duplicate groups in originele foto's\n")
    
    # Verwerk duplicates
    removed_count = 0
    removed_size = 0
    
    for idx, (file_hash, files) in enumerate(sorted(duplicates.items()), 1):
        # Sorteer op datum (oudste eerst), dan naam
        files_sorted = sorted(files, key=lambda x: (x.stat().st_mtime, str(x)))
        
        keep_file = files_sorted[0]  # Behoudt oudste
        duplicates_to_remove = files_sorted[1:]  # Rest verwijderen
        
        if idx % 100 == 0:
            print(f"Processing group {idx}/{len(duplicates)}...")
        
        for dup_file in duplicates_to_remove:
            size = dup_file.stat().st_size
            mtime = datetime.fromtimestamp(dup_file.stat().st_mtime).strftime('%Y-%m-%d %H:%M')
            
            # Behoud relatieve mapstructuur in backup
            rel_path = dup_file.relative_to(path)
            backup_file = backup_dir / rel_path
            backup_file.parent.mkdir(parents=True, exist_ok=True)
            
            try:
                shutil.move(str(dup_file), str(backup_file))
                removed_count += 1
                removed_size += size
                
                # Remove from cache
                file_key = str(dup_file)
                if file_key in cached_hashes:
                    del cached_hashes[file_key]
                
                if idx <= 10 or idx % 100 == 0:  # Toon eerst 10 en dan periodiek
                    print(f"  Group {idx}: Moved duplicate {dup_file.name} ({format_size(size)})")
                
            except Exception as e:
                print(f"    ✗ Error moving {rel_path}: {e}", file=sys.stderr)
    
    # Opruimen lege folders (niet Immich folders)
    print("\nCleaning up empty directories...")
    empty_count = 0
    for item in sorted(path.rglob('*'), reverse=True):
        if item.is_dir() and not should_skip_folder(item):
            try:
                if not list(item.iterdir()):
                    item.rmdir()
                    empty_count += 1
            except OSError:
                pass
    
    if empty_count > 0:
        print(f"Removed {empty_count} empty directories\n")
    
    # Update cache na cleanup
    if removed_count > 0:
        save_hash_cache(hash_map, cache_file)
    
    return removed_count, removed_size

def main():
    if len(sys.argv) < 2:
        print("Usage: python3 foto_cleanup.py <directory> [--backup BACKUP_DIR] [--no-cache]")
        print("Example: python3 foto_cleanup.py /mnt/data/fotos")
        print("Example: python3 foto_cleanup.py /mnt/data/fotos --backup /mnt/backup")
        print("\nNote: Immich cache folders (thumbs/, .cache/, etc) are automatically skipped!")
        sys.exit(1)
    
    directory = sys.argv[1]
    backup_dir = None
    use_cache = True
    
    # Parse arguments
    i = 2
    while i < len(sys.argv):
        if sys.argv[i] == '--backup' and i + 1 < len(sys.argv):
            backup_dir = sys.argv[i + 1]
            i += 2
        elif sys.argv[i] == '--no-cache':
            use_cache = False
            i += 1
        else:
            i += 1
    
    print("=" * 60)
    print("FOTO CLEANUP - ORIGINELE DUPLICATEN VERWIJDEREN")
    print("Immich folders blijven onaangeraakt!")
    print("=" * 60)
    print()
    
    removed_count, removed_size = find_and_cleanup_duplicates(
        directory, backup_dir, use_cache
    )
    
    print("=" * 60)
    print("SUMMARY")
    print("=" * 60)
    print(f"Duplicate files moved to backup: {removed_count}")
    print(f"Space freed: {format_size(removed_size)}")
    print()
    print("✓ Cleanup complete! Immich cache zal automatisch regenereren.")

if __name__ == '__main__':
    main()

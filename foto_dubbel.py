#!/usr/bin/env python3
"""
Foto duplicate finder - detecteert identieke foto's gebaseerd op SHA256 hash
Optimized voor Raspberry Pi 5 (lokale executie in plaats van SMB)
"""

import hashlib
import json
from pathlib import Path
from collections import defaultdict
import sys
from datetime import datetime

def get_file_hash(filepath, chunk_size=65536):
    """Bereken SHA256 hash van bestand (memory-efficient)"""
    sha256 = hashlib.sha256()
    try:
        with open(filepath, 'rb') as f:
            while chunk := f.read(chunk_size):
                sha256.update(chunk)
        return sha256.hexdigest()
    except (IOError, OSError) as e:
        print(f"Error reading {filepath}: {e}", file=sys.stderr)
        return None

def find_duplicates(directory, extensions=None):
    """Vind alle duplicate foto's in directory"""
    if extensions is None:
        extensions = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff', '.webp', '.raw', '.heic'}
    
    path = Path(directory)
    if not path.exists():
        print(f"Error: Directory {directory} exists not", file=sys.stderr)
        sys.exit(1)
    
    print(f"Scanning directory: {path}")
    print(f"Extensions: {', '.join(sorted(extensions))}")
    print()
    
    # Verzamel alle foto's met hashes
    hash_map = defaultdict(list)
    total_files = 0
    skipped = 0
    
    for item in sorted(path.rglob('*')):
        if item.is_file() and item.suffix.lower() in extensions:
            total_files += 1
            file_hash = get_file_hash(item)
            
            if file_hash:
                hash_map[file_hash].append(item)
            else:
                skipped += 1
            
            if total_files % 100 == 0:
                print(f"Processed {total_files} files...", file=sys.stderr)
    
    print(f"Total files processed: {total_files} (skipped: {skipped})")
    print()
    
    # Filter nur duplicates
    duplicates = {h: files for h, files in hash_map.items() if len(files) > 1}
    
    return duplicates, hash_map

def format_size(bytes):
    """Format bestandsgrootte leesbaar"""
    for unit in ['B', 'KB', 'MB', 'GB']:
        if bytes < 1024:
            return f"{bytes:.1f}{unit}"
        bytes /= 1024
    return f"{bytes:.1f}TB"

def print_report(duplicates, hash_map):
    """Print gedetailleerd rapport van duplicates"""
    if not duplicates:
        print("✓ Geen duplicates gevonden!")
        return
    
    print(f"Found {len(duplicates)} duplicate groups:\n")
    
    total_duplicate_size = 0
    total_duplicate_count = 0
    
    for idx, (file_hash, files) in enumerate(sorted(duplicates.items()), 1):
        print(f"Group {idx}: {len(files)} identical files")
        print(f"  Hash: {file_hash}")
        
        # Sorteer op path voor consistentie
        files_sorted = sorted(files)
        for file_path in files_sorted:
            size = file_path.stat().st_size
            mtime = datetime.fromtimestamp(file_path.stat().st_mtime).strftime('%Y-%m-%d %H:%M:%S')
            print(f"    [{format_size(size)}] {file_path.relative_to(file_path.parents[-2])} ({mtime})")
        
        group_size = files_sorted[0].stat().st_size * (len(files) - 1)
        total_duplicate_size += group_size
        total_duplicate_count += len(files) - 1
        print()
    
    print(f"Summary:")
    print(f"  Duplicate groups: {len(duplicates)}")
    print(f"  Duplicate files: {total_duplicate_count}")
    print(f"  Wasted space: {format_size(total_duplicate_size)}")

def export_json(duplicates, output_file):
    """Exporteer duplicates naar JSON voor verdere verwerking"""
    data = {}
    for file_hash, files in duplicates.items():
        data[file_hash] = [str(f) for f in sorted(files)]
    
    with open(output_file, 'w') as f:
        json.dump(data, f, indent=2)
    
    print(f"Exported to {output_file}")

def main():
    if len(sys.argv) < 2:
        print("Usage: python3 foto_dubbel.py <directory> [--export JSON_FILE]")
        print("Example: python3 foto_dubbel.py /mnt/data/fotos")
        print("Example: python3 foto_dubbel.py /mnt/data/fotos --export duplicates.json")
        sys.exit(1)
    
    directory = sys.argv[1]
    export_file = None
    
    if '--export' in sys.argv:
        export_idx = sys.argv.index('--export')
        if export_idx + 1 < len(sys.argv):
            export_file = sys.argv[export_idx + 1]
    
    print("=" * 60)
    print("FOTO DUPLICATE FINDER")
    print("=" * 60)
    print()
    
    duplicates, hash_map = find_duplicates(directory)
    print_report(duplicates, hash_map)
    
    if export_file:
        print()
        export_json(duplicates, export_file)

if __name__ == '__main__':
    main()

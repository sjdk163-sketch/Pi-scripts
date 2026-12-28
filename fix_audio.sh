#!/bin/bash
#
# fix_multi_audio_v2.sh
# Scant een filmmap (MKV, MP4, AVI) op bestanden met meerdere audiosporen
# en behoudt alleen de voorkeurstaal, via streamcopy (geen kwaliteitsverlies,
# zeer snel, geen CPU-belasting) zodat Jellyfin op de Pi5 Direct Play/remux
# kan doen i.p.v. zwaar te transcoderen.
#
# Gebruik:
#   ./fix_multi_audio_v2.sh /media/HDD/Films
#   DRY_RUN=1 ./fix_multi_audio_v2.sh /media/HDD/Films   # testrun, geen wijzigingen
#
# Vereist: ffprobe, ffmpeg, python3

set -uo pipefail

LIBRARY_DIR="${1:-/media/HDD/Films}"
LOG_DIR="/home/pi/logs"
LOG_FILE="$LOG_DIR/fix_multi_audio_$(date +%Y%m%d_%H%M%S).log"
PREFERRED_LANGS=("eng" "en" "nld" "nl" "dut")
DRY_RUN="${DRY_RUN:-0}"
EXTENSIONS=("mkv" "mp4" "avi")

mkdir -p "$LOG_DIR"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG_FILE"
}

log "=== Start scan: $LIBRARY_DIR (DRY_RUN=$DRY_RUN) ==="

for cmd in ffprobe ffmpeg python3; do
    if ! command -v "$cmd" &>/dev/null; then
        log "FOUT: $cmd niet gevonden. Installeer met: sudo apt install ffmpeg"
        exit 1
    fi
done

total_files=0
fixed_files=0
skipped_files=0
error_files=0

# find-expressie opbouwen voor meerdere extensies
find_args=()
for ext in "${EXTENSIONS[@]}"; do
    [ ${#find_args[@]} -gt 0 ] && find_args+=(-o)
    find_args+=(-iname "*.${ext}")
done

while IFS= read -r -d '' file; do
    total_files=$((total_files + 1))
    ext="${file##*.}"
    log "--- Bekijk: $file"

    probe_json=$(ffprobe -v quiet -print_format json -show_streams "$file" 2>/dev/null)
    if [ -z "$probe_json" ]; then
        log "  FOUT: ffprobe kon bestand niet lezen, overslaan"
        error_files=$((error_files + 1))
        continue
    fi

    # audio streams ophalen: ffmpeg-stream-index (relatief, per type) | taal
    audio_info=$(echo "$probe_json" | python3 -c "
import json, sys
data = json.load(sys.stdin)
audio_idx = 0
for s in data.get('streams', []):
    if s.get('codec_type') == 'audio':
        lang = s.get('tags', {}).get('language', 'und')
        print(f'{audio_idx}|{lang}')
        audio_idx += 1
")

    audio_count=$(echo "$audio_info" | grep -c . || true)

    if [ "$audio_count" -le 1 ]; then
        log "  OK: slechts $audio_count audiospoor, geen actie nodig"
        skipped_files=$((skipped_files + 1))
        continue
    fi

    log "  Gevonden: $audio_count audiosporen -> $(echo "$audio_info" | tr '\n' ' ')"

    chosen_idx=""
    for pref in "${PREFERRED_LANGS[@]}"; do
        match=$(echo "$audio_info" | grep -i "|$pref$" | head -1 | cut -d'|' -f1)
        if [ -n "$match" ]; then
            chosen_idx="$match"
            chosen_lang="$pref"
            break
        fi
    done

    if [ -z "$chosen_idx" ]; then
        chosen_idx=$(echo "$audio_info" | head -1 | cut -d'|' -f1)
        chosen_lang="onbekend (fallback eerste spoor)"
    fi

    log "  Gekozen audiospoor (relatieve index) $chosen_idx ($chosen_lang)"

    tmp_file="${file%.*}_fixed.${ext}.tmp.${ext}"

    if [ "$DRY_RUN" = "1" ]; then
        log "  DRY RUN: zou remuxen naar audiospoor index $chosen_idx"
        fixed_files=$((fixed_files + 1))
        continue
    fi

    # streamcopy: video 1:1, gekozen audiospoor, alle ondertitels (indien container dat ondersteunt)
    # tijdslimiet naar grootte: 60 s per GB, minimaal 600 s (vangnet tegen vastlopers)
    size_gb=$(( $(stat -c %s "$file") / 1000000000 ))
    limit=$(( size_gb * 60 ))
    [ "$limit" -lt 600 ] && limit=600
    log "  Remux ($size_gb GB, tijdslimiet ${limit}s)"
    if timeout "$limit" ffmpeg -y -nostdin -i "$file" \
        -map 0:v -map "0:a:${chosen_idx}" -map 0:s? \
        -c copy \
        "$tmp_file" < /dev/null >> "$LOG_FILE" 2>&1; then
        mv "$tmp_file" "$file"
        log "  SUCCES: origineel vervangen door versie met alleen audiospoor $chosen_idx"
        fixed_files=$((fixed_files + 1))
    else
        log "  FOUT: ffmpeg remux mislukt, origineel NIET aangeraakt"
        rm -f "$tmp_file"
        error_files=$((error_files + 1))
    fi
done < <(find "$LIBRARY_DIR" -type f \( "${find_args[@]}" \) -print0)

log "=== Klaar. Totaal: $total_files | Gefixt: $fixed_files | Overgeslagen: $skipped_files | Fouten: $error_files ==="
log "Volledig log: $LOG_FILE"

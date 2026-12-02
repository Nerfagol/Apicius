#!/bin/bash
set -euo pipefail

umask 077
backup_dir="${BACKUP_DIR:-/backups}"
upload_dir="${UPLOAD_DIR:-/uploads}"
retention_days="${BACKUP_RETENTION_DAYS:-30}"
interval_seconds="${BACKUP_INTERVAL_SECONDS:-86400}"

mkdir -p "$backup_dir"

while true; do
  timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
  work_dir="$(mktemp -d "$backup_dir/.backup-${timestamp}-XXXXXX")"
  dump_path="$work_dir/family-kbju-${timestamp}.dump"
  upload_path="$work_dir/family-kbju-uploads-${timestamp}.tar.gz"
  checksum_path="$work_dir/SHA256SUMS.txt"

  cleanup() {
    rm -rf -- "$work_dir"
  }
  trap cleanup EXIT

  pg_dump --format=custom --compress=9 --file="$dump_path"
  pg_restore --list "$dump_path" >/dev/null
  tar --create --gzip --file="$upload_path" --directory="$upload_dir" .
  (
    cd "$work_dir"
    sha256sum "$(basename "$dump_path")" "$(basename "$upload_path")" >SHA256SUMS.txt
    sha256sum -c "$(basename "$checksum_path")" >/dev/null
  )

  mv "$dump_path" "$backup_dir/"
  mv "$upload_path" "$backup_dir/"
  mv "$checksum_path" "$backup_dir/family-kbju-${timestamp}-SHA256SUMS.txt"
  touch "$backup_dir/.last-success"
  trap - EXIT
  rm -rf -- "$work_dir"

  find "$backup_dir" -maxdepth 1 -type f \
    \( -name "family-kbju-*.dump" -o -name "family-kbju-uploads-*.tar.gz" \
       -o -name "family-kbju-*-SHA256SUMS.txt" \) \
    -mtime "+$retention_days" -delete

  if [ "${BACKUP_ONCE:-false}" = true ]; then
    break
  fi

  sleep "$interval_seconds"
done

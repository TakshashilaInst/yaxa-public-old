#!/bin/bash
# Daily backup of Yaxa's data (logins, student work, cohorts, settings, usage log) to /home/yaxa/backups.
# Leaves out what can be rebuilt: the library search index (knowledge_bases) and the parse cache.
# Keeps the newest 7. These copies are on the same server: they undo mistakes, not a lost server.
# Run by yaxa-backup.timer as the yaxa user. The health page warns when the newest copy is over 36 hours old.
set -euo pipefail
HOME_DIR="${DEEPTUTOR_HOME:-/home/yaxa/yaxa-home}"
DEST="${YAXA_BACKUP_DIR:-/home/yaxa/backups}"
mkdir -p "$DEST" && chmod 700 "$DEST"
umask 077
out="$DEST/yaxa-data-$(date +%Y-%m-%d).tar.gz"
tar -czf "$out.part" -C "$HOME_DIR" --exclude=data/knowledge_bases --exclude=data/parse_cache data secrets
mv "$out.part" "$out"
ls -1t "$DEST"/yaxa-data-*.tar.gz | tail -n +8 | xargs -r rm -f
echo "backup: $out ($(du -h "$out" | cut -f1))"

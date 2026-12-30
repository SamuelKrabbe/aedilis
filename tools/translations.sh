#!/usr/bin/env bash
# Collects every text of the app, updates po/*.po and builds what the app reads.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
find aedilis -name '*.py' | LC_ALL=C sort | xgettext --from-code=UTF-8 -L Python -k_ -kngettext:1,2 --no-location --no-wrap --omit-header -f - -o - |
    { printf 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'; cat; } > po/aedilis.pot
for file in po/*.po; do
    [[ -e "$file" ]] || continue
    msgmerge -q --no-wrap --no-fuzzy-matching --update --backup=none "$file" po/aedilis.pot
    language="$(basename "$file" .po)"
    mkdir -p "aedilis/locale/$language/LC_MESSAGES"
    msgfmt --check-format -o "aedilis/locale/$language/LC_MESSAGES/aedilis.mo" "$file"
    printf '%s: ' "$language"; msgfmt --statistics -o /dev/null "$file" 2>&1
done

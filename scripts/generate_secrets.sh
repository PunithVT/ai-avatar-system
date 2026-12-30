#!/usr/bin/env bash
# Fill in SECRET_KEY and JWT_SECRET_KEY in an env file, each with its own
# random value.
#
#   bash scripts/generate_secrets.sh              # .env
#   bash scripts/generate_secrets.sh .env.prod
#
# Safe to run again: only values the app would refuse as placeholders (or a
# missing or empty key) are replaced. A real key is never touched, because
# changing it signs every user out.
set -euo pipefail

if [ $# -gt 0 ]; then
  ENV_FILE="$1"
else
  ENV_FILE="$(cd "$(dirname "$0")/.." && pwd)/.env"
fi

if [ ! -f "$ENV_FILE" ]; then
  echo "ERROR: $ENV_FILE not found. Create it first, e.g. cp .env.example .env" >&2
  exit 1
fi

# The value the app would read: last assignment wins; quotes, inline comments
# and Windows line endings are not part of it.
current_value() {
  awk -v key="$1" '
    { line = $0; sub(/\r$/, "", line); sub(/^[ \t]*(export[ \t]+)?/, "", line) }
    line ~ "^" key "[ \t]*=" {
      sub(/^[^=]*=[ \t]*/, "", line)
      quote = substr(line, 1, 1)
      if (quote == "\"" || quote == "\047") {
        line = substr(line, 2)
        if (index(line, quote)) line = substr(line, 1, index(line, quote) - 1)
      } else sub(/[ \t]+#.*$/, "", line)
      if (line ~ /^#/) line = ""
      value = line
    }
    END { print value }
  ' "$ENV_FILE"
}

# Keep in step with _PLACEHOLDER_SECRET_PREFIXES in backend/app/config.py.
is_placeholder() {
  case "$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')" in
    '' | generate-with* | replace_with* | your-* | your_* | change-this* | change_this* | '$('*) return 0 ;;
    *) return 1 ;;
  esac
}

TMP=""
trap '[ -z "$TMP" ] || rm -f "$TMP"' EXIT

for key in SECRET_KEY JWT_SECRET_KEY; do
  current="$(current_value "$key")"
  if ! is_placeholder "$current"; then
    if [ "${#current}" -lt 32 ]; then
      echo "WARNING: $key in $ENV_FILE is shorter than 32 characters, so the app will refuse to start." >&2
      echo "         It was left alone. To get a generated key, empty it ($key=) and run this again." >&2
    fi
    continue
  fi
  secret="$(openssl rand -hex 32)"
  # Written beside the original and moved over it, so an interruption cannot
  # leave half a file. `cp -p` keeps its permissions. (Not `sed -i`: the GNU
  # and macOS versions disagree on its arguments.) The value travels in the
  # environment rather than in the arguments, which `ps` shows to everyone.
  TMP="$(mktemp "$ENV_FILE.XXXXXX")"
  cp -p "$ENV_FILE" "$TMP"
  SECRET="$secret" awk -v key="$key" '
    $0 ~ "^[ \t]*(export[ \t]+)?" key "[ \t]*=" {
      if (!done) print key "=" ENVIRON["SECRET"]
      done = 1
      next
    }
    { print }
    END { if (!done) print key "=" ENVIRON["SECRET"] }
  ' "$ENV_FILE" > "$TMP"
  mv "$TMP" "$ENV_FILE"
  TMP=""
  echo "Generated $key in $ENV_FILE"
done

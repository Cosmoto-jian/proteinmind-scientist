#!/usr/bin/env bash
# Copy the cv interpreter and standard library without opening /home/ubuntu.
set -euo pipefail
cv=/home/ubuntu/miniforge3/envs/cv
base=/srv/proteinmind/python312
version=$("$cv/bin/python" -c 'import platform; print(platform.python_version())')
[[ "$version" == 3.12.15 ]] || { echo "Expected cv Python 3.12.15; found $version" >&2; exit 1; }
install -d -m 0755 "$base/bin" "$base/lib/python3.12"
install -m 0755 "$cv/bin/python3.12" "$base/bin/python3.12"
ln -sfn python3.12 "$base/bin/python3"
ln -sfn python3.12 "$base/bin/python"
rsync -rt --exclude site-packages --exclude __pycache__ "$cv/lib/python3.12/" "$base/lib/python3.12/"
# Copy only shared libraries used by the interpreter and standard extension modules.
# Dereference each SONAME, so the private prefix has no links into the home directory.
while IFS= read -r library; do
    install -m 0755 "$library" "$base/lib/$(basename "$library")"
done < <(ldd "$cv/bin/python3.12" "$cv"/lib/python3.12/lib-dynload/*.so | \
    awk -v prefix="$cv/" '$2 == "=>" && index($3, prefix) == 1 {print $3}' | sort -u)
sudo -u proteinmind "$base/bin/python" -I -c \
    'import bz2, ctypes, hashlib, lzma, sqlite3, ssl, sys, zlib; assert sys.version_info[:3] == (3,12,15)'

#!/bin/bash
# Double-click to turn a DRM-free EPUB or text file into an audiobook with your Mac's voices.
cd "$(dirname "$0")"
clear
echo "Read Aloud audiobook maker"
echo
if ! /usr/bin/python3 -c 'import sys' >/dev/null 2>&1; then
  echo "Your Mac needs Apple's free command line tools first. A window will offer to install them."
  echo "When that finishes, double-click this file again."
  xcode-select --install 2>/dev/null
  read -n1 -s -p "Press any key to close."; exit 0
fi
FILE=$(osascript -e 'POSIX path of (choose file with prompt "Choose a book to turn into an audiobook (EPUB, TXT or Markdown):")' 2>/dev/null) || exit 0
CHOICE=$(osascript -e 'button returned of (display dialog "Start with a short sample to check the voices, or make the whole book? The whole book can take an hour or more. Your Mac will stay awake while it works." buttons {"Cancel", "Short sample", "Whole book"} default button "Whole book")' 2>/dev/null) || exit 0
if [ "$CHOICE" = "Short sample" ]; then EXTRA="--sample"; else EXTRA=""; fi
caffeinate -i /usr/bin/python3 make_audiobook.py "$FILE" $EXTRA
echo
read -n1 -s -p "Finished. Press any key to close this window."

#!/usr/bin/env bash
# Bootstraps everything needed (system deps, venv, python packages) and runs downloader.py.
# Usage: ./setup_and_run.sh <source> [downloader.py options...]
# Example: ./setup_and_run.sh "https://www.youtube.com/@Mridulras/videos" -o downloads -q 1080 --min-views 2000 -w 4
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [ "$#" -eq 0 ]; then
    echo "Usage: $0 <source-url-or-txt-file> [downloader.py options...]"
    echo "Example: $0 \"https://www.youtube.com/@Mridulras/videos\" -o downloads -q 1080 --min-views 2000 -w 4"
    exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "ffmpeg not found, installing..."
    if command -v apt-get >/dev/null 2>&1; then
        sudo apt-get update -y
        sudo apt-get install -y ffmpeg python3-venv python3-pip
    else
        echo "ffmpeg is required but no supported package manager was found. Install ffmpeg manually and re-run."
        exit 1
    fi
fi

if [ ! -d ".venv" ]; then
    echo "Creating virtual environment..."
    python3 -m venv .venv
fi

echo "Installing Python dependencies..."
./.venv/bin/pip install --quiet --upgrade pip
./.venv/bin/pip install --quiet -r requirements.txt

echo "Starting downloader..."
exec ./.venv/bin/python downloader.py "$@"

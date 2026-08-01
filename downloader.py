#!/usr/bin/env python3
"""Batch-download YouTube videos (with title + description) from a txt list, in parallel."""

import argparse
import concurrent.futures
import os
import random
import re
import sys
import threading
import time

import yt_dlp
from openpyxl import Workbook

print_lock = threading.Lock()


def log(msg):
    with print_lock:
        print(msg, flush=True)


class RateLimiter:
    """Serializes request start times across all worker threads with a randomized gap,
    so parallel workers don't hammer YouTube in a burst that triggers IP throttling/bot checks."""

    def __init__(self, min_interval: float = 0.0, max_interval: float = 0.0):
        self.min_interval = min_interval
        self.max_interval = max(max_interval, min_interval)
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait(self):
        if self.max_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            delay = self._next_allowed - now
            if delay > 0:
                time.sleep(delay)
                now = time.monotonic()
            self._next_allowed = now + random.uniform(self.min_interval, self.max_interval)


def base_ydl_opts(cookiefile=None, cookies_from_browser=None):
    opts = {"quiet": True, "no_warnings": True, "noprogress": True}
    if cookiefile:
        opts["cookiefile"] = cookiefile
    if cookies_from_browser:
        opts["cookiesfrombrowser"] = (cookies_from_browser,)
    return opts


def sanitize_folder_name(name: str, max_len: int = 150) -> str:
    name = re.sub(r'[\\/:*?"<>|]', "_", name).strip()
    name = re.sub(r"\s+", " ", name)
    return name[:max_len].rstrip() or "untitled"


def read_urls(path: str):
    urls = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            urls.append(line)
    return urls


def expand_urls(urls, min_views=None, cookiefile=None, cookies_from_browser=None):
    """Expand any channel/playlist URLs into individual video URLs. Plain video URLs pass through unchanged.
    If min_views is set, videos with fewer views are skipped (using view counts from the channel listing)."""
    expanded = []
    for url in urls:
        try:
            opts = {
                **base_ydl_opts(cookiefile, cookies_from_browser),
                "extract_flat": "in_playlist",
                "skip_download": True,
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)

            entries = info.get("entries") if info else None
            if entries is not None:
                count = 0
                skipped = 0
                for entry in entries:
                    if not entry:
                        continue
                    views = entry.get("view_count")
                    if min_views is not None and (views is None or views < min_views):
                        skipped += 1
                        continue
                    entry_url = entry.get("url")
                    vid = entry.get("id")
                    if entry_url and entry_url.startswith("http"):
                        expanded.append(entry_url)
                        count += 1
                    elif vid:
                        expanded.append(f"https://www.youtube.com/watch?v={vid}")
                        count += 1
                suffix = f" (skipped {skipped} with < {min_views} views)" if min_views is not None else ""
                log(f"Expanded channel/playlist URL into {count} video(s){suffix}: {url}")
            else:
                views = info.get("view_count") if info else None
                if min_views is not None and views is not None and views < min_views:
                    log(f"Skipping (views {views} < {min_views}): {url}")
                else:
                    expanded.append(url)
        except Exception as e:
            log(f"WARNING: could not expand '{url}' as a channel/playlist ({e}); treating it as a single video")
            expanded.append(url)
    return expanded


def write_xlsx(records, path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Videos"
    ws.append(["Link", "Title", "Description", "Video ID"])
    for r in records:
        ws.append([r["url"], r["title"], r["description"], r["video_id"]])
    for col, width in zip("ABCD", (45, 40, 60, 15)):
        ws.column_dimensions[col].width = width
    wb.save(path)


def download_one(
    url: str,
    output_dir: str,
    quality: str,
    audio_only: bool,
    index: int,
    total: int,
    rate_limiter: RateLimiter,
    cookiefile=None,
    cookies_from_browser=None,
):
    prefix = f"[{index}/{total}]"
    try:
        probe_opts = {
            **base_ydl_opts(cookiefile, cookies_from_browser),
            "skip_download": True,
            "noplaylist": True,
        }
        rate_limiter.wait()
        with yt_dlp.YoutubeDL(probe_opts) as probe:
            info = probe.extract_info(url, download=False)

        if info is None:
            log(f"{prefix} FAILED (no info): {url}")
            return {"url": url, "status": "failed", "error": "no info returned"}

        title = info.get("title") or "untitled"
        video_id = info.get("id") or "unknown"
        description = info.get("description") or ""

        folder_name = f"{sanitize_folder_name(title)} [{video_id}]"
        video_dir = os.path.join(output_dir, folder_name)
        os.makedirs(video_dir, exist_ok=True)

        with open(os.path.join(video_dir, "title.txt"), "w", encoding="utf-8") as f:
            f.write(title + "\n")

        with open(os.path.join(video_dir, "description.txt"), "w", encoding="utf-8") as f:
            f.write(description + "\n")

        log(f"{prefix} Downloading: {title}")

        if audio_only:
            dl_opts = {
                **base_ydl_opts(cookiefile, cookies_from_browser),
                "noplaylist": True,
                "format": "bestaudio/best",
                "outtmpl": os.path.join(video_dir, "audio.%(ext)s"),
                "postprocessors": [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }],
                "retries": 5,
                "fragment_retries": 5,
            }
        else:
            if quality == "best":
                fmt = "bestvideo+bestaudio/best"
            else:
                fmt = f"bestvideo[height<={quality}]+bestaudio/best[height<={quality}]"
            dl_opts = {
                **base_ydl_opts(cookiefile, cookies_from_browser),
                "noplaylist": True,
                "format": fmt,
                "outtmpl": os.path.join(video_dir, "video.%(ext)s"),
                "merge_output_format": "mp4",
                "retries": 5,
                "fragment_retries": 5,
            }

        rate_limiter.wait()
        with yt_dlp.YoutubeDL(dl_opts) as ydl:
            ydl.download([url])

        log(f"{prefix} Done: {title}")
        return {
            "url": url,
            "status": "success",
            "title": title,
            "description": description,
            "video_id": video_id,
            "folder": video_dir,
        }

    except Exception as e:
        log(f"{prefix} FAILED: {url} -> {e}")
        return {"url": url, "status": "failed", "error": str(e)}


def main():
    parser = argparse.ArgumentParser(
        description="Download YouTube videos in parallel, saving title & description alongside each video."
    )
    parser.add_argument("source", help="Path to a txt file of YouTube URLs, OR a single video/playlist/channel URL")
    parser.add_argument("-o", "--output", default="downloads", help="Output directory (default: downloads)")
    parser.add_argument("-w", "--workers", type=int, default=4, help="Number of parallel downloads (default: 4)")
    parser.add_argument("-q", "--quality", default="1080", help="Max video height, e.g. 720, 1080, or 'best' (default: 1080)")
    parser.add_argument("--audio-only", action="store_true", help="Download audio only, saved as mp3")
    parser.add_argument("--min-views", type=int, default=None, help="Skip videos with fewer than this many views (channel/playlist sources only)")
    parser.add_argument("--sleep-interval", type=float, default=3.0, help="Minimum seconds to wait between requests, randomized (default: 3, use 0 to disable)")
    parser.add_argument("--max-sleep-interval", type=float, default=7.0, help="Maximum seconds to wait between requests, randomized (default: 7)")
    parser.add_argument("--cookies", metavar="FILE", default=None, help="Path to a Netscape-format cookies.txt file, for authenticated requests")
    parser.add_argument("--cookies-from-browser", metavar="BROWSER", default=None, help="Load cookies from a local browser instead (e.g. chrome, firefox, edge, brave)")
    args = parser.parse_args()

    if os.path.isfile(args.source):
        raw_urls = read_urls(args.source)
    else:
        raw_urls = [args.source.strip()]

    if not raw_urls:
        print("No URLs found in input.")
        sys.exit(1)

    log("Resolving input URL(s) (expanding any channel/playlist links)...")
    urls = expand_urls(
        raw_urls,
        min_views=args.min_views,
        cookiefile=args.cookies,
        cookies_from_browser=args.cookies_from_browser,
    )
    if not urls:
        print("No videos found to download.")
        sys.exit(1)

    os.makedirs(args.output, exist_ok=True)
    total = len(urls)
    log(
        f"Found {total} video(s) total. Downloading with {args.workers} parallel workers "
        f"(max quality: {args.quality}p, sleep {args.sleep_interval}-{args.max_sleep_interval}s between requests)..."
    )

    rate_limiter = RateLimiter(args.sleep_interval, args.max_sleep_interval)

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = [
            executor.submit(
                download_one,
                url,
                args.output,
                args.quality,
                args.audio_only,
                i + 1,
                total,
                rate_limiter,
                args.cookies,
                args.cookies_from_browser,
            )
            for i, url in enumerate(urls)
        ]
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())

    succeeded = [r for r in results if r["status"] == "success"]
    failed = [r for r in results if r["status"] == "failed"]

    log("")
    log(f"Summary: {len(succeeded)} succeeded, {len(failed)} failed out of {total}")
    if failed:
        log("Failed URLs:")
        for r in failed:
            log(f"  - {r['url']}: {r['error']}")

    if succeeded:
        xlsx_path = os.path.join(args.output, "metadata.xlsx")
        write_xlsx(succeeded, xlsx_path)
        log(f"Saved metadata sheet: {xlsx_path}")


if __name__ == "__main__":
    main()

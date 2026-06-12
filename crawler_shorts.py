#!/usr/bin/env python3
"""Douyin Short Video Crawler.

Searches or monitors Douyin creators for short vertical food videos (<= 60s)
and outputs them to list_video.json for batch dubbing.
"""
import argparse
import json
import os
import re
import sys
import time
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
)

def parse_duration(text: str) -> int | None:
    """Parse duration string like '00:45' or '01:12' into seconds."""
    # Matches patterns like 00:45 or 1:30
    matches = re.findall(r'\b(\d{1,2}):(\d{2})\b', text)
    if not matches:
        return None
    for m in matches:
        m_val, s_val = int(m[0]), int(m[1])
        if m_val < 60 and s_val < 60:
            return m_val * 60 + s_val
    return None

def solve_captcha_prompt(page, headless: bool) -> bool:
    """Check if captcha intermediate page is shown and handle it."""
    title = page.title() or ""
    if "验证码" in title or "security" in page.url or page.query_selector("div.captcha-container") or page.query_selector("iframe[src*='captcha']"):
        print("\n[!] WARNING: Douyin Captcha / Verification page detected.")
        if headless:
            print("[!] ERROR: Script is running in HEADLESS mode and cannot solve the captcha.")
            print("[!] Please run the script in HEADED mode by adding the '--headed' flag.")
            return False
        else:
            print("[!] ACTION REQUIRED: Please solve the slider/captcha in the browser window manually.")
            print("[!] Waiting for you to solve the captcha (timeout 120s)...")
            # Poll page title and URL until verification is bypassed
            for _ in range(240):
                time.sleep(0.5)
                new_title = page.title() or ""
                if "验证码" not in new_title and "security" not in page.url:
                    print("[+] Verification bypassed successfully!")
                    return True
            print("[!] Timeout waiting for captcha solution.")
            return False
    return True

def crawl_douyin(
    keyword: str | None,
    creators_file: str | None,
    limit: int,
    max_duration: int,
    output_file: str,
    headed: bool
):
    launch_args = [
        "--disable-blink-features=AutomationControlled",
        "--disable-features=IsolateOrigins,site-per-process",
    ]
    
    # Resolve creators
    creator_urls = []
    if not keyword:
        # Load creators file
        c_file = creators_file or "creators.json"
        if not os.path.exists(c_file) and creators_file is None:
            c_file = "creators.example.json"
            
        if os.path.exists(c_file):
            print(f"[*] Loading creator profiles from: {c_file}")
            with open(c_file, "r", encoding="utf-8") as f:
                creator_urls = json.load(f)
        else:
            print(f"[!] Creator list file not found: {c_file}")
            print("[*] Please create 'creators.json' or run with --keyword '<search_term>'")
            sys.exit(1)

    print("[*] Launching Playwright browser...")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed, args=launch_args)
        context = browser.new_context(
            user_agent=_UA,
            viewport={"width": 1280, "height": 800},
            locale="zh-CN",
        )
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        page = context.new_page()

        results = []
        urls_to_visit = []

        if keyword:
            # Search mode
            search_url = f"https://www.douyin.com/search/{keyword}?type=video"
            urls_to_visit.append((search_url, f"Search: {keyword}"))
        else:
            # Creator monitoring mode
            for url in creator_urls:
                urls_to_visit.append((url, f"Creator Profile: {url}"))

        for target_url, description in urls_to_visit:
            print(f"\n[*] Visiting {description}...")
            try:
                page.goto(target_url, wait_until="domcontentloaded", timeout=40000)
                page.wait_for_timeout(3000)  # Wait for scripts to execute
                
                # Check for captcha
                if not solve_captcha_prompt(page, headless=not headed):
                    continue
                
                # Wait for page to settle and navigate back to the results after captcha resolution
                page.wait_for_timeout(5000)
                
                # Scroll down slightly to trigger loading more elements
                try:
                    page.evaluate("window.scrollTo(0, 500)")
                    page.wait_for_timeout(2000)
                except Exception as eval_err:
                    print(f"[*] Settle-down scroll warning: {eval_err}")

                # Query all links matching Douyin videos
                anchors = page.query_selector_all("a[href*='/video/']")
                print(f"[+] Found {len(anchors)} potential video links on page.")
                
                if len(anchors) == 0:
                    try:
                        page.screenshot(path="debug_search.png")
                        with open("debug_search.html", "w", encoding="utf-8") as f:
                            f.write(page.content())
                        print("[!] Debug files saved: debug_search.png and debug_search.html")
                    except Exception as debug_err:
                        print(f"[!] Failed to save debug files: {debug_err}")

                seen_video_ids = set()
                count_added = 0

                for a in anchors:
                    if count_added >= limit:
                        break

                    href = a.get_attribute("href") or ""
                    # Match video ID
                    match = re.search(r'/video/(\d+)', href)
                    if not match:
                        continue
                    video_id = match.group(1)
                    if video_id in seen_video_ids:
                        continue
                    seen_video_ids.add(video_id)

                    canonical_url = f"https://www.douyin.com/video/{video_id}"

                    # 1. Filter by aspect ratio (bounding box check)
                    box = a.bounding_box()
                    if box:
                        width, height = box["width"], box["height"]
                        # Vertical short video should be taller than wide
                        is_vertical = height > width
                        if not is_vertical:
                            # Skip horizontal video
                            continue
                    
                    # 2. Filter by duration (parse text inside card)
                    # We look at the anchor text or surrounding card text
                    card_text = ""
                    try:
                        # Get closest list item or container element
                        card = page.evaluate_handle("el => el.closest('li') || el.closest('div[data-e2e=\"user-post-cell\"]') || el.parentElement", a)
                        card_element = card.as_element()
                        if card_element:
                            card_text = card_element.inner_text() or ""
                    except Exception:
                        card_text = a.inner_text() or ""

                    duration_sec = parse_duration(card_text)
                    
                    # Log finding
                    title_snippet = card_text.replace("\n", " ").strip()[:50]
                    duration_str = f"{duration_sec}s" if duration_sec else "unknown"
                    print(f"  Found video {video_id}: duration={duration_str}, preview='{title_snippet}'")

                    if duration_sec is not None and duration_sec > max_duration:
                        # Skip long videos
                        continue

                    # Video is short and vertical, add to queue
                    results.append({
                        "url": canonical_url,
                        "source_lang": "zh",
                        "voice": "male"
                    })
                    count_added += 1
                    print(f"    [ADDED] -> {canonical_url}")

            except Exception as e:
                print(f"[!] Error processing {target_url}: {e}")

        browser.close()

    print(f"\n[*] Finished crawling. Found {len(results)} matching short vertical videos.")
    
    # Save to JSON
    if results:
        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print(f"[+] Saved {len(results)} URLs to: {output_file}")
        print(f"[+] You can now run batch dubbing with: .venv/bin/python batch_run_json.py --json {output_file}")
    else:
        print("[!] No new short vertical videos matching filters were found.")

def main():
    parser = argparse.ArgumentParser(description="Scrape Douyin for short vertical food videos.")
    parser.add_argument("--keyword", help="Search keyword (e.g. 美食, 探店). If set, search mode will be used.")
    parser.add_argument("--creators-file", help="JSON file containing creator profile URLs to monitor (default: creators.json).")
    parser.add_argument("--limit", type=int, default=5, help="Max videos to extract per creator or search query (default: 5).")
    parser.add_argument("--max-duration", type=int, default=60, help="Maximum video duration in seconds (default: 60).")
    parser.add_argument("--output", default="list_video.json", help="Output JSON file path (default: list_video.json).")
    parser.add_argument("--headed", action="store_true", help="Run Playwright browser in headed mode to solve captchas manually.")
    
    args = parser.parse_args()
    crawl_douyin(
        keyword=args.keyword,
        creators_file=args.creators_file,
        limit=args.limit,
        max_duration=args.max_duration,
        output_file=args.output,
        headed=args.headed
    )

if __name__ == "__main__":
    main()

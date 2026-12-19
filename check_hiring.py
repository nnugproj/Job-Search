#!/usr/bin/env python3
"""
check_hiring.py
Check companies from sponsors.csv for open career pages matching target
departments and junior-level keywords.

Usage:
    pip install pandas requests beautifulsoup4
    python check_hiring.py --input sponsors.csv --output hiring_matches.csv --top-only
"""

import argparse
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlparse

import pandas as pd
import requests
from bs4 import BeautifulSoup

# --- Keyword Configuration ---
HIRING_PATHS = [
    "/careers", "/career", "/jobs", "/vacancies",
    "/werken-bij", "/vacatures", "/join-us", "/work-with-us"
]

DEPT_KEYWORDS = [
    r"\bmarketing\b",
    r"\bgo-to-market\b",
    r"\bgtm\b",
    r"\bstrategy\b",
    r"\bstrategic\b",
    r"\bresearch\b",
    r"\banalyst\b",
    r"\badvertising\b",
    r"\bcommunications?\b",
    r"\bpr\b",
    r"\bbrand\b",
]

JUNIOR_KEYWORDS = [
    r"\bjunior\b",
    r"\bjr\.?\b",
    r"\bentry[- ]level\b",
    r"\bgraduate\b",
    r"\btrainee\b",
    r"\bstarter\b",
    r"\bassociate\b",
    r"\bintern(?:ship)?\b",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}

DEPT_RE = re.compile("|".join(DEPT_KEYWORDS), re.IGNORECASE)
JUNIOR_RE = re.compile("|".join(JUNIOR_KEYWORDS), re.IGNORECASE)
CAREER_LINK_RE = re.compile(
    r"(career|jobs?|vacanc|vacatur|werken[- ]?bij|join[- ]?us|hiring)",
    re.IGNORECASE,
)


def normalize_url(url: str) -> str:
    url = str(url).strip()
    if not url or url.lower() == "nan":
        return ""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def fetch_page(url: str, timeout: int = 8):
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
        if resp.status_code == 200 and "text/html" in resp.headers.get("Content-Type", ""):
            return resp.text, resp.url
    except requests.RequestException:
        pass
    return None, None


def find_career_url(base_url: str, html: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        text = a.get_text(" ", strip=True)
        if CAREER_LINK_RE.search(href) or CAREER_LINK_RE.search(text):
            full_url = urljoin(base_url, href)
            if urlparse(full_url).scheme in ("http", "https"):
                return full_url
    return None


def scan_company(row: dict, timeout: int = 8) -> dict | None:
    name = row.get("name", "")
    website = normalize_url(row.get("website_url", ""))
    if not website:
        return None

    html, final_url = fetch_page(website, timeout=timeout)
    if not html:
        return None

    career_url = find_career_url(final_url, html)
    target_url = career_url or final_url
    target_html = html

    # If a dedicated career link was found, fetch it
    if career_url and career_url != final_url:
        c_html, c_final = fetch_page(career_url, timeout=timeout)
        if c_html:
            target_html = c_html
            target_url = c_final
    else:
        # Fallback: probe a couple of common paths
        for path in HIRING_PATHS[:4]:
            probe = urljoin(final_url.rstrip("/") + "/", path.lstrip("/"))
            p_html, p_final = fetch_page(probe, timeout=5)
            if p_html:
                target_html = p_html
                target_url = p_final
                career_url = p_final
                break

    text = BeautifulSoup(target_html, "html.parser").get_text(" ", strip=True)
    dept_hits = sorted(set(m.group(0).lower() for m in DEPT_RE.finditer(text)))
    jr_hits = sorted(set(m.group(0).lower() for m in JUNIOR_RE.finditer(text)))

    if career_url or dept_hits or jr_hits:
        return {
            "name": name,
            "city": row.get("city", ""),
            "sector": row.get("sector", ""),
            "is_top_company": row.get("is_top_company", False),
            "website_url": website,
            "career_url": career_url or "",
            "dept_matches": ", ".join(dept_hits),
            "junior_matches": ", ".join(jr_hits),
            "has_career_page": bool(career_url),
        }
    return None


def main():
    parser = argparse.ArgumentParser(description="Check sponsors.csv for hiring & target roles.")
    parser.add_argument("--input", default="sponsors.csv", help="Path to sponsors CSV")
    parser.add_argument("--output", default="hiring_matches.csv", help="Path to output CSV")
    parser.add_argument("--top-only", action="store_true", help="Only scan is_top_company == True")
    parser.add_argument("--sector", default="", help="Filter by sector substring (e.g. Marketing)")
    parser.add_argument("--limit", type=int, default=0, help="Max companies to scan (0 = all)")
    parser.add_argument("--workers", type=int, default=12, help="Concurrent worker threads")
    args = parser.parse_args()

    df = pd.read_csv(args.input)
    if args.top_only and "is_top_company" in df.columns:
        df = df[df["is_top_company"] == True]
    if args.sector and "sector" in df.columns:
        df = df[df["sector"].fillna("").str.contains(args.sector, case=False)]
    if args.limit > 0:
        df = df.head(args.limit)

    rows = df.to_dict(orient="records")
    print(f"Scanning {len(rows)} companies with {args.workers} workers...")

    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {executor.submit(scan_company, r): r for r in rows}
        for i, future in enumerate(as_completed(futures), 1):
            res = future.result()
            if res:
                results.append(res)
            if i % 25 == 0 or i == len(rows):
                print(f"  Progress: {i}/{len(rows)} | Matches found: {len(results)}")

    out_df = pd.DataFrame(results)
    if not out_df.empty:
        out_df = out_df.sort_values(
            by=["junior_matches", "dept_matches", "has_career_page"],
            ascending=[False, False, False],
        )
    out_df.to_csv(args.output, index=False, encoding="utf-8-sig")
    print(f"Done! Saved {len(out_df)} matches to {args.output}")


if __name__ == "__main__":
    main()

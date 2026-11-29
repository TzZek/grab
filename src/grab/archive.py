"""Article preservation: archive.today submission + headless PDF snapshot.

Best-effort wrappers, both fail soft so the article pipeline keeps going
when archive.today rate-limits or no Chromium-family browser is installed.

Run directly:
  grab archive submit <url>
  grab archive pdf <url> [--output file.pdf]
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import httpx

from grab import log, vlog

# ---------------------------------------------------------------------------
# archive.today / archive.ph submission
# ---------------------------------------------------------------------------

_ARCHIVE_BASE = "https://archive.ph"
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_ARCHIVE_DOMAIN_RE = re.compile(r"https?://archive\.(ph|today|is|li|fo|md|vn)/", re.IGNORECASE)


def submit_to_archive(url: str, timeout: int = 90) -> str | None:
    """Submit a URL to archive.today. Returns the archive URL or None on failure.

    The flow:
      1. GET archive.ph/ to extract the submitid (CSRF token).
      2. POST archive.ph/submit/ with submitid + url + anyway=1.
      3. Read the archive URL from Location (already archived) or
         Refresh (new capture in progress).
      4. Fall back to the SHARE_LONGLINK input field in the response body.

    The returned URL may be a /wip/ page that auto-redirects to the final
    archive once the capture completes. That is fine for end-user use.
    """
    log("submitting to archive.today...")
    headers = {"User-Agent": _USER_AGENT}

    try:
        with httpx.Client(headers=headers, timeout=30, follow_redirects=True) as client:
            front = client.get(f"{_ARCHIVE_BASE}/")
            submitid_match = re.search(
                r'name=["\']submitid["\']\s+value=["\']([^"\']+)["\']',
                front.text,
            )
            submitid = submitid_match.group(1) if submitid_match else ""
            vlog(f"archive submitid: {submitid or 'none (continuing without)'}")

            data = {"url": url, "anyway": "1"}
            if submitid:
                data["submitid"] = submitid

            resp = client.post(
                f"{_ARCHIVE_BASE}/submit/",
                data=data,
                follow_redirects=False,
                timeout=timeout,
            )
    except (httpx.TimeoutException, httpx.HTTPError) as e:
        log(f"archive submission failed: {e}")
        return None

    archive_url = _extract_archive_url(resp)
    if archive_url:
        log(f"archived: {archive_url}")
        return archive_url

    body = resp.text or ""
    vlog(f"archive response: status={resp.status_code} headers={dict(resp.headers)}")
    vlog(f"archive body length: {len(body)} chars; first 400: {body[:400]!r}")

    if _looks_like_challenge(body):
        log("archive submission blocked by a Cloudflare/captcha challenge")
        log("  retry later, or submit manually at https://archive.ph/")
    else:
        log("archive submission completed but URL could not be extracted")
        log("  rerun with -v to see the response body for diagnosis")
    return None


def _extract_archive_url(resp: httpx.Response) -> str | None:
    """Pull the archive URL out of the submit response, in order of preference.

    Tries (in order): Location header, Refresh header, meta refresh tag,
    SHARE_LONGLINK input field, any archive.* href in body, any archive.*
    URL anywhere in the body. Whichever matches first wins.
    """
    # 1. Location header (canonical redirect, any status code)
    location = resp.headers.get("location", "")
    if location and _ARCHIVE_DOMAIN_RE.match(location):
        vlog(f"archive url via Location header: {location}")
        return location

    # 2. Refresh header. Format is '0;url=https://archive.ph/...'.
    # Use a regex so a query string with '=' in the target URL is preserved.
    refresh = resp.headers.get("refresh", "")
    m = re.search(r"url=([^;]+)", refresh, re.IGNORECASE)
    if m:
        candidate = m.group(1).strip().strip('"\'')
        if _ARCHIVE_DOMAIN_RE.match(candidate):
            vlog(f"archive url via Refresh header: {candidate}")
            return candidate

    body = resp.text or ""

    # 3. Meta refresh tag inside the HTML body (sometimes used instead of header)
    m = re.search(
        r'<meta\s+http-equiv=["\']refresh["\'][^>]*content=["\'][^"\']*url=([^"\';\s]+)',
        body, re.IGNORECASE,
    )
    if m and _ARCHIVE_DOMAIN_RE.match(m.group(1)):
        vlog(f"archive url via meta refresh: {m.group(1)}")
        return m.group(1)

    # 4. SHARE_LONGLINK input on archive.today's confirmation page
    m = re.search(
        r'id=["\']SHARE_LONGLINK["\'][^>]*value=["\']([^"\']+)["\']',
        body,
    )
    if m and _ARCHIVE_DOMAIN_RE.match(m.group(1)):
        vlog(f"archive url via SHARE_LONGLINK: {m.group(1)}")
        return m.group(1)

    # 5. Any href pointing at archive.* in the body (e.g. share buttons)
    for href in re.findall(r'href=["\'](https?://archive\.[^"\']+)["\']', body, re.IGNORECASE):
        if _ARCHIVE_DOMAIN_RE.match(href) and "/submit" not in href and "/?" not in href:
            vlog(f"archive url via href: {href}")
            return href

    # 6. Last resort: any archive.* URL anywhere in the body that looks like
    # a capture URL (has a path segment beyond the domain).
    m = re.search(
        r"https?://archive\.(?:ph|today|is|li|fo|md|vn)/(?!submit\b)[A-Za-z0-9]+(?:/[^\s\"'<>]*)?",
        body, re.IGNORECASE,
    )
    if m:
        vlog(f"archive url via body scan: {m.group(0)}")
        return m.group(0)

    return None


def _looks_like_challenge(body: str) -> bool:
    """Detect Cloudflare interstitials and captchas in the response body."""
    lower = body.lower()
    markers = (
        "cf-challenge", "cf-browser-verification", "cf_chl_",
        "checking your browser", "g-recaptcha", "hcaptcha",
        "just a moment", "verify you are human",
    )
    return any(m in lower for m in markers)


# ---------------------------------------------------------------------------
# Headless Chromium PDF capture
# ---------------------------------------------------------------------------

_CHROMIUM_CANDIDATES = (
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
    "chrome",
    "brave-browser",
    "brave",
)


def find_chromium() -> str | None:
    """Locate an installed Chromium-family browser binary, if any."""
    for cmd in _CHROMIUM_CANDIDATES:
        path = shutil.which(cmd)
        if path:
            return path
    return None


def save_pdf(url: str, output_path: Path, timeout: int = 60) -> Path | None:
    """Capture URL as a PDF via headless Chromium. Returns path or None.

    Fails soft: returns None (and logs a warning) when no browser is
    available, the subprocess fails, or output is empty/missing.
    """
    chromium = find_chromium()
    if not chromium:
        log("no chromium-family browser found; skipping pdf snapshot")
        log("  install one of: chromium, google-chrome, brave")
        return None

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    log(f"capturing pdf via {Path(chromium).name}...")

    cmd = [
        chromium,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--no-pdf-header-footer",
        "--no-default-browser-check",
        "--disable-dev-shm-usage",
        "--hide-scrollbars",
        "--virtual-time-budget=10000",  # ms budget for JS to settle
        f"--user-agent={_USER_AGENT}",
        f"--print-to-pdf={output_path}",
        url,
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        log(f"chromium pdf capture timed out after {timeout}s")
        return None
    except OSError as e:
        log(f"chromium pdf capture failed to launch: {e}")
        return None

    if result.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()[:300]
        log(f"chromium pdf capture failed (exit {result.returncode})")
        if stderr:
            vlog(f"chromium stderr: {stderr}")
        if output_path.exists() and output_path.stat().st_size == 0:
            output_path.unlink(missing_ok=True)
        return None

    size_kb = output_path.stat().st_size / 1024
    log(f"saved pdf: {output_path.name} ({size_kb:.0f} KB)")
    return output_path


# ---------------------------------------------------------------------------
# Standalone CLI
# ---------------------------------------------------------------------------

def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(
        prog="grab-archive",
        description="Submit URLs to archive.today and capture PDF snapshots",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_submit = sub.add_parser("submit", help="Submit a URL to archive.today")
    p_submit.add_argument("url")
    p_submit.add_argument("--timeout", type=int, default=90)

    p_pdf = sub.add_parser("pdf", help="Capture a URL as PDF via headless Chromium")
    p_pdf.add_argument("url")
    p_pdf.add_argument("-o", "--output", help="Output PDF path", default="snapshot.pdf")
    p_pdf.add_argument("--timeout", type=int, default=60)

    args = parser.parse_args()

    if args.cmd == "submit":
        result = submit_to_archive(args.url, timeout=args.timeout)
        if result:
            print(result)
        else:
            raise SystemExit(1)
    elif args.cmd == "pdf":
        out = save_pdf(args.url, Path(args.output), timeout=args.timeout)
        if out:
            print(str(out.resolve()))
        else:
            raise SystemExit(1)


if __name__ == "__main__":
    main()

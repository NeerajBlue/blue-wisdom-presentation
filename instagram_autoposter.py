#!/usr/bin/env python3
"""
Instagram Graph API Auto-Poster for Blue Wisdom / Shashwat Path

Publishes single-image posts (or batches from a JSON queue) using Meta's
Instagram Graph API without external dependencies.

Environment Variables (or .env file / GitHub Actions Secrets):
    META_GRAPH_VERSION=v21.0
    BW_IG_USER_ID=<Instagram Business/Creator Account ID for Blue Wisdom>
    BW_ACCESS_TOKEN=<Long-lived Meta Graph API Access Token for Blue Wisdom>
    SP_IG_USER_ID=<Instagram Business/Creator Account ID for Shashwat Path>
    SP_ACCESS_TOKEN=<Long-lived Meta Graph API Access Token for Shashwat Path>

Usage:
    # Dry run (validates queue and previews posts without calling Meta API):
    python3 instagram_autoposter.py --queue daily_queue.json --dry-run

    # Publish batch from JSON queue:
    python3 instagram_autoposter.py --queue daily_queue.json

    # Publish a single post:
    python3 instagram_autoposter.py --account bw --image-url https://... --caption "Hello"
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse


GRAPH_HOST = "https://graph.facebook.com"
DEFAULT_GRAPH_VERSION = os.environ.get("META_GRAPH_VERSION", "v21.0")
MAX_CAPTION_LENGTH = 2200
MAX_HASHTAGS = 30
PLACEHOLDER_HOSTS = {"your-public-cdn-url", "example.com", "example.org"}


def load_dotenv(env_path: Path = Path(".env")) -> None:
    """Minimal .env loader (no external dependencies required)."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _credential_env_names(account: str) -> tuple[str, str]:
    prefix = account.strip().upper()
    if not prefix:
        raise ValueError("Account identifier cannot be empty.")
    return f"{prefix}_IG_USER_ID", f"{prefix}_ACCESS_TOKEN"


def get_credentials(account: str) -> Dict[str, str]:
    """Load IG User ID and Access Token for the given queue account key."""
    uid_key, token_key = _credential_env_names(account)
    ig_user_id = os.environ.get(uid_key, "").strip()
    access_token = os.environ.get(token_key, "").strip()
    if not ig_user_id or not access_token:
        raise EnvironmentError(
            f"Missing Instagram credentials for account '{account}'. "
            f"Set {uid_key} and {token_key} in GitHub Settings -> Secrets and variables -> Actions (or .env)."
        )
    return {"ig_user_id": ig_user_id, "access_token": access_token}


def build_caption(caption: str, hashtags: Optional[List[str]] = None) -> str:
    """Combine caption text and hashtags, validating Instagram limits."""
    full_text = caption.strip()
    if hashtags:
        tags = [t if t.startswith("#") else f"#{t}" for t in hashtags if str(t).strip()]
        if len(tags) > MAX_HASHTAGS:
            raise ValueError(f"Instagram allows at most {MAX_HASHTAGS} hashtags (got {len(tags)}).")
        if tags:
            full_text = f"{full_text}\n\n{' '.join(tags)}" if full_text else " ".join(tags)

    if len(full_text) > MAX_CAPTION_LENGTH:
        raise ValueError(
            f"Instagram caption exceeds {MAX_CAPTION_LENGTH}-character limit ({len(full_text)} chars)."
        )
    return full_text


def check_image_url(image_url: str) -> Optional[str]:
    """Return a warning/error message if image_url is invalid or still a placeholder."""
    url = (image_url or "").strip()
    if not url:
        return "Missing 'image_url'."
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return f"Invalid 'image_url' (must be a public http/https URL): {url}"
    host = parsed.netloc.split(":")[0].lower()
    if host in PLACEHOLDER_HOSTS or "your-public-cdn-url" in host:
        return f"Placeholder 'image_url' must be replaced with a real public HTTPS image URL: {url}"
    return None


def _graph_request(url: str, method: str = "GET", params: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Execute a request against the Meta Graph API and surface detailed errors."""
    data = None
    target_url = url
    if params:
        encoded = urllib.parse.urlencode(params)
        if method.upper() == "GET":
            sep = "&" if "?" in url else "?"
            target_url = f"{url}{sep}{encoded}"
        else:
            data = encoded.encode("utf-8")

    req = urllib.request.Request(target_url, data=data, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        err_raw = exc.read().decode("utf-8", errors="replace")
        try:
            err_obj = json.loads(err_raw).get("error", {})
        except json.JSONDecodeError:
            err_obj = {}
        if err_obj:
            err_type = err_obj.get("type", "GraphAPIError")
            err_code = err_obj.get("code", exc.code)
            err_sub = err_obj.get("error_subcode")
            msg = err_obj.get("message", err_raw)
            sub_str = f", subcode={err_sub}" if err_sub else ""
            raise RuntimeError(f"Meta Graph API HTTP {exc.code} [{err_type} code={err_code}{sub_str}]: {msg}") from exc
        raise RuntimeError(f"Meta Graph API HTTP {exc.code}: {err_raw}") from exc


def wait_for_container(
    graph_version: str,
    creation_id: str,
    access_token: str,
    timeout_sec: int = 60,
    poll_interval: float = 3.0,
) -> None:
    """Poll Instagram media container until FINISHED or timeout."""
    deadline = time.monotonic() + timeout_sec
    status_url = f"{GRAPH_HOST}/{graph_version}/{creation_id}"
    while True:
        res = _graph_request(
            status_url,
            method="GET",
            params={"fields": "status_code,status", "access_token": access_token},
        )
        status_code = res.get("status_code", "")
        if status_code == "FINISHED":
            return
        if status_code in {"ERROR", "EXPIRED"}:
            raise RuntimeError(f"Instagram media container {creation_id} failed ({status_code}): {res}")
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Timed out waiting for media container {creation_id} to finish (last status: {res})."
            )
        time.sleep(poll_interval)


def publish_instagram_post(
    account: str,
    image_url: str,
    caption: str,
    hashtags: Optional[List[str]] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Validate and optionally publish a single image post to Instagram."""
    full_caption = build_caption(caption, hashtags)
    url_issue = check_image_url(image_url)
    graph_version = os.environ.get("META_GRAPH_VERSION", DEFAULT_GRAPH_VERSION).strip() or "v21.0"

    print(f"\n=== Preparing Instagram Post (account={account}) ===")
    print(f"Graph API  : {graph_version}")
    print(f"Image URL  : {image_url}")
    print(f"Length     : {len(full_caption)} chars")
    print("--- Preview ---")
    print(full_caption)
    print("---------------")

    if dry_run:
        if url_issue:
            print(f"[DRY RUN WARNING] {url_issue}")
        uid_key, token_key = _credential_env_names(account)
        if not os.environ.get(uid_key, "").strip() or not os.environ.get(token_key, "").strip():
            print(f"[DRY RUN WARNING] Secrets {uid_key} / {token_key} are not set.")
        print("[DRY RUN] Skipping Meta Graph API calls.")
        return {"status": "dry_run", "account": account, "length": len(full_caption)}

    if url_issue:
        raise ValueError(url_issue)

    creds = get_credentials(account)
    ig_user_id = creds["ig_user_id"]
    access_token = creds["access_token"]

    print("1. Creating Instagram media container...")
    container_res = _graph_request(
        f"{GRAPH_HOST}/{graph_version}/{ig_user_id}/media",
        method="POST",
        params={
            "image_url": image_url.strip(),
            "caption": full_caption,
            "access_token": access_token,
        },
    )
    creation_id = container_res.get("id")
    if not creation_id:
        raise RuntimeError(f"Failed to create media container; unexpected response: {container_res}")
    print(f"   Container ID: {creation_id}")

    print("2. Waiting for media container processing...")
    wait_for_container(graph_version, creation_id, access_token)

    print("3. Publishing media container...")
    publish_res = _graph_request(
        f"{GRAPH_HOST}/{graph_version}/{ig_user_id}/media_publish",
        method="POST",
        params={
            "creation_id": creation_id,
            "access_token": access_token,
        },
    )
    media_id = publish_res.get("id", "unknown")
    print(f"   Published successfully! Media ID: {media_id}")
    return {"status": "published", "account": account, "creation_id": creation_id, "media_id": media_id}


def run_queue(queue_path: Path, dry_run: bool = False) -> None:
    """Process all queued Instagram posts in a JSON array file."""
    if not queue_path.is_file():
        raise FileNotFoundError(f"Queue file not found: {queue_path}")
    items = json.loads(queue_path.read_text(encoding="utf-8"))
    if not isinstance(items, list) or not items:
        raise ValueError("Queue JSON must be a non-empty list of post objects.")

    for idx, item in enumerate(items, start=1):
        account = item.get("account", "bw")
        if item.get("enabled", True) is False:
            print(f"\n[{idx}/{len(items)}] Skipping disabled Instagram queue item (account={account}).")
            continue
        print(f"\n[{idx}/{len(items)}] Processing Instagram queue item...")
        publish_instagram_post(
            account=account,
            image_url=item.get("image_url", ""),
            caption=item.get("caption", ""),
            hashtags=item.get("hashtags"),
            dry_run=dry_run,
        )


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    load_dotenv()
    parser = argparse.ArgumentParser(description="Auto-publish image posts to Instagram via Meta Graph API.")
    parser.add_argument("--account", default="bw", help="Account key (e.g. 'bw' or 'sp')")
    parser.add_argument("--image-url", help="Public HTTPS URL of the image to publish")
    parser.add_argument("--caption", help="Inline caption text")
    parser.add_argument("--caption-file", type=Path, help="Path to UTF-8 text file containing the caption")
    parser.add_argument("--hashtags", nargs="*", help="Optional hashtags to append")
    parser.add_argument("--queue", type=Path, help="Path to JSON queue file")
    parser.add_argument("--dry-run", action="store_true", help="Validate and preview without calling Meta API")
    args = parser.parse_args()

    try:
        if args.queue:
            run_queue(args.queue, dry_run=args.dry_run)
            return 0

        if args.caption_file:
            caption_text = args.caption_file.read_text(encoding="utf-8")
        elif args.caption:
            caption_text = args.caption
        else:
            parser.error("Provide --queue, --caption, or --caption-file.")

        if not args.image_url:
            parser.error("Provide --image-url when publishing a single post.")

        publish_instagram_post(
            account=args.account,
            image_url=args.image_url,
            caption=caption_text,
            hashtags=args.hashtags,
            dry_run=args.dry_run,
        )
        return 0
    except Exception as exc:
        sys.stdout.flush()
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

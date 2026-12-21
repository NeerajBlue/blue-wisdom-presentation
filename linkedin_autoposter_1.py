#!/usr/bin/env python3
"""
LinkedIn Posts & Images API Auto-Poster for Blue Wisdom / Neeraj Bhardwaj

Prerequisites:
1. Create a LinkedIn Developer App and enable the "Share on LinkedIn" and
   (optionally for company pages) "Community Management API" products.
2. Obtain an OAuth 2.0 Access Token with `w_member_social` (for personal profile)
   and/or `w_organization_social` (for a Blue Wisdom company page).
3. Set your author URN:
   - Personal profile: urn:li:person:<YOUR_PERSON_ID>
   - Company page    : urn:li:organization:<YOUR_ORG_ID>

Environment Variables (or .env file):
    LINKEDIN_ACCESS_TOKEN=<OAuth 2.0 Access Token>
    LINKEDIN_AUTHOR_URN=urn:li:person:<YOUR_ID>
    LINKEDIN_API_VERSION=202501  (YYYYMM format)

Usage:
    # Dry run (validates payload without posting):
    python3 linkedin_autoposter.py \\
        --image path/to/blue_wisdom_today.png \\
        --caption-file li_caption.txt --dry-run

    # Publish live with local image:
    python3 linkedin_autoposter.py \\
        --image path/to/blue_wisdom_today.png \\
        --caption "Strategy sets the direction..."

    # Batch publish from a JSON queue file:
    python3 linkedin_autoposter.py --queue daily_linkedin_queue.json
"""

import argparse
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional


API_BASE = "https://api.linkedin.com/rest"
DEFAULT_API_VERSION = os.environ.get("LINKEDIN_API_VERSION", "202501")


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


def _li_headers(access_token: str, content_type: Optional[str] = "application/json") -> Dict[str, str]:
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Linkedin-Version": os.environ.get("LINKEDIN_API_VERSION", DEFAULT_API_VERSION),
        "X-Restli-Protocol-Version": "2.0.0",
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def _http_json(url: str, method: str, headers: Dict[str, str], body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            result = json.loads(raw) if raw else {}
            if "x-restli-id" in resp.headers:
                result.setdefault("id", resp.headers["x-restli-id"])
            return result
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LinkedIn API HTTP {exc.code}: {err_body}") from exc


def get_credentials() -> Dict[str, str]:
    token = os.environ.get("LINKEDIN_ACCESS_TOKEN", "").strip()
    author_urn = os.environ.get("LINKEDIN_AUTHOR_URN", "").strip()
    if not token or not author_urn:
        raise EnvironmentError(
            "Missing LinkedIn credentials. Set LINKEDIN_ACCESS_TOKEN and LINKEDIN_AUTHOR_URN in your environment or .env file."
        )
    return {"access_token": token, "author_urn": author_urn}


def upload_image(access_token: str, author_urn: str, image_path: Path) -> str:
    """Initialize an image upload with LinkedIn, PUT raw image bytes, and return the image URN."""
    if not image_path.is_file():
        raise FileNotFoundError(f"Image file not found: {image_path}")

    init_res = _http_json(
        url=f"{API_BASE}/images?action=initializeUpload",
        method="POST",
        headers=_li_headers(access_token),
        body={"initializeUploadRequest": {"owner": author_urn}},
    )
    upload_url = init_res["value"]["uploadUrl"]
    image_urn = init_res["value"]["image"]

    mime_type, _ = mimetypes.guess_type(str(image_path))
    content_type = mime_type or "application/octet-stream"
    img_bytes = image_path.read_bytes()

    req = urllib.request.Request(
        url=upload_url,
        data=img_bytes,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": content_type,
        },
        method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=60):
            pass
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"LinkedIn image PUT failed HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')}") from exc

    return image_urn


def create_post(
    author_urn: str,
    access_token: str,
    commentary: str,
    image_urn: Optional[str] = None,
    alt_text: str = "Blue Wisdom leadership graphic",
    visibility: str = "PUBLIC",
) -> str:
    """Publish a text or single-image post via the LinkedIn Posts REST API."""
    payload: Dict[str, Any] = {
        "author": author_urn,
        "commentary": commentary,
        "visibility": visibility,
        "distribution": {
            "feedDistribution": "MAIN_FEED",
            "targetEntities": [],
            "thirdPartyDistributionChannels": [],
        },
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }
    if image_urn:
        payload["content"] = {
            "media": {
                "title": alt_text,
                "id": image_urn,
            }
        }
    res = _http_json(
        url=f"{API_BASE}/posts",
        method="POST",
        headers=_li_headers(access_token),
        body=payload,
    )
    return res.get("id", "unknown")


def publish_linkedin_post(
    caption: str,
    hashtags: Optional[List[str]] = None,
    image_path: Optional[Path] = None,
    alt_text: str = "Blue Wisdom leadership graphic",
    visibility: str = "PUBLIC",
    dry_run: bool = False,
) -> Dict[str, Any]:
    full_text = caption.strip()
    if hashtags:
        tags = [t if t.startswith("#") else f"#{t}" for t in hashtags if t.strip()]
        if tags:
            full_text = f"{full_text}\n\n{' '.join(tags)}"

    if len(full_text) > 3000:
        raise ValueError(f"LinkedIn post exceeds 3,000-character limit ({len(full_text)} chars).")

    print("\n=== Preparing LinkedIn Post ===")
    print(f"Image      : {image_path if image_path else '(text-only)'}")
    print(f"Visibility : {visibility}")
    print(f"Length     : {len(full_text)} chars")
    print("--- Preview ---")
    print(full_text)
    print("---------------")

    if dry_run:
        print("[DRY RUN] Skipping LinkedIn API calls.")
        return {"status": "dry_run", "length": len(full_text)}

    creds = get_credentials()
    image_urn = None
    if image_path:
        print("1. Uploading image to LinkedIn...")
        image_urn = upload_image(creds["access_token"], creds["author_urn"], image_path)
        print(f"   Image URN: {image_urn}")

    print("2. Publishing post to LinkedIn...")
    post_id = create_post(
        author_urn=creds["author_urn"],
        access_token=creds["access_token"],
        commentary=full_text,
        image_urn=image_urn,
        alt_text=alt_text,
        visibility=visibility,
    )
    print(f"   Published successfully! Post ID: {post_id}")
    return {"status": "published", "post_id": post_id, "image_urn": image_urn}


def run_queue(queue_path: Path, dry_run: bool = False) -> None:
    items = json.loads(queue_path.read_text(encoding="utf-8"))
    if not isinstance(items, list):
        raise ValueError("Queue JSON must be a list of post objects.")
    for idx, item in enumerate(items, start=1):
        print(f"\n[{idx}/{len(items)}] Processing LinkedIn queue item...")
        img = Path(item["image_path"]) if item.get("image_path") else None
        publish_linkedin_post(
            caption=item["caption"],
            hashtags=item.get("hashtags"),
            image_path=img,
            alt_text=item.get("alt_text", "Blue Wisdom leadership graphic"),
            visibility=item.get("visibility", "PUBLIC"),
            dry_run=dry_run,
        )


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Auto-publish text or image posts to LinkedIn.")
    parser.add_argument("--image", type=Path, help="Local path to image file (PNG/JPG)")
    parser.add_argument("--caption", help="Inline post text")
    parser.add_argument("--caption-file", type=Path, help="Path to UTF-8 text file containing the post")
    parser.add_argument("--alt-text", default="Blue Wisdom leadership graphic", help="Alt text / title for the image")
    parser.add_argument("--visibility", choices=["PUBLIC", "CONNECTIONS"], default="PUBLIC")
    parser.add_argument("--queue", type=Path, help="Path to JSON queue file")
    parser.add_argument("--dry-run", action="store_true", help="Validate and preview without calling LinkedIn API")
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

        publish_linkedin_post(
            caption=caption_text,
            image_path=args.image,
            alt_text=args.alt_text,
            visibility=args.visibility,
            dry_run=args.dry_run,
        )
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
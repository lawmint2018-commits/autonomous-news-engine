#!/usr/bin/env python3
"""Deploy a static site directory to Cloudflare Pages via the direct-upload API.

Self-contained (stdlib only): the repo cannot import the connector
helper ``pages_deploy.py`` — it lives on the developer VM, not in the
repo — so this script re-implements the same direct-upload flow with
credentials taken from the environment only.

Credentials (never hardcoded, never committed):
  * ``CLOUDFLARE_API_TOKEN`` — Cloudflare API token with Pages:Edit
    scope. In GitHub Actions this comes from the repo secret of the
    same name (``${{ secrets.CLOUDFLARE_API_TOKEN }}``). The script
    fails with a clear message and makes no network call when it is
    unset.
  * ``CF_ACCOUNT_ID`` — Cloudflare account id. In GitHub Actions
    this comes from the repo variable of the same name
    (``${{ vars.CF_ACCOUNT_ID }}``). Fails clearly when unset.

Usage::

    CLOUDFLARE_API_TOKEN=... CF_ACCOUNT_ID=... python3 \\
        scripts/cf_pages_deploy.py --project usnews7 --site-dir dist \\
        [--branch main] [--result data/last_deploy.json]

Flow (mirrors the connector's ``pages_deploy.py``):
  1. GET the Pages project; CREATE it (``production_branch: main``)
     when it does not exist yet — a fresh project, re-attached domain
     comes later (Phase 13).
  2. GET an upload JWT for the project.
  3. Hash every file (``sha256(base64 + ext)[:32]``, same scheme as
     ``pages_deploy.py``) and refuse an empty deploy or one without
     ``/index.html`` — an empty manifest once 404'd the whole old
     site (2026-11-27 lesson, carried over here).
  4. ``check-missing`` → upload only the missing asset hashes →
     ``upsert-hashes``.
  5. POST the deployment (manifest + branch). Prints the live URL
     and deployment id; with ``--result`` writes
     ``{"url", "id", "project", "deployed_at"}`` as JSON to that path
     (the deploy workflow passes ``data/last_deploy.json`` and
     commits it).

Exit 0 on a successful deployment, 1 on any failure (with the
Cloudflare error body printed, truncated).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "https://api.cloudflare.com/client/v4"

#: Files never uploaded (same exclusion as pages_deploy.py).
EXCLUDE = {"README.md"}

#: Cloudflare Pages special files (wrangler's IGNORE_LIST in
#: packages/wrangler/src/pages/validate.ts). These are NOT assets:
#: they are fields on the deployment-creation request. Uploading
#: them as ordinary assets (the old behaviour) makes the deploy
#: succeed while no rule is ever registered — _redirects ships as
#: a downloadable file (HTTP 200) and _headers is ignored the
#: same way. Audit fix 2026-12-03: _redirects had never worked
#: on this project via this deploy path; _headers would not have
#: either. They are excluded from the manifest here and sent as
#: multipart fields in step 5 instead.
SPECIAL_FILES = {"_redirects", "_headers", "_routes.json",
                 "_worker.js"}


class DeployError(RuntimeError):
    """A deployment step failed (message is safe to print)."""


def _api_call(method: str, url: str, token: str,
              body: bytes | None = None,
              content_type: str = "application/json") -> dict:
    """One authenticated Cloudflare API call. Returns the parsed JSON
    body (or a ``{"success": False, ...}`` dict on HTTP/parse error).
    """
    headers = {"Authorization": f"Bearer {token}"}
    if body is not None:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, headers=headers,
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"success": False,
                    "errors": [{"message": f"HTTP {exc.code}: {raw[:500]}"}]}
    except Exception as exc:  # network error, timeout, ...
        return {"success": False,
                "errors": [{"message": f"request failed: {exc!r}"}]}


def _jwt_call(jwt: str, path: str, body: object) -> dict:
    """One call to the Pages assets API, authenticated with the
    upload JWT (not the API token)."""
    req = urllib.request.Request(
        API + path, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {jwt}"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"success": False,
                    "errors": [{"message": f"HTTP {exc.code}: {raw[:500]}"}]}
    except Exception as exc:
        return {"success": False,
                "errors": [{"message": f"request failed: {exc!r}"}]}


def _require_env(name: str) -> str:
    """Read a required credential from the environment. Fails with a
    clear message — and before any network call — when it is unset.
    """
    value = os.environ.get(name)
    if not value:
        raise DeployError(
            f"{name} is not set. Set it in the environment "
            f"(in GitHub Actions: {'a repo secret' if 'TOKEN' in name else 'a repo variable'} "
            f"named {name}); it is never hardcoded or committed.")
    return value


def _collect_files(site_dir: Path) -> list[tuple[str, str, str, str]]:
    """Walk ``site_dir``; return ``(manifest_path, hash, b64, content_type)``
    per file, using the same hash scheme as ``pages_deploy.py``:
    ``sha256(base64_content + extension)[:32]``.
    """
    files = []
    for root, _dirs, names in os.walk(site_dir):
        for name in sorted(names):
            if name in EXCLUDE:
                continue
            full = Path(root) / name
            rel = "/" + full.relative_to(site_dir).as_posix()
            # Special files are not assets (see SPECIAL_FILES above):
            # only the site-root copies are deployment fields, so a
            # nested _redirects/_headers (if one ever appears) is
            # skipped here too rather than shipped as a stray file.
            if rel in {"/" + special for special in SPECIAL_FILES}:
                continue
            raw = full.read_bytes()
            b64 = base64.b64encode(raw).decode()
            ext = name.rsplit(".", 1)[-1] if "." in name else ""
            digest = hashlib.sha256((b64 + ext).encode()).hexdigest()[:32]
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            files.append((rel, digest, b64, ctype))
    return files


def deploy(project: str, site_dir: Path, account_id: str, token: str,
           branch: str = "main") -> dict:
    """Run the full direct-upload flow. Returns
    ``{"url", "id", "project", "deployed_at"}``. Raises
    :class:`DeployError` on any failure. Makes no network call before
    the caller has supplied both credentials (checked in ``main``).
    """
    site_dir = Path(site_dir)
    if not site_dir.is_dir():
        raise DeployError(f"site_dir {site_dir} does not exist or is not "
                          "a directory — run the site generator first.")

    # 1. Project: fetch, create when missing (fresh project).
    proj = _api_call("GET",
                     f"{API}/accounts/{account_id}/pages/projects/{project}",
                     token)
    if not proj.get("success"):
        created = _api_call(
            "POST", f"{API}/accounts/{account_id}/pages/projects",
            token, {"name": project, "production_branch": branch})
        if not created.get("success"):
            raise DeployError(
                "could not create Pages project "
                f"{project!r}: {json.dumps(created)[:600]}")
        print(f"project {project!r} created")
    else:
        print(f"project {project!r} exists")

    # 2. Upload JWT.
    tok = _api_call(
        "GET",
        f"{API}/accounts/{account_id}/pages/projects/{project}/upload-token",
        token)
    if not tok.get("success") or not (tok.get("result") or {}).get("jwt"):
        raise DeployError(
            "UPLOAD_TOKEN_FAILED: "
            f"{json.dumps(tok)[:600]}")
    jwt = tok["result"]["jwt"]

    # 3. Manifest (refuse an empty / index-less deploy).
    files = _collect_files(site_dir)
    manifest_paths = {path for (path, _h, _b, _c) in files}
    if not files or "/index.html" not in manifest_paths:
        raise DeployError(
            "EMPTY_DEPLOY_REFUSED: site_dir has no files or no "
            "/index.html — refusing to deploy an empty site. Check the "
            "build/dist first.")
    print(f"{len(files)} files prepared")

    # 4. Upload only the missing asset hashes.
    hashes = [f[1] for f in files]
    missing_resp = _jwt_call(jwt, "/pages/assets/check-missing",
                             {"hashes": hashes})
    res = missing_resp.get("result")
    if isinstance(res, dict):
        missing = res.get("missing", hashes)
    elif isinstance(res, list):
        missing = res
    else:
        missing = hashes
    print(f"missing: {len(missing)}")
    by_hash = {f[1]: f for f in files}
    to_upload = [by_hash[h] for h in missing if h in by_hash]
    if to_upload:
        payload = [{"key": h, "value": b64,
                    "metadata": {"contentType": ct}, "base64": True}
                   for (_p, h, b64, ct) in to_upload]
        up = _jwt_call(jwt, "/pages/assets/upload", payload)
        if not up.get("success"):
            raise DeployError(f"UPLOAD_FAILED: {json.dumps(up)[:600]}")
        print("upload: ok")
    upsert = _jwt_call(jwt, "/pages/assets/upsert-hashes",
                       {"hashes": hashes})
    if not upsert.get("success"):
        raise DeployError(f"UPSERT_FAILED: {json.dumps(upsert)[:600]}")

    # 5. Create the deployment (manifest + branch, multipart form).
    # Special files (_redirects, _headers) are NOT assets — they
    # travel as their own multipart fields (wrangler's behaviour),
    # so the platform parses them instead of serving them as
    # downloadable files. A missing special file is simply omitted
    # (no field), never an error.
    manifest = {p: h for (p, h, _b, _c) in files}
    boundary = "----cfpagesboundary7d1a"
    parts: list[bytes] = []

    def _field(name: str, value: str) -> bytes:
        return (f"--{boundary}\r\n"
                f"Content-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                f"{value}\r\n").encode()

    def _file_field(name: str, path: Path) -> bytes:
        return (f"--{boundary}\r\n"
                f"Content-Disposition: form-data; name=\"{name}\"; "
                f"filename=\"{name}\"\r\n"
                f"Content-Type: text/plain\r\n\r\n").encode() + \
            path.read_bytes() + b"\r\n"

    parts.append(_field("manifest", json.dumps(manifest)))
    parts.append(_field("branch", branch))
    for special in ("_redirects", "_headers"):
        special_path = site_dir / special
        if special_path.is_file():
            parts.append(_file_field(special, special_path))
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)
    dep = _api_call(
        "POST",
        f"{API}/accounts/{account_id}/pages/projects/{project}/deployments",
        token, body,
        content_type=f"multipart/form-data; boundary={boundary}")
    if not dep.get("success"):
        raise DeployError(
            f"DEPLOYMENT_FAILED: {json.dumps(dep)[:800]}")
    result = dep["result"] or {}
    info = {
        "url": result.get("url"),
        "id": result.get("id"),
        "project": project,
        "deployed_at": datetime.now(timezone.utc).isoformat(),
    }
    print(f"LIVE_URL: {info['url']}")
    print(f"SUBDOMAIN: https://{project}.pages.dev")
    print(f"DEPLOYMENT_ID: {info['id']}")
    return info


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deploy a static site directory to Cloudflare "
                    "Pages (direct upload, self-contained).")
    parser.add_argument("--project", default="usnews7",
                        help="Cloudflare Pages project name "
                             "(default: usnews7)")
    parser.add_argument("--site-dir", type=Path, required=True,
                        help="built site directory (e.g. dist/)")
    parser.add_argument("--branch", default="main",
                        help="production branch recorded on the "
                             "deployment (default: main)")
    parser.add_argument("--result", type=Path, default=None,
                        help="write deployment info JSON here "
                             "(e.g. data/last_deploy.json)")
    args = parser.parse_args(argv)
    try:
        # Credentials are checked FIRST: no network call is made
        # when either is missing, and the message names the fix.
        token = _require_env("CLOUDFLARE_API_TOKEN")
        account_id = _require_env("CF_ACCOUNT_ID")
        info = deploy(args.project, args.site_dir, account_id, token,
                      branch=args.branch)
    except DeployError as exc:
        print(f"cf_pages_deploy: {exc}", file=sys.stderr)
        return 1
    if args.result is not None:
        args.result.parent.mkdir(parents=True, exist_ok=True)
        args.result.write_text(json.dumps(info, indent=2, sort_keys=True)
                               + "\n", encoding="utf-8")
        print(f"deployment info written to {args.result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

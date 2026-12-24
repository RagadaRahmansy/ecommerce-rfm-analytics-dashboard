from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.core.config import get_settings
from app.core.logging import logger

GITHUB_API_BASE = "https://api.github.com"
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


@dataclass
class GitHubExtractTelemetry:
    repos_synced: List[str] = field(default_factory=list)
    pages_fetched: int = 0
    not_modified_hits: int = 0
    retries_performed: int = 0
    rate_limit_remaining: Optional[int] = None
    pr_rows_extracted: int = 0
    commit_rows_extracted: int = 0


class GitHubRestExtractorService:
    """Production-grade GitHub REST API v3 extractor.

    Features:
    - Strict anti-SSRF host pinning (https://api.github.com) & repo slug regex check
    - HTTP Link-header cursor pagination (rel="next")
    - Incremental high-watermark extraction (?since= on commits, early-stop on PRs)
    - Conditional ETag caching (If-None-Match -> 304 Not Modified)
    - Rate-limit awareness (X-RateLimit-Remaining) & exponential backoff on 429/5xx
    """

    def __init__(
        self,
        *,
        token: Optional[str] = None,
        transport: Optional[httpx.BaseTransport] = None,
        backoff_base_seconds: float = 0.5,
        max_retries: int = 3,
    ) -> None:
        settings = get_settings()
        self._token = token if token is not None else settings.github_token
        self._transport = transport
        self._backoff_base = backoff_base_seconds
        self._max_retries = max_retries
        # In-memory ETag store keyed by request URL (tenant-safe per process)
        self._etag_cache: Dict[str, str] = {}

    @staticmethod
    def _validate_repo(repo_slug: str) -> str:
        slug = repo_slug.strip()
        if not _REPO_SLUG_RE.match(slug) or ".." in slug:
            raise ValueError(f"Rejected unsafe GitHub repository slug: {repo_slug!r}")
        return slug

    def _build_headers(self, etag: Optional[str] = None) -> Dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "LakeForge-MDS-DataEngineer/1.0",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if etag:
            headers["If-None-Match"] = etag
        return headers

    @staticmethod
    def _parse_next_link(link_header: Optional[str]) -> Optional[str]:
        if not link_header:
            return None
        match = _NEXT_LINK_RE.search(link_header)
        if not match:
            return None
        next_url = match.group(1)
        # Anti-SSRF guard: follow pagination ONLY if it stays pinned on api.github.com
        if not next_url.startswith(GITHUB_API_BASE + "/"):
            raise PermissionError(f"Blocked off-origin pagination Link URL: {next_url}")
        return next_url

    def _get_json_with_retry(
        self,
        client: httpx.Client,
        url: str,
        params: Optional[Dict[str, Any]],
        telemetry: GitHubExtractTelemetry,
    ) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
        """Execute GET with ETag caching, rate-limit check, and exponential backoff."""
        cache_key = f"{url}|{sorted((params or {}).items())}"
        etag = self._etag_cache.get(cache_key)

        for attempt in range(1, self._max_retries + 1):
            resp = client.get(url, params=params, headers=self._build_headers(etag))

            rem = resp.headers.get("X-RateLimit-Remaining")
            if rem is not None and rem.isdigit():
                telemetry.rate_limit_remaining = int(rem)

            if resp.status_code == 304:
                telemetry.not_modified_hits += 1
                return [], None

            if resp.status_code == 200:
                if "ETag" in resp.headers:
                    self._etag_cache[cache_key] = resp.headers["ETag"]
                data = resp.json()
                if not isinstance(data, list):
                    raise ValueError(f"Expected JSON array from GitHub API, got {type(data).__name__}")
                next_url = self._parse_next_link(resp.headers.get("Link"))
                return data, next_url

            # Handle transient rate-limits (429 / secondary rate limit 403) and 5xx
            is_rate_limit = resp.status_code == 429 or (
                resp.status_code == 403 and resp.headers.get("X-RateLimit-Remaining") == "0"
            )
            is_retryable = is_rate_limit or resp.status_code >= 500
            if is_retryable and attempt < self._max_retries:
                telemetry.retries_performed += 1
                sleep_s = self._backoff_base * (2 ** (attempt - 1))
                logger.warning(
                    "GitHub API returned HTTP %s (attempt %s/%s). Retrying in %.2fs.",
                    resp.status_code,
                    attempt,
                    self._max_retries,
                    sleep_s,
                )
                time.sleep(sleep_s)
                continue

            raise RuntimeError(
                f"GitHub API request failed with HTTP {resp.status_code}: {resp.text[:240]}"
            )

        return [], None

    @staticmethod
    def _flatten_pr(repo_slug: str, raw: Dict[str, Any]) -> Dict[str, Any]:
        user_obj = raw.get("user") if isinstance(raw.get("user"), dict) else {}
        base_obj = raw.get("base") if isinstance(raw.get("base"), dict) else {}
        pr_num = raw.get("number")
        return {
            "pr_uid": f"{repo_slug}#{pr_num}" if pr_num is not None else None,
            "repo_full_name": repo_slug,
            "pr_number": pr_num,
            "title": (raw.get("title") or "").strip()[:240] or None,
            "state": raw.get("state"),
            "is_draft": "true" if bool(raw.get("draft", False)) else "false",
            "author_login": user_obj.get("login") or "ghost",
            "author_association": raw.get("author_association") or "NONE",
            "base_branch": base_obj.get("ref") or "main",
            "created_at": raw.get("created_at"),
            "updated_at": raw.get("updated_at"),
            "closed_at": raw.get("closed_at"),
            "merged_at": raw.get("merged_at"),
        }

    @staticmethod
    def _flatten_commit(repo_slug: str, raw: Dict[str, Any]) -> Dict[str, Any]:
        commit_obj = raw.get("commit") if isinstance(raw.get("commit"), dict) else {}
        c_author = commit_obj.get("author") if isinstance(commit_obj.get("author"), dict) else {}
        gh_author = raw.get("author") if isinstance(raw.get("author"), dict) else {}
        raw_msg = str(commit_obj.get("message") or "").strip()
        headline = raw_msg.splitlines()[0][:240] if raw_msg else "(empty commit message)"
        return {
            "commit_sha": raw.get("sha"),
            "repo_full_name": repo_slug,
            "author_login": gh_author.get("login") or c_author.get("name") or "unknown",
            "author_email": c_author.get("email"),
            "message_headline": headline,
            "committed_at": c_author.get("date"),
        }

    def extract_repositories(
        self,
        *,
        repos: List[str],
        max_pages: int = 2,
        per_page: int = 30,
        pr_watermark: Optional[str] = None,
        commit_watermark: Optional[str] = None,
    ) -> Tuple[Dict[str, List[Dict[str, Any]]], GitHubExtractTelemetry]:
        """Extract Pull Requests & Commits across repositories with pagination & watermarks."""
        telemetry = GitHubExtractTelemetry()
        all_prs: List[Dict[str, Any]] = []
        all_commits: List[Dict[str, Any]] = []

        client_kwargs: Dict[str, Any] = {"timeout": 15.0}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        with httpx.Client(**client_kwargs) as client:
            for raw_slug in repos:
                repo = self._validate_repo(raw_slug)
                telemetry.repos_synced.append(repo)

                # 1. Pull Requests (sorted by updated desc -> enables high-watermark early stop!)
                pr_url: Optional[str] = f"{GITHUB_API_BASE}/repos/{repo}/pulls"
                pr_params: Optional[Dict[str, Any]] = {
                    "state": "all",
                    "sort": "updated",
                    "direction": "desc",
                    "per_page": per_page,
                }
                for _page in range(max_pages):
                    if not pr_url:
                        break
                    items, next_url = self._get_json_with_retry(client, pr_url, pr_params, telemetry)
                    telemetry.pages_fetched += 1
                    if not items:
                        break

                    stop_early = False
                    for item in items:
                        flat = self._flatten_pr(repo, item)
                        if pr_watermark and flat.get("updated_at") and str(flat["updated_at"]) <= pr_watermark:
                            stop_early = True
                            continue
                        all_prs.append(flat)

                    if stop_early:
                        break
                    pr_url = next_url
                    pr_params = None  # Link header already includes query params

                # 2. Commits (native ?since= high-watermark supported by GitHub REST API)
                commit_url: Optional[str] = f"{GITHUB_API_BASE}/repos/{repo}/commits"
                commit_params: Optional[Dict[str, Any]] = {"per_page": per_page}
                if commit_watermark:
                    commit_params["since"] = commit_watermark

                for _page in range(max_pages):
                    if not commit_url:
                        break
                    items, next_url = self._get_json_with_retry(
                        client, commit_url, commit_params, telemetry
                    )
                    telemetry.pages_fetched += 1
                    if not items:
                        break
                    for item in items:
                        all_commits.append(self._flatten_commit(repo, item))
                    commit_url = next_url
                    commit_params = None

        telemetry.pr_rows_extracted = len(all_prs)
        telemetry.commit_rows_extracted = len(all_commits)
        return {
            "github_pull_requests": all_prs,
            "github_commits": all_commits,
        }, telemetry

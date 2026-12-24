from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import get_settings
from app.domain.schemas import SyncGitHubRequest
from app.repositories.db import create_all_tables, db_transaction
from app.repositories.lakehouse_repo import LakehouseRepository
from app.services.auth_service import AuthService
from app.services.github_extractor_service import GitHubRestExtractorService
from app.services.lineage_service import LineageService
from app.services.orchestrator_service import DagOrchestratorService


@pytest.fixture()
def isolated_github_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "gh_meta.db"
    lake_path = tmp_path / "gh_lake"
    monkeypatch.setenv("LAKEFORGE_METADATA_DB_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LAKEFORGE_DATA_LAKE_ROOT", str(lake_path))
    monkeypatch.setenv("LAKEFORGE_JWT_SECRET_KEY", "test-secret-key-at-least-32-bytes-long-99999")
    get_settings.cache_clear()
    create_all_tables(f"sqlite:///{db_path.as_posix()}")
    with db_transaction() as db:
        tenant_ids = AuthService().seed_default_tenants_and_users(db)
    yield {"lake_path": lake_path, "tenant_ids": tenant_ids}
    get_settings.cache_clear()


def test_github_repo_slug_anti_ssrf_validation():
    """Invalid or SSRF-like repository slugs are strictly rejected by Pydantic."""
    bad_slugs = [
        "https://evil.com/owner/repo",
        "../etc/passwd",
        "owner/repo?inject=1",
        "singleword",
        "a/b/c",
    ]
    for bad in bad_slugs:
        with pytest.raises(ValidationError):
            SyncGitHubRequest(repos=[bad])

    ok = SyncGitHubRequest(repos=["duckdb/duckdb", "pola-rs/polars"])
    assert ok.repos == ["duckdb/duckdb", "pola-rs/polars"]


def test_github_rest_pagination_rate_limit_etag_and_dora_medallion(isolated_github_env):
    """End-to-end deterministic GitHub REST API test:
    - Link-header pagination (page 1 -> page 2)
    - HTTP 429 rate-limit retry with backoff
    - Conditional ETag (If-None-Match -> 304 Not Modified) on 2nd sync
    - Malformed PR row routed to DLQ without breaking valid rows
    - SCD Type 2 contributor role change (CONTRIBUTOR -> MEMBER)
    - Gold DORA Engineering Metrics mart computation
    """
    call_counter = {"pr_page1": 0, "commit_page1": 0}

    def mock_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        query = str(request.url.query)

        # Simulate off-origin SSRF protection not triggered here; standard api.github.com paths
        if path == "/repos/duckdb/duckdb/pulls":
            if "page=2" in query:
                return httpx.Response(
                    200,
                    headers={"X-RateLimit-Remaining": "4997"},
                    json=[
                        # Valid open PR (same contributor later promoted to MEMBER -> tests SCD2!)
                        {
                            "number": 102,
                            "title": "Optimize Parquet zstd compression",
                            "state": "open",
                            "draft": False,
                            "user": {"login": "alya_dev"},
                            "author_association": "MEMBER",
                            "base": {"ref": "main"},
                            "created_at": "2026-12-22T10:00:00Z",
                            "updated_at": "2026-12-23T15:00:00Z",
                            "closed_at": None,
                            "merged_at": None,
                        },
                        # Poison/corrupt PR with invalid state -> routed to DLQ Quarantine!
                        {
                            "number": 103,
                            "title": "Corrupt webhook state",
                            "state": "INVALID_STATE_XYZ",
                            "draft": False,
                            "user": {"login": "bot_user"},
                            "author_association": "NONE",
                            "base": {"ref": "main"},
                            "created_at": "2026-12-22T11:00:00Z",
                            "updated_at": "2026-12-22T12:00:00Z",
                            "closed_at": None,
                            "merged_at": None,
                        },
                    ],
                )

            call_counter["pr_page1"] += 1
            # First call triggers HTTP 429 to verify automatic exponential backoff retry
            if call_counter["pr_page1"] == 1:
                return httpx.Response(
                    429,
                    headers={"X-RateLimit-Remaining": "0"},
                    json={"message": "API rate limit exceeded"},
                )
            # Conditional ETag check on subsequent sync
            if request.headers.get("If-None-Match") == '"etag-pr-v1"':
                return httpx.Response(304, headers={"X-RateLimit-Remaining": "4996"})

            return httpx.Response(
                200,
                headers={
                    "ETag": '"etag-pr-v1"',
                    "X-RateLimit-Remaining": "4998",
                    "Link": '<https://api.github.com/repos/duckdb/duckdb/pulls?state=all&page=2>; rel="next"',
                },
                json=[
                    {
                        "number": 101,
                        "title": "Add vectorized ASOF join pushdown",
                        "state": "closed",
                        "draft": False,
                        "user": {"login": "alya_dev"},
                        "author_association": "CONTRIBUTOR",
                        "base": {"ref": "main"},
                        "created_at": "2026-12-20T08:00:00Z",
                        "updated_at": "2026-12-20T20:00:00Z",
                        "closed_at": "2026-12-20T20:00:00Z",
                        "merged_at": "2026-12-20T20:00:00Z",  # Exactly 12.0 hours lead time
                    }
                ],
            )

        if path == "/repos/duckdb/duckdb/commits":
            call_counter["commit_page1"] += 1
            if request.headers.get("If-None-Match") == '"etag-commit-v1"':
                return httpx.Response(304, headers={"X-RateLimit-Remaining": "4995"})
            return httpx.Response(
                200,
                headers={"ETag": '"etag-commit-v1"', "X-RateLimit-Remaining": "4997"},
                json=[
                    {
                        "sha": "abc123def4567890",
                        "author": {"login": "alya_dev"},
                        "commit": {
                            "author": {
                                "name": "Alya Dev",
                                "email": "alya@duckdb.example.org",
                                "date": "2026-12-20T19:30:00Z",
                            },
                            "message": "feat: add ASOF join pushdown\n\nDetailed commit body.",
                        },
                    }
                ],
            )

        return httpx.Response(404, json={"message": "Not Found"})

    transport = httpx.MockTransport(mock_handler)
    extractor = GitHubRestExtractorService(
        token="ghp_mock_token_never_logged",
        transport=transport,
        backoff_base_seconds=0.01,
        max_retries=3,
    )
    lake = LakehouseRepository(isolated_github_env["lake_path"])
    orch = DagOrchestratorService(lake)
    alpha_id = isolated_github_env["tenant_ids"]["tenant_alpha"]

    # Run 1: Full multi-page sync with 429 retry + 1 poison PR -> DLQ
    with db_transaction() as db:
        run1, telemetry1 = orch.execute_github_sync(
            db,
            tenant_id=alpha_id,
            actor_user_id=None,
            request=SyncGitHubRequest(repos=["duckdb/duckdb"], max_pages=2, per_page=10),
            extractor=extractor,
        )
        assert run1.status == "SUCCESS"
        assert run1.quality_gate_passed is True
        assert telemetry1["retries_performed"] == 1
        assert telemetry1["pages_fetched"] == 3  # PR p1 + PR p2 + Commits p1
        assert telemetry1["pr_rows_extracted"] == 3
        assert run1.total_rows_quarantined == 1  # PR #103 INVALID_STATE_XYZ isolated in DLQ

    # Verify DuckDB Silver & Gold DORA tables + PII masking for non-admin
    con = lake.create_duckdb_session(alpha_id, allowed_layers=["silver", "gold"], mask_pii=True)
    try:
        prs = con.execute(
            "SELECT pr_number, lifecycle_status, lead_time_hours FROM silver.stg_github_prs ORDER BY pr_number"
        ).fetchall()
        assert prs == [(101, "MERGED", 12.0), (102, "OPEN", None)]

        scd2_rows = con.execute(
            "SELECT author_login, author_association, version_num, is_current, author_email "
            "FROM silver.dim_contributors_scd2 ORDER BY version_num ASC"
        ).fetchall()
        assert len(scd2_rows) == 2
        assert scd2_rows[0][1] == "CONTRIBUTOR" and scd2_rows[0][3] is False
        assert scd2_rows[1][1] == "MEMBER" and scd2_rows[1][3] is True
        assert scd2_rows[1][4].startswith("***@")  # PII masked!

        dora = con.execute(
            "SELECT repo_full_name, SUM(total_prs), SUM(merged_prs), MAX(avg_lead_time_hours) "
            "FROM gold.mart_dora_engineering_metrics GROUP BY repo_full_name"
        ).fetchall()
        assert dora == [("duckdb/duckdb", 2, 1, 12.0)]
    finally:
        con.close()

    # Run 2: Same ETag -> 304 Not Modified hits without re-downloading!
    with db_transaction() as db:
        run2, telemetry2 = orch.execute_github_sync(
            db,
            tenant_id=alpha_id,
            actor_user_id=None,
            request=SyncGitHubRequest(
                repos=["duckdb/duckdb"], max_pages=2, per_page=10, use_watermark=False
            ),
            extractor=extractor,
        )
        assert run2.status == "SUCCESS"
        assert telemetry2["not_modified_hits"] == 2
        assert telemetry2["pr_rows_extracted"] == 0


def test_github_sqlglot_column_lineage():
    """sqlglot AST lineage automatically connects GitHub Bronze -> Silver -> Gold DORA mart."""
    svc = LineageService()
    impact = svc.analyze_impact("bronze.github_pull_requests.merged_at")
    assert "silver.stg_github_prs.lead_time_hours" in impact["downstream"]
    assert "gold.mart_dora_engineering_metrics.avg_lead_time_hours" in impact["downstream"]
    assert "gold.mart_dora_engineering_metrics" in impact["impacted_gold_marts"]

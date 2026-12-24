from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass(frozen=True)
class ColumnContract:
    name: str
    dtype: str  # "string", "int64", "float64", "datetime", "date", "boolean"
    nullable: bool = True
    is_pii: bool = False
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    accepted_values: Optional[List[str]] = None
    description: str = ""


@dataclass(frozen=True)
class SourceDatasetContract:
    table_name: str
    primary_key: str
    watermark_column: str
    partition_column: str
    owner: str
    tier: str
    sla_seconds: int
    description: str
    columns: List[ColumnContract] = field(default_factory=list)

    @property
    def schema_map(self) -> Dict[str, str]:
        return {col.name: col.dtype for col in self.columns}

    @property
    def required_columns(self) -> List[str]:
        return [col.name for col in self.columns]


SOURCE_CONTRACTS: Dict[str, SourceDatasetContract] = {
    "customers": SourceDatasetContract(
        table_name="customers",
        primary_key="customer_id",
        watermark_column="updated_at",
        partition_column="ingest_dt",
        owner="crm-platform@lakeforge.io",
        tier="TIER_1",
        sla_seconds=300,
        description="Customer master feed with loyalty tier, region, and contact PII.",
        columns=[
            ColumnContract("customer_id", "string", nullable=False, description="Unique customer identifier"),
            ColumnContract("full_name", "string", nullable=False, is_pii=True, description="Customer full name (PII)"),
            ColumnContract("email", "string", nullable=False, is_pii=True, description="Customer email address (PII)"),
            ColumnContract("phone", "string", nullable=True, is_pii=True, description="Customer phone number (PII)"),
            ColumnContract("region", "string", nullable=False, accepted_values=["APAC", "EMEA", "AMER", "LATAM"]),
            ColumnContract("loyalty_tier", "string", nullable=False, accepted_values=["BRONZE", "SILVER", "GOLD", "PLATINUM"]),
            ColumnContract("updated_at", "datetime", nullable=False, description="Last modification timestamp (UTC)"),
        ],
    ),
    "products": SourceDatasetContract(
        table_name="products",
        primary_key="product_id",
        watermark_column="updated_at",
        partition_column="ingest_dt",
        owner="catalog-ops@lakeforge.io",
        tier="TIER_1",
        sla_seconds=600,
        description="SKU master catalog with category, unit cost, and list price.",
        columns=[
            ColumnContract("product_id", "string", nullable=False),
            ColumnContract("sku_code", "string", nullable=False),
            ColumnContract("product_name", "string", nullable=False),
            ColumnContract("category", "string", nullable=False, accepted_values=["ELECTRONICS", "APPAREL", "HOME", "FMCG", "BEAUTY"]),
            ColumnContract("unit_cost", "float64", nullable=False, min_value=0.01, max_value=50000.0),
            ColumnContract("list_price", "float64", nullable=False, min_value=0.01, max_value=100000.0),
            ColumnContract("updated_at", "datetime", nullable=False),
        ],
    ),
    "orders": SourceDatasetContract(
        table_name="orders",
        primary_key="order_id",
        watermark_column="updated_at",
        partition_column="ingest_dt",
        owner="commerce-core@lakeforge.io",
        tier="TIER_1",
        sla_seconds=180,
        description="Omnichannel order headers with status, gross amount, discounts, and channel.",
        columns=[
            ColumnContract("order_id", "string", nullable=False),
            ColumnContract("customer_id", "string", nullable=False),
            ColumnContract("order_status", "string", nullable=False, accepted_values=["PENDING", "PAID", "SHIPPED", "DELIVERED", "CANCELLED", "REFUNDED"]),
            ColumnContract("channel", "string", nullable=False, accepted_values=["WEB", "MOBILE_APP", "MARKETPLACE", "B2B_PORTAL"]),
            ColumnContract("currency", "string", nullable=False, accepted_values=["USD", "IDR", "EUR", "SGD"]),
            ColumnContract("gross_amount", "float64", nullable=False, min_value=0.0, max_value=500000000.0),
            ColumnContract("discount_amount", "float64", nullable=False, min_value=0.0, max_value=250000000.0),
            ColumnContract("order_ts", "datetime", nullable=False),
            ColumnContract("updated_at", "datetime", nullable=False),
        ],
    ),
    "order_items": SourceDatasetContract(
        table_name="order_items",
        primary_key="order_item_id",
        watermark_column="updated_at",
        partition_column="ingest_dt",
        owner="commerce-core@lakeforge.io",
        tier="TIER_1",
        sla_seconds=180,
        description="Line-item breakdown for every order referencing product SKUs.",
        columns=[
            ColumnContract("order_item_id", "string", nullable=False),
            ColumnContract("order_id", "string", nullable=False),
            ColumnContract("product_id", "string", nullable=False),
            ColumnContract("quantity", "int64", nullable=False, min_value=1, max_value=10000),
            ColumnContract("unit_price", "float64", nullable=False, min_value=0.01, max_value=100000.0),
            ColumnContract("updated_at", "datetime", nullable=False),
        ],
    ),
    "inventory_movements": SourceDatasetContract(
        table_name="inventory_movements",
        primary_key="movement_id",
        watermark_column="movement_ts",
        partition_column="ingest_dt",
        owner="supply-chain@lakeforge.io",
        tier="TIER_1",
        sla_seconds=300,
        description="Append-only warehouse stock movement ledger (INBOUND, OUTBOUND, ADJUSTMENT, RETURN).",
        columns=[
            ColumnContract("movement_id", "string", nullable=False),
            ColumnContract("warehouse_code", "string", nullable=False, accepted_values=["WH-JKT", "WH-SBY", "WH-SGP", "WH-NYC"]),
            ColumnContract("product_id", "string", nullable=False),
            ColumnContract("movement_type", "string", nullable=False, accepted_values=["INBOUND", "OUTBOUND", "ADJUSTMENT", "RETURN"]),
            ColumnContract("qty_delta", "int64", nullable=False, min_value=-10000, max_value=50000),
            ColumnContract("reference_doc", "string", nullable=False),
            ColumnContract("movement_ts", "datetime", nullable=False),
        ],
    ),
    "payment_events": SourceDatasetContract(
        table_name="payment_events",
        primary_key="payment_event_id",
        watermark_column="event_ts",
        partition_column="ingest_dt",
        owner="payments-risk@lakeforge.io",
        tier="TIER_1",
        sla_seconds=180,
        description="Payment gateway settlement and refund webhooks.",
        columns=[
            ColumnContract("payment_event_id", "string", nullable=False),
            ColumnContract("order_id", "string", nullable=False),
            ColumnContract("provider", "string", nullable=False, accepted_values=["STRIPE_SIM", "MIDTRANS_SIM", "VA_BANK", "EWALLET"]),
            ColumnContract("payment_status", "string", nullable=False, accepted_values=["AUTHORIZED", "CAPTURED", "FAILED", "REFUNDED"]),
            ColumnContract("settled_amount", "float64", nullable=False, min_value=0.0, max_value=500000000.0),
            ColumnContract("event_ts", "datetime", nullable=False),
        ],
    ),
    "github_pull_requests": SourceDatasetContract(
        table_name="github_pull_requests",
        primary_key="pr_uid",
        watermark_column="updated_at",
        partition_column="ingest_dt",
        owner="eng-analytics@lakeforge.io",
        tier="TIER_1",
        sla_seconds=300,
        description="Live GitHub REST API pull request stream (flattened JSON with Link pagination & ETag support).",
        columns=[
            ColumnContract("pr_uid", "string", nullable=False, description="Deterministic repo#number identifier"),
            ColumnContract("repo_full_name", "string", nullable=False),
            ColumnContract("pr_number", "int64", nullable=False, min_value=1),
            ColumnContract("title", "string", nullable=False),
            ColumnContract("state", "string", nullable=False, accepted_values=["open", "closed"]),
            ColumnContract("is_draft", "string", nullable=False, accepted_values=["true", "false"]),
            ColumnContract("author_login", "string", nullable=False),
            ColumnContract("author_association", "string", nullable=False),
            ColumnContract("base_branch", "string", nullable=False),
            ColumnContract("created_at", "datetime", nullable=False),
            ColumnContract("updated_at", "datetime", nullable=False),
            ColumnContract("closed_at", "datetime", nullable=True),
            ColumnContract("merged_at", "datetime", nullable=True),
        ],
    ),
    "github_commits": SourceDatasetContract(
        table_name="github_commits",
        primary_key="commit_sha",
        watermark_column="committed_at",
        partition_column="ingest_dt",
        owner="eng-analytics@lakeforge.io",
        tier="TIER_1",
        sla_seconds=300,
        description="Live GitHub REST API commit history stream with incremental ?since= high-watermark.",
        columns=[
            ColumnContract("commit_sha", "string", nullable=False),
            ColumnContract("repo_full_name", "string", nullable=False),
            ColumnContract("author_login", "string", nullable=False),
            ColumnContract("author_email", "string", nullable=True, is_pii=True, description="Commit author email (PII)"),
            ColumnContract("message_headline", "string", nullable=False),
            ColumnContract("committed_at", "datetime", nullable=False),
        ],
    ),
}

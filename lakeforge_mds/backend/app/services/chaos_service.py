from __future__ import annotations

import random
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.domain.schemas import ChaosProfile

REGIONS = ["APAC", "EMEA", "AMER", "LATAM"]
TIERS = ["BRONZE", "SILVER", "GOLD", "PLATINUM"]
CATEGORIES = ["ELECTRONICS", "APPAREL", "HOME", "FMCG", "BEAUTY"]
CHANNELS = ["WEB", "MOBILE_APP", "MARKETPLACE", "B2B_PORTAL"]
CURRENCIES = ["USD", "IDR", "EUR", "SGD"]
ORDER_STATUSES = ["PAID", "SHIPPED", "DELIVERED", "PAID", "DELIVERED", "PENDING", "CANCELLED"]
WAREHOUSES = ["WH-JKT", "WH-SBY", "WH-SGP", "WH-NYC"]
PROVIDERS = ["STRIPE_SIM", "MIDTRANS_SIM", "VA_BANK", "EWALLET"]

FIRST_NAMES = ["Alya", "Rafi", "Maya", "Dimas", "Clara", "Kenji", "Lucas", "Nadia", "Tariq", "Elena"]
LAST_NAMES = ["Pratama", "Santoso", "Wijaya", "Tanaka", "Silva", "Kurniawan", "Vance", "Putri", "Chen", "Hidayat"]


class ChaosDataGeneratorService:
    """Generates realistic multi-tenant omnichannel batches with configurable production chaos."""

    def generate_batch(
        self,
        *,
        tenant_id: str,
        chaos_profile: ChaosProfile,
        batch_size: int = 120,
        reference_time: Optional[datetime] = None,
        backfill_start_date: Optional[date] = None,
        backfill_end_date: Optional[date] = None,
        seed: Optional[int] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        rng = random.Random(seed if seed is not None else int(datetime.now(timezone.utc).timestamp() * 1000))
        now = reference_time or datetime.now(timezone.utc)
        tenant_tag = tenant_id[:6].upper()

        # 1. Customers (stable pool of 40 customers + evolving loyalty tiers to exercise SCD Type 2)
        customers: List[Dict[str, Any]] = []
        customer_ids: List[str] = []
        for idx in range(1, 41):
            cid = f"CUST-{tenant_tag}-{idx:04d}"
            customer_ids.append(cid)
            fname = FIRST_NAMES[(idx + rng.randint(0, 2)) % len(FIRST_NAMES)]
            lname = LAST_NAMES[(idx * 3) % len(LAST_NAMES)]
            # Evolve ~25% of customers' loyalty tier or region across runs to create genuine SCD2 history
            tier = TIERS[(idx + rng.choice([0, 0, 0, 1])) % len(TIERS)]
            region = REGIONS[(idx + rng.choice([0, 0, 0, 0, 1])) % len(REGIONS)]
            customers.append(
                {
                    "customer_id": cid,
                    "full_name": f"{fname} {lname}",
                    "email": f"{fname.lower()}.{lname.lower()}.{idx}@commerce.example.com",
                    "phone": f"+62-812-{1000 + idx:04d}-{5000 + idx:04d}",
                    "region": region,
                    "loyalty_tier": tier,
                    "updated_at": (now - timedelta(minutes=rng.randint(1, 45))).isoformat(),
                }
            )

        # 2. Products (stable catalog of 24 SKUs)
        products: List[Dict[str, Any]] = []
        product_map: Dict[str, Dict[str, Any]] = {}
        for idx in range(1, 25):
            pid = f"PROD-{tenant_tag}-{idx:03d}"
            category = CATEGORIES[idx % len(CATEGORIES)]
            unit_cost = round(8.0 + (idx * 7.5), 2)
            list_price = round(unit_cost * rng.uniform(1.35, 1.85), 2)
            row = {
                "product_id": pid,
                "sku_code": f"SKU-{category[:3]}-{idx:04d}",
                "product_name": f"{category.title()} Pro Item #{idx}",
                "category": category,
                "unit_cost": unit_cost,
                "list_price": list_price,
                "updated_at": (now - timedelta(minutes=rng.randint(5, 60))).isoformat(),
            }
            products.append(row)
            product_map[pid] = row
        product_ids = list(product_map.keys())

        # 3. Orders, Order Items, Payment Events, Inventory Movements
        orders: List[Dict[str, Any]] = []
        order_items: List[Dict[str, Any]] = []
        payment_events: List[Dict[str, Any]] = []
        inventory_movements: List[Dict[str, Any]] = []

        # Seed initial inbound stock movements so ledger balances stay realistic
        for pid in product_ids:
            wh = rng.choice(WAREHOUSES)
            inventory_movements.append(
                {
                    "movement_id": f"MOV-IN-{uuid.uuid4().hex[:10].upper()}",
                    "warehouse_code": wh,
                    "product_id": pid,
                    "movement_type": "INBOUND",
                    "qty_delta": rng.randint(60, 180),
                    "reference_doc": f"PO-{now.strftime('%Y%m%d')}-{pid[-3:]}",
                    "movement_ts": (now - timedelta(hours=rng.randint(2, 12))).isoformat(),
                }
            )

        for i in range(batch_size):
            oid = f"ORD-{now.strftime('%Y%m%d')}-{uuid.uuid4().hex[:8].upper()}"
            cid = rng.choice(customer_ids)
            currency = rng.choice(CURRENCIES)
            channel = rng.choice(CHANNELS)
            status = rng.choice(ORDER_STATUSES)

            if backfill_start_date and backfill_end_date:
                span_days = max(1, (backfill_end_date - backfill_start_date).days + 1)
                chosen_day = backfill_start_date + timedelta(days=rng.randint(0, span_days - 1))
                order_ts = datetime(
                    chosen_day.year,
                    chosen_day.month,
                    chosen_day.day,
                    rng.randint(0, 23),
                    rng.randint(0, 59),
                    tzinfo=timezone.utc,
                )
            else:
                order_ts = now - timedelta(hours=rng.randint(0, 72), minutes=rng.randint(0, 59))

            num_items = rng.randint(1, 3)
            chosen_prods = rng.sample(product_ids, k=num_items)
            gross_usd = 0.0
            for pid in chosen_prods:
                qty = rng.randint(1, 5)
                uprice = product_map[pid]["list_price"]
                gross_usd += qty * uprice
                order_items.append(
                    {
                        "order_item_id": f"OI-{uuid.uuid4().hex[:10].upper()}",
                        "order_id": oid,
                        "product_id": pid,
                        "quantity": qty,
                        "unit_price": uprice,
                        "updated_at": now.isoformat(),
                    }
                )
                inventory_movements.append(
                    {
                        "movement_id": f"MOV-OUT-{uuid.uuid4().hex[:10].upper()}",
                        "warehouse_code": rng.choice(WAREHOUSES),
                        "product_id": pid,
                        "movement_type": "OUTBOUND",
                        "qty_delta": -qty,
                        "reference_doc": oid,
                        "movement_ts": (order_ts + timedelta(minutes=15)).isoformat(),
                    }
                )

            fx_mult = {"USD": 1.0, "EUR": 0.92, "SGD": 1.34, "IDR": 15800.0}[currency]
            gross_local = round(gross_usd * fx_mult, 2)
            discount_local = round(gross_local * rng.choice([0.0, 0.05, 0.1, 0.15]), 2)
            net_local = round(max(0.0, gross_local - discount_local), 2)

            orders.append(
                {
                    "order_id": oid,
                    "customer_id": cid,
                    "order_status": status,
                    "channel": channel,
                    "currency": currency,
                    "gross_amount": gross_local,
                    "discount_amount": discount_local,
                    "order_ts": order_ts.isoformat(),
                    "updated_at": now.isoformat(),
                }
            )

            pay_status = "CAPTURED" if status in ("PAID", "SHIPPED", "DELIVERED") else (
                "REFUNDED" if status == "REFUNDED" else ("FAILED" if status == "CANCELLED" else "AUTHORIZED")
            )
            settled_amt = net_local if pay_status == "CAPTURED" else 0.0
            payment_events.append(
                {
                    "payment_event_id": f"PAY-{uuid.uuid4().hex[:10].upper()}",
                    "order_id": oid,
                    "provider": rng.choice(PROVIDERS),
                    "payment_status": pay_status,
                    "settled_amount": settled_amt,
                    "event_ts": (order_ts + timedelta(minutes=3)).isoformat(),
                }
            )

        # ── Inject Requested Production Chaos Scenarios ──
        if chaos_profile in (ChaosProfile.DUPLICATE_STORM, ChaosProfile.MIXED_CHAOS):
            # Duplicate 25% of orders and payment webhooks to test Silver idempotent deduplication
            dup_count = max(5, len(orders) // 4)
            orders.extend([dict(row) for row in orders[:dup_count]])
            payment_events.extend([dict(row) for row in payment_events[:dup_count]])

        if chaos_profile in (ChaosProfile.LATE_ARRIVING, ChaosProfile.MIXED_CHAOS):
            # Inject out-of-order late events from 5-12 days ago
            for idx in range(min(10, len(orders))):
                late_ts = now - timedelta(days=rng.randint(5, 12))
                orders[idx]["order_ts"] = late_ts.isoformat()

        if chaos_profile in (ChaosProfile.SCHEMA_DRIFT_ADDITIVE, ChaosProfile.MIXED_CHAOS):
            # Upstream added two unannounced columns: campaign_code & risk_score
            for row in orders:
                row["campaign_code"] = rng.choice(["Q4-FLASH", "ORGANIC", "VIP-RETENTION"])
                row["risk_score"] = round(rng.uniform(0.01, 0.99), 3)

        if chaos_profile == ChaosProfile.SCHEMA_DRIFT_BREAKING:
            # Breaking schema drift: remove required 'currency' column & corrupt gross_amount into text
            for row in orders:
                row.pop("currency", None)
                row["gross_amount"] = "CORRUPT_TEXT_AMOUNT"

        if chaos_profile in (ChaosProfile.POISON_PILL, ChaosProfile.MIXED_CHAOS):
            # Inject invalid records (null PK, negative gross amount, invalid currency) -> caught by DLQ
            orders.append(
                {
                    "order_id": None,
                    "customer_id": customer_ids[0],
                    "order_status": "PAID",
                    "channel": "WEB",
                    "currency": "USD",
                    "gross_amount": 150.0,
                    "discount_amount": 0.0,
                    "order_ts": now.isoformat(),
                    "updated_at": now.isoformat(),
                }
            )
            orders.append(
                {
                    "order_id": f"ORD-POISON-NEG-{uuid.uuid4().hex[:6]}",
                    "customer_id": customer_ids[1],
                    "order_status": "PAID",
                    "channel": "WEB",
                    "currency": "USD",
                    "gross_amount": -999.99,
                    "discount_amount": 0.0,
                    "order_ts": now.isoformat(),
                    "updated_at": now.isoformat(),
                }
            )
            orders.append(
                {
                    "order_id": f"ORD-POISON-FX-{uuid.uuid4().hex[:6]}",
                    "customer_id": customer_ids[2],
                    "order_status": "PAID",
                    "channel": "MOBILE_APP",
                    "currency": "ZZZ_INVALID",
                    "gross_amount": 250.0,
                    "discount_amount": 10.0,
                    "order_ts": now.isoformat(),
                    "updated_at": now.isoformat(),
                }
            )
            # Also inject an orphan customer_id to trigger Silver Quality Gate referential integrity breach
            # when explicitly running POISON_PILL
            if chaos_profile == ChaosProfile.POISON_PILL:
                orders.append(
                    {
                        "order_id": f"ORD-ORPHAN-{uuid.uuid4().hex[:6]}",
                        "customer_id": "CUST-DOES-NOT-EXIST-9999",
                        "order_status": "PAID",
                        "channel": "WEB",
                        "currency": "USD",
                        "gross_amount": 500.0,
                        "discount_amount": 0.0,
                        "order_ts": now.isoformat(),
                        "updated_at": now.isoformat(),
                    }
                )

        return {
            "customers": customers,
            "products": products,
            "orders": orders,
            "order_items": order_items,
            "inventory_movements": inventory_movements,
            "payment_events": payment_events,
        }

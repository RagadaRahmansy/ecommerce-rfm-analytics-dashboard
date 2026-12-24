from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

import sqlglot
from sqlglot import exp

from app.domain.contracts import SOURCE_CONTRACTS
from app.domain.dag_definitions import DAG_ASSETS, DAG_ASSET_MAP
from app.services.transform_service import SQL_MODELS_ROOT


class LineageService:
    """AST-powered table-level & column-level lineage engine built on sqlglot.

    Parses the actual DuckDB SQL transformation models to extract:
    - Table-to-table DAG dependencies
    - Column-level lineage edges with exact SQL transformation expressions
    - Upstream root-cause & downstream blast-radius impact analysis
    """

    def _parse_model_column_lineage(self, asset_id: str, sql_text: str) -> Dict[str, Any]:
        """Parse a DuckDB SQL model via sqlglot AST and resolve CTE + table column sources."""
        parsed = sqlglot.parse_one(sql_text, read="duckdb")
        cte_map: Dict[str, exp.Select] = {}
        for cte in parsed.find_all(exp.CTE):
            if cte.alias and isinstance(cte.this, exp.Select):
                cte_map[cte.alias] = cte.this

        # Resolve physical source tables referenced across the query
        physical_tables: Set[str] = set()
        for tbl in parsed.find_all(exp.Table):
            if tbl.db and tbl.name:
                physical_tables.add(f"{tbl.db}.{tbl.name}")

        # Build recursive mapping from CTE output columns -> underlying physical table.column refs
        cte_col_sources: Dict[Tuple[str, str], Set[str]] = {}

        def _extract_alias_map(select_expr: exp.Select) -> Dict[str, str]:
            alias_to_table: Dict[str, str] = {}
            from_clause = select_expr.args.get("from_") or select_expr.args.get("from")
            if from_clause is not None:
                for tbl in from_clause.find_all(exp.Table):
                    full = f"{tbl.db}.{tbl.name}" if tbl.db else tbl.name
                    alias_to_table[tbl.alias or tbl.name] = full
            for join in select_expr.args.get("joins") or []:
                for tbl in join.find_all(exp.Table):
                    full = f"{tbl.db}.{tbl.name}" if tbl.db else tbl.name
                    alias_to_table[tbl.alias or tbl.name] = full
            return alias_to_table

        def _resolve_expr_sources(expr: exp.Expression, alias_to_table: Dict[str, str]) -> Set[str]:
            refs: Set[str] = set()
            default_tables = list(alias_to_table.values())
            for col in expr.find_all(exp.Column):
                col_name = col.name
                tbl_alias = col.table
                target_tables = (
                    [alias_to_table[tbl_alias]]
                    if tbl_alias and tbl_alias in alias_to_table
                    else default_tables
                )
                for target in target_tables:
                    if target in cte_map:
                        upstream_set = cte_col_sources.get((target, col_name))
                        if upstream_set:
                            refs.update(upstream_set)
                        else:
                            # Fallback: match any column from CTE's own upstream tables
                            refs.add(f"{target}.{col_name}")
                    elif "." in target:
                        refs.add(f"{target}.{col_name}")
            return refs

        # Process CTEs in declaration order
        for cte_name, cte_select in cte_map.items():
            alias_map = _extract_alias_map(cte_select)
            for proj in cte_select.expressions:
                out_name = proj.alias_or_name
                if out_name:
                    cte_col_sources[(cte_name, out_name)] = _resolve_expr_sources(proj, alias_map)

        # Process final outer SELECT
        columns_out: List[Dict[str, Any]] = []
        if isinstance(parsed, exp.Select):
            outer_alias_map = _extract_alias_map(parsed)
            for proj in parsed.expressions:
                out_col = proj.alias_or_name
                if not out_col:
                    continue
                sources = sorted(_resolve_expr_sources(proj, outer_alias_map))
                # Clean any unresolved CTE prefixes to physical tables when possible
                physical_sources = [s for s in sources if s.split(".")[0] in ("bronze", "silver", "gold")]
                columns_out.append(
                    {
                        "column_id": f"{asset_id}.{out_col}",
                        "asset_id": asset_id,
                        "column_name": out_col,
                        "expression_sql": proj.sql(dialect="duckdb"),
                        "upstream_columns": physical_sources,
                    }
                )

        return {
            "asset_id": asset_id,
            "physical_upstream_tables": sorted(physical_tables),
            "columns": columns_out,
        }

    def build_full_lineage_graph(self) -> Dict[str, Any]:
        """Return full table-level and AST-derived column-level lineage graph."""
        table_nodes: List[Dict[str, Any]] = []
        table_edges: List[Dict[str, str]] = []
        column_nodes: Dict[str, Dict[str, Any]] = {}
        column_edges: List[Dict[str, str]] = []

        # 1. Seed Bronze columns from declarative Source Contracts
        for table_name, contract in SOURCE_CONTRACTS.items():
            asset_id = f"bronze.{table_name}"
            for col in contract.columns:
                cid = f"{asset_id}.{col.name}"
                column_nodes[cid] = {
                    "column_id": cid,
                    "asset_id": asset_id,
                    "column_name": col.name,
                    "layer": "bronze",
                    "dtype": col.dtype,
                    "is_pii": col.is_pii,
                    "expression_sql": f"SOURCE_CONTRACT({table_name}.{col.name})",
                }

        # 2. Parse Silver & Gold SQL models with sqlglot
        for node in DAG_ASSETS:
            node_columns: List[Dict[str, Any]] = []
            if node.layer == "bronze":
                tname = node.asset_id.split(".", 1)[1]
                contract = SOURCE_CONTRACTS.get(tname)
                if contract:
                    node_columns = [
                        {
                            "column_id": f"{node.asset_id}.{c.name}",
                            "column_name": c.name,
                            "is_pii": c.is_pii,
                            "expression_sql": f"RAW({c.dtype})",
                        }
                        for c in contract.columns
                    ]
            elif node.sql_file:
                sql_path = SQL_MODELS_ROOT / node.sql_file
                if sql_path.exists():
                    parsed = self._parse_model_column_lineage(
                        node.asset_id, sql_path.read_text(encoding="utf-8")
                    )
                    for col_info in parsed["columns"]:
                        cid = col_info["column_id"]
                        is_pii = (
                            col_info["column_name"] in node.pii_columns
                            or any(
                                column_nodes.get(up, {}).get("is_pii", False)
                                for up in col_info["upstream_columns"]
                            )
                        )
                        column_nodes[cid] = {
                            "column_id": cid,
                            "asset_id": node.asset_id,
                            "column_name": col_info["column_name"],
                            "layer": node.layer,
                            "dtype": "derived",
                            "is_pii": is_pii,
                            "expression_sql": col_info["expression_sql"],
                        }
                        node_columns.append(
                            {
                                "column_id": cid,
                                "column_name": col_info["column_name"],
                                "is_pii": is_pii,
                                "expression_sql": col_info["expression_sql"],
                            }
                        )
                        for up_cid in col_info["upstream_columns"]:
                            column_edges.append(
                                {
                                    "source": up_cid,
                                    "target": cid,
                                    "transformation": col_info["expression_sql"],
                                }
                            )

            table_nodes.append(
                {
                    "asset_id": node.asset_id,
                    "layer": node.layer,
                    "owner": node.owner,
                    "tier": node.tier,
                    "tags": node.tags,
                    "sql_file": node.sql_file,
                    "columns": node_columns,
                }
            )
            for up in node.upstream:
                table_edges.append({"source": up, "target": node.asset_id})

        return {
            "tables": table_nodes,
            "table_edges": table_edges,
            "columns": list(column_nodes.values()),
            "column_edges": column_edges,
            "stats": {
                "total_tables": len(table_nodes),
                "total_columns": len(column_nodes),
                "total_column_edges": len(column_edges),
            },
        }

    def analyze_impact(self, target_id: str) -> Dict[str, Any]:
        """Compute full upstream provenance & downstream blast radius for a table or column."""
        graph = self.build_full_lineage_graph()

        # Determine if target_id is a column (3 dot parts: layer.table.col) or table (2 parts)
        parts = target_id.split(".")
        is_column = len(parts) == 3

        edges = graph["column_edges"] if is_column else graph["table_edges"]
        adj_down: Dict[str, List[str]] = {}
        adj_up: Dict[str, List[str]] = {}
        for edge in edges:
            adj_down.setdefault(edge["source"], []).append(edge["target"])
            adj_up.setdefault(edge["target"], []).append(edge["source"])

        def _bfs(start: str, adj: Dict[str, List[str]]) -> List[str]:
            visited: List[str] = []
            seen: Set[str] = {start}
            q = deque([start])
            while q:
                curr = q.popleft()
                for nxt in adj.get(curr, []):
                    if nxt not in seen:
                        seen.add(nxt)
                        visited.append(nxt)
                        q.append(nxt)
            return visited

        upstream = _bfs(target_id, adj_up)
        downstream = _bfs(target_id, adj_down)
        impacted_gold_assets = sorted(
            {
                (".".join(x.split(".")[:2]) if is_column else x)
                for x in downstream
                if x.startswith("gold.")
            }
        )
        col_meta = next((c for c in graph["columns"] if c["column_id"] == target_id), None)

        return {
            "target_id": target_id,
            "target_type": "column" if is_column else "table",
            "expression_sql": col_meta["expression_sql"] if col_meta else None,
            "is_pii": col_meta["is_pii"] if col_meta else False,
            "upstream": upstream,
            "downstream": downstream,
            "blast_radius_count": len(downstream),
            "impacted_gold_marts": impacted_gold_assets,
        }

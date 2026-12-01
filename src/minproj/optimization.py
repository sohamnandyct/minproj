from __future__ import annotations

import heapq
import math

import polars as pl


def shortest_supply_paths(
    nodes: pl.DataFrame,
    edges: pl.DataFrame,
    supply_node_ids: set[str],
    demand_node_ids: set[str],
    *,
    directed: bool = False,
) -> pl.DataFrame:
    """Return the least-cost verified route from any supply node to each demand node."""
    required_nodes = {"node_id"}
    required_edges = {
        "edge_id",
        "source_node_id",
        "target_node_id",
        "routing_cost",
    }
    if missing := required_nodes - set(nodes.columns):
        raise ValueError(f"nodes missing required columns: {sorted(missing)}")
    if missing := required_edges - set(edges.columns):
        raise ValueError(f"edges missing required columns: {sorted(missing)}")
    if nodes["node_id"].null_count() or nodes["node_id"].n_unique() != nodes.height:
        raise ValueError("node_id must be non-null and unique")
    if edges["edge_id"].null_count() or edges["edge_id"].n_unique() != edges.height:
        raise ValueError("edge_id must be non-null and unique")

    node_ids = set(nodes["node_id"])
    unknown_terminals = (supply_node_ids | demand_node_ids) - node_ids
    if unknown_terminals:
        raise ValueError(
            f"unknown supply/demand nodes: {sorted(unknown_terminals)[:5]}"
        )
    edge_endpoints = set(edges["source_node_id"]) | set(edges["target_node_id"])
    unknown_endpoints = edge_endpoints - node_ids
    if unknown_endpoints:
        raise ValueError(
            f"edges reference unknown nodes: {sorted(unknown_endpoints)[:5]}"
        )
    invalid = edges.filter(
        pl.col("routing_cost").is_null()
        | ~pl.col("routing_cost").is_finite()
        | (pl.col("routing_cost") < 0)
    )
    if invalid.height:
        raise ValueError(f"{invalid.height} edges have invalid routing_cost")

    adjacency: dict[str, list[tuple[str, float, str]]] = {}
    for edge_id, source, target, cost in edges.select(
        "edge_id", "source_node_id", "target_node_id", "routing_cost"
    ).iter_rows():
        adjacency.setdefault(source, []).append((target, cost, edge_id))
        if not directed:
            adjacency.setdefault(target, []).append((source, cost, edge_id))

    distances = {node_id: 0.0 for node_id in supply_node_ids}
    origins = {node_id: node_id for node_id in supply_node_ids}
    previous: dict[str, tuple[str, str]] = {}
    queue = [(0.0, node_id) for node_id in supply_node_ids]
    heapq.heapify(queue)
    pending = set(demand_node_ids)
    while queue and pending:
        distance, current = heapq.heappop(queue)
        if distance != distances.get(current):
            continue
        pending.discard(current)
        for neighbor, cost, edge_id in adjacency.get(current, []):
            candidate = distance + cost
            if candidate < distances.get(neighbor, math.inf):
                distances[neighbor] = candidate
                origins[neighbor] = origins[current]
                previous[neighbor] = (current, edge_id)
                heapq.heappush(queue, (candidate, neighbor))

    result = []
    for demand in sorted(demand_node_ids):
        if demand not in distances:
            result.append(
                {
                    "demand_node_id": demand,
                    "supply_node_id": None,
                    "total_routing_cost": None,
                    "path_node_ids": [],
                    "path_edge_ids": [],
                    "route_found": False,
                }
            )
            continue
        path_nodes = [demand]
        path_edges = []
        cursor = demand
        while cursor not in supply_node_ids:
            cursor, edge_id = previous[cursor]
            path_nodes.append(cursor)
            path_edges.append(edge_id)
        result.append(
            {
                "demand_node_id": demand,
                "supply_node_id": origins[demand],
                "total_routing_cost": distances[demand],
                "path_node_ids": list(reversed(path_nodes)),
                "path_edge_ids": list(reversed(path_edges)),
                "route_found": True,
            }
        )
    return pl.DataFrame(result)

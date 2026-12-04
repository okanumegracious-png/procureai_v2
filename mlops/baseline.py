"""Leakage-aware temporal baseline for procurement unit-price evaluation."""
from __future__ import annotations

from collections import defaultdict
from statistics import median

from mlops.metrics import wape


def temporal_split(rows: list[dict], test_fraction: float = 0.2):
    if not 0 < test_fraction < 1:
        raise ValueError("test_fraction must be between 0 and 1")
    ordered = sorted(rows, key=lambda row: (row["created_at"], row["quote_id"]))
    split_at = int(len(ordered) * (1 - test_fraction))
    if split_at < 1 or split_at >= len(ordered):
        raise ValueError("Not enough observations for a temporal train/test split")
    return ordered[:split_at], ordered[split_at:]


def evaluate_group_median_baseline(rows: list[dict]) -> dict:
    """Evaluate a transparent historical-median baseline on a future holdout."""
    train, test = temporal_split(rows)
    by_item = defaultdict(list)
    by_category = defaultdict(list)
    all_prices = []
    for row in train:
        price = float(row["unit_price"])
        all_prices.append(price)
        by_item[(row["item_key"], row["category"], row["unit"])].append(price)
        by_category[(row["category"], row["unit"])].append(price)

    global_median = median(all_prices)
    actual, predicted = [], []
    for row in test:
        key = (row["item_key"], row["category"], row["unit"])
        category_key = (row["category"], row["unit"])
        prediction = median(by_item[key]) if key in by_item else (
            median(by_category[category_key]) if category_key in by_category else global_median
        )
        actual.append(float(row["unit_price"]))
        predicted.append(float(prediction))

    return {
        "baseline": "temporal_group_median",
        "train_rows": len(train),
        "test_rows": len(test),
        "wape": wape(actual, predicted),
        "currency": sorted({row["currency"] for row in rows}),
        "evaluation": "chronological_holdout",
    }

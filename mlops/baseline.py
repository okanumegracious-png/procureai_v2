"""Leakage-aware temporal baseline grouped by purchase request."""
from collections import defaultdict
from statistics import median
from mlops.metrics import wape

def temporal_split(rows, test_fraction=0.2):
    if not 0<test_fraction<1: raise ValueError("test_fraction must be between 0 and 1")
    groups=defaultdict(list)
    for row in rows: groups[row.get("request_id",row.get("quote_id"))].append(row)
    ordered=sorted(groups.items(),key=lambda pair:(max(r["created_at"] for r in pair[1]),str(pair[0])))
    split=int(len(ordered)*(1-test_fraction))
    if split<1 or split>=len(ordered): raise ValueError("Not enough distinct purchase requests for temporal split")
    train_ids={key for key,_ in ordered[:split]}
    train=[r for r in rows if r.get("request_id",r.get("quote_id")) in train_ids]
    test=[r for r in rows if r.get("request_id",r.get("quote_id")) not in train_ids]
    return train,test

def evaluate_group_median_baseline(rows):
    currencies={r.get("currency") for r in rows}
    if len(currencies)!=1: raise ValueError("Evaluation requires exactly one workspace currency")
    train,test=temporal_split(rows)
    item_prices=defaultdict(list); category_prices=defaultdict(list); all_prices=[]
    for r in train:
        price=float(r["unit_price"]); all_prices.append(price)
        item_prices[(r["item_key"],r["category"],r["unit"])].append(price)
        category_prices[(r["category"],r["unit"])].append(price)
    fallback=median(all_prices); actual=[]; predicted=[]
    for r in test:
        key=(r["item_key"],r["category"],r["unit"]); cat=(r["category"],r["unit"])
        predicted.append(median(item_prices[key]) if key in item_prices else median(category_prices[cat]) if cat in category_prices else fallback)
        actual.append(float(r["unit_price"]))
    return {"baseline":"temporal_group_median","train_rows":len(train),"test_rows":len(test),
        "train_requests":len({r.get("request_id",r.get("quote_id")) for r in train}),
        "test_requests":len({r.get("request_id",r.get("quote_id")) for r in test}),
        "wape":wape(actual,predicted),"currency":next(iter(currencies)),
        "evaluation":"chronological_purchase_request_holdout"}

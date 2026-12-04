"""First offline candidate model for procurement unit-price estimation."""
from datetime import datetime
from mlops.baseline import temporal_split,evaluate_group_median_baseline
from mlops.data import MIN_MODEL_ITEMS,MIN_MODEL_REQUESTS,MIN_MODEL_ROWS
from mlops.kpis import KPI_CONTRACTS
from mlops.metrics import promotion_gate,wape

def _features(rows):
    result=[]
    for r in rows:
        dt=datetime.fromisoformat(str(r["created_at"]).replace("Z","+00:00"))
        result.append({"item_key":r["item_key"],"category":r["category"],"unit":r["unit"],
            "quantity":float(r["quantity"]),"year":dt.year,"month":dt.month})
    return result

def build_price_pipeline():
    try:
        from sklearn.compose import ColumnTransformer
        from sklearn.ensemble import RandomForestRegressor
        from sklearn.pipeline import Pipeline
        from sklearn.preprocessing import OneHotEncoder
    except ImportError as exc:
        raise RuntimeError("Install MLOps dependencies with pip install -r mlops/requirements.txt") from exc
    transform=ColumnTransformer([
        ("categorical",OneHotEncoder(handle_unknown="ignore"),["item_key","category","unit"]),
        ("numeric","passthrough",["quantity","year","month"]),
    ])
    return Pipeline([("features",transform),("model",RandomForestRegressor(
        n_estimators=300,max_depth=8,min_samples_leaf=2,max_features=0.8,
        random_state=42,n_jobs=-1))])

def evaluate_price_candidate(rows):
    if not rows: raise ValueError("No usable observations")
    currencies={r.get("currency") for r in rows}
    if len(currencies)!=1: raise ValueError("Evaluation requires exactly one workspace currency")
    items=len({r["item_key"] for r in rows})
    requests=len({r.get("request_id",r.get("quote_id")) for r in rows})
    if len(rows)<MIN_MODEL_ROWS or items<MIN_MODEL_ITEMS or requests<MIN_MODEL_REQUESTS:
        raise ValueError(f"Requires {MIN_MODEL_ROWS} quotes, {MIN_MODEL_ITEMS} items and {MIN_MODEL_REQUESTS} requests")
    train,test=temporal_split(rows)
    baseline=evaluate_group_median_baseline(rows)
    model=build_price_pipeline()
    model.fit(_features(train),[float(r["unit_price"]) for r in train])
    predicted=model.predict(_features(test)).tolist()
    candidate=wape([float(r["unit_price"]) for r in test],predicted)
    contract=KPI_CONTRACTS["procurement_price_v1"]
    gate=promotion_gate(candidate,baseline["wape"],float(contract.pilot_target),0.05)
    return model,{"model_id":contract.model_id,"business_outcome":contract.business_outcome,
        "primary_kpi":contract.primary_metric,"pilot_target_wape":contract.pilot_target,
        "currency":next(iter(currencies)),"observations":len(rows),"distinct_items":items,
        "distinct_purchase_requests":requests,"train_quotes":len(train),"test_quotes":len(test),
        "baseline":baseline,"candidate_wape":candidate,"promotion":gate,
        "production_ready":False,"human_approval_required":True}

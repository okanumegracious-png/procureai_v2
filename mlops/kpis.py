"""Business KPI contracts for ProcureAI models.

Targets are pilot hypotheses, not claims about achieved production performance.
A model cannot be promoted until a business owner approves its baseline and target.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class KPIContract:
    model_id: str
    business_outcome: str
    primary_metric: str
    direction: str
    pilot_target: float | None
    unit: str
    baseline_required: bool = True
    human_approval_required: bool = True


KPI_CONTRACTS = {
    "procurement_price_v1": KPIContract(
        model_id="procurement_price_v1",
        business_outcome="Reduce avoidable purchase-price variance without weakening technical compliance.",
        primary_metric="wape",
        direction="minimize",
        pilot_target=0.15,
        unit="ratio",
    ),
    "demand_forecast_v1": KPIContract(
        model_id="demand_forecast_v1",
        business_outcome="Reduce stockouts and excess inventory through better demand planning.",
        primary_metric="wape",
        direction="minimize",
        pilot_target=0.20,
        unit="ratio",
    ),
    "supplier_reliability_v1": KPIContract(
        model_id="supplier_reliability_v1",
        business_outcome="Improve on-time, complete supplier delivery.",
        primary_metric="on_time_delivery_rate",
        direction="maximize",
        pilot_target=None,
        unit="ratio",
    ),
    "predictive_maintenance_v1": KPIContract(
        model_id="predictive_maintenance_v1",
        business_outcome="Reduce unplanned equipment downtime and emergency maintenance spend.",
        primary_metric="unplanned_downtime_hours",
        direction="minimize",
        pilot_target=None,
        unit="hours",
    ),
}

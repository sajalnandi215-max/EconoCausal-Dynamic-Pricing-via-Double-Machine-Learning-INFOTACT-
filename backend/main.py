
import os
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from scipy import stats
from scipy.optimize import milp, Bounds, LinearConstraint


# ============================================================
# 1. APPLICATION CONFIGURATION
# ============================================================

BASE_DIR = Path(__file__).resolve().parent

DATA_FILE = BASE_DIR / "prescribed_discount_matrix.csv"
BASELINE_FILE = BASE_DIR / "training_baseline.csv"

ALLOWED_ORIGINS = os.getenv(
    "CORS_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173"
).split(",")

app = FastAPI(
    title="EconoCausal API Engine",
    description=(
        "Dynamic Pricing and Prescriptive Analytics "
        "powered by Double Machine Learning"
    ),
    version="2.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in ALLOWED_ORIGINS],
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


# ============================================================
# 2. GLOBAL DATA
# ============================================================

df = pd.DataFrame()
baseline_df = pd.DataFrame()

REQUIRED_COLUMNS = {
    "Customer_ID",
    "ite_uplift",
    "prescribed_discount"
}

TIER_UPLIFT_COLUMNS = {
    10: "ite_uplift_10",
    20: "ite_uplift_20",
    30: "ite_uplift_30"
}


def load_data():

    global df, baseline_df

    if not DATA_FILE.exists():
        raise RuntimeError(
            f"Prescription dataset not found: {DATA_FILE}"
        )

    data = pd.read_csv(DATA_FILE)

    missing = REQUIRED_COLUMNS - set(data.columns)

    if missing:
        raise RuntimeError(
            f"Missing CSV columns: {sorted(missing)}"
        )

    if data.empty:
        raise RuntimeError("Prescription dataset is empty.")

    if data["Customer_ID"].duplicated().any():
        raise RuntimeError("Duplicate Customer_ID values found.")

    data["ite_uplift"] = pd.to_numeric(
        data["ite_uplift"], errors="coerce"
    )

    data["prescribed_discount"] = pd.to_numeric(
        data["prescribed_discount"], errors="coerce"
    )

    if not np.isfinite(
        data[["ite_uplift", "prescribed_discount"]].to_numpy()
    ).all():
        raise RuntimeError("Invalid numeric values in prescription data.")

    if (data["prescribed_discount"] < 0).any():
        raise RuntimeError("Negative discount values are not allowed.")

    for col in TIER_UPLIFT_COLUMNS.values():
        if col in data.columns:
            data[col] = pd.to_numeric(
                data[col], errors="coerce"
            )

            if not np.isfinite(data[col].to_numpy()).all():
                raise RuntimeError(f"Invalid values in {col}")

    df = data.sort_values(
        "ite_uplift",
        ascending=False
    ).reset_index(drop=True)

    if BASELINE_FILE.exists():
        baseline = pd.read_csv(BASELINE_FILE)

        if baseline.empty:
            raise RuntimeError("Training baseline is empty.")

        baseline_df = baseline.select_dtypes(
            include=np.number
        ).copy()

        if baseline_df.empty:
            raise RuntimeError(
                "No numeric features in training baseline."
            )

    else:
        baseline_df = pd.DataFrame()

    print(f"Loaded {len(df)} customer records.")
    print(f"Training baseline available: {not baseline_df.empty}")


@app.on_event("startup")
def startup_event():
    load_data()


# ============================================================
# 3. PYDANTIC SCHEMAS
# ============================================================

class CustomerRecommendationRequest(BaseModel):

    customer_id: str = Field(
        ...,
        min_length=1,
        description="Existing customer ID from prescription CSV"
    )


class DriftDetectionRequest(BaseModel):

    features: Dict[str, List[float]] = Field(
        ...,
        description="Incoming numeric feature batches"
    )


class OptimizationRequest(BaseModel):

    budget: float = Field(
        ...,
        gt=0,
        description="Total expected discount budget in USD"
    )


# ============================================================
# 4. HELPER FUNCTIONS
# ============================================================

def ensure_data_loaded():

    if df.empty:
        raise HTTPException(
            status_code=503,
            detail="Prescription dataset is unavailable."
        )


def get_numeric(value):

    number = float(value)

    if not np.isfinite(number):
        raise ValueError("Non-finite numeric value.")

    return number


# ============================================================
# 5. ROOT AND HEALTH ENDPOINTS
# ============================================================

@app.get("/")
def root():

    return {
        "status": "online",
        "service": "EconoCausal Inference Engine",
        "version": "2.0.0",
        "records_loaded": len(df),
        "baseline_available": not baseline_df.empty
    }


@app.get("/health")
def health():

    return {
        "status": "healthy" if not df.empty else "degraded",
        "dataset_loaded": not df.empty,
        "baseline_loaded": not baseline_df.empty
    }


# ============================================================
# 6. DASHBOARD ANALYTICS
# ============================================================

@app.get("/api/dashboard-data")
def get_dashboard_data(
    budget: float = Query(default=5000, gt=0),
    cost_per_discount: float = Query(default=10, gt=0)
):

    ensure_data_loaded()

    total_customers = len(df)

    target_count = min(
        int(budget / cost_per_discount),
        total_customers
    )

    targeted = df.head(target_count)

    incremental_conversions = float(
        targeted["ite_uplift"].sum()
    )

    total_uplift = float(df["ite_uplift"].sum())

    random_benchmark = (
        target_count / total_customers
    ) * total_uplift

    targeting_efficiency = (
        incremental_conversions / random_benchmark
        if random_benchmark > 0
        else None
    )

    # Estimated cumulative ITE ranking curve.
    # This is NOT an observed-outcome Qini evaluation.

    curve_steps = 20
    step_size = max(
        1,
        int(np.ceil(total_customers / curve_steps))
    )

    uplift_curve = []
    running_uplift = 0.0

    for start in range(0, total_customers, step_size):

        chunk = df.iloc[start:start + step_size]

        running_uplift += float(
            chunk["ite_uplift"].sum()
        )

        population_pct = (
            (start + len(chunk)) / total_customers
        ) * 100

        random_uplift = (
            population_pct / 100
        ) * total_uplift

        uplift_curve.append({
            "population_pct": round(population_pct, 2),
            "causal": round(running_uplift, 4),
            "random": round(random_uplift, 4)
        })

    customer_columns = [
        "Customer_ID",
        "ite_uplift",
        "prescribed_discount"
    ]

    top_customers = (
        df.head(15)[customer_columns]
        .to_dict(orient="records")
    )

    return {
        "kpis": {
            "budget": budget,
            "targeted_customers": target_count,
            "total_customers": total_customers,
            "incremental_orders": round(
                incremental_conversions, 4
            ),
            "roi_multiplier": (
                round(targeting_efficiency, 4)
                if targeting_efficiency is not None
                else None
            ),
            "metric_note": (
                "Targeting efficiency ratio based on estimated ITE; "
                "not financial ROI."
            )
        },
        "uplift_curve": uplift_curve,
        "curve_type": "estimated_ite_ranking_curve_not_qini",
        "top_customers": top_customers
    }


# ============================================================
# 7. CUSTOMER DISCOUNT RECOMMENDATION
# ============================================================

@app.post("/api/recommend-discount")
def recommend_discount(
    request: CustomerRecommendationRequest
):

    ensure_data_loaded()

    customer = df[
        df["Customer_ID"].astype(str)
        == request.customer_id
    ]

    if customer.empty:
        raise HTTPException(
            status_code=404,
            detail="Customer not found."
        )

    row = customer.iloc[0]

    prescribed_discount = get_numeric(
        row["prescribed_discount"]
    )

    ite = get_numeric(row["ite_uplift"])

    return {
        "customer_id": request.customer_id,
        "predicted_ite": round(ite, 6),
        "recommended_discount": prescribed_discount,
        "recommendation_source": (
            "Precomputed DML prescription matrix"
        ),
        "available_tier_predictions": {
            str(tier): (
                round(float(row[column]), 6)
                if column in df.columns
                else None
            )
            for tier, column in TIER_UPLIFT_COLUMNS.items()
        }
    }


# ============================================================
# 8. BUDGET-CONSTRAINED DISCOUNT OPTIMIZATION
# ============================================================

@app.post("/api/optimize-budget")
def optimize_budget(
    request: OptimizationRequest
):

    ensure_data_loaded()

    required = {
        "baseline_conversion_prob",
        "product_margin",
        "ite_uplift_10",
        "ite_uplift_20",
        "ite_uplift_30"
    }

    missing = required - set(df.columns)

    if missing:
        raise HTTPException(
            status_code=422,
            detail={
                "message": (
                    "Advanced optimization requires "
                    "additional DML and business columns."
                ),
                "missing_columns": sorted(missing)
            }
        )

    if not np.isfinite(
        df[list(required)].to_numpy(dtype=float)
    ).all():
        raise HTTPException(
            status_code=422,
            detail="Invalid optimization data."
        )

    if (
        (df["baseline_conversion_prob"] < 0).any()
        or (df["baseline_conversion_prob"] > 1).any()
        or (df["product_margin"] <= 0).any()
    ):
        raise HTTPException(
            status_code=422,
            detail="Invalid probabilities or product margins."
        )

    customers = len(df)
    tiers = [0, 10, 20, 30]

    # One binary decision variable per customer per tier.
    variable_count = customers * len(tiers)

    profits = np.zeros(variable_count)
    spending = np.zeros(variable_count)

    for i, (_, row) in enumerate(df.iterrows()):

        base_prob = float(
            row["baseline_conversion_prob"]
        )

        margin = float(row["product_margin"])

        for j, discount in enumerate(tiers):

            idx = i * len(tiers) + j

            if discount == 0:
                uplift = 0.0

            else:
                uplift = float(
                    row[TIER_UPLIFT_COLUMNS[discount]]
                )

            probability = np.clip(
                base_prob + uplift,
                0,
                1
            )

            spending[idx] = (
                probability * discount
            )

            profits[idx] = (
                probability * (margin - discount)
            )

    # Maximize expected profit by minimizing negative profit.
    objective = -profits

    # Each customer must receive exactly one tier.
    assignment_matrix = np.zeros(
        (customers, variable_count)
    )

    for i in range(customers):

        start = i * len(tiers)
        assignment_matrix[i, start:start + 4] = 1

    constraints = [
        LinearConstraint(
            assignment_matrix,
            lb=np.ones(customers),
            ub=np.ones(customers)
        ),
        LinearConstraint(
            spending.reshape(1, -1),
            lb=-np.inf,
            ub=request.budget
        )
    ]

    result = milp(
        c=objective,
        integrality=np.ones(variable_count),
        bounds=Bounds(
            np.zeros(variable_count),
            np.ones(variable_count)
        ),
        constraints=constraints
    )

    if not result.success:
        raise HTTPException(
            status_code=500,
            detail=f"Optimization failed: {result.message}"
        )

    decisions = np.rint(result.x).reshape(
        customers, len(tiers)
    )

    prescriptions = []

    for i in range(customers):

        tier_index = int(np.argmax(decisions[i]))
        discount = tiers[tier_index]

        idx = i * len(tiers) + tier_index

        prescriptions.append({
            "Customer_ID": str(df.iloc[i]["Customer_ID"]),
            "recommended_discount": discount,
            "expected_profit": round(
                float(profits[idx]), 2
            ),
            "expected_discount_cost": round(
                float(spending[idx]), 2
            )
        })

    prescriptions_df = pd.DataFrame(prescriptions)

    return {
        "status": "success",
        "budget": request.budget,
        "expected_budget_used": round(
            float(spending @ result.x), 2
        ),
        "expected_total_profit": round(
            float(profits @ result.x), 2
        ),
        "customers_optimized": customers,
        "discount_distribution": {
            str(tier): int(
                (prescriptions_df["recommended_discount"] == tier).sum()
            )
            for tier in tiers
        },
        "prescriptions": prescriptions
    }


# ============================================================
# 9. DATA DRIFT DETECTION USING KS-TEST
# ============================================================

@app.post("/api/drift-detect")
def detect_data_drift(
    batch: DriftDetectionRequest
):

    if baseline_df.empty:
        raise HTTPException(
            status_code=503,
            detail=(
                "Training baseline unavailable. "
                "Provide backend/training_baseline.csv."
            )
        )

    if not batch.features:
        raise HTTPException(
            status_code=400,
            detail="No features supplied."
        )

    results = {}
    drift_detected = False

    for feature, incoming_values in batch.features.items():

        if feature not in baseline_df.columns:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown baseline feature: {feature}"
            )

        incoming = np.asarray(
            incoming_values,
            dtype=float
        )

        reference = baseline_df[feature].dropna().to_numpy()

        if len(incoming) < 10:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"At least 10 values required for {feature}."
                )
            )

        if (
            len(reference) < 10
            or not np.isfinite(incoming).all()
        ):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid data for feature: {feature}"
            )

        statistic, p_value = stats.ks_2samp(
            reference,
            incoming
        )

        feature_drift = bool(p_value < 0.05)

        drift_detected = (
            drift_detected or feature_drift
        )

        results[feature] = {
            "ks_statistic": round(float(statistic), 4),
            "p_value": round(float(p_value), 6),
            "drift_detected": feature_drift
        }

    return {
        "drift_detected": drift_detected,
        "alert_level": (
            "WARNING" if drift_detected else "HEALTHY"
        ),
        "significance_level": 0.05,
        "metrics": results,
        "recommendation": (
            "Investigate feature drift and evaluate whether "
            "causal model retraining is required."
            if drift_detected
            else "No statistically significant drift detected "
                 "in the submitted features."
        )
    }


# ============================================================
# 10. RUN APPLICATION
# ============================================================

if __name__ == "__main__":

    import uvicorn

    uvicorn.run(
        "main:app",
        host="127.0.0.1",
        port=8000,
        reload=True
    )

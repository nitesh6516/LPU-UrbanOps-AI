# FastAPI router for AI/ML model management and anomaly detection

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
import json
import math
import os
import statistics

from ..database import get_db
from ..models.telemetry import Telemetry

router = APIRouter(prefix="/api/models", tags=["models"])

MODEL_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../trained_models/isolation_forest.joblib"))
FALLBACK_MODEL_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../trained_models/isolation_forest_stats.json"))


def _compute_stats_model(rows):
    """Lightweight pure-Python statistical fallback when scikit-learn DLLs are blocked."""
    by_metric = {}
    for r in rows:
        by_metric.setdefault(r.metric, []).append(r.value)
    stats = {}
    for metric, vals in by_metric.items():
        mean = statistics.fmean(vals)
        stdev = statistics.pstdev(vals) if len(vals) > 1 else 0.0
        stats[metric] = {"mean": mean, "stdev": max(stdev, 1e-6), "count": len(vals)}
    return {"engine": "zscore-fallback", "metrics": stats}


@router.post("/train", summary="Train Isolation Forest on stored telemetry")
def train_model(db: Session = Depends(get_db)):
    rows = db.query(Telemetry).all()
    if not rows:
        raise HTTPException(status_code=404, detail="No telemetry data to train on")

    os.makedirs(os.path.dirname(MODEL_PATH), exist_ok=True)
    try:
        import joblib
        import pandas as pd
        from ..ml.isolation_forest import train_isolation_forest

        df = pd.DataFrame([
            {"segment_id": r.segment_id, "metric": r.metric, "value": r.value}
            for r in rows
        ])
        df = pd.get_dummies(df, columns=["metric"], prefix="metric")
        X = df.drop(columns=["segment_id"], errors="ignore")
        model = train_isolation_forest(X)
        joblib.dump({"model": model, "columns": list(X.columns)}, MODEL_PATH)
        return {"status": "trained", "engine": "isolation_forest", "samples": len(rows), "model_path": MODEL_PATH}
    except Exception:
        stats_model = _compute_stats_model(rows)
        with open(FALLBACK_MODEL_PATH, "w", encoding="utf-8") as f:
            json.dump(stats_model, f)
        return {"status": "trained", "engine": "statistical_fallback", "samples": len(rows), "model_path": FALLBACK_MODEL_PATH}


@router.get("/status", summary="Check if a trained model exists")
def model_status():
    if os.path.isfile(MODEL_PATH):
        return {"trained": True, "engine": "isolation_forest", "model_path": MODEL_PATH}
    if os.path.isfile(FALLBACK_MODEL_PATH):
        return {"trained": True, "engine": "statistical_fallback", "model_path": FALLBACK_MODEL_PATH}
    return {"trained": False, "engine": None, "model_path": None}


@router.get("/anomalies", summary="Return latest anomalies based on Isolation Forest")
def get_anomalies(db: Session = Depends(get_db)):
    from .telemetry import get_latest
    latest = get_latest(db)
    if not latest:
        return []

    if os.path.isfile(MODEL_PATH):
        try:
            import joblib
            import pandas as pd

            bundle = joblib.load(MODEL_PATH)
            model = bundle["model"] if isinstance(bundle, dict) else bundle
            columns = bundle.get("columns") if isinstance(bundle, dict) else None
            df = pd.DataFrame(latest)
            encoded = pd.get_dummies(df, columns=["metric"], prefix="metric")
            X = encoded.drop(columns=["segment_id", "timestamp"], errors="ignore")
            if columns:
                X = X.reindex(columns=columns, fill_value=0)
            scores = model.decision_function(X)
            results = []
            for idx, score in enumerate(scores):
                if score < 0:
                    rec = dict(latest[idx])
                    rec["score"] = round(float(score), 4)
                    results.append(rec)
            return results
        except Exception:
            pass

    if not os.path.isfile(FALLBACK_MODEL_PATH):
        rows = db.query(Telemetry).all()
        if not rows:
            raise HTTPException(status_code=404, detail="Model not trained")
        stats_model = _compute_stats_model(rows)
        os.makedirs(os.path.dirname(FALLBACK_MODEL_PATH), exist_ok=True)
        with open(FALLBACK_MODEL_PATH, "w", encoding="utf-8") as f:
            json.dump(stats_model, f)
    else:
        with open(FALLBACK_MODEL_PATH, "r", encoding="utf-8") as f:
            stats_model = json.load(f)

    metric_stats = stats_model.get("metrics", {})
    results = []
    for rec in latest:
        st = metric_stats.get(rec["metric"])
        if not st:
            continue
        z = abs(rec["value"] - st["mean"]) / max(st["stdev"], 1e-6)
        if z >= 1.35:
            item = dict(rec)
            item["score"] = round(-float(z), 4)
            results.append(item)
    results.sort(key=lambda r: r["score"])
    return results

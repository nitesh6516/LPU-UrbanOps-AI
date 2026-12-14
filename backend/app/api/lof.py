from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
import json
import os

from ..database import get_db
from ..models.telemetry import Telemetry

router = APIRouter(prefix="/api/lof", tags=["lof"])

LOF_MODEL_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../trained_models/lof.joblib"))
FALLBACK_LOF_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../trained_models/lof_fallback.json"))


def _build_knn_baseline(rows):
    """Pure-Python per-metric sorted values for LOF-style local density fallback."""
    by_metric = {}
    for r in rows:
        by_metric.setdefault(r.metric, []).append(float(r.value))
    return {"engine": "knn-density-fallback", "by_metric": by_metric}


@router.post("/train", summary="Train Local Outlier Factor on stored telemetry")
def train_lof_model(db: Session = Depends(get_db)):
    rows = db.query(Telemetry).all()
    if not rows:
        raise HTTPException(status_code=404, detail="No telemetry data to train on")

    os.makedirs(os.path.dirname(LOF_MODEL_PATH), exist_ok=True)
    try:
        import joblib
        import pandas as pd
        from ..ml.lof import train_lof

        df = pd.DataFrame([
            {"segment_id": r.segment_id, "metric": r.metric, "value": r.value}
            for r in rows
        ])
        df = pd.get_dummies(df, columns=["metric"], prefix="metric")
        X = df.drop(columns=["segment_id"], errors="ignore")
        model = train_lof(X)
        joblib.dump({"model": model, "columns": list(X.columns)}, LOF_MODEL_PATH)
        return {"status": "trained", "engine": "lof", "samples": len(rows), "model_path": LOF_MODEL_PATH}
    except Exception:
        baseline = _build_knn_baseline(rows)
        with open(FALLBACK_LOF_PATH, "w", encoding="utf-8") as f:
            json.dump(baseline, f)
        return {"status": "trained", "engine": "local_density_fallback", "samples": len(rows), "model_path": FALLBACK_LOF_PATH}


@router.get("/status", summary="Check LOF model existence")
def lof_status():
    if os.path.isfile(LOF_MODEL_PATH):
        return {"trained": True, "engine": "lof", "model_path": LOF_MODEL_PATH}
    if os.path.isfile(FALLBACK_LOF_PATH):
        return {"trained": True, "engine": "local_density_fallback", "model_path": FALLBACK_LOF_PATH}
    return {"trained": False, "engine": None, "model_path": None}


@router.get("/anomalies", summary="Detect anomalies using LOF model")
def lof_anomalies(db: Session = Depends(get_db)):
    rows = db.query(Telemetry).order_by(Telemetry.timestamp.desc()).limit(250).all()
    if not rows:
        return []

    if os.path.isfile(LOF_MODEL_PATH):
        try:
            import joblib
            import pandas as pd

            bundle = joblib.load(LOF_MODEL_PATH)
            model = bundle["model"] if isinstance(bundle, dict) else bundle
            df = pd.DataFrame([
                {"id": r.id, "segment_id": r.segment_id, "metric": r.metric, "value": r.value}
                for r in rows
            ])
            encoded = pd.get_dummies(df, columns=["metric"], prefix="metric")
            X = encoded.drop(columns=["id", "segment_id"], errors="ignore")
            preds = model.fit_predict(X)
            lofs = getattr(model, "negative_outlier_factor_", None)
            results = []
            for idx, pred in enumerate(preds):
                if pred == -1:
                    r = rows[idx]
                    results.append({
                        "segment_id": r.segment_id,
                        "metric": r.metric,
                        "value": r.value,
                        "score": round(float(lofs[idx]), 4) if lofs is not None else -1.5,
                        "timestamp": r.timestamp.isoformat(),
                    })
            return results[:50]
        except Exception:
            pass

    if not os.path.isfile(FALLBACK_LOF_PATH):
        baseline = _build_knn_baseline(rows)
        os.makedirs(os.path.dirname(FALLBACK_LOF_PATH), exist_ok=True)
        with open(FALLBACK_LOF_PATH, "w", encoding="utf-8") as f:
            json.dump(baseline, f)
    else:
        with open(FALLBACK_LOF_PATH, "r", encoding="utf-8") as f:
            baseline = json.load(f)

    # Pure-Python local k-nearest-neighbor distance ratio against per-metric values
    by_metric = baseline.get("by_metric", {})
    results = []
    seen = set()
    for r in rows:
        key = (r.segment_id, r.metric)
        if key in seen:
            continue
        seen.add(key)
        vals = by_metric.get(r.metric, [])
        if len(vals) < 4:
            continue
        dists = sorted(abs(r.value - v) for v in vals)
        k = min(5, len(dists) - 1)
        local_dist = sum(dists[1 : k + 1]) / max(k, 1)
        median_spread = sorted(abs(vals[i] - vals[j]) for i in range(len(vals)) for j in range(i + 1, len(vals)))
        typical = median_spread[len(median_spread) // 2] if median_spread else 1.0
        ratio = local_dist / max(typical, 1e-6)
        if ratio >= 1.4:
            results.append({
                "segment_id": r.segment_id,
                "metric": r.metric,
                "value": r.value,
                "score": round(-float(ratio), 4),
                "timestamp": r.timestamp.isoformat(),
            })
    results.sort(key=lambda item: item["score"])
    return results

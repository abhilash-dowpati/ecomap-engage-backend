"""Experimental autoregressive forecasts from historic model-estimated AQI.

Not a source API forecast and not a ground-sensor observation. All fitting
uses past timestamps only. The chronological holdout is evaluated without
fitting on the holdout targets.
"""
from datetime import datetime, timezone
import numpy as np
from sklearn.linear_model import Ridge
from sklearn.ensemble import RandomForestRegressor, RandomForestClassifier
from sklearn.metrics import accuracy_score

FIELDS = {"european_aqi", "pm2_5", "pm10", "nitrogen_dioxide", "ozone"}
LAGS = 24
MIN_POINTS = 96
MIN_TEST = 12

def train_aqi_forecast(hourly, field="european_aqi", horizon=24, now=None, method="ridge"):
    if method not in ("ridge", "random_forest"):
        return {"available": False, "reason": "Unknown model; use ridge or random_forest"}
    if field not in FIELDS or horizon not in (24, 48, 72):
        return {"available": False, "reason": "Unsupported parameter or horizon"}
    now = now or datetime.now(timezone.utc)
    cutoff = now.timestamp()
    times = hourly.get("time") or []
    values = hourly.get(field) or []
    pairs = []
    for stamp, value in zip(times, values):
        try:
            stamp = float(stamp)
            val = float(value)
        except (TypeError, ValueError):
            continue
        if np.isfinite(val) and np.isfinite(stamp) and 0 <= val < 10000 and stamp <= cutoff:
            pairs.append((stamp, val))
    pairs = sorted(set(pairs), key=lambda p: p[0])
    # Model must see a contiguous hourly sequence. Reject irregular/missing days.
    if len(pairs) < MIN_POINTS:
        return {"available": False, "reason": "Fewer than 96 valid historical hourly samples", "trainingPoints": len(pairs)}
    contiguous = [pairs[-1]]
    for p in reversed(pairs[:-1]):
        if abs(contiguous[-1][0] - p[0] - 3600) > 120:
            break
        contiguous.append(p)
    contiguous.reverse()
    if len(contiguous) < MIN_POINTS:
        return {"available": False, "reason": "Fewer than 96 continuous past hourly samples", "trainingPoints": len(contiguous)}
    stamps = np.asarray([p[0] for p in contiguous], dtype=float)
    y = np.asarray([p[1] for p in contiguous], dtype=float)
    # Time-series autoregression with no future input variables.
    X = np.asarray([y[i-LAGS:i][::-1] for i in range(LAGS, len(y))], dtype=float)
    targets = y[LAGS:]
    split = len(targets) - max(MIN_TEST, int(round(0.2 * len(targets))))
    if split < 40:
        return {"available": False, "reason": "Insufficient history for chronological training/test split"}
    model = (Ridge(alpha=2.0) if method == "ridge" else RandomForestRegressor(n_estimators=48, max_depth=10, min_samples_leaf=2, random_state=42, n_jobs=1))
    model.fit(X[:split], targets[:split])
    predicted = np.maximum(0.0, model.predict(X[split:]))
    actual = targets[split:]
    model_mae = float(np.mean(np.abs(predicted - actual)))
    baseline_mae = float(np.mean(np.abs(X[split:, 0] - actual)))
    # Optional next-hour AQI category classifier trained on the same historical time order.
    classification = None
    if field == "european_aqi" and len(set(int(v > 20) + int(v > 40) + int(v > 60) + int(v > 80) + int(v > 100) for v in targets[:split])) >= 2:
        def category(v):
            return sum(v > b for b in (20, 40, 60, 80, 100))
        classes = np.asarray([category(v) for v in targets], dtype=int)
        clf = RandomForestClassifier(n_estimators=48, max_depth=8, min_samples_leaf=2, random_state=42, n_jobs=1)
        clf.fit(X[:split], classes[:split])
        evaluation = clf.predict(X[split:])
        classification = {"type": "experimental_aqi_category", "accuracy": round(float(accuracy_score(classes[split:], evaluation)), 3),
                          "persistenceAccuracy": round(float(np.mean(np.asarray([category(v) for v in X[split:, 0]]) == classes[split:])), 3),
                          "holdoutExamples": int(len(classes) - split)}
    # Only after holdout evaluation, refit for operational predictions.
    model.fit(X, targets)
    history = list(y[-LAGS:][::-1])
    forecast = []
    for h in range(1, horizon + 1):
        next_value = max(0.0, float(model.predict(np.asarray(history[:LAGS], dtype=float).reshape(1, -1))[0]))
        history = [next_value] + history[:LAGS-1]
        forecast.append({"time": datetime.fromtimestamp(stamps[-1] + h * 3600, timezone.utc).isoformat(),
                         "value": round(next_value, 3), "stepHours": h})
    return {
        "available": True,
        "model": ("Ridge" if method == "ridge" else "Random Forest") + " autoregression, 24 hourly lags",
        "method": method,
        "classification": classification,
        "origin": "locally fitted from prior CAMS modelled hourly values",
        "sourceForecastUsed": False,
        "dataClass": "historical model estimates, not ground observations",
        "forecastClass": "experimental independent model prediction",
        "variable": field, "horizonHours": horizon,
        "historyCount": len(y), "lastHistoricalTime": datetime.fromtimestamp(stamps[-1], timezone.utc).isoformat(),
        "trainingExamples": int(split), "holdoutExamples": int(len(targets) - split),
        "validation": {"design": "chronological holdout, one-hour-ahead",
                       "modelMAE": round(model_mae, 3),
                       "persistenceMAE": round(baseline_mae, 3),
                       "beatsPersistence": bool(model_mae < baseline_mae)},
        "points": forecast
    }

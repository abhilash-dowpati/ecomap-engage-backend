"""Station-level recursive water-level forecasting with chronological evaluation."""
from datetime import datetime, timedelta, timezone
import numpy as np
from sklearn.linear_model import Ridge
from sklearn.ensemble import RandomForestRegressor

def river_forecast(rows, method="ridge", steps=1, now=None):
    def unavailable(reason):
        return {"available":False,"reason":reason,"experimental":True,"historyCount":len(rows)}
    if method not in ("ridge","random_forest") or steps not in (1,4,12):
        return unavailable("Unsupported model or prediction horizon")
    now=now or datetime.now(timezone.utc)
    parsed={}
    for row in rows:
        try:
            t=datetime.fromisoformat(row["observedAt"].replace("Z","+00:00"))
            v=float(row["value"])
            if t.tzinfo is None or t>now or not np.isfinite(v) or isinstance(row["value"],bool):continue
            parsed[t]=(v,row)
        except (KeyError,TypeError,ValueError,OverflowError):continue
    times=sorted(parsed)
    if len(times)<48:return unavailable("At least 48 valid timestamped readings required")
    vals=np.array([parsed[t][0] for t in times])
    intervals=np.array([(b-a).total_seconds() for a,b in zip(times,times[1:])])
    cadence=float(np.median(intervals))
    if not 0<cadence<=21600:return unavailable("Monitoring cadence unsuitable")
    ok=np.abs(intervals-cadence)<=max(1,0.1*cadence)
    lag=3
    indices=[i for i in range(lag,len(vals)) if np.all(ok[i-lag:i])]
    split=int(len(vals)*0.7)
    train=[i for i in indices if i<split]
    origins=[i for i in range(max(split,lag-1),len(vals)-steps) if np.all(ok[i-lag+1:i+steps])]
    if len(train)<24 or len(origins)<8:return unavailable("Insufficient contiguous training or held-out forecast windows")
    if not np.all(ok[-(lag-1):]):return unavailable("Latest lag readings are irregular")
    # A stale last observation is not a future prediction.
    if (times[-1]+timedelta(seconds=cadence))<=now:return unavailable("Latest reading is too old for a future next-interval forecast")
    def model():
        return Ridge(alpha=0.01) if method=="ridge" else RandomForestRegressor(n_estimators=48,max_depth=9,min_samples_leaf=2,random_state=42,n_jobs=1)
    def fit(m,idx):
        m.fit(np.array([vals[i-lag:i][::-1] for i in idx]),vals[idx])
        return m
    def recurse(m,initial,n):
        recent=list(initial); out=[]
        for _ in range(n):
            p=float(m.predict(np.array([recent[-lag:][::-1]]))[0])
            if not np.isfinite(p):raise ValueError("Non-finite forecast")
            out.append(p);recent.append(p)
        return out
    m=fit(model(),train)
    # Bound evaluation cost while retaining evenly spaced chronological origins.
    if len(origins)>32:origins=[origins[i] for i in np.linspace(0,len(origins)-1,32,dtype=int)]
    actual=np.array([vals[i+steps] for i in origins])
    pred=np.array([recurse(m,vals[i-lag+1:i+1],steps)[-1] for i in origins])
    baseline=np.array([vals[i] for i in origins])
    e=pred-actual;be=baseline-actual
    mae=float(np.mean(np.abs(e)));bmae=float(np.mean(np.abs(be)))
    rmse=float(np.sqrt(np.mean(e**2)));brmse=float(np.sqrt(np.mean(be**2)))
    m=fit(model(),indices)
    future=recurse(m,vals[-lag:],steps)
    points=[{"forecastAt":(times[-1]+timedelta(seconds=cadence*(i+1))).isoformat(),"value":round(v,4)} for i,v in enumerate(future)]
    return {"available":True,"experimental":True,"notOfficialWarning":True,"sourceForecastUsed":False,
        "source":"Environment Agency observed water levels","method":("Ridge" if method=="ridge" else "Random Forest")+" autoregression (3 lags)",
        "historyCount":len(times),"trainingSamples":len(train),"testSamples":len(origins),"horizonSteps":steps,
        "cadenceMinutes":round(cadence/60,2),"horizonMinutes":round(cadence*steps/60,2),
        "validation":"Chronological recursive endpoint holdout; overlapping windows are correlated",
        "testMAE":round(mae,4),"testRMSE":round(rmse,4),"persistenceMAE":round(bmae,4),"persistenceRMSE":round(brmse,4),
        "beatsPersistence":mae<bmae,"points":points,
        "forecast":{**points[-1],"observedLast":parsed[times[-1]][1],"units":"same as selected station readings"}}

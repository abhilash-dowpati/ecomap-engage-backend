"""Reproducible archived CAMS AQI benchmark, all 63 sampling locations."""
import csv, hashlib, json, math, statistics, sys, time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen, Request
import numpy as np
from aqi_forecast import evaluate_recursive_horizon

START, END = "2026-11-01", "2026-11-30"
URL = ("https://ecomap-engage-backend-production.up.railway.app"
       "/api/v1/spatial/aqi-grid/history?start_date="+START+"&end_date="+END)
OUT=Path("benchmark_results")
OUT.mkdir(exist_ok=True)
last_error=None
for attempt in range(3):
    try:
        with urlopen(Request(URL,headers={"Accept":"application/json"}),timeout=120) as response:
            raw=response.read()
        data=json.loads(raw)
        break
    except Exception as exc:
        last_error=exc
        time.sleep(3)
else:
    raise RuntimeError("Historical archive unavailable") from last_error
(OUT/"source_snapshot.json").write_bytes(raw)
features=data.get("features",[])
assert data.get("type")=="FeatureCollection" and len(features)==63
expected=list(range(int(datetime(2026,11,1,tzinfo=timezone.utc).timestamp()),
                    int(datetime(2026,12,1,tzinfo=timezone.utc).timestamp()),3600))
rows=[]
seen=set()
for feature in features:
    p=feature["properties"]
    loc=(float(p["sampleLatitude"]),float(p["sampleLongitude"]))
    assert loc not in seen
    seen.add(loc)
    hourly=p.get("hourly") or {}
    values=hourly.get("european_aqi") or []
    times=hourly.get("time") or []
    usable=(times==expected and len(values)==len(expected) and
            all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) and v>=0 for v in values))
    for model in ("ridge","random_forest"):
        for horizon in (24,48,72):
            result=evaluate_recursive_horizon(np.asarray(values,dtype=float),horizon,model) if usable else {"available":False,"reason":"Incomplete or invalid month; no imputation"}
            rows.append({"latitude":loc[0],"longitude":loc[1],"method":model,"horizonHours":horizon,**result})
summary=[]
for model in ("ridge","random_forest"):
    for horizon in (24,48,72):
        group=[r for r in rows if r["method"]==model and r["horizonHours"]==horizon and r["available"]]
        def weighted(key, squared=False):
            return ((sum((r[key]**(2 if squared else 1))*r["testOrigins"] for r in group)/sum(r["testOrigins"] for r in group))**(0.5 if squared else 1)) if group else None
        mae,base=weighted("modelMAE"),weighted("persistenceMAE")
        summary.append({"method":model,"horizonHours":horizon,"evaluatedCells":len(group),"totalCells":63,
            "testOrigins":sum(r["testOrigins"] for r in group),"MAE":mae,"RMSE":weighted("modelRMSE",True),
            "persistenceMAE":base,"persistenceRMSE":weighted("persistenceRMSE",True),
            "improvementPercent":100*(base-mae)/base if base else None,
            "cellsBeatingPersistence":sum(r["beatsPersistence"] for r in group)})
report={"period":{"start":START,"end":END},"retrievedAt":datetime.now(timezone.utc).isoformat(),"source":URL,
        "sourceSHA256":hashlib.sha256(raw).hexdigest(),"dataClass":"CAMS model estimates, not sensor truth",
        "aggregation":"Pooled errors reconstructed from rounded per-cell metrics, weighted by origins. Windows overlap; no independence assumed.",
        "summary":summary,"cells":rows}
(OUT/"aqi_benchmark.json").write_text(json.dumps(report,indent=2))
with (OUT/"aqi_benchmark.csv").open("w",newline="") as stream:
    writer=csv.DictWriter(stream,fieldnames=list(summary[0]))
    writer.writeheader();writer.writerows(summary)
print("AQI_BENCHMARK_SUMMARY "+json.dumps({k:v for k,v in report.items() if k!="cells"}),flush=True)
if any(x["evaluatedCells"]==0 for x in summary):sys.exit(1)

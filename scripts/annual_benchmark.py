"""Compare annual models on the committed district dataset."""
import csv,json,hashlib
from pathlib import Path
from annual_forecast import evaluate_annual_horizon
src=Path("data/west_midlands_7_areas.json")
raw=src.read_bytes()
data=json.loads(raw)
rows=[]
for area in data["areas"]:
 for metric in ("carbon","waste"):
  for method in ("ridge","random_forest"):
   for horizon in (1,2,3):
    rows.append({"area":area["name"],"areaCode":area["code"],"metric":metric,"method":method,"horizonYears":horizon,**evaluate_annual_horizon(area[metric],metric,method,horizon)})
out=Path("annual_results")
out.mkdir(exist_ok=True)
(out/"annual_benchmark.json").write_text(json.dumps({"source":str(src),"sha256":hashlib.sha256(raw).hexdigest(),"rows":rows},indent=2))
keys=sorted(set().union(*(row.keys() for row in rows)))
with (out/"annual_benchmark.csv").open("w",newline="") as f:
 w=csv.DictWriter(f,fieldnames=keys);w.writeheader();w.writerows(rows)
for method in ("ridge","random_forest"):
 for h in (1,2,3):
  group=[r for r in rows if r["metric"]=="carbon" and r["method"]==method and r["horizonYears"]==h and r["available"]]
  print("ANNUAL_SUMMARY",json.dumps({"method":method,"horizon":h,"districts":len(group),"origins":sum(r["testOrigins"] for r in group),"MAE":sum(r["modelMAE"] for r in group)/len(group),"persistenceMAE":sum(r["persistenceMAE"] for r in group)/len(group),"districtsBeatingPersistence":sum(r["beatsPersistence"] for r in group)}))
assert sum(r["available"] for r in rows if r["metric"]=="carbon")==42

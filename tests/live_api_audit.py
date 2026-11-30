"""Integration audit against the deployed EcoMap Engage API.
Run by GitHub Actions after deployment; no mock data or invented observations.
"""
import json
import sys
import time
import urllib.request
import urllib.error

ROOT = "https://ecomap-engage-backend-production.up.railway.app"
PATHS = [
    "/api/v1/health",
    "/api/v1/predictions/annual/carbon",
    "/api/v1/predictions/annual/waste",
    "/api/v1/predictions/flood-risk",
    "/api/v1/sources/status",
    "/api/v1/spatial/river-points",
    "/api/v1/spatial/aqi-grid",
    "/api/v1/spatial/seven-authorities",
    "/api/v1/areas/seven-district-statistics",
    "/api/v1/carbon/emissions",
    "/api/v1/waste/management",
    "/api/v1/spatial/flood-areas",
    "/api/v1/spatial/flood-snapshot-trend",
    "/api/v1/validation/spatial",
    "/api/v1/validation/spatial?include_predictions=true&method=ridge",
    "/api/v1/predictions/aqi-grid?variable=european_aqi&horizon=24&method=ridge",
    "/api/v1/predictions/aqi-grid?variable=european_aqi&horizon=24&method=random_forest",
    "/api/v1/predictions/aqi?latitude=52.4862&longitude=-1.8904&variable=european_aqi&horizon=24&method=ridge",
    "/api/v1/predictions/aqi?latitude=52.4862&longitude=-1.8904&variable=european_aqi&horizon=24&method=random_forest",
]
errors = []
def fetch(path, timeout=90):
    for attempt in range(3):
        try:
            request = urllib.request.Request(ROOT+path, headers={"Accept": "application/json", "User-Agent": "EcoMapEngage-IntegrationAudit/1.0"})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read())
        except Exception as exc:
            if attempt == 2:
                errors.append({"endpoint":path,"error":str(exc)})
            else:
                time.sleep(4)
    return None

results = {}
for path in PATHS:
    payload = fetch(path)
    if payload is None:
        results[path]={"passed":False}
        continue
    entry = {"passed":True}
    if "/predictions/annual/" in path:
        districts=payload.get("districts",[])
        entry["districts"]=len(districts)
        entry["available"]=sum(bool(d.get("available")) for d in districts)
        entry["historicalYears"]=[d.get("historicalYears") for d in districts]
        if len(districts)!=7:errors.append({"endpoint":path,"error":"Expected seven district forecast statuses"})
        if any(x.get("available") and x.get("sourceForecastUsed") is not False for x in districts):
            errors.append({"endpoint":path,"error":"Non-independent annual forecast found"})
    if path.endswith("flood-risk"):
        entry["available"]=payload.get("available")
        if payload.get("available"):errors.append({"endpoint":path,"error":"Flood risk forecast must not run without historical event validation"})
    if path.endswith("sources/status"):
        layer_status=payload.get("layers",{})
        entry["sources"]={key:{"mode":v.get("dataType"),"retrievedAt":v.get("retrievedAt"),"period":v.get("reportingPeriod"),"stale":v.get("stale")} for key,v in layer_status.items()}
        if set(("river","flood","air","carbon","waste"))-set(layer_status):
            errors.append({"endpoint":path,"error":"Missing official source status for one or more layers"})
        for key in ("carbon","waste"):
            if layer_status.get(key,{}).get("dataType")!="official_published_annual":
                errors.append({"endpoint":path,"error":"Annual dataset incorrectly classified as live: "+key})
    if path.endswith("river-points"):
        entry["count"]=len(payload.get("features",[]))
        if entry["count"]<100:errors.append({"endpoint":path,"error":"Extended river station coverage below 100 points"})
    if path.endswith("aqi-grid"):
        entry["count"]=len(payload.get("features",[]))
        if entry["count"] != 63: errors.append({"endpoint":path,"error":"Expected 63 model sample cells"})
    if path.endswith("seven-authorities"):
        codes={f.get("properties",{}).get("areaCode") for f in payload.get("features",[])}
        entry["codes"]=sorted(x for x in codes if x)
        if len(codes)!=7:errors.append({"endpoint":path,"error":"Expected all 7 district polygons"})
    if path.endswith("seven-district-statistics"):
        entry["count"]=len(payload.get("areas",[]))
        if entry["count"]!=7:errors.append({"endpoint":path,"error":"Expected all 7 annual district records"})
    if path.endswith("flood-areas"):
        entry["count"]=len(payload.get("features",[]))
        entry["unmapped"]=payload.get("metadata",{}).get("unmappedWarnings")
    if path.endswith("flood-snapshot-trend"):
        entry["count"]=len(payload.get("points",[]))
    if path.endswith("validation/spatial") or "/validation/spatial?" in path:
        entry["groups"]={k:{"checked":v.get("checked"),"failed":v.get("failed"),"error":v.get("error")}
                         for k,v in payload.items() if isinstance(v,dict)}
        for k,v in entry["groups"].items():
            if v.get("failed") or v.get("error"):
                errors.append({"endpoint":path,"error":f"{k}: {v}"})
    if "/predictions/aqi-grid?" in path:
        entry["count"]=len(payload.get("features",[]))
        entry["meta"]=payload.get("metadata",{})
        if entry["count"]!=63:errors.append({"endpoint":path,"error":"Expected 63 historical-trained grid predictions"})
        for ix,feature in enumerate(payload.get("features",[])):
            props=feature.get("properties",{})
            try:
                val=float(props["predictedValue"])
                valid=props.get("sourceForecastUsed") is False and val>=0 and val<10000
            except (ValueError,TypeError,KeyError):
                valid=False
            if not valid:errors.append({"endpoint":path,"error":"Invalid predicted grid cell "+str(ix)})
    if "/predictions/aqi?" in path:
        entry["available"]=payload.get("available")
        entry["model"]=payload.get("model")
        entry["holdout"]=payload.get("validation")
        entry["predictedPoints"]=len(payload.get("points",[]))
        if payload.get("available"):
            if payload.get("sourceForecastUsed") is not False or len(payload.get("points",[]))!=24:
                errors.append({"endpoint":path,"error":"Invalid locally generated forecast points"})
        else:
            errors.append({"endpoint":path,"error":"Insufficient historical samples or model not available: "+str(payload.get("reason"))})
    results[path]=entry
    print(json.dumps({"endpoint":path,**entry},default=str),flush=True)

report={"results":results,"errors":errors,"checkedEndpoints":len(PATHS),"ok":not errors}
with open("live_audit_report.json","w",encoding="utf-8") as handle:json.dump(report,handle,indent=2)
print("AUDIT SUMMARY:",json.dumps({"checked":len(PATHS),"errors":len(errors),"report":"live_audit_report.json"}))
sys.exit(1 if errors else 0)

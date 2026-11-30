"""On-demand validation of map records and model outputs.

Distinguishes structural data validity from independent source verification.
A passing check does not establish scientific forecast accuracy.
"""
import math
from datetime import datetime
from aqi_forecast import FIELDS, train_aqi_forecast

AREA_CODES={"E08000025","E08000026","E08000027","E08000028","E08000029","E08000030","E08000031"}

def _valid_geometry(geometry, kind):
    if not isinstance(geometry,dict): return False
    coords=geometry.get("coordinates")
    typ=geometry.get("type")
    if kind=="point":
        return typ=="Point" and isinstance(coords,list) and len(coords)>=2 and all(
            isinstance(v,(int,float)) and math.isfinite(v) for v in coords[:2]) and -180<=coords[0]<=180 and -90<=coords[1]<=90
    return typ in ("Polygon","MultiPolygon") and isinstance(coords,list) and bool(coords)

def validate_points(collection):
    items=collection.get("features",[])
    checks=[]
    ids=set()
    for i,f in enumerate(items):
        p=f.get("properties") or {}
        identifier=p.get("stationReference")
        duplicate=bool(identifier and identifier in ids)
        if identifier:ids.add(identifier)
        ok=_valid_geometry(f.get("geometry"),"point") and bool(identifier) and not duplicate
        checks.append({"index":i,"id":identifier,"valid":ok,"reason":"" if ok else "Bad coordinates, reference or duplicate"})
    return _summary(checks)

def validate_areas(geojson, values):
    areas=values.get("areas",[])
    records={a.get("code"):a for a in areas}
    codes=set()
    checks=[]
    for i,f in enumerate(geojson.get("features",[])):
        p=f.get("properties") or {}
        code=p.get("areaCode")
        available=records.get(code)
        valid=_valid_geometry(f.get("geometry"),"area") and code in AREA_CODES and code not in codes and available is not None
        codes.add(code)
        for kind in ("carbon","waste"):
            for period,v in (available or {}).get(kind,{}).items():
                try:
                    number=float(v)
                    if not math.isfinite(number) or number<0 or (kind=="waste" and number>100): valid=False
                except (TypeError,ValueError):valid=False
        checks.append({"index":i,"id":code,"valid":valid,"reason":"" if valid else "Bad geometry, join, duplication or annual rate"})
    for code in AREA_CODES-codes:checks.append({"index":None,"id":code,"valid":False,"reason":"Missing authority boundary"})
    return _summary(checks)

def validate_grid(grid):
    checks=[]
    unique=set()
    for i,f in enumerate(grid.get("features",[])):
        p=f.get("properties",{})
        coords=(p.get("sampleLatitude"),p.get("sampleLongitude"))
        hourly=p.get("hourly") or {}
        times=hourly.get("time") or []
        valid=_valid_geometry(f.get("geometry"),"area") and all(isinstance(x,(float,int)) and math.isfinite(x) for x in coords)
        valid=valid and coords not in unique and len(times)>0
        unique.add(coords)
        for field in FIELDS:
            values=hourly.get(field) or []
            if len(values)!=len(times):valid=False
            if any(not math.isfinite(float(v)) for v in values if v is not None):valid=False
        checks.append({"index":i,"id":str(coords),"valid":valid,"reason":"" if valid else "Bad sample geometry, timestamps or pollutant series"})
    return _summary(checks)

def validate_predictions(grid, method="ridge", now=None):
    checks=[]
    for i,f in enumerate(grid.get("features",[])):
        p=f.get("properties") or {}
        result=train_aqi_forecast(p.get("hourly") or {}, method=method, now=now)
        forecast=result.get("points") or []
        valid=bool(result.get("available")) and len(forecast)==24 and all(
            math.isfinite(q.get("value",float("nan"))) and q.get("value",0)>=0 for q in forecast)
        checks.append({"index":i,"id":str((p.get("sampleLatitude"),p.get("sampleLongitude"))),
            "valid":valid,"reason":"" if valid else result.get("reason","Invalid predicted values"),
            "holdoutMAE":result.get("validation",{}).get("modelMAE")})
    return _summary(checks)

def _summary(checks):
    failed=[r for r in checks if not r["valid"]]
    return {"checked":len(checks),"passed":len(checks)-len(failed),"failed":len(failed),"failures":failed}

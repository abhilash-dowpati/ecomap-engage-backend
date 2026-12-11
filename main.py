import os, asyncio, logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import httpx
import psycopg
from psycopg.types.json import Jsonb
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse

log = logging.getLogger('uvicorn.error')
BASE = 'https://environment.data.gov.uk/flood-monitoring'
SOURCES = {
 'river': (BASE+'/id/stations', {'lat':52.4862,'long':-1.8904,'dist':30,'parameter':'level','_limit':500}, 900),
 'river_extended': (BASE+'/id/stations', {'lat':52.4862,'long':-1.8904,'dist':40,'parameter':'level','_limit':1000}, 900),
 'flood': (BASE+'/id/floods', {}, 300),
 'air': ('https://air-quality-api.open-meteo.com/v1/air-quality', {'latitude':52.4862,'longitude':-1.8904,'current':'pm10,pm2_5,nitrogen_dioxide,ozone,european_aqi','timezone':'Europe/London'}, 3600),
 'boundaries': ('https://services1.arcgis.com/ESMARspQHYMw9BZ9/arcgis/rest/services/Local_Authority_Districts_DEC_2025_Boundaries_UK_BGC/FeatureServer/0/query', {'where':"LAD25CD='E08000025'",'outFields':'*','outSR':4326,'f':'geojson'},86400),
}
async def connect():
 return await psycopg.AsyncConnection.connect(os.environ['DATABASE_URL'], connect_timeout=10)
async def init_db():
 async with await connect() as c:
  await c.execute('CREATE EXTENSION IF NOT EXISTS postgis')
  await c.execute('CREATE TABLE IF NOT EXISTS environmental_snapshots (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, layer text NOT NULL, fetched_at timestamptz NOT NULL, source text NOT NULL, payload jsonb NOT NULL)')
  await c.execute('CREATE INDEX IF NOT EXISTS snapshots_layer_time ON environmental_snapshots(layer, fetched_at DESC)')
  await c.execute('CREATE TABLE IF NOT EXISTS river_stations (station_id text PRIMARY KEY, properties jsonb NOT NULL, geom geometry(Point,4326) NOT NULL)')
  await c.execute('CREATE INDEX IF NOT EXISTS river_stations_geom ON river_stations USING gist(geom)')
async def latest(key):
 async with await connect() as c:
  cur=await c.execute('SELECT fetched_at,source,payload FROM environmental_snapshots WHERE layer=%s ORDER BY fetched_at DESC LIMIT 1',(key,))
  row=await cur.fetchone()
  return None if row is None else {'fetchedAt':row[0].isoformat(),'source':row[1],'data':row[2],'stale':False}
locks={k:asyncio.Lock() for k in SOURCES}
async def collect(key):
 async with locks[key]:
  url,params,ttl=SOURCES[key]
  old=await latest(key)
  now=datetime.now(timezone.utc)
  if old and (now-datetime.fromisoformat(old['fetchedAt'])).total_seconds()<ttl: return old
  try:
   async with httpx.AsyncClient(timeout=25,follow_redirects=True) as client:
    response=await client.get(url,params=params); response.raise_for_status(); data=response.json()
   if not isinstance(data,dict) or 'error' in data: raise ValueError('invalid upstream response')
   if key in ('river','river_extended','flood') and not isinstance(data.get('items'),list): raise ValueError('missing items')
   if key=='air' and not isinstance(data.get('current'),dict): raise ValueError('missing current')
   if key=='boundaries' and not data.get('features'): raise ValueError('missing boundary')
  except (httpx.HTTPError,ValueError):
   if old: return {**old,'stale':True}
   raise HTTPException(502,'Environmental source unavailable')
  stamp=datetime.now(timezone.utc)
  async with await connect() as c:
   await c.execute('INSERT INTO environmental_snapshots(layer,fetched_at,source,payload) VALUES (%s,%s,%s,%s)',(key,stamp,str(response.url),Jsonb(data)))
   if key in ('river','river_extended'):
    for s in data['items']:
     sid=s.get('@id') or s.get('stationReference'); lat=s.get('lat'); lon=s.get('long')
     if sid and isinstance(lat,(int,float)) and isinstance(lon,(int,float)) and -90<=lat<=90 and -180<=lon<=180:
      await c.execute('INSERT INTO river_stations VALUES (%s,%s,ST_SetSRID(ST_MakePoint(%s,%s),4326)) ON CONFLICT(station_id) DO UPDATE SET properties=EXCLUDED.properties,geom=EXCLUDED.geom',(sid,Jsonb(s),lon,lat))
  return {'fetchedAt':stamp.isoformat(),'source':str(response.url),'data':data,'stale':False}
async def worker(key):
 while True:
  try: await collect(key)
  except Exception: log.exception('Collection failed for %s',key)
  await asyncio.sleep(SOURCES[key][2])
@asynccontextmanager
async def lifespan(app):
 await init_db()
 tasks=[asyncio.create_task(worker(k)) for k in SOURCES]
 try: yield
 finally:
  for t in tasks: t.cancel()
  await asyncio.gather(*tasks,return_exceptions=True)
app=FastAPI(title='EcoMap Engage API',version='0.3.0',lifespan=lifespan)
app.add_middleware(CORSMiddleware,allow_origins=['*'],allow_methods=['GET'],allow_headers=['*'])
@app.get('/',include_in_schema=False)
async def home(): return RedirectResponse('/docs')
@app.get('/api/v1/health')
async def health():
 try:
  async with await connect() as c:
   cur=await c.execute('SELECT PostGIS_Version()'); version=(await cur.fetchone())[0]
  return {'status':'ok','database':'connected','postgis':version,'version':'0.3.0'}
 except Exception: raise HTTPException(503,'Database unavailable')
@app.get('/api/v1/river/stations')
async def stations(): return await collect('river')
@app.get('/api/v1/floods',description='England-wide warnings')
async def floods(): return await collect('flood')
@app.get('/api/v1/air-quality/current',description='Modelled Birmingham centre air quality')
async def air(): return await collect('air')
@app.get('/api/v1/boundaries')
async def boundaries(): return await collect('boundaries')
@app.get('/api/v1/history/{layer}')
async def history(layer:str,limit:int=Query(20,ge=1,le=100)):
 if layer not in SOURCES: raise HTTPException(404,'Unknown layer')
 async with await connect() as c:
  cur=await c.execute('SELECT fetched_at,source,payload FROM environmental_snapshots WHERE layer=%s ORDER BY fetched_at DESC LIMIT %s',(layer,limit))
  return [{'fetchedAt':r[0].isoformat(),'source':r[1],'data':r[2]} for r in await cur.fetchall()]
@app.get('/api/v1/river/geojson')
async def geojson():
 async with await connect() as c:
  cur=await c.execute('SELECT station_id,properties,ST_AsGeoJSON(geom)::json FROM river_stations')
  return {'type':'FeatureCollection','features':[{'type':'Feature','id':r[0],'properties':r[1],'geometry':r[2]} for r in await cur.fetchall()]}
@app.get('/api/v1/layers')
async def layers():
 return {'implemented':list(SOURCES),'pending':['emissions','waste_statistics','waste_sites'],'air_quality_type':'modelled'}


# River observation history from the official Environment Agency monitoring API.
# Separate from collection-time database snapshots, which cannot be treated as
# retrospective observations.
import re
from datetime import timedelta
from fastapi import Path

STATION_REF = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

def _station_ref(reference):
 if not STATION_REF.fullmatch(reference):
  raise HTTPException(status_code=422, detail='Invalid station reference')
 return reference


def _select_level_series(groups):
 # EA measure notations carry parameter and qualifier, e.g. -level-stage-.
 candidates=[(str(key).lower(),rows) for key,rows in groups.items()
             if re.search(r"(?:^|[-/])level(?:[-/]|$)",str(key).lower())]
 if not candidates:return []
 stage=[item for item in candidates if "-stage-" in item[0]]
 return max(stage or candidates,key=lambda item:len(item[1]))[1]

async def _station_readings(reference, days):
 reference=_station_ref(reference)
 since=(datetime.now(timezone.utc)-timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%SZ')
 url=f'{BASE}/id/stations/{reference}/readings'
 params={'since':since,'_limit':5000}
 try:
  async with httpx.AsyncClient(timeout=35,follow_redirects=True) as client:
   resp=await client.get(url,params=params)
   if resp.status_code==404: raise HTTPException(404,'Unknown Environment Agency station')
   resp.raise_for_status()
   payload=resp.json()
  if not isinstance(payload.get('items'),list): raise ValueError('Invalid upstream readings')
 except (httpx.HTTPError, ValueError):
  raise HTTPException(502,'Official monitoring readings temporarily unavailable')
 items=[]
 for item in payload['items']:
  try:
   value=float(item['value'])
   timestamp=datetime.fromisoformat(item['dateTime'].replace('Z','+00:00'))
   if not -10000 < value < 10000: continue
   measure=item.get('measure','')
   if isinstance(measure,dict): measure=measure.get('@id','')
   items.append({'observedAt':timestamp.isoformat(),'value':value,'measure':measure,'stationReference':reference})
  except (KeyError,ValueError,TypeError,OverflowError): continue
 # Some sites have more than one level-related measure; don't mix series.
 group={}
 for item in items: group.setdefault(item['measure'],[]).append(item)
 if not group: return []
 series=_select_level_series(group)
 dedup={r['observedAt']:r for r in series}
 return sorted(dedup.values(), key=lambda p:p['observedAt'])

@app.get('/api/v1/river/history/{station_reference}')
async def river_observed_history(station_reference: str=Path(...), days:int=Query(7,ge=1,le=14)):
 rows=await _station_readings(station_reference,days)
 return {'stationReference':station_reference,'source':'Environment Agency observed readings','historicalType':'actual_observations','days':days,'count':len(rows),'items':rows,'retrievedAt':datetime.now(timezone.utc).isoformat()}


# Historical river station observations, date-scoped. The EA public near-real-time
# monitoring API may not retain observations for every historical day; never invent them.
from datetime import date as history_date
from annual_forecast import annual_forecast, flood_risk_forecast, evaluate_annual_horizon

async def _hydrology_older_readings(reference,first,last):
 """EA Hydrology long-term quality-controlled archive, mapped by stationReference.
 No station, measure or values are guessed if the historic catalogue has no match.
 """
 root="https://environment.data.gov.uk/hydrology"
 async with httpx.AsyncClient(timeout=35,follow_redirects=True) as client:
  station_response=await client.get(root+"/id/stations",params={"stationReference":reference,"_limit":12})
  station_response.raise_for_status()
  candidates=station_response.json().get("items") or []
  station=next((s for s in candidates if str(s.get("stationReference") or "").upper()==reference.upper()),None)
  if not station:
   return [],"EA Hydrology archive: stationReference not found"
  measures=station.get("measures") or []
  if isinstance(measures,dict):measures=[measures]
  stage=next((m for m in measures if isinstance(m,dict) and
    str(m.get("parameter") or "").lower()=="level" and
    "stage" in str(m.get("qualifier") or "").lower()),None)
  if stage is None:stage=next((m for m in measures if isinstance(m,dict) and
     str(m.get("parameter") or "").lower()=="level"),None)
  if not stage:
   return [],"EA Hydrology archive: no matching water-level measure"
  identifier=str(stage.get("notation") or "")
  if not identifier:
   identifier=str(stage.get("@id") or "").rstrip("/").split("/")[-1]
  if not identifier or not re.fullmatch(r"[A-Za-z0-9_.-]{1,160}",identifier):
   return [],"EA Hydrology archive: valid stage-measure identifier unavailable"
  address=root+"/id/measures/"+quote(identifier,safe="")+"/readings"
  response=await client.get(address,params={
   "mineq-date":str(first),"maxeq-date":str(last),"_limit":5000})
  response.raise_for_status()
  records=response.json().get("items") or []
  if not isinstance(records,list):raise ValueError("Invalid archived level readings")
  output={}
  for row in records:
   try:
    raw=row.get("dateTime") or row.get("date")
    stamp=datetime.fromisoformat(str(raw).replace("Z","+00:00"))
    if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
    val=float(row["value"])
    if not (-10000<val<10000) or not first<=stamp.date()<=last:continue
    if row.get("quality") is not None and str(row.get("quality")).lower() in ("bad","fail","invalid"):continue
    output[stamp.isoformat()]={"observedAt":stamp.isoformat(),"value":val,
      "measure":identifier,"stationReference":reference}
   except (TypeError,KeyError,ValueError,OverflowError):continue
  return sorted(output.values(),key=lambda p:p["observedAt"]),address

@app.get("/api/v1/river/history-range/{station_reference}")
async def river_history_range(station_reference:str=Path(...),
                              start_date:history_date=Query(...),end_date:history_date=Query(...)):
 ref=_station_ref(station_reference)
 today=datetime.now(timezone.utc).date()
 if start_date>end_date or end_date>today:raise HTTPException(422,"Invalid date range")
 if (end_date-start_date).days>30:raise HTTPException(422,"Select up to 31 days per request")
 if end_date<(today-timedelta(days=27)):
  try:
   rows,source=await _hydrology_older_readings(ref,start_date,end_date)
  except (httpx.HTTPError,ValueError) as exc:
   log.warning("Archive unavailable for station %s: %s",ref,exc)
   rows,source=[],"EA long-term archive unavailable"
  return {"stationReference":ref,"source":source,"startDate":str(start_date),"endDate":str(end_date),
   "items":rows,"count":len(rows),"truncated":len(rows)>=5000,"archiveType":"quality_controlled_hydrology",
   "warning":("No matched historical observations in the EA Hydrology archive for this station and dates" if not rows else "Qualified historic readings; some stations have no archived values"),
   "retrievedAt":datetime.now(timezone.utc).isoformat()}
 source=f"{BASE}/id/stations/{ref}/readings"
 try:
  async with httpx.AsyncClient(timeout=40,follow_redirects=True) as client:
   response=await client.get(source,params={"startdate":str(start_date),"enddate":str(end_date),"_limit":5000})
   if response.status_code==404:raise HTTPException(404,"Unknown station")
   response.raise_for_status()
   payload=response.json()
  if not isinstance(payload.get("items"),list):raise ValueError("Malformed EA response")
 except (httpx.HTTPError,ValueError) as e:
  raise HTTPException(502,"Environment Agency historical reading request failed") from e
 groups={}
 for raw in payload["items"]:
  try:
   instant=datetime.fromisoformat(str(raw["dateTime"]).replace("Z","+00:00"))
   value=float(raw["value"])
   if not (-10000<value<10000) or not start_date<=instant.date()<=end_date:continue
   measure=raw.get("measure") or ""
   if isinstance(measure,dict):measure=measure.get("@id") or ""
   if not isinstance(measure,str):continue
   groups.setdefault(measure,{})[instant.isoformat()]={"observedAt":instant.isoformat(),"value":value,
      "measure":measure,"stationReference":ref}
  except (KeyError,TypeError,ValueError,OverflowError):continue
 chosen=_select_level_series(groups) or {}
 items=sorted(chosen.values(),key=lambda o:o["observedAt"])
 return {"stationReference":ref,"source":source,"startDate":str(start_date),"endDate":str(end_date),
  "items":items,"count":len(items),"truncated":len(payload["items"])>=5000,
  "warning":"Older Environment Agency readings may not be retained in this public API; missing readings have not been estimated",
  "retrievedAt":datetime.now(timezone.utc).isoformat()}

@app.get("/api/v1/predictions/annual/{metric}")
async def predict_annual_environment(metric:str,method:str=Query("ridge"),
                                     years_ahead:int=Query(1,ge=1,le=3)):
 if metric not in ("carbon","waste"):raise HTTPException(404,"Unknown annual metric")
 if method not in ("ridge","random_forest"):raise HTTPException(422,"Unknown model")
 source=await seven_district_statistics()
 predictions=[]
 for area in source["areas"]:
  rows=area.get(metric) or {}
  prediction=await asyncio.to_thread(annual_forecast,rows,metric,method,years_ahead)
  horizon_metrics=await asyncio.to_thread(evaluate_annual_horizon,rows,metric,method,years_ahead)
  predictions.append({"areaCode":area["code"],"name":area["name"],"historicalYears":len(rows),
                      **prediction,"horizonValidation":horizon_metrics})
 return {"metric":metric,"publisher":source[metric]["publisher"],"sourceUrl":source[metric]["sourceUrl"],
  "reportingPeriod":source[metric]["year"],"yearsAhead":years_ahead,"model":method,
  "historicalType":"official published annual figures",
  "dataCompleteness":"Only verified years included; sparse series are not forecast",
  "districts":predictions}

@app.get("/api/v1/predictions/flood-risk")
async def predict_flood_risk():
 # Never equate stored warning counts with geolocated flood-event ground truth.
 trend=await flood_snapshot_trend(limit=100)
 return {"source":"Environment Agency warnings and locally stored snapshots",
  "snapshotCount":len(trend.get("points",[])) if isinstance(trend,dict) else 0,
  **flood_risk_forecast()}

@app.get('/api/v1/predictions/river/{station_reference}')
async def river_ml_prediction(station_reference: str=Path(...), days:int=Query(7,ge=3,le=14), method:str=Query('ridge')):
 if method not in ('ridge','random_forest'):raise HTTPException(422,'Unknown model method')
 # An explicitly experimental one-step-ahead lag regression, with a held-out
 # chronological test and a persistence baseline. No prediction if evidence is thin.
 rows=await _station_readings(station_reference,days)
 if len(rows)<48:
  return {'available':False,'reason':'At least 48 timestamped readings required','count':len(rows),'source':'Environment Agency','experimental':True}
 from statistics import median, mean
 times=[datetime.fromisoformat(r['observedAt']) for r in rows]
 intervals=[(times[i]-times[i-1]).total_seconds() for i in range(1,len(times))]
 interval=median(intervals)
 if interval<=0 or interval>21600:
  return {'available':False,'reason':'Monitoring cadence unsuitable for forecasting','count':len(rows),'experimental':True}
 # Partition into contiguous runs, excluding irregular gaps before fitting.
 values=[r['value'] for r in rows]
 pairs=[]
 for i in range(3,len(rows)):
  if any(abs((times[j]-times[j-1]).total_seconds()-interval)>max(1,0.1*interval) for j in range(i-2,i+1)): continue
  pairs.append(([values[i-1],values[i-2],values[i-3]],values[i]))
 if len(pairs)<36:
  return {'available':False,'reason':'Insufficient continuous readings to train and validate','count':len(rows),'experimental':True}
 try:
  import numpy as np
  from sklearn.linear_model import Ridge
  X=np.array([p[0] for p in pairs],dtype=float)
  y=np.array([p[1] for p in pairs],dtype=float)
  split=max(24,int(len(X)*.8))
  if len(X)-split<8: split=len(X)-8
  from sklearn.ensemble import RandomForestRegressor
  model=Ridge(alpha=1.,fit_intercept=True) if method=='ridge' else RandomForestRegressor(n_estimators=48,max_depth=9,min_samples_leaf=2,random_state=42,n_jobs=1)
  model.fit(X[:split],y[:split])
  predicted=model.predict(X[split:])
  error=float(np.mean(np.abs(predicted-y[split:])))
  persistence=float(np.mean(np.abs(X[split:,0]-y[split:])))
  rmse=float(np.sqrt(np.mean((predicted-y[split:])**2)))
  persistence_rmse=float(np.sqrt(np.mean((X[split:,0]-y[split:])**2)))
  if any(abs(v-interval)>max(1,0.1*interval) for v in intervals[-2:]):
   return {'available':False,'reason':'Most recent readings are not contiguous at the station cadence','historyCount':len(rows),'experimental':True}
  # Refit on historical readings for live forecast after evaluation.
  model.fit(X,y)
  forecast=float(model.predict(np.array([values[-3:][::-1]],dtype=float))[0])
  if not np.isfinite(forecast): raise ValueError('Nonfinite forecast')
  point_time=(times[-1]+timedelta(seconds=interval)).isoformat()
 except Exception:
  raise HTTPException(503,'Prediction model could not be evaluated')
 return {'available':True,'experimental':True,'notOfficialWarning':True,
  'stationReference':station_reference,'source':'Environment Agency observed history',
  'method':('Ridge' if method=='ridge' else 'Random Forest')+' autoregression (3 lags)','trainingSamples':split,'testSamples':len(X)-split,
  'validation':'Chronological holdout','testMAE':round(error,4),'persistenceMAE':round(persistence,4),
  'testRMSE':round(rmse,4),'persistenceRMSE':round(persistence_rmse,4),'beatsPersistence':error<persistence,
  'forecast':{'observedLast':rows[-1],'forecastAt':point_time,'value':round(forecast,4),'units':'same as selected station readings'},
  'cadenceMinutes':round(interval/60,1),'historyCount':len(rows),'sourceForecastUsed':False}


# Published local-authority annual records, supplied as versioned source-cited files.
# Kept distinct from live environmental telemetry and forecast products.
from pathlib import Path as FilesystemPath
import json

PUBLIC_DATA = FilesystemPath(__file__).resolve().parent / "data"

def read_annual_dataset(filename):
 try:
  with (PUBLIC_DATA / filename).open("r", encoding="utf-8") as stream:
   dataset = json.load(stream)
  if dataset.get("areaCode") != "E08000025":
   raise ValueError("Unexpected local authority")
  points = dataset.get("timeSeries", [])
  if not isinstance(points, list) or not points:
   raise ValueError("Dataset lacks records")
  return dataset
 except (OSError, json.JSONDecodeError, ValueError):
  log.exception("Cannot read validated annual dataset: %s", filename)
  raise HTTPException(503,"Annual records unavailable")

@app.get('/api/v1/carbon/emissions', description='Published Birmingham annual territorial greenhouse-gas emissions per person; not live')
async def carbon_emissions():
 return read_annual_dataset("carbon_birmingham.json")

@app.get('/api/v1/waste/management', description='Published Birmingham annual household waste recycling rates; not live')
async def waste_management():
 return read_annual_dataset("waste_birmingham.json")


# Spatial API: points, official warning polygons and sampled air-model grid.
# Geometry attribution and timestamp are included with every response.
from fastapi.responses import JSONResponse
from urllib.parse import quote
from datetime import timedelta
from typing import Literal

GRID_CENTER = (52.4862, -1.8904)
GRID_SPACING = 0.1
GRID_HALF_HEIGHT = 3
GRID_HALF_WIDTH = 4
GRID_VARIABLES = "european_aqi,pm2_5,pm10,nitrogen_dioxide,ozone"
GRID_API = "https://air-quality-api.open-meteo.com/v1/air-quality"
_grid_cache = {"until":None, "data":None}
_grid_lock = asyncio.Lock()

def _position_polygon(lat, lon):
 half=GRID_SPACING/2
 return {"type":"Polygon","coordinates":[[
  [round(lon-half,5),round(lat-half,5)],
  [round(lon+half,5),round(lat-half,5)],
  [round(lon+half,5),round(lat+half,5)],
  [round(lon-half,5),round(lat+half,5)],
  [round(lon-half,5),round(lat-half,5)]
 ]]}

@app.get("/api/v1/spatial/river-points")
async def river_points():
 result=await collect("river_extended")
 items=result["data"]["items"]
 features=[]
 for raw in items:
  try:
   lat=float(raw["lat"]);lon=float(raw["long"])
   if not (-90<=lat<=90 and -180<=lon<=180):continue
  except (KeyError,ValueError,TypeError):continue
  measures=raw.get("measures") or []
  if isinstance(measures,dict):measures=[measures]
  measure=next((m for m in measures if isinstance(m,dict) and m.get("parameter")=="level" and m.get("qualifier")=="Stage"),None)
  if measure is None:
   measure=next((m for m in measures if isinstance(m,dict) and m.get("parameter")=="level"),None)
  features.append({"type":"Feature","geometry":{"type":"Point","coordinates":[lon,lat]},
   "properties":{"stationReference":raw.get("stationReference"),"name":raw.get("label"),
    "river":raw.get("riverName"),"town":raw.get("town"),"catchment":raw.get("catchmentName"),
    "measure":measure,"status":raw.get("status"),"source":"Environment Agency",
    "observationType":"point_station","latestReadingStatus":"fetch_on_selection"}})
 return {"type":"FeatureCollection","features":features,
  "metadata":{"source":result["source"],"fetchedAt":result["fetchedAt"],"stale":result["stale"],
    "spatialType":"Point","count":len(features),"searchRadiusKm":40,"parameter":"level","notes":"40 km search centred on Birmingham; retains stations even when their recent readings are unavailable. Selected readings are retrieved separately."}}

async def _grid_chunk(client, positions):
 params={"latitude":",".join(str(lat) for lat,lon in positions),
 "longitude":",".join(str(lon) for lat,lon in positions),
 "current":GRID_VARIABLES,"hourly":GRID_VARIABLES,"past_days":7,"forecast_days":4,
 "domains":"cams_europe","timeformat":"unixtime","timezone":"GMT"}
 response=await client.get(GRID_API,params=params)
 response.raise_for_status()
 result=response.json()
 data=result if isinstance(result,list) else [result]
 if len(data)!=len(positions):raise ValueError("Air-model grid response size mismatch")
 return data

@app.get("/api/v1/spatial/aqi-grid")
async def spatial_aqi_grid():
 now=datetime.now(timezone.utc)
 async with _grid_lock:
  if _grid_cache["data"] is not None and _grid_cache["until"]>now:
   return _grid_cache["data"]
  positions=[(round(GRID_CENTER[0]+r*GRID_SPACING,4),round(GRID_CENTER[1]+c*GRID_SPACING,4))
    for r in range(-GRID_HALF_HEIGHT,GRID_HALF_HEIGHT+1)
    for c in range(-GRID_HALF_WIDTH,GRID_HALF_WIDTH+1)]
  try:
   async with httpx.AsyncClient(timeout=50,follow_redirects=True) as client:
    batches=await asyncio.gather(*[_grid_chunk(client,positions[i:i+21]) for i in range(0,len(positions),21)])
   values=[entry for batch in batches for entry in batch]
   features=[]
   for (lat,lon),reading in zip(positions,values):
    if not isinstance(reading,dict):continue
    features.append({"type":"Feature",
     "geometry":_position_polygon(lat,lon),
     "properties":{"sampleLatitude":lat,"sampleLongitude":lon,
      "modelLatitude":reading.get("latitude"),"modelLongitude":reading.get("longitude"),
      "current":reading.get("current"),"hourly":reading.get("hourly"),
      "currentUnits":reading.get("current_units"),"hourlyUnits":reading.get("hourly_units"),
      "source":"Open-Meteo / CAMS Europe","dataType":"model_estimate"}})
   if not features:raise ValueError("Air-model grid has no usable samples")
   result={"type":"FeatureCollection","features":features,
    "metadata":{"source":GRID_API,"fetchedAt":now.isoformat(),"stale":False,
     "spatialType":"sample_tile","count":len(features),"spacingDegrees":GRID_SPACING,
     "historicalType":"model_reanalysis_or_forecast_archive",
     "notes":"Rectangles visualise sample locations, not original atmospheric model grid cell boundaries. Forecast values are not measurements."}}
   _grid_cache.update({"until":now+timedelta(minutes=30),"data":result})
   return result
  except (httpx.HTTPError,ValueError) as exc:
   if _grid_cache["data"] is not None:
    return {**_grid_cache["data"],"metadata":{**_grid_cache["data"]["metadata"],"stale":True,"staleReason":"Source unavailable"}}
   log.warning("Grid source unavailable: %s",exc)
   raise HTTPException(502,"CAMS modelled AQI grid unavailable")


# Historical CAMS Europe sampling grid. Explicit archive dates allow users to inspect
# environmental model values from before the 7-day rolling live-model window.
# Date-scoped HTTP requests are cached, never fabricated or interpolated.
from datetime import date as calendar_date
from collections import OrderedDict

_HISTORY_START = calendar_date(2023,10,1)  # Earliest nominal CAMS Europe archive period; availability varies.
_history_grid_cache = OrderedDict()
_history_grid_lock = asyncio.Lock()

@app.get("/api/v1/spatial/aqi-grid/history")
async def spatial_aqi_grid_history(start_date:calendar_date=Query(...),end_date:calendar_date=Query(...)):
 today=datetime.now(timezone.utc).date()
 if start_date>end_date:raise HTTPException(422,"Start date must be on or before end date")
 if start_date<_HISTORY_START or end_date>today:raise HTTPException(422,"Historical range must be between 2023-10-01 and today")
 if (end_date-start_date).days>30:raise HTTPException(422,"Select at most 31 calendar days per historical query")
 key=(str(start_date),str(end_date))
 async with _history_grid_lock:
  cached=_history_grid_cache.get(key)
  if cached is not None:
   _history_grid_cache.move_to_end(key)
   return cached
  positions=[(round(GRID_CENTER[0]+r*GRID_SPACING,4),round(GRID_CENTER[1]+col*GRID_SPACING,4))
    for r in range(-GRID_HALF_HEIGHT,GRID_HALF_HEIGHT+1)
    for col in range(-GRID_HALF_WIDTH,GRID_HALF_WIDTH+1)]
  async def chunk(client,pts):
   params={"latitude":",".join(str(p[0]) for p in pts),
           "longitude":",".join(str(p[1]) for p in pts),
           "hourly":GRID_VARIABLES,
           "start_date":str(start_date),"end_date":str(end_date),
           "domains":"cams_europe","timeformat":"unixtime","timezone":"GMT"}
   response=await client.get(GRID_API,params=params)
   response.raise_for_status()
   data=response.json()
   result=data if isinstance(data,list) else [data]
   if len(result)!=len(pts):raise ValueError("Archived AQI sample count differs from requested points")
   return result
  try:
   async with httpx.AsyncClient(timeout=75,follow_redirects=True) as client:
    batches=await asyncio.gather(*(chunk(client,positions[i:i+16]) for i in range(0,len(positions),16)))
   payload=[v for group in batches for v in group]
  except (httpx.HTTPError,ValueError) as exc:
   log.warning("Historical CAMS Europe query failed for %s..%s: %s",start_date,end_date,exc)
   raise HTTPException(502,"Historical CAMS Europe source could not supply this range") from exc
  features=[]
  valid=0
  for (lat,lon),item in zip(positions,payload):
   hourly=item.get("hourly") or {}
   times=hourly.get("time") or []
   values=hourly.get("european_aqi") or []
   count=sum(1 for v in values if isinstance(v,(int,float)) and v>=0)
   valid+=bool(count)
   features.append({"type":"Feature",
       "geometry":_position_polygon(lat,lon),
       "properties":{"sampleLatitude":lat,"sampleLongitude":lon,
         "modelLatitude":item.get("latitude"),"modelLongitude":item.get("longitude"),
         "hourly":hourly,"hourlyUnits":item.get("hourly_units"),
         "validAQIHours":count,
         "source":"Open-Meteo / CAMS Europe historic model archive",
         "dataType":"historical_model_estimate"}})
  result={"type":"FeatureCollection","features":features,
    "metadata":{"source":GRID_API,"sourceModel":"CAMS Europe via Open-Meteo",
     "startDate":str(start_date),"endDate":str(end_date),
     "fetchedAt":datetime.now(timezone.utc).isoformat(),
     "count":len(features),"cellsWithAQIData":valid,
     "historicalType":"archived_model_estimates_not_sensor_observations",
     "notes":"A grid cell is a 0.1 degree sampling tile, not a provider grid polygon. Missing values remain null."}}
  _history_grid_cache[key]=result
  while len(_history_grid_cache)>8:_history_grid_cache.popitem(last=False)
  return result

@app.get("/api/v1/spatial/flood-areas")
async def spatial_flood_areas(limit:int=Query(25,ge=1,le=40)):
 # Use official polygon boundaries: never draw a guessed buffer or centroid as an area.
 warnings=await collect("flood")
 items=[x for x in warnings["data"]["items"] if str(x.get("severityLevel")) in ("1","2","3")]
 def region_match(item):
  label=" ".join(str(item.get(k) or "") for k in ("description","eaAreaName"))
  area=item.get("floodArea") or {}
  if isinstance(area,dict):label+=" "+str(area.get("label") or "")
  return any(x in label.lower() for x in ("birmingham","west midlands","warwickshire","worcestershire","solihull","coventry","staffordshire","shropshire"))
 candidate=sorted(items,key=lambda x:(not region_match(x),x.get("severityLevel",4)))[:limit]
 async def get_geometry(client,warning):
  area=warning.get("floodArea") or {}
  identifier=warning.get("floodAreaID") or (area.get("notation") if isinstance(area,dict) else None)
  if not identifier:return None
  polygon=area.get("polygon") if isinstance(area,dict) else None
  if isinstance(polygon,dict):polygon=polygon.get("@id")
  if isinstance(polygon,str) and polygon.startswith(BASE+"/"):
   url=polygon
  else:
   url=BASE+"/id/floodAreas/"+quote(str(identifier),safe="")+"/polygon"
  try:
   response=await client.get(url,headers={"Accept":"application/geo+json, application/json"})
   response.raise_for_status()
   geo=response.json()
   if geo.get("type") not in ("FeatureCollection","Feature","Polygon","MultiPolygon"):return None
   return geo
  except (httpx.HTTPError,ValueError,AttributeError):return None
 features=[]
 try:
  async with httpx.AsyncClient(timeout=15,follow_redirects=True) as client:
   geometries=await asyncio.gather(*(get_geometry(client,x) for x in candidate))
  for item,geo in zip(candidate,geometries):
   if not geo:continue
   if geo["type"]=="FeatureCollection":
    parts=[feature.get("geometry") for feature in geo.get("features",[])]
   elif geo["type"]=="Feature":parts=[geo.get("geometry")]
   else:parts=[geo]
   for shape in parts:
    if not isinstance(shape,dict) or shape.get("type") not in ("Polygon","MultiPolygon"):continue
    features.append({"type":"Feature","geometry":shape,
     "properties":{"severityLevel":item.get("severityLevel"),"description":item.get("description"),
      "message":item.get("message"),"timeMessageChanged":item.get("timeMessageChanged"),
      "floodArea":item.get("floodArea"),"source":"Environment Agency","dataType":"official_flood_area"}})
 except httpx.HTTPError:pass
 return {"type":"FeatureCollection","features":features,
  "metadata":{"fetchedAt":warnings["fetchedAt"],"stale":warnings["stale"],"source":"Environment Agency",
   "spatialType":"official_warning_polygon","warningsConsidered":len(candidate),
   "unmappedWarnings":sum(g is None for g in geometries) if "geometries" in locals() else len(candidate),
   "featureCount":len(features),"limited":len(items)>len(candidate),
   "notes":"Only polygons returned by official service are included; missing polygons must not be interpreted as no risk."}}


# Shared seven-district geometry, joined only to published authority-level values.
WEST_MIDLANDS_CODES = {"E08000025","E08000026","E08000027","E08000028","E08000029","E08000030","E08000031"}
SEVEN_LAD_BOUNDARIES = "https://services1.arcgis.com/ESMARspQHYMw9BZ9/arcgis/rest/services/Local_Authority_Districts_DEC_2025_Boundaries_UK_BGC/FeatureServer/0/query"
_seven_area_cache = {"expires":None,"data":None}
_seven_lock = asyncio.Lock()

@app.get("/api/v1/spatial/seven-authorities")
async def seven_authorities():
 now=datetime.now(timezone.utc)
 async with _seven_lock:
  if _seven_area_cache["data"] is not None and _seven_area_cache["expires"]>now:
   return _seven_area_cache["data"]
  ids=",".join("'"+code+"'" for code in sorted(WEST_MIDLANDS_CODES))
  # Live ONS ArcGIS boundary service; do not substitute approximate polygons.
  params={"where":"LAD25CD IN ("+ids+")","outFields":"LAD25CD,LAD25NM",
   "outSR":4326,"f":"geojson"}
  try:
   async with httpx.AsyncClient(timeout=35,follow_redirects=True) as client:
    response=await client.get(SEVEN_LAD_BOUNDARIES,params=params)
    response.raise_for_status()
    raw=response.json()
   if raw.get("type")!="FeatureCollection":raise ValueError("Non GeoJSON authority response")
   features=[]
   for feature in raw.get("features",[]):
    props=feature.get("properties") or {}
    code=props.get("LAD25CD") or props.get("lad25cd")
    geometry=feature.get("geometry")
    if code in WEST_MIDLANDS_CODES and geometry and geometry.get("type") in ("Polygon","MultiPolygon"):
     features.append({"type":"Feature","geometry":geometry,
      "properties":{"areaCode":code,"name":props.get("LAD25NM") or props.get("lad25nm"),
      "source":"ONS Local Authority Districts Dec 2025"}})
   if not features:raise ValueError("No seven-authority geometries")
   result={"type":"FeatureCollection","features":features,
    "metadata":{"source":SEVEN_LAD_BOUNDARIES,"fetchedAt":now.isoformat(),
     "count":len(features),"missingAreaCodes":sorted(WEST_MIDLANDS_CODES-{x["properties"]["areaCode"] for x in features}),
     "notes":"Official district polygons; no estimated boundaries.","stale":False}}
   _seven_area_cache.update({"expires":now+timedelta(hours=24),"data":result})
   return result
  except (httpx.HTTPError,ValueError,TypeError) as exc:
   if _seven_area_cache["data"] is not None:
    previous=_seven_area_cache["data"]
    return {**previous,"metadata":{**previous["metadata"],"stale":True}}
   log.warning("Seven authority boundaries unavailable: %s",exc)
   raise HTTPException(502,"Official authority boundaries unavailable")

@app.get("/api/v1/areas/seven-district-statistics")
async def seven_district_statistics():
 try:
  with (PUBLIC_DATA/"west_midlands_7_areas.json").open("r",encoding="utf-8") as stream:
   dataset=json.load(stream)
  areas=dataset.get("areas",[])
  if {x.get("code") for x in areas} != WEST_MIDLANDS_CODES:
   raise ValueError("Seven-authority dataset code mismatch")
  return dataset
 except (OSError,ValueError,json.JSONDecodeError):
  raise HTTPException(503,"Area-comparison dataset unavailable")


@app.get("/api/v1/spatial/flood-snapshot-trend")
async def flood_snapshot_trend(limit:int=Query(100,ge=1,le=100)):
 # Operational collection history, NOT a comprehensive historic flood archive.
 async with await connect() as conn:
  cur=await conn.execute(
   "SELECT fetched_at,payload FROM environmental_snapshots WHERE layer=%s ORDER BY fetched_at DESC LIMIT %s",
   ("flood",limit))
  rows=await cur.fetchall()
 result=[]
 for stamp,document in reversed(rows):
  items=document.get("items",[]) if isinstance(document,dict) else []
  if not isinstance(items,list):continue
  active=[x for x in items if str(x.get("severityLevel")) in ("1","2","3")]
  result.append({"capturedAt":stamp.isoformat(),"warningCount":len(active),
   "severity1":sum(str(x.get("severityLevel"))=="1" for x in active),
   "severity2":sum(str(x.get("severityLevel"))=="2" for x in active),
   "severity3":sum(str(x.get("severityLevel"))=="3" for x in active)})
 return {"datasetType":"stored_polling_snapshots","source":"Environment Agency warning feed snapshots",
  "collectionStart":result[0]["capturedAt"] if result else None,
  "collectionEnd":result[-1]["capturedAt"] if result else None,
  "points":result,
  "caveat":"Only times when EcoMap collected the feed are available. Do not infer no flood warnings for earlier gaps or use as a forecast."}


# AQI forecasts: calculated by this service using past modelled historical data.
# Only historical hours are sent into the local regression: source forecasts are not used.
from aqi_forecast import train_aqi_forecast, FIELDS
from fastapi import Path as UrlPath

@app.get("/api/v1/predictions/aqi")
async def aqi_prediction(
 latitude:float=Query(52.4862,ge=51.9,le=53.1),
 longitude:float=Query(-1.8904,ge=-2.7,le=-1.1),
 variable:str=Query("european_aqi"),
 horizon:int=Query(24),
 method:str=Query("ridge"),
):
 if method not in ("ridge","random_forest"):
  raise HTTPException(422,"Unsupported forecasting method")
 if variable not in FIELDS or horizon not in (24,48,72):
  raise HTTPException(422,"Unsupported AQI variable or forecast horizon")
 params={"latitude":latitude,"longitude":longitude,
  "hourly":variable,"past_days":7,"forecast_days":1,
  "domains":"cams_europe","timeformat":"unixtime","timezone":"GMT"}
 try:
  async with httpx.AsyncClient(timeout=35,follow_redirects=True) as client:
   response=await client.get(GRID_API,params=params)
   response.raise_for_status()
   data=response.json()
  if not isinstance(data.get("hourly"),dict):raise ValueError("Missing historical hours")
 except (httpx.HTTPError,ValueError,AttributeError):
  raise HTTPException(502,"Historical CAMS input unavailable")
 output=await asyncio.to_thread(train_aqi_forecast,data["hourly"],variable,horizon,None,method)
 output["location"]={"latitude":latitude,"longitude":longitude}
 output["historicalSource"]="Open-Meteo CAMS Europe historical model estimates"
 output["historicalSourceUrl"]=str(response.url)
 output["fittedAt"]=datetime.now(timezone.utc).isoformat()
 output["disclaimer"]="Independent fitted forecast, experimental, not an air-quality warning. One-hour holdout and separate recursive horizon validation are provided when history permits."
 return output


_aqi_predictions_cache = {}
_aqi_predictions_lock = asyncio.Lock()

@app.get("/api/v1/predictions/aqi-grid")
async def aqi_grid_predictions(variable:str=Query("european_aqi"),horizon:int=Query(24),method:str=Query("ridge")):
 if variable not in FIELDS or horizon not in (24,48,72):
  raise HTTPException(422,"Unsupported variable or forecast horizon")
 if method not in ("ridge","random_forest"):raise HTTPException(422,"Unsupported forecasting method")
 key=(variable,horizon,method)
 now=datetime.now(timezone.utc)
 async with _aqi_predictions_lock:
  cached=_aqi_predictions_cache.get(key)
  if cached and cached["expires"]>now:return cached["payload"]
  grid=await spatial_aqi_grid()
  entries=[]
  unavailable=0
  for feature in grid.get("features",[]):
   props=feature.get("properties",{})
   result=await asyncio.to_thread(train_aqi_forecast,props.get("hourly") or {},variable,horizon,now,method)
   if result.get("available") and result.get("points"):
    entries.append({"type":"Feature","geometry":feature["geometry"],"properties":{
     "sampleLatitude":props.get("sampleLatitude"),"sampleLongitude":props.get("sampleLongitude"),
     "predictedValue":result["points"][-1]["value"],
     "predictionTime":result["points"][-1]["time"],
     "validation":result["validation"],"horizonValidation":result.get("horizonValidation"),"model":result["model"],
     "sourceForecastUsed":False,"historicalCount":result["historyCount"],
     "source":"Locally fitted EcoMap Engage model using historical CAMS estimates"}})
   else:unavailable+=1
  payload={"type":"FeatureCollection","features":entries,"metadata":{
   "variable":variable,"horizonHours":horizon,"fittedAt":now.isoformat(),
   "model":("Ridge" if method=="ridge" else "Random Forest")+" autoregression from past hourly samples (24 lags)",
   "method":method,
   "sourceForecastUsed":False,"historySource":"CAMS European modelled historic values via Open-Meteo",
   "inputGridCount":len(grid.get("features",[])),"forecastGridCount":len(entries),
   "unavailableCells":unavailable,"historicalInputType":"modelled, not observed monitoring sensor",
   "evaluation":"One-hour holdout plus separate recursive validation at the selected horizon when sufficient history exists",
   "disclaimer":"Experimental predictions, not official environmental alerts"}}
  if entries:_aqi_predictions_cache[key]={"expires":now+timedelta(minutes=30),"payload":payload}
  return payload


# On-demand full-record audit. These checks validate shapes, ranges and model outputs;
# scientific source provenance and forecast calibration require separate review.
from validation import validate_points, validate_grid, validate_areas, validate_predictions

@app.get("/api/v1/validation/spatial")
async def validate_spatial_records(include_predictions:bool=Query(False),method:str=Query("ridge")):
 if method not in ("ridge","random_forest"):
  raise HTTPException(422,"Unsupported model method")
 checks={}
 try:
  stations=await river_points()
  checks["riverStations"]=await asyncio.to_thread(validate_points,stations)
 except Exception as exc:
  checks["riverStations"]={"error":str(exc)}
 try:
  boundaries=await seven_authorities()
  annual=await seven_district_statistics()
  checks["sevenDistricts"]=await asyncio.to_thread(validate_areas,boundaries,annual)
 except Exception as exc:
  checks["sevenDistricts"]={"error":str(exc)}
 grid=None
 try:
  grid=await spatial_aqi_grid()
  checks["aqiGrid"]=await asyncio.to_thread(validate_grid,grid)
 except Exception as exc:
  checks["aqiGrid"]={"error":str(exc)}
 try:
  areas=await spatial_flood_areas(limit=40)
  invalid=[]
  for i,feature in enumerate(areas.get("features",[])):
   geometry=feature.get("geometry") or {}
   props=feature.get("properties") or {}
   if geometry.get("type") not in ("Polygon","MultiPolygon") or str(props.get("severityLevel")) not in ("1","2","3"):
    invalid.append({"index":i,"reason":"Invalid official warning geometry or severity"})
  checks["floodAreas"]={"checked":len(areas.get("features",[])),
   "passed":len(areas.get("features",[]))-len(invalid),"failed":len(invalid),
   "failures":invalid,"unmappedWarnings":areas.get("metadata",{}).get("unmappedWarnings")}
 except Exception as exc:
  checks["floodAreas"]={"error":str(exc)}
 if include_predictions and grid:
  checks["aqiPredictions"]=await asyncio.to_thread(validate_predictions,grid,method)
 checks["retrievedAt"]=datetime.now(timezone.utc).isoformat()
 checks["scope"]="Every returned item in the listed collections, not all historical records ever published"
 checks["disclaimer"]="Geometric/temporal validation and finite outputs are not proof of forecast accuracy"
 return checks


# Source provenance / currency of the last successfully retrieved datasets.
# 'Latest published' statistics must never be labelled real-time telemetry.
@app.get("/api/v1/sources/status")
async def source_status():
 datasets = {
  "river":{"key":"river_extended","publisher":"Environment Agency","mode":"near_real_time","refreshSeconds":900},
  "flood":{"key":"flood","publisher":"Environment Agency","mode":"near_real_time","refreshSeconds":300},
  "air":{"key":"air","publisher":"CAMS Europe / Open-Meteo","mode":"modelled","refreshSeconds":3600},
 }
 out={}
 for layer,spec in datasets.items():
  try:
   record=await latest(spec["key"])
   fetched=record.get("fetchedAt") if record else None
   age=(datetime.now(timezone.utc)-datetime.fromisoformat(fetched)).total_seconds() if fetched else None
   out[layer]={"publisher":spec["publisher"],"dataType":spec["mode"],
      "retrievedAt":fetched,"retrievalAgeSeconds":round(age) if age is not None else None,
      "refreshSeconds":spec["refreshSeconds"],
      "stale":age is None or age>spec["refreshSeconds"]*2,
      "sourceUrl":record.get("source") if record else None}
  except Exception:
   out[layer]={"publisher":spec["publisher"],"dataType":spec["mode"],"retrievedAt":None,"stale":True}
 try:
  with (PUBLIC_DATA/"west_midlands_7_areas.json").open("r",encoding="utf-8") as h:
   annual=json.load(h)
  for kind in ("carbon","waste"):
   s=annual[kind]
   out[kind]={"publisher":s["publisher"],"dataType":"official_published_annual",
    "reportingPeriod":s["year"],"sourceUrl":s["sourceUrl"],
    "stale":False,"note":"Latest version packaged with this deployment; publication updates require dataset verification and ingestion, not five-minute polling"}
 except (OSError,KeyError,ValueError):
  for kind in ("carbon","waste"):
   out[kind]={"dataType":"official_published_annual","stale":True,
    "note":"Published annual data unavailable; not real-time"}
 return {"checkedAt":datetime.now(timezone.utc).isoformat(),"layers":out}

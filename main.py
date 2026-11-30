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
   if key in ('river','flood') and not isinstance(data.get('items'),list): raise ValueError('missing items')
   if key=='air' and not isinstance(data.get('current'),dict): raise ValueError('missing current')
   if key=='boundaries' and not data.get('features'): raise ValueError('missing boundary')
  except (httpx.HTTPError,ValueError):
   if old: return {**old,'stale':True}
   raise HTTPException(502,'Environmental source unavailable')
  stamp=datetime.now(timezone.utc)
  async with await connect() as c:
   await c.execute('INSERT INTO environmental_snapshots(layer,fetched_at,source,payload) VALUES (%s,%s,%s,%s)',(key,stamp,str(response.url),Jsonb(data)))
   if key=='river':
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
 series=max(group.values(),key=len)
 dedup={r['observedAt']:r for r in series}
 return sorted(dedup.values(), key=lambda p:p['observedAt'])

@app.get('/api/v1/river/history/{station_reference}')
async def river_observed_history(station_reference: str=Path(...), days:int=Query(7,ge=1,le=14)):
 rows=await _station_readings(station_reference,days)
 return {'stationReference':station_reference,'source':'Environment Agency observed readings','historicalType':'actual_observations','days':days,'count':len(rows),'items':rows,'retrievedAt':datetime.now(timezone.utc).isoformat()}

@app.get('/api/v1/predictions/river/{station_reference}')
async def river_ml_prediction(station_reference: str=Path(...), days:int=Query(7,ge=3,le=14)):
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
  if any((times[j]-times[j-1]).total_seconds() > 2*interval for j in range(i-2,i+1)): continue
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
  model=Ridge(alpha=1.,fit_intercept=True).fit(X[:split],y[:split])
  predicted=model.predict(X[split:])
  error=float(np.mean(np.abs(predicted-y[split:])))
  persistence=float(np.mean(np.abs(X[split:,0]-y[split:])))
  # Refit on historical readings for live forecast after evaluation.
  model.fit(X,y)
  forecast=float(model.predict(np.array([values[-3:][::-1]],dtype=float))[0])
  if not np.isfinite(forecast): raise ValueError('Nonfinite forecast')
  point_time=(times[-1]+timedelta(seconds=interval)).isoformat()
 except Exception:
  raise HTTPException(503,'Prediction model could not be evaluated')
 return {'available':True,'experimental':True,'notOfficialWarning':True,
  'stationReference':station_reference,'source':'Environment Agency observed history',
  'method':'Ridge autoregression (3 lags)','trainingSamples':split,'testSamples':len(X)-split,
  'validation':'Chronological holdout','testMAE':round(error,4),'persistenceMAE':round(persistence,4),
  'forecast':{'observedLast':rows[-1],'forecastAt':point_time,'value':round(forecast,4),'units':'same as selected station readings'},
  'cadenceMinutes':round(interval/60,1),'historyCount':len(rows)}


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

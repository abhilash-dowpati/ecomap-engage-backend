import os
import time
from datetime import datetime, timezone
import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse

app = FastAPI(title='EcoMap Engage API', version='0.2.0', description='Birmingham environmental monitoring backend')
app.add_middleware(CORSMiddleware, allow_origins=['*'], allow_methods=['GET'], allow_headers=['*'])
BASE = 'https://environment.data.gov.uk/flood-monitoring'
SOURCES = {
    'river': (BASE+'/id/stations', {'lat':52.4862,'long':-1.8904,'dist':30,'parameter':'level','_limit':500}, 900),
    'flood': (BASE+'/id/floods', {}, 300),
    'air': ('https://air-quality-api.open-meteo.com/v1/air-quality', {'latitude':52.4862,'longitude':-1.8904,'current':'pm10,pm2_5,nitrogen_dioxide,ozone,european_aqi','timezone':'Europe/London'}, 3600),
}
cache = {}
async def collect(key):
    url, params, ttl = SOURCES[key]
    old = cache.get(key)
    if old and time.monotonic()-old[0]<ttl:
        return old[1]
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            response = await client.get(url, params=params)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError('Unexpected upstream payload')
            result = {'source':str(response.url),'fetchedAt':datetime.now(timezone.utc).isoformat(),'stale':False,'data':data}
            cache[key] = (time.monotonic(),result)
            return result
    except (httpx.HTTPError, ValueError):
        if old:
            return {**old[1], 'stale':True}
        raise HTTPException(502, 'Environmental source unavailable')

@app.get('/', include_in_schema=False)
async def home():
    return RedirectResponse('/docs')

@app.get('/api/v1/health')
async def health():
    return {'status':'ok','service':'EcoMap Engage','version':'0.2.0'}

@app.get('/api/v1/river/stations', tags=['River monitoring'])
async def stations():
    return await collect('river')

@app.get('/api/v1/floods', tags=['Flood warnings'], description='Active warnings across England; not yet geographically filtered.')
async def floods():
    return await collect('flood')

@app.get('/api/v1/air-quality/current', tags=['Air quality'], description='Modelled air quality at Birmingham city centre, not station observations.')
async def air_quality():
    return await collect('air')

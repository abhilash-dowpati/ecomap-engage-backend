# EcoMap Engage FastAPI backend

Backend API: https://ecomap-engage-backend-production.up.railway.app/docs

## Deployment

Railway builds `Dockerfile` from the GitHub `main` branch. Configure `DATABASE_URL` on the Railway service; do not commit database credentials. FastAPI initialises PostGIS tables and runs source polling for river monitoring, flood warnings, air-model centre values and the Birmingham boundary.

## Source files

- `main.py` — API, official source adapters, spatial GeoJSON, historical records and experimental forecasting
- `requirements.txt` — runtime libraries
- `Dockerfile` — Python container
- `data/carbon_birmingham.json` — published Birmingham emissions history, 2005–2024
- `data/waste_birmingham.json` — published selected Birmingham household-recycling years
- `data/west_midlands_7_areas.json` — seven metropolitan district comparison; carbon 2024 and waste 2024/25, with earlier verified waste entries where available

## Important REST routes

- `GET /api/v1/health`
- `GET /api/v1/spatial/river-points` — Environment Agency point features
- `GET /api/v1/spatial/aqi-grid` — modelled CAMS sampling grid (display rectangles are not actual model cell boundaries)
- `GET /api/v1/spatial/flood-areas` — official flood warning polygons
- `GET /api/v1/spatial/seven-authorities` — same ONS authority boundaries used by carbon and waste
- `GET /api/v1/areas/seven-district-statistics` — source-labelled annual district comparison
- `GET /api/v1/carbon/emissions`
- `GET /api/v1/waste/management`
- `GET /api/v1/river/history/{station_reference}?days=14` — retrieved historical readings
- `GET /api/v1/predictions/river/{station_reference}?days=14` — experimental, holdout-evaluated one-step river prediction, not an official warning
- `GET /api/v1/spatial/flood-snapshot-trend` — snapshots collected by this system; not a complete historical warning database

## Measurement distinctions

River points are observed station positions, flood polygons are official warning areas, the AQI grid is a sampled atmospheric model, and carbon/waste values are published annual local-authority statistics. A new API request does not make an annual record live telemetry. No historical measurements or forecasts should be invented. Missing values and missing years remain unavailable.

The current seven-area carbon comparison contains 2024 observations only. To create an authentic multi-year series for all seven, ingest the official DESNZ historic dataset and verify units and codes. The currently available historical waste records cover six of the seven districts for 2023/24 and all seven for 2024/25.

## Local development

Install dependencies with `pip install -r requirements.txt`, set `DATABASE_URL`, and run `uvicorn main:app --reload`. Use one worker for background collection and configure a data-retention policy before long-running publication. Refer to the FastAPI docs for request/response schemas.

For dissertation reproducibility, retain dataset publication dates, source URLs, area-code mapping, environmental metadata, sampling resolution, model holdout design and missing-data handling.

## AQI forecast evaluation

The one-hour holdout is distinct from recursive 24-, 48- or 72-hour endpoint evaluation. A fixed training prefix is used; at least five later forecast origins are required, with up to 16 evenly spaced origins. The persistence baseline is the last available value at each origin. MAE and RMSE are calculated in the original variable units. Overlapping test windows are correlated; results are descriptive, not independent estimates. CAMS values are model estimates, not sensor ground truth. No unsupported horizon score is substituted when history is insufficient.

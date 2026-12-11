# EcoMap Engage — Backend

The EcoMap Engage backend collects and processes environmental data for the Birmingham and West Midlands Web GIS dashboard. It provides REST endpoints for spatial features, historical records and experimental forecasts using FastAPI and PostgreSQL/PostGIS.

[API documentation](https://ecomap-engage-backend-production.up.railway.app/docs) · [Live dashboard](https://ecomap-engage-frontend-production.up.railway.app/) · [Frontend repository](https://github.com/abhilash-dowpati/ecomap-engage-frontend)

## Environmental data

| Dataset | Source | Spatial representation | Coverage |
|---|---|---|---|
| Air quality | CAMS Europe via Open-Meteo | 63 sampling locations | Current and archived hourly model estimates |
| River levels | Environment Agency | Monitoring stations | Latest and available historical readings |
| Flood warnings | Environment Agency | Official warning polygons | Current warnings and collected snapshots |
| Carbon emissions | DESNZ via ONS | Seven metropolitan districts | 2005–2024; 140 district-year records |
| Household recycling | Defra and linked historical publications | Seven metropolitan districts | 2023/24 and 2024/25; 13 district-year records |
| Administrative boundaries | Office for National Statistics | Local authority polygons | Retrieved from the ONS spatial service |

Annual datasets are stored in JSON files with source links, units, reporting periods and area codes. Current and archived environmental records are retrieved through external services. The air-quality sampling tiles are not the original CAMS grid boundaries.

## Implementation

Source adapters retrieve environmental records and convert spatial features to GeoJSON. Station references and local authority codes associate measurements with map features. Retrieval timestamps and source metadata distinguish current records, archived readings and annual statistics. Missing values remain unavailable.

| File or directory | Description |
|---|---|
| `main.py` | API routes, source adapters, spatial processing, historical retrieval and river forecasting |
| `aqi_forecast.py` | Air-quality model training, forecasting and validation |
| `annual_forecast.py` | Annual forecasts and flood-risk model readiness |
| `validation.py` | Spatial and numerical validation |
| `data/` | Annual environmental datasets |
| `scripts/` | Historical source inspection and benchmarking |
| `tests/` | Unit, model and live API tests |
| `.github/workflows/` | Automated test and benchmark workflows |
| `requirements.txt` | Python dependencies |
| `Dockerfile` | Container configuration |

## Forecasting

| Variable | Approach | Prediction horizon |
|---|---|---|
| Air quality | Ridge Regression and Random Forest autoregression | 24, 48 or 72 hours |
| River levels | Ridge Regression and Random Forest | Next monitoring interval |
| Carbon emissions | Annual Ridge trend and autoregressive models | 1–3 years |
| Household recycling | Annual forecasting model, subject to sufficient history | Unavailable with current sparse district records |
| Flood risk | Data readiness assessment | No validated model available |

The air-quality models use 24 hourly lag features. Chronological holdout testing measures next-hour errors, while separate recursive evaluation measures errors at the requested forecast horizon against persistence. MAE and RMSE are reported in the variable's units. River and annual models use time-ordered evaluation against persistence. Annual multi-year projections have not been separately validated at each horizon.

## REST API

| Endpoint | Purpose |
|---|---|
| `GET /api/v1/health` | Service health |
| `GET /api/v1/sources/status` | Source availability and freshness |
| `GET /api/v1/spatial/aqi-grid` | Air-quality sampling features |
| `GET /api/v1/spatial/aqi-grid/history` | Archived air-quality data |
| `GET /api/v1/spatial/river-points` | River monitoring stations |
| `GET /api/v1/river/history/{station_reference}` | Recent river readings |
| `GET /api/v1/river/history-range/{station_reference}` | Date-scoped river history |
| `GET /api/v1/spatial/flood-areas` | Official warning polygons |
| `GET /api/v1/spatial/flood-snapshot-trend` | Collected warning snapshots |
| `GET /api/v1/spatial/seven-authorities` | District boundaries |
| `GET /api/v1/areas/seven-district-statistics` | District environmental statistics |
| `GET /api/v1/carbon/emissions` | Birmingham emissions |
| `GET /api/v1/waste/management` | Birmingham recycling |
| `GET /api/v1/predictions/aqi` | Location-specific forecast |
| `GET /api/v1/predictions/aqi-grid` | Spatial AQI forecast |
| `GET /api/v1/predictions/river/{station_reference}` | River-level forecast |
| `GET /api/v1/predictions/annual/{kind}` | Annual forecast |
| `GET /api/v1/predictions/flood-risk` | Flood model readiness |
| `GET /api/v1/validation/spatial` | Spatial and optional model validation |

Request parameters and response schemas are documented in the interactive API documentation.

## Local setup

Use Python 3.12 and a PostgreSQL database with PostGIS support. Set the `DATABASE_URL` environment variable before starting the server. Do not commit credentials.

```sh
git clone https://github.com/abhilash-dowpati/ecomap-engage-backend.git
cd ecomap-engage-backend
python -m pip install -r requirements.txt
uvicorn main:app --reload
```

The local API documentation is available at http://localhost:8000/docs. Use one worker for background collection. Railway uses the repository Dockerfile and configured environment variables.

## Testing and reproducibility

Run the unit and model tests from the repository root:

```sh
python -m unittest discover -s tests -v
```

Run the deployed API integration audit:

```sh
python tests/live_api_audit.py
```

Run the November 2026 archived AQI benchmark:

```sh
python -m scripts.aqi_benchmark
```

The benchmark evaluates both models at three horizons across 63 sampling locations. It records the retrieved dataset, source checksum and per-location and aggregated results in `benchmark_results/`. The [recorded benchmark](https://github.com/abhilash-dowpati/ecomap-engage-backend/actions/runs/48781605660) includes downloadable workflow artifacts. These artifacts have a finite retention period and are not committed to the repository. Live retrieval requires access to the historical API and may change if the archive is revised.

See [GitHub Actions](https://github.com/abhilash-dowpati/ecomap-engage-backend/actions) for execution logs and test reports.

## Limitations

CAMS values are model estimates, not independent ground-sensor observations. Overlapping forecast evaluation windows are correlated. Historical waste coverage is incomplete, with Solihull's 2023/24 record unavailable in the district dataset. Flood snapshots reflect collection times and do not constitute a complete event archive. Annual statistics are not live telemetry. Forecasts are experimental and must not replace official environmental warnings or health advice.

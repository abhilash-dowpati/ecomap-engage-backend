# EcoMap Engage FastAPI
Run `pip install -r requirements.txt` then `uvicorn main:app --reload`. Open http://localhost:8000/docs.
For Railway, upload these files to a GitHub repository and deploy that repository into the existing EcoMap project. Railway detects the Dockerfile. Set the health check to /api/v1/health. The cache is in-memory, not persistent. Flood warnings cover England; air quality is modelled. PostgreSQL/PostGIS and other layers are not yet implemented.

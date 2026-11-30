"""Conservative annual environmental forecast from verified historical year:value data.
Models are fitted only when 7 consecutive records and holdout skill above persistence exist.
"""
from datetime import datetime,timezone
import numpy as np
from sklearn.linear_model import Ridge
from sklearn.ensemble import RandomForestRegressor

def annual_forecast(records,metric="carbon",method="ridge",years_ahead=1):
 if method not in ("ridge","random_forest") or years_ahead not in (1,2,3):
  return {"available":False,"reason":"Unsupported model or forecast horizon"}
 points={}
 for year,value in (records or {}).items():
  try:
   y=int(str(year).split("/")[0]);v=float(value)
   if not 2000<=y<=datetime.now(timezone.utc).year or not np.isfinite(v):continue
   if metric=="waste" and not 0<=v<=100:continue
   if metric=="carbon" and v<0:continue
   points[y]=v
  except (TypeError,ValueError,OverflowError):continue
 rows=sorted(points.items())
 if len(rows)<7:return {"available":False,"reason":"At least seven annual historical records needed for chronological evaluation","historyCount":len(rows)}
 years=np.asarray([r[0] for r in rows],dtype=int);y=np.asarray([r[1] for r in rows],dtype=float)
 if not np.all(np.diff(years)==1):
  return {"available":False,"reason":"Historical annual sequence has gaps; no interpolated values used","historyCount":len(rows)}
 # Long annual carbon emissions have a secular downward trend. A fixed 5-year
 # calendar-time Ridge model is validated on the last two years using rolling
 # origin (the target year's value never enters its own training window).
 # This is not a forecast copied from the data source.
 if metric=="carbon" and method=="ridge":
  window=5
  actual=[];forecast=[];persistence=[]
  for idx in range(len(y)-2,len(y)):
   model=Ridge(alpha=0.05)
   window_years=years[idx-window:idx].astype(float)
   window_values=y[idx-window:idx]
   model.fit((window_years-window_years[0]).reshape(-1,1),window_values)
   prediction=float(model.predict([[years[idx]-window_years[0]]])[0])
   actual.append(y[idx]);forecast.append(prediction);persistence.append(y[idx-1])
  mae=float(np.mean(np.abs(np.asarray(forecast)-actual)))
  baseline=float(np.mean(np.abs(np.asarray(persistence)-actual)))
  validation={"MAE":round(mae,4),"persistenceMAE":round(baseline,4),
              "holdoutYears":[int(v) for v in years[-2:]],
              "evaluation":"Two rolling-origin one-year predictions; fixed five-year Ridge trend"}
  if mae>baseline:
   return {"available":False,"reason":"Five-year calendar Ridge failed to beat year-to-year persistence",
     "historyCount":len(rows),"validation":validation}
  recent_years=years[-window:].astype(float)
  trend=Ridge(alpha=0.05)
  trend.fit((recent_years-recent_years[0]).reshape(-1,1),y[-window:])
  future=[{"year":int(years[-1]+i),
           "value":round(max(0,float(trend.predict([[years[-1]+i-recent_years[0]]])[0])),3)}
          for i in range(1,years_ahead+1)]
  return {"available":True,"model":"Ridge 5-year rolling annual trend",
   "type":"experimental_annual_ml","sourceForecastUsed":False,
   "historyCount":len(rows),"trainingYears":[int(years[0]),int(years[-1])],
   "validation":validation,"forecasts":future,
   "caveat":"Two-year rolling-origin holdout; annual atmospheric emissions may shift unexpectedly. Not an official DESNZ future statistic."}
 X=np.asarray([[y[i-1],y[i-2],(years[i]-years[0])/10] for i in range(2,len(y))]);target=y[2:]
 def model():return Ridge(alpha=4.0) if method=="ridge" else RandomForestRegressor(n_estimators=60,max_depth=3,min_samples_leaf=2,random_state=7,n_jobs=1)
 m=model();m.fit(X[:-2],target[:-2]);prediction=m.predict(X[-2:])
 mae=float(np.mean(np.abs(prediction-target[-2:])));baseline=float(np.mean(np.abs(target[-2:]-y[-3:-1])))
 validation={"MAE":round(mae,4),"persistenceMAE":round(baseline,4),"holdoutYears":[int(v) for v in years[-2:]]}
 if mae>baseline:return {"available":False,"reason":"Model failed to beat persistence baseline on held-out annual observations","historyCount":len(rows),"validation":validation}
 m=model();m.fit(X,target);recent=list(y[-2:]);future=[]
 for i in range(1,years_ahead+1):
  p=float(m.predict([[recent[-1],recent[-2],(years[-1]+i-years[0])/10]])[0])
  if not np.isfinite(p):return {"available":False,"reason":"Non-finite projected value"}
  p=max(0,min(100,p)) if metric=="waste" else max(0,p)
  future.append({"year":int(years[-1])+i,"value":round(p,3)});recent.append(p)
 return {"available":True,"model":method,"type":"experimental_annual_ml","sourceForecastUsed":False,
   "historyCount":len(rows),"trainingYears":[int(years[0]),int(years[-1])],
   "validation":validation,"forecasts":future,
   "caveat":"Based on two-year time-ordered holdout; not official future statistics"}

def flood_risk_forecast(event_labels=None,*,min_days=365):
 return {"available":False,"reason":"At least one verified year of geolocated historic flood-event labels and aligned predictors must be obtained before training","requiredDays":min_days,"sourceForecastUsed":False}

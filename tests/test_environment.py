import unittest
import json
from datetime import datetime, timezone, timedelta

import numpy as np
from aqi_forecast import train_aqi_forecast, evaluate_recursive_horizon
from annual_forecast import annual_forecast,flood_risk_forecast
from validation import validate_points, validate_areas, validate_grid, validate_predictions, AREA_CODES
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

class ModelTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,11,30,12,tzinfo=timezone.utc)
        start=(self.now-timedelta(hours=168)).timestamp()
        stamps=[int(start+3600*i) for i in range(169)]
        vals=[27+14*np.sin(i/12)+3*np.sin(i/4) for i in range(len(stamps))]
        self.input={"time":stamps,"european_aqi":vals}

    def test_ridge_future_is_independently_trained(self):
        result=train_aqi_forecast(self.input,horizon=24,now=self.now,method="ridge")
        self.assertTrue(result["available"],result)
        self.assertFalse(result["sourceForecastUsed"])
        self.assertEqual(len(result["points"]),24)
        self.assertGreaterEqual(result["validation"]["modelMAE"],0)
        self.assertGreater(datetime.fromisoformat(result["points"][0]["time"]),self.now-timedelta(hours=1))
        self.assertTrue(all(np.isfinite(p["value"]) for p in result["points"]))

    def test_random_forest_and_classification(self):
        result=train_aqi_forecast(self.input,horizon=24,now=self.now,method="random_forest")
        self.assertTrue(result["available"],result)
        self.assertIn("Random Forest",result["model"])
        self.assertIsNotNone(result["classification"])
        self.assertGreaterEqual(result["classification"]["accuracy"],0)
        self.assertLessEqual(result["classification"]["accuracy"],1)

    def test_future_source_values_are_not_used(self):
        augmented={k:list(v) for k,v in self.input.items()}
        for i in range(1,73):
            augmented["time"].append(int(self.now.timestamp()+i*3600))
            augmented["european_aqi"].append(999.0)
        original=train_aqi_forecast(self.input,now=self.now,method="ridge")
        with_future=train_aqi_forecast(augmented,now=self.now,method="ridge")
        self.assertEqual(original["points"],with_future["points"])

    def test_missing_input_rejected(self):
        result=train_aqi_forecast({"time":[int(self.now.timestamp())],"european_aqi":[30]},now=self.now)
        self.assertFalse(result["available"])

    def test_invalid_method_rejected(self):
        self.assertFalse(train_aqi_forecast(self.input,method="not_a_model")["available"])


class RecordTests(unittest.TestCase):
    def test_every_annual_district_record(self):
        d=json.loads((ROOT/"data/west_midlands_7_areas.json").read_text())
        self.assertEqual({x["code"] for x in d["areas"]},AREA_CODES)
        self.assertEqual(len(d["areas"]),7)
        for a in d["areas"]:
            self.assertIn("2024",a["carbon"])
            self.assertIn("2024/25",a["waste"])
            for metric in ("carbon","waste"):
                for value in a[metric].values():
                    self.assertTrue(np.isfinite(float(value)))
                    self.assertGreaterEqual(float(value),0)
                    if metric=="waste":self.assertLessEqual(float(value),100)

    def test_all_station_points(self):
        features=[{"geometry":{"type":"Point","coordinates":[-1.89+i*.001,52.48]},
                   "properties":{"stationReference":str(i)}} for i in range(100)]
        self.assertEqual(validate_points({"features":features})["passed"],100)

    def test_duplicate_station_detected(self):
        point={"geometry":{"type":"Point","coordinates":[-1.9,52.4]},
               "properties":{"stationReference":"same"}}
        self.assertEqual(validate_points({"features":[point,point]})["failed"],1)

    def test_all_areas_polygon_joins(self):
        d=json.loads((ROOT/"data/west_midlands_7_areas.json").read_text())
        features=[{"geometry":{"type":"Polygon","coordinates":[[[-2,52],[-1,52],[-1,53],[-2,52]]]},
                   "properties":{"areaCode":a["code"]}} for a in d["areas"]]
        self.assertEqual(validate_areas({"features":features},d)["passed"],7)

    def test_grid_all_sample_cells(self):
        now=int(datetime.now(timezone.utc).timestamp())
        times=[now-(120-i)*3600 for i in range(121)]
        features=[]
        for j in range(63):
            features.append({"geometry":{"type":"Polygon","coordinates":[[[-2,52],[-1,52],[-1,53],[-2,52]]]},
             "properties":{"sampleLatitude":52.1+j*.01,"sampleLongitude":-1.9,
              "hourly":{"time":times,**{name:[20.0]*len(times) for name in
                   ("european_aqi","pm2_5","pm10","nitrogen_dioxide","ozone")}}}})
        summary=validate_grid({"features":features})
        self.assertEqual(summary["passed"],63)
        results=validate_predictions({"features":features},method="ridge")
        self.assertEqual(results["checked"],63)
        self.assertEqual(results["passed"],63)

if __name__=="__main__":
    unittest.main()

class AnnualReadinessTests(unittest.TestCase):
    def test_all_seven_have_20_years_of_official_carbon(self):
        with (ROOT/"data"/"west_midlands_7_areas.json").open(encoding="utf8") as stream:
            data=json.load(stream)
        self.assertEqual(len(data["areas"]),7)
        expected={str(y) for y in range(2005,2025)}
        for area in data["areas"]:
            self.assertEqual(set(area["carbon"]),expected,area["name"])
            self.assertTrue(all(float(v)>=0 for v in area["carbon"].values()))

    def test_carbon_forecasts_are_independent_with_rolling_holdout(self):
        with (ROOT/"data"/"west_midlands_7_areas.json").open(encoding="utf8") as stream:
            data=json.load(stream)
        outputs=[annual_forecast(a["carbon"],metric="carbon",method="ridge",years_ahead=2) for a in data["areas"]]
        for result in outputs:
            self.assertTrue(result["available"],result)
            self.assertFalse(result["sourceForecastUsed"])
            self.assertEqual([p["year"] for p in result["forecasts"]],[2025,2026])
            self.assertLessEqual(result["validation"]["MAE"],result["validation"]["persistenceMAE"])

    def test_waste_history_not_fabricated(self):
        with (ROOT/"data"/"west_midlands_7_areas.json").open(encoding="utf8") as stream:
            data=json.load(stream)
        for area in data["areas"]:
            result=annual_forecast(area.get("waste",{}),metric="waste")
            self.assertFalse(result["available"],area["name"])

    def test_sparse_actual_carbon_does_not_fabricate_forecast(self):
        result=annual_forecast({"2024":3.4},metric="carbon")
        self.assertFalse(result["available"])
        self.assertEqual(result["historyCount"],1)

    def test_sparse_waste_does_not_fabricate_forecast(self):
        result=annual_forecast({"2023/24":20.2,"2024/25":21.2},metric="waste")
        self.assertFalse(result["available"])

    def test_valid_historical_sequence_respects_holdout(self):
        records={str(y): 4.8-.12*(y-2010)+.01*np.sin(y) for y in range(2010,2025)}
        result=annual_forecast(records,metric="carbon")
        self.assertTrue("validation" in result or "reason" in result)
        if result["available"]:
            self.assertFalse(result["sourceForecastUsed"])
            self.assertGreater(result["forecasts"][0]["year"],2024)

    def test_missing_years_not_interpolated(self):
        records={str(y):10+y/100 for y in range(2015,2025) if y!=2019}
        self.assertFalse(annual_forecast(records)["available"])

    def test_flood_risk_requires_ground_truth(self):
        self.assertFalse(flood_risk_forecast()["available"])


class HorizonValidationTests(unittest.TestCase):
    def test_all_requested_horizons_have_separate_metrics(self):
        y=np.asarray([30+7*np.sin(i/12)+0.01*i for i in range(240)])
        for h in (24,48,72):
            r=evaluate_recursive_horizon(y,h,"ridge")
            self.assertTrue(r["available"],r)
            self.assertEqual(r["horizonHours"],h)
            self.assertGreaterEqual(r["testOrigins"],5)
            self.assertGreaterEqual(r["modelRMSE"]+0.0001,r["modelMAE"])
            self.assertGreaterEqual(r["persistenceRMSE"]+0.0001,r["persistenceMAE"])
    def test_insufficient_history_is_explicit(self):
        r=evaluate_recursive_horizon(np.arange(96,dtype=float),72,"ridge")
        self.assertFalse(r["available"])
        self.assertNotIn("modelMAE",r)
    def test_constant_series_no_division_by_zero(self):
        r=evaluate_recursive_horizon(np.full(200,20.),48,"ridge")
        self.assertTrue(r["available"])
        self.assertEqual(r["modelMAE"],0)
        self.assertEqual(r["persistenceMAE"],0)
        self.assertIsNone(r["relativeMAEImprovementPercent"])
    def test_persistence_is_origin_value(self):
        r=evaluate_recursive_horizon(np.arange(240,dtype=float),48,"ridge")
        self.assertEqual(r["persistenceMAE"],48.0)
        self.assertEqual(r["persistenceRMSE"],48.0)
    def test_random_forest_horizon_metrics_are_finite(self):
        r=evaluate_recursive_horizon(np.arange(170,dtype=float),72,"random_forest")
        self.assertTrue(r["available"],r)
        self.assertTrue(np.isfinite(r["modelRMSE"]))
    def test_horizon_metrics_ignore_future_provider_values(self):
        now=datetime(2026,11,30,12,tzinfo=timezone.utc)
        times=[int(now.timestamp())-3600*(168-i) for i in range(169)]
        values=[30+7*np.sin(i/12) for i in range(169)]
        a=train_aqi_forecast({"time":times,"european_aqi":values},horizon=72,now=now)
        b=train_aqi_forecast({"time":times+[int(now.timestamp())+3600],"european_aqi":values+[999.]},horizon=72,now=now)
        self.assertEqual(a["horizonValidation"],b["horizonValidation"])
        self.assertEqual(a["points"],b["points"])


class AnnualHorizonEvaluationTests(unittest.TestCase):
    def test_carbon_all_districts_models_horizons(self):
        from annual_forecast import evaluate_annual_horizon
        data=json.loads((ROOT/"data/west_midlands_7_areas.json").read_text())
        for district in data["areas"]:
            for model in ("ridge","random_forest"):
                for horizon in (1,2,3):
                    result=evaluate_annual_horizon(district["carbon"],"carbon",model,horizon)
                    self.assertTrue(result["available"],result)
                    self.assertEqual(result["testOrigins"],14-horizon)
                    self.assertGreaterEqual(result["modelRMSE"]+0.0001,result["modelMAE"])
                    self.assertEqual(max(result["originYears"])+horizon,2024)
    def test_sparse_annual_data_not_forecast(self):
        from annual_forecast import evaluate_annual_horizon
        self.assertFalse(evaluate_annual_horizon({"2023/24":20,"2024/25":22},"waste","ridge",1)["available"])
    def test_linear_persistence_at_requested_horizon(self):
        from annual_forecast import evaluate_annual_horizon
        result=evaluate_annual_horizon({str(y):float(y-2000) for y in range(2005,2025)},"carbon","ridge",3)
        self.assertEqual(result["persistenceMAE"],3)


class RiverHorizonTests(unittest.TestCase):
    def test_recursive_river_horizons(self):
        from river_forecast import river_forecast
        now=datetime(2026,11,30,12,tzinfo=timezone.utc)
        rows=[{"observedAt":(now-timedelta(minutes=15*(239-i))).isoformat(),"value":float(1+.15*np.sin(i/16))} for i in range(240)]
        for method in ("ridge","random_forest"):
            for h in (1,4,12):
                result=river_forecast(rows,method,h,now)
                self.assertTrue(result["available"],result)
                self.assertEqual(len(result["points"]),h)
                self.assertEqual(result["horizonMinutes"],15*h)
                self.assertGreaterEqual(result["testRMSE"]+0.0001,result["testMAE"])
                self.assertFalse(result["sourceForecastUsed"])
    def test_stale_and_irregular_latest_are_rejected(self):
        from river_forecast import river_forecast
        now=datetime(2026,11,30,12,tzinfo=timezone.utc)
        rows=[{"observedAt":(now-timedelta(minutes=15*(120-i))).isoformat(),"value":float(i)} for i in range(120)]
        self.assertFalse(river_forecast(rows,now=now)["available"])
        rows[-1]["observedAt"]=now.isoformat()
        self.assertFalse(river_forecast(rows,now=now)["available"])
    def test_future_provider_records_are_ignored(self):
        from river_forecast import river_forecast
        now=datetime(2026,11,30,12,tzinfo=timezone.utc)
        rows=[{"observedAt":(now-timedelta(minutes=15*(119-i))).isoformat(),"value":float(i)/100} for i in range(120)]
        future={"observedAt":(now+timedelta(minutes=15)).isoformat(),"value":999.}
        self.assertEqual(river_forecast(rows,now=now),river_forecast(rows+[future],now=now))

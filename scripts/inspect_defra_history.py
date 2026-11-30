"""Inspect Defra WasteDataFlow raw per-LA fields without assuming metric comparability."""
import csv,io,urllib.request
sources={
"2021/22":"https://s3.eu-west-1.amazonaws.com/data.defra.gov.uk/Waste/Waste_collection_and_recycling_England_data_2021-22.csv",
"2022/23":"https://s3.eu-west-1.amazonaws.com/data.defra.gov.uk/Waste/Waste_collection_England_data_2022-23.csv"}
names=("Birmingham","Coventry","Dudley","Sandwell","Solihull","Walsall","Wolverhampton")
for year,url in sources.items():
 try:
  req=urllib.request.Request(url,headers={"User-Agent":"EcoMap-Engage-Research/1.0"})
  with urllib.request.urlopen(req,timeout=35) as res: raw=res.read()
  data=raw.decode("utf-8-sig",errors="replace")
  reader=csv.reader(io.StringIO(data))
  print("SOURCE",year,url,"bytes",len(raw))
  for i,row in enumerate(reader):
   if i<8:print("HEAD",i,str(row)[:1200])
   if any(name.lower() in str(row).lower() for name in names):
    print("DISTRICT",i,str(row)[:1800])
   if i>8000:break
 except Exception as exc:print("SOURCE_ERROR",year,repr(exc))

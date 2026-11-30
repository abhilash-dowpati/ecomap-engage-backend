"""Inspect the published Environment Agency Historic Flood Warnings download.
This is a diagnostic only: it does not turn warnings into observed flood-event labels.
"""
import io,zipfile,urllib.request,json,struct
url="https://environment.data.gov.uk/api/file/download?fileDataSetId=766cb094-b392-4bd6-a02e-f60e143f3213&fileName=Historic_Flood_Warnings.zip"
req=urllib.request.Request(url,headers={"User-Agent":"EcoMap-Engage-Research/1.0"})
with urllib.request.urlopen(req,timeout=90) as response:
    data=response.read()
print("archive_bytes",len(data))
with zipfile.ZipFile(io.BytesIO(data)) as z:
    for info in z.infolist():
        name=info.filename
        print("archive_file",name,"bytes",info.file_size)
        if info.file_size>50_000_000:continue
        if name.lower().endswith(".csv"):
            with z.open(info) as stream:
                for i in range(2):
                    line=stream.readline(5000).decode("utf-8-sig",errors="replace").strip()
                    print("csv_head",i,line[:1300])
        if name.lower().endswith(".dbf"):
            raw=z.read(info)
            field_count=(struct.unpack("<H",raw[8:10])[0]-33)//32
            fields=[raw[32+i*32:43+i*32].split(b"\\x00")[0].decode("latin1",errors="replace") for i in range(max(0,field_count))]
            print("dbf_fields",json.dumps(fields),"rows",struct.unpack("<I",raw[4:8])[0])

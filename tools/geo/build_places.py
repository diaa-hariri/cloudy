"""Compact GeoNames (cities1000 + admin1 codes, CC BY 4.0) into data/geonames/places.tsv for offline
place names: latitude, longitude, name, region, country code. Standard library only."""

import csv
import io
import sys
import zipfile

src, out = sys.argv[1], sys.argv[2]
admin1 = {}
with open(f"{src}/admin1CodesASCII.txt", encoding="utf-8") as f:
    for row in csv.reader(f, delimiter="\t"):
        admin1[row[0]] = row[1]
rows = 0
with (
    zipfile.ZipFile(f"{src}/cities1000.zip") as z,
    open(out, "w", encoding="utf-8") as w,
    z.open("cities1000.txt") as raw,
):
    for line in io.TextIOWrapper(raw, encoding="utf-8"):
        c = line.rstrip("\n").split("\t")
        # name, latitude, longitude, country code, admin1 code (GeoNames column order)
        name, lat, lon, cc, a1 = c[1], c[4], c[5], c[8], c[10]
        region = admin1.get(f"{cc}.{a1}", "")
        w.write(f"{float(lat):.4f}\t{float(lon):.4f}\t{name}\t{region}\t{cc}\n")
        rows += 1
print(f"{rows} places")

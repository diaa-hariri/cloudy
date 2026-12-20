"""Names of the places in places.tsv and of their regions in French and Arabic, from GeoNames
alternate names (CC BY 4.0), into names.tsv: key ("country|region|name" or "country|region"), language, name.
Keys are those of the stored English names, so they stay stable whatever language is shown; English keeps the
stored names (GeoNames' own English region names are longer). Only names that differ are written. Standard library only; streams the alternate names once."""

import csv
import io
import sys
import zipfile

LANGS = {"fr", "ar"}
src, out = sys.argv[1], sys.argv[2]

best: dict[str, tuple[int, int]] = {}  # key -> (population, geonameid): the largest place of a key wins
admin1: dict[str, str] = {}
with open(f"{src}/admin1CodesASCII.txt", encoding="utf-8") as f:
    for row in csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
        admin1[row[0]] = row[1]
        best[f"{row[0].split('.')[0]}|{row[1]}"] = (sys.maxsize, int(row[3]))
with zipfile.ZipFile(f"{src}/cities1000.zip") as z, z.open("cities1000.txt") as raw:
    for line in io.TextIOWrapper(raw, encoding="utf-8"):
        c = line.rstrip("\n").split("\t")
        key = f"{c[8]}|{admin1.get(f'{c[8]}.{c[10]}', '')}|{c[1]}"
        pop = int(c[14] or 0)
        if key not in best or pop > best[key][0]:
            best[key] = (pop, int(c[0]))
keys = {gid: key for key, (_, gid) in best.items()}

names: dict[tuple[str, str], tuple[int, str]] = {}
with zipfile.ZipFile(f"{src}/alternateNamesV2.zip") as z, z.open("alternateNamesV2.txt") as raw:
    for line in io.TextIOWrapper(raw, encoding="utf-8"):
        # id, geonameid, language, name, preferred, short, colloquial, historic, from, to
        c = line.rstrip("\n").split("\t")
        if len(c) < 8 or c[2] not in LANGS or not c[3] or "\t" in c[3]:
            continue
        key = keys.get(int(c[1]))
        if key is None or c[6] == "1" or c[7] == "1" or (len(c) > 9 and c[9]):
            continue
        score = 2 * (c[4] == "1") + (c[5] == "1")
        if (key, c[2]) not in names or score > names[(key, c[2])][0]:
            names[(key, c[2])] = (score, c[3])

rows = 0
with open(out, "w", encoding="utf-8") as w:
    for (key, lang), (_, name) in sorted(names.items()):
        if name != key.rsplit("|", 1)[1]:
            w.write(f"{key}\t{lang}\t{name}\n")
            rows += 1
print(f"{rows} names")

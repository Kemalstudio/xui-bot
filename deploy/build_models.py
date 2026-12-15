"""Справочник Google Play (supported_devices.csv) -> data/models.tsv: «код модели<TAB>название».

Запускается из install.sh: python deploy/build_models.py SRC.csv DST.tsv
"""
import csv
import os
import sys


def main(src: str, dst: str) -> None:
    names: dict[str, str] = {}
    with open(src, encoding="utf-16", newline="") as f:
        rows = csv.reader(f)
        next(rows, None)  # Retail Branding, Marketing Name, Device, Model
        for row in rows:
            if len(row) < 4:
                continue
            brand, name, _, model = (x.strip() for x in row[:4])
            if not model or not name or model in names or "\t" in model + name:
                continue
            # «Redmi» + «Redmi Note 13» -> без повтора; «Samsung» + «Galaxy S24» -> «Samsung Galaxy S24»
            names[model] = name if not brand or brand.lower() in name.lower() else f"{brand} {name}"
    if len(names) < 1000:
        sys.exit(f"Подозрительно мало моделей ({len(names)}), справочник не обновлён")
    with open(dst + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        f.writelines(f"{m}\t{n}\n" for m, n in names.items())
    os.replace(dst + ".tmp", dst)
    print(f"Моделей в справочнике: {len(names)}")


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")  # консоль без UTF-8 не должна ронять установку
    main(*sys.argv[1:3])

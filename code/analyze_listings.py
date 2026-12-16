"""Перевірка зібраних оголошень: пропуски, хвости, повтори."""

from __future__ import annotations

import csv
import json
import re
import statistics
from collections import Counter
from pathlib import Path

CSV_PATH = Path(__file__).resolve().parent / "data" / "processed" / "kyiv_apartments_sale.csv"

PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?\s?38[\s\-]?)?0\d{2}[\s\-)]*\d{3}[\s\-]?\d{2}[\s\-]?\d{2}(?!\d)"
)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.\w{2,}")

KYIV_LAT = (50.21, 50.59)
KYIV_LON = (30.23, 30.83)

TEXT_PATTERNS = {
    "repair": r"ремонт",
    "furniture": r"мебл",
    "newbuild": r"новобуд|від забудов|первинн|здач[аі]",
    "secondary": r"вторин",
    "euro": r"євроремонт",
    "no_repair": r"без ремонту|потребує ремонт",
}


def num(value: str) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def pct(part: int, whole: int) -> float:
    return round(100 * part / whole, 1) if whole else 0.0


def quantiles(values: list[float]) -> dict:
    ordered = sorted(values)
    def q(p: float) -> float:
        if not ordered:
            return 0.0
        index = min(len(ordered) - 1, max(0, int(round(p * (len(ordered) - 1)))))
        return round(ordered[index], 2)
    return {
        "min": round(ordered[0], 2),
        "p05": q(0.05),
        "p25": q(0.25),
        "median": q(0.50),
        "p75": q(0.75),
        "p95": q(0.95),
        "p99": q(0.99),
        "max": round(ordered[-1], 2),
    }


def main() -> None:
    with CSV_PATH.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    n = len(rows)
    ids = [row["realty_id"] for row in rows]
    prices = [num(row["price_usd"]) for row in rows]
    areas = [num(row["total_area_m2"]) for row in rows]
    ppm = [num(row["price_per_m2_usd"]) for row in rows]
    rooms = [num(row["rooms_count"]) for row in rows]
    dates = sorted(row["publishing_date"] for row in rows if row["publishing_date"])

    coords = []
    outside = 0
    missing_coords = 0
    for row in rows:
        lat = num(row["latitude"])
        lon = num(row["longitude"])
        if lat is None or lon is None:
            missing_coords += 1
            continue
        coords.append((lat, lon))
        if not (KYIV_LAT[0] <= lat <= KYIV_LAT[1] and KYIV_LON[0] <= lon <= KYIV_LON[1]):
            outside += 1

    floor_bad = 0
    area_room_odd = 0
    tiny_price = 0
    huge_price = 0
    cheap_m2 = 0
    dear_m2 = 0
    huge_area = 0
    phones = 0
    emails = 0
    short_desc = 0
    empty_desc = 0
    text_hits = Counter()
    for row, price, area, room, per_m in zip(rows, prices, areas, rooms, ppm):
        floor = num(row["floor"])
        floors = num(row["floors_count"])
        if floor is not None and floors is not None and floor > floors:
            floor_bad += 1
        if area is not None and room is not None and room > 0 and area / room < 8:
            area_room_odd += 1
        if price is not None and price < 20000:
            tiny_price += 1
        if price is not None and price > 500000:
            huge_price += 1
        if per_m is not None and per_m < 400:
            cheap_m2 += 1
        if per_m is not None and per_m > 8000:
            dear_m2 += 1
        if area is not None and area > 250:
            huge_area += 1
        description = row["description"] or ""
        if not description:
            empty_desc += 1
        elif len(description) < 40:
            short_desc += 1
        if PHONE_RE.search(description):
            phones += 1
        if EMAIL_RE.search(description):
            emails += 1
        lowered = description.lower()
        for name, pattern in TEXT_PATTERNS.items():
            if re.search(pattern, lowered):
                text_hits[name] += 1

    street_keys = Counter()
    desc_keys = Counter()
    for row in rows:
        street_keys[(row["street"], row["total_area_m2"], row["floor"], row["rooms_count"], row["price_usd"])] += 1
        if row["description"]:
            desc_keys[row["description"][:180]] += 1
    near_dupes = sum(count - 1 for count in street_keys.values() if count > 1)
    desc_dupes = sum(count - 1 for count in desc_keys.values() if count > 1)

    uah_ratio = []
    for row in rows:
        usd = num(row["price_usd"])
        uah = num(row["price_uah"])
        if usd and uah:
            uah_ratio.append(uah / usd)

    newbuild = sum(1 for row in rows if row["is_newbuild"] == "1")
    developer_offer = sum(1 for row in rows if "забудов" in (row["offer_type"] or "").lower())
    owner = sum(1 for row in rows if row["offer_type"] == "Від власника")
    agent = sum(1 for row in rows if row["offer_type"] == "Від посередника")

    district = Counter(row["district"] or "не вказано" for row in rows)
    admin = Counter((row["admin_district"] or "не вказано") for row in rows)
    walls = Counter(row["wall_type"] or "не вказано" for row in rows)
    years = Counter(row["year_built_label"] or "не вказано" for row in rows)
    room_counts = Counter(str(int(float(row["rooms_count"]))) if row["rooms_count"] else "?" for row in rows)

    # Якщо адміністративний район заповнений, дивлюсь на нього, а не на мікрорайон.
    admin_when_present = Counter(
        row["admin_district"] for row in rows if row["admin_district"]
    )
    district_when_admin_missing = Counter(
        row["district"] or "не вказано" for row in rows if not row["admin_district"]
    )

    report = {
        "n": n,
        "unique_ids": len(set(ids)),
        "publishing_min": dates[0] if dates else None,
        "publishing_max": dates[-1] if dates else None,
        "price_usd": quantiles([value for value in prices if value is not None]),
        "area_m2": quantiles([value for value in areas if value is not None]),
        "price_per_m2": quantiles([value for value in ppm if value is not None]),
        "uah_per_usd": quantiles(uah_ratio),
        "coords_present_pct": pct(n - missing_coords, n),
        "coords_outside_kyiv_bbox": outside,
        "coords_outside_pct_of_present": pct(outside, n - missing_coords),
        "floor_above_building": floor_bad,
        "area_per_room_under_8m2": area_room_odd,
        "price_under_20k": tiny_price,
        "price_over_500k": huge_price,
        "m2_under_400": cheap_m2,
        "m2_over_8000": dear_m2,
        "area_over_250": huge_area,
        "phones_left": phones,
        "emails_left": emails,
        "empty_description": empty_desc,
        "short_description": short_desc,
        "text_hits_pct": {key: pct(value, n) for key, value in text_hits.items()},
        "near_duplicate_extra_rows": near_dupes,
        "description_duplicate_extra_rows": desc_dupes,
        "newbuild_flag": newbuild,
        "offer_developer": developer_offer,
        "offer_owner": owner,
        "offer_agent": agent,
        "rooms": dict(room_counts.most_common()),
        "top_districts": district.most_common(12),
        "top_admin_when_present": admin_when_present.most_common(12),
        "top_district_when_admin_missing": district_when_admin_missing.most_common(8),
        "admin_missing": sum(1 for row in rows if not row["admin_district"]),
        "district_unique": len(district),
        "walls": walls.most_common(10),
        "years": years.most_common(12),
        "living_missing": sum(1 for row in rows if not row["living_area_m2"]),
        "kitchen_missing": sum(1 for row in rows if not row["kitchen_area_m2"]),
        "wall_missing": sum(1 for row in rows if not row["wall_type"]),
        "year_label_missing": sum(1 for row in rows if not row["year_built_label"]),
        "metro_missing": sum(1 for row in rows if not row["metro_station"]),
        "street_missing": sum(1 for row in rows if not row["street"]),
        "median_desc_len": statistics.median(len(row["description"] or "") for row in rows),
    }
    days = Counter(row["publishing_date"][:10] for row in rows if row["publishing_date"])
    desc = Counter((row["description"] or "")[:180] for row in rows if row["description"])
    multi = [count for count in desc.values() if count > 1]
    structural = Counter(
        (row["street"], row["total_area_m2"], row["floor"], row["rooms_count"], row["price_usd"])
        for row in rows
    )
    multi_structural = [count for count in structural.values() if count > 1]
    official = {
        "Голосіївський",
        "Дарницький",
        "Деснянський",
        "Дніпровський",
        "Оболонський",
        "Печерський",
        "Подільський",
        "Святошинський",
        "Солом'янський",
        "Шевченківський",
    }
    alias = {
        "Оболонь": "Оболонський",
        "Голосіїв": "Голосіївський",
        "Печерськ": "Печерський",
        "Поділ": "Подільський",
    }
    raion = Counter()
    micro_only = 0
    for row in rows:
        name = alias.get(row["admin_district"] or row["district"] or "", row["admin_district"] or row["district"] or "")
        if name in official:
            raion[name] += 1
        else:
            micro_only += 1
    report["by_day"] = dict(sorted(days.items()))
    report["description_groups_over_1"] = len(multi)
    report["description_max_copies"] = max(desc.values()) if desc else 0
    report["description_rows_in_copied_texts"] = sum(multi)
    report["structural_groups_over_1"] = len(multi_structural)
    report["structural_max_copies"] = max(structural.values())
    report["raion_if_name_is_official"] = raion.most_common()
    report["district_is_micro_only"] = micro_only
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

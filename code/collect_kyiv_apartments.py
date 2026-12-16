"""Збір оголошень про продаж квартир у Києві через офіційний API DIM.RIA.

Ключ читається з config/domria_api_key.txt. Імена продавців, номери рахунків,
номери квартир, телефони й пошти з описів не зберігаю. Якщо запуск обірвався,
наступний продовжує з уже збережених карток і не качає їх знову.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
KEY_PATH = ROOT / "config" / "domria_api_key.txt"
DATA_DIR = Path(__file__).resolve().parent / "data"
REFERENCE_DIR = DATA_DIR / "reference"
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
LISTINGS_PATH = RAW_DIR / "listings.jsonl"
ERRORS_PATH = RAW_DIR / "errors.jsonl"
SOURCE_META_PATH = RAW_DIR / "source_meta.json"
CSV_PATH = PROCESSED_DIR / "kyiv_apartments_sale.csv"
REPORT_PATH = PROCESSED_DIR / "collection_report.json"
OPTIONS_PATH = REFERENCE_DIR / "options_sale_apartment.json"
LABELS_PATH = REFERENCE_DIR / "characteristic_labels.json"

BASE = "https://developers.ria.com/dom"
CITY_ID = 10
CITY_NAME = "Київ"
TARGET_DEFAULT = 5000

# Номери характеристик квартири в довіднику DIM.RIA.
CHAR_ROOMS = 209
CHAR_TOTAL_AREA = 214
CHAR_LIVING_AREA = 216
CHAR_KITCHEN_AREA = 218
CHAR_FLOOR = 227
CHAR_FLOORS = 228
CHAR_WALL = 118
CHAR_YEAR = 443
CHAR_PRICE = 234
CHAR_PRICE_TYPE = 247
CHAR_OFFER = 1437
CHAR_UTILITIES_WINTER = 1607
CHAR_UTILITIES_SUMMER = 1608
CHAR_REGISTRATION = 1792

CHECKBOXES = {
    273: "is_bargain",
    1011: "is_negotiable",
    274: "installment",
    2001: "e_oselia",
    2064: "e_vidnovlennia",
    2143: "housing_voucher",
    2021: "without_commission",
    1315: "assignment",
    1501: "kitchen_studio",
    1502: "multilevel",
    1503: "attic",
    1504: "penthouse",
    1646: "no_furniture",
    1464: "starting_price",
}

CURRENCY_BY_ID = {1: "USD", 2: "EUR", 3: "UAH"}
DROPPED_CHARACTERISTICS = {CHAR_REGISTRATION}

PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?\s?38[\s\-]?)?0\d{2}[\s\-)]*\d{3}[\s\-]?\d{2}[\s\-]?\d{2}(?!\d)"
)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.\w{2,}")
API_KEY_RE = re.compile(r"api_key=[^&\s\"']+")

COLUMNS = [
    "realty_id",
    "url",
    "publishing_date",
    "created_at",
    "price_usd",
    "price_eur",
    "price_uah",
    "price_original",
    "currency",
    "price_per_m2_usd",
    "price_type",
    "rooms_count",
    "total_area_m2",
    "living_area_m2",
    "kitchen_area_m2",
    "floor",
    "floors_count",
    "wall_type",
    "year_built_label",
    "year_built_from",
    "year_built_to",
    "is_under_construction",
    "offer_type",
    "is_newbuild",
    "developer_name",
    "realty_sale_type",
    "city",
    "district",
    "admin_district",
    "district_type",
    "street",
    "building_number",
    "latitude",
    "longitude",
    "metro_station",
    "osm_building_id",
    "show_on_map",
    "description",
    "photos_count",
    "is_commercial",
    "is_developer",
    "is_bargain",
    "is_negotiable",
    "installment",
    "e_oselia",
    "e_vidnovlennia",
    "housing_voucher",
    "without_commission",
    "assignment",
    "kitchen_studio",
    "multilevel",
    "attic",
    "penthouse",
    "no_furniture",
    "starting_price",
    "utilities_winter",
    "utilities_summer",
    "characteristics_json",
]

_thread_local = threading.local()
_write_lock = threading.Lock()
_rate_lock = threading.Lock()
_next_request_at = 0.0


class HourlyLimitError(RuntimeError):
    """DIM.RIA віддав годинний ліміт. Далі стукати в API не варто: ліміт від цього не зросте."""


def configure_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def redact(text: str) -> str:
    return API_KEY_RE.sub("api_key=***", text)


def load_api_key() -> str:
    if not KEY_PATH.exists():
        raise SystemExit(f"API key file not found: {KEY_PATH}")
    key = KEY_PATH.read_text(encoding="utf-8").strip()
    if not key:
        raise SystemExit(f"API key file is empty: {KEY_PATH}")
    return key


def session() -> requests.Session:
    current = getattr(_thread_local, "session", None)
    if current is None:
        current = requests.Session()
        current.headers.update(
            {
                "Accept": "application/json",
                "User-Agent": "kyiv-apartments",
            }
        )
        _thread_local.session = current
    return current


def wait_for_slot(min_interval: float) -> None:
    global _next_request_at
    with _rate_lock:
        now = time.monotonic()
        if now < _next_request_at:
            time.sleep(_next_request_at - now)
        _next_request_at = time.monotonic() + min_interval


def fetch_json(path: str, params: dict | None, api_key: str, min_interval: float) -> dict | list:
    query = {"api_key": api_key, "lang_id": 4}
    if params:
        query.update(params)
    url = f"{BASE}/{path}"
    last_error = "unknown error"
    for attempt in range(3):
        wait_for_slot(min_interval)
        try:
            response = session().get(url, params=query, timeout=(10, 45))
        except requests.RequestException as exc:
            last_error = redact(str(exc))
            time.sleep(2)
            continue
        if response.status_code == 429:
            try:
                body = response.json()
            except json.JSONDecodeError:
                body = {}
            message = str(body.get("error") or "HTTP 429")
            if body.get("error_type") == "HourOverlimit" or "погодин" in message.lower():
                raise HourlyLimitError(message)
            last_error = message
            time.sleep(5)
            continue
        if response.status_code >= 500:
            last_error = f"HTTP {response.status_code}"
            time.sleep(2)
            continue
        try:
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, json.JSONDecodeError) as exc:
            last_error = redact(str(exc))
            time.sleep(2)
    raise RuntimeError(last_error)


def parse_amount(value: object) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace("\xa0", "").replace(" ", "").replace(",", ".")
    text = re.sub(r"[^0-9.\-]", "", text)
    if text in {"", ".", "-", "-."}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def as_number(value: object) -> int | float | None:
    parsed = parse_amount(value)
    if parsed is None:
        return None
    if parsed.is_integer():
        return int(parsed)
    return round(parsed, 4)


def coordinate(value: object, low: float, high: float) -> float | None:
    parsed = parse_amount(value)
    if parsed is None or parsed == 0 or not (low <= parsed <= high):
        return None
    return round(parsed, 6)


def pick(data: dict, *keys: str) -> object:
    for key in keys:
        value = data.get(key)
        if value not in (None, ""):
            return value
    return None


def characteristics_of(info: dict) -> dict[str, object]:
    raw = info.get("characteristics_values") or {}
    if not isinstance(raw, dict):
        return {}
    return {str(key): value for key, value in raw.items()}


def char_value(chars: dict[str, object], characteristic_id: int) -> object:
    return chars.get(str(characteristic_id))


def is_checked(chars: dict[str, object], characteristic_id: int) -> int:
    value = char_value(chars, characteristic_id)
    if value in (None, "", 0, "0", False):
        return 0
    return 1


def build_labels(options: list) -> dict:
    characteristics: dict[str, dict] = {}
    values: dict[str, dict] = {}
    for group in options:
        for item in group.get("items") or []:
            characteristic_id = str(item.get("characteristic_id"))
            characteristics[characteristic_id] = {
                "name_uk": item.get("label_uk") or item.get("name") or "",
                "type": item.get("type_on_add") or "",
                "field": item.get("field_name") or "",
            }
            children = item.get("children") or {}
            if isinstance(children, dict):
                for value_id, child in children.items():
                    if not isinstance(child, dict):
                        continue
                    values[str(value_id)] = {
                        "name_uk": child.get("name_uk") or child.get("name") or "",
                        "parent_id": characteristic_id,
                    }
    return {"characteristics": characteristics, "values": values}


def value_label(labels: dict, value: object) -> str | None:
    if value is None:
        return None
    found = labels["values"].get(str(value))
    if not found:
        return None
    name = found.get("name_uk") or ""
    return name or None


def parse_year_label(label: str | None) -> tuple[int | None, int | None, int]:
    if not label:
        return None, None, 0
    lowered = label.lower()
    if "не вказано" in lowered:
        return None, None, 0
    under_construction = int("здач" in lowered)
    years = [int(item) for item in re.findall(r"(?:19|20)\d{2}", label)]
    if not years:
        return None, None, under_construction
    if lowered.startswith("до"):
        return None, years[0], under_construction
    if len(years) == 1:
        return years[0], years[0], under_construction
    return min(years), max(years), under_construction


def redact_description(text: str) -> str:
    cleaned = PHONE_RE.sub("[телефон видалено]", text)
    cleaned = EMAIL_RE.sub("[email видалено]", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def listing_url(info: dict) -> str:
    beautiful = info.get("beautiful_url") or ""
    if not beautiful:
        return f"https://dom.ria.com/uk/realty-{info.get('realty_id')}.html"
    return f"https://dom.ria.com/uk/{beautiful}"


def flatten(info: dict, labels: dict) -> dict:
    chars = characteristics_of(info)
    price_arr = info.get("priceArr") if isinstance(info.get("priceArr"), dict) else {}
    price_usd = parse_amount(price_arr.get("1") or price_arr.get(1))
    price_eur = parse_amount(price_arr.get("2") or price_arr.get(2))
    price_uah = parse_amount(price_arr.get("3") or price_arr.get(3))
    currency_id = info.get("currency_type_id")
    currency = CURRENCY_BY_ID.get(int(currency_id)) if str(currency_id).isdigit() else None
    if currency is None and currency_id in CURRENCY_BY_ID:
        currency = CURRENCY_BY_ID[currency_id]
    price_original = parse_amount(pick(info, "price_total", "price"))
    if price_original is None:
        price_original = parse_amount(char_value(chars, CHAR_PRICE))
    if price_usd is None and currency == "USD":
        price_usd = price_original
    if price_eur is None and currency == "EUR":
        price_eur = price_original
    if price_uah is None and currency == "UAH":
        price_uah = price_original

    total_area = parse_amount(pick(info, "total_square_meters"))
    if total_area is None:
        total_area = parse_amount(char_value(chars, CHAR_TOTAL_AREA))
    living_area = parse_amount(pick(info, "living_square_meters"))
    if living_area is None:
        living_area = parse_amount(char_value(chars, CHAR_LIVING_AREA))
    kitchen_area = parse_amount(pick(info, "kitchen_square_meters"))
    if kitchen_area is None:
        kitchen_area = parse_amount(char_value(chars, CHAR_KITCHEN_AREA))
    rooms = parse_amount(pick(info, "rooms_count"))
    if rooms is None:
        rooms = parse_amount(char_value(chars, CHAR_ROOMS))
    floor = parse_amount(pick(info, "floor"))
    if floor is None:
        floor = parse_amount(char_value(chars, CHAR_FLOOR))
    floors = parse_amount(pick(info, "floors_count"))
    if floors is None:
        floors = parse_amount(char_value(chars, CHAR_FLOORS))

    year_label = value_label(labels, char_value(chars, CHAR_YEAR))
    year_from, year_to, under_construction = parse_year_label(year_label)
    wall = value_label(labels, char_value(chars, CHAR_WALL)) or pick(info, "wall_type_uk", "wall_type")
    offer = value_label(labels, char_value(chars, CHAR_OFFER))
    price_type = value_label(labels, char_value(chars, CHAR_PRICE_TYPE)) or pick(info, "price_type_uk", "price_type")

    price_per_m2 = None
    if price_usd and total_area:
        price_per_m2 = round(price_usd / total_area, 2)

    description = pick(info, "description_uk", "description") or ""
    description = redact_description(str(description))

    show_building = info.get("is_show_building_no")
    building_number = pick(info, "building_number_str", "building_number_for_map")
    if show_building in (0, "0", False):
        building_number = None

    newbuild_id = info.get("newbuild_id")
    developer_name = pick(info, "user_newbuild_name_uk", "user_newbuild_name")
    is_newbuild = int(
        (bool(newbuild_id) and str(newbuild_id) not in {"0", "None"})
        or bool(developer_name)
        or (bool(offer) and "забудов" in str(offer).lower())
    )

    kept_chars = {
        key: value
        for key, value in chars.items()
        if int(key) not in DROPPED_CHARACTERISTICS
    }

    record = {
        "realty_id": int(info["realty_id"]),
        "url": listing_url(info),
        "publishing_date": pick(info, "publishing_date"),
        "created_at": pick(info, "created_at"),
        "price_usd": as_number(price_usd),
        "price_eur": as_number(price_eur),
        "price_uah": as_number(price_uah),
        "price_original": as_number(price_original),
        "currency": currency,
        "price_per_m2_usd": price_per_m2,
        "price_type": price_type,
        "rooms_count": as_number(rooms),
        "total_area_m2": as_number(total_area),
        "living_area_m2": as_number(living_area),
        "kitchen_area_m2": as_number(kitchen_area),
        "floor": as_number(floor),
        "floors_count": as_number(floors),
        "wall_type": wall,
        "year_built_label": year_label,
        "year_built_from": year_from,
        "year_built_to": year_to,
        "is_under_construction": under_construction,
        "offer_type": offer,
        "is_newbuild": is_newbuild,
        "developer_name": developer_name,
        "realty_sale_type": info.get("realty_sale_type"),
        "city": pick(info, "city_name_uk") or CITY_NAME,
        "district": pick(info, "district_name_uk", "district_name"),
        "admin_district": pick(info, "admin_district_name_uk", "admin_district_name_ru"),
        "district_type": pick(info, "district_type_name_uk", "district_type_name"),
        "street": pick(info, "street_name_uk", "street_name"),
        "building_number": building_number,
        "latitude": coordinate(info.get("latitude"), 44.0, 53.0),
        "longitude": coordinate(info.get("longitude"), 22.0, 41.0),
        "metro_station": pick(info, "metro_station_name_uk", "metro_station_name"),
        "osm_building_id": info.get("osm_building_id") or None,
        "show_on_map": info.get("show_on_map"),
        "description": description,
        "photos_count": as_number(info.get("photos_count")),
        "is_commercial": int(bool(info.get("is_commercial"))),
        "is_developer": int(bool(info.get("is_developer"))),
        "utilities_winter": as_number(char_value(chars, CHAR_UTILITIES_WINTER)),
        "utilities_summer": as_number(char_value(chars, CHAR_UTILITIES_SUMMER)),
        "characteristics_json": json.dumps(kept_chars, ensure_ascii=False, separators=(",", ":")),
    }
    for characteristic_id, column in CHECKBOXES.items():
        record[column] = is_checked(chars, characteristic_id)
    if info.get("is_bargain") not in (None, ""):
        record["is_bargain"] = int(bool(info.get("is_bargain")))
    return record


def rejection_reason(record: dict, info: dict) -> str | None:
    if int(info.get("city_id") or 0) != CITY_ID:
        return "not_kyiv"
    if int(info.get("realty_type_id") or 0) != 2:
        return "not_apartment"
    if int(info.get("advert_type_id") or 0) != 1:
        return "not_sale"
    price = record.get("price_usd")
    area = record.get("total_area_m2")
    rooms = record.get("rooms_count")
    if price is None or price <= 0:
        return "missing_price"
    if area is None or area <= 0:
        return "missing_area"
    if rooms is None or rooms <= 0:
        return "missing_rooms"
    return None


def load_saved() -> tuple[dict[int, dict], int]:
    saved: dict[int, dict] = {}
    valid = 0
    if not LISTINGS_PATH.exists():
        return saved, valid
    with LISTINGS_PATH.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            saved[int(record["realty_id"])] = record
            if record.get("include_in_training"):
                valid += 1
    return saved, valid


def append_jsonl(path: Path, payload: dict) -> None:
    with _write_lock:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
            handle.flush()


def extract_ids(payload: dict) -> list[int]:
    ids: list[int] = []
    for item in payload.get("items") or []:
        if isinstance(item, dict):
            ids.append(int(item["realty_id"]))
        else:
            ids.append(int(item))
    return ids


def fetch_one(realty_id: int, api_key: str, min_interval: float) -> tuple[int, dict | None, str | None]:
    try:
        payload = fetch_json(f"info/{realty_id}", None, api_key, min_interval)
    except HourlyLimitError:
        raise
    except Exception as exc:  # помилку записую і йду далі; повтор буде при наступному запуску
        return realty_id, None, redact(str(exc))
    if not isinstance(payload, dict) or "realty_id" not in payload:
        return realty_id, None, "unexpected_payload"
    return realty_id, payload, None


def search_page(page: int, api_key: str, min_interval: float) -> dict:
    payload = fetch_json(
        "search",
        {
            "category": 1,
            "realty_type": 2,
            "operation_type": 1,
            "state_id": 10,
            "city_id": CITY_ID,
            "page": page,
            "sort": "pub_d",
        },
        api_key,
        min_interval,
    )
    if not isinstance(payload, dict):
        raise RuntimeError("search returned a non-object")
    return payload


def repair_record(record: dict, labels: dict) -> dict:
    """Поправляю вже збережений рядок, без нового запиту до API."""
    try:
        chars = json.loads(record.get("characteristics_json") or "{}")
    except json.JSONDecodeError:
        chars = {}
    wall = value_label(labels, chars.get("118") or chars.get(118))
    if wall:
        record["wall_type"] = wall
    latitude = coordinate(record.get("latitude"), 44.0, 53.0)
    longitude = coordinate(record.get("longitude"), 22.0, 41.0)
    if latitude is None or longitude is None:
        latitude, longitude = None, None
    record["latitude"] = latitude
    record["longitude"] = longitude
    offer = str(record.get("offer_type") or "")
    if record.get("developer_name") or "забудов" in offer.lower():
        record["is_newbuild"] = 1
    return record


def load_labels() -> dict:
    if LABELS_PATH.exists():
        return json.loads(LABELS_PATH.read_text(encoding="utf-8"))
    return {"characteristics": {}, "values": {}}


def load_source_count() -> int | None:
    if not SOURCE_META_PATH.exists():
        return None
    payload = json.loads(SOURCE_META_PATH.read_text(encoding="utf-8"))
    value = payload.get("available_on_source")
    return int(value) if value else None


def ordered_training(saved: dict[int, dict], limit: int) -> list[dict]:
    ordered_ids: list[int] = []
    if LISTINGS_PATH.exists():
        with LISTINGS_PATH.open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                item = json.loads(line)
                if item.get("include_in_training"):
                    ordered_ids.append(int(item["realty_id"]))
    selected: list[dict] = []
    seen: set[int] = set()
    for realty_id in ordered_ids:
        record = saved.get(realty_id)
        if record is None or realty_id in seen or not record.get("include_in_training"):
            continue
        seen.add(realty_id)
        selected.append(record)
        if len(selected) >= limit:
            break
    if len(selected) < limit:
        for record in saved.values():
            if record.get("include_in_training") and int(record["realty_id"]) not in seen:
                selected.append(record)
            if len(selected) >= limit:
                break
    return selected


def rewrite_listings(saved: dict[int, dict]) -> None:
    ordered: list[dict] = []
    seen: set[int] = set()
    if LISTINGS_PATH.exists():
        with LISTINGS_PATH.open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                realty_id = int(json.loads(line)["realty_id"])
                if realty_id in seen or realty_id not in saved:
                    continue
                seen.add(realty_id)
                ordered.append(saved[realty_id])
    for realty_id, record in saved.items():
        if realty_id not in seen:
            ordered.append(record)
    temporary = LISTINGS_PATH.with_suffix(".jsonl.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        for record in ordered:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    temporary.replace(LISTINGS_PATH)


def write_outputs(records: list[dict], available_count: int | None, pages_fetched: int) -> None:
    training = [record for record in records if record.get("include_in_training")]
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    with CSV_PATH.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for record in training:
            writer.writerow(record)

    def values(column: str) -> list[float]:
        found = []
        for record in training:
            value = record.get(column)
            if isinstance(value, (int, float)):
                found.append(float(value))
        return found

    def median(items: list[float]) -> float | None:
        if not items:
            return None
        ordered = sorted(items)
        middle = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[middle]
        return round((ordered[middle - 1] + ordered[middle]) / 2, 2)

    missing = {}
    for column in COLUMNS:
        if column == "characteristics_json":
            continue
        empty = sum(1 for record in training if record.get(column) in (None, ""))
        missing[column] = round(empty / len(training), 4) if training else None

    districts: dict[str, int] = {}
    for record in training:
        name = record.get("district") or "не вказано"
        districts[name] = districts.get(name, 0) + 1
    top_districts = dict(sorted(districts.items(), key=lambda item: item[1], reverse=True)[:15])

    prices = values("price_usd")
    areas = values("total_area_m2")
    with_coordinates = sum(
        1 for record in training if record.get("latitude") not in (None, "") and record.get("longitude") not in (None, "")
    )
    with_description = sum(1 for record in training if record.get("description"))
    report = {
        "collected_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "DIM.RIA official API https://developers.ria.com/dom",
        "city": CITY_NAME,
        "city_id": CITY_ID,
        "operation": "продаж",
        "realty_type": "квартира",
        "sort": "pub_d (дата публікації, від новіших)",
        "available_on_source": available_count,
        "pages_fetched": pages_fetched,
        "saved_listings": len(records),
        "training_listings": len(training),
        "rejected": len(records) - len(training),
        "price_usd": {
            "min": min(prices) if prices else None,
            "median": median(prices),
            "max": max(prices) if prices else None,
        },
        "total_area_m2": {
            "min": min(areas) if areas else None,
            "median": median(areas),
            "max": max(areas) if areas else None,
        },
        "share_with_coordinates": round(with_coordinates / len(training), 4) if training else None,
        "share_with_description": round(with_description / len(training), 4) if training else None,
        "missing_share": missing,
        "top_districts": top_districts,
        "personal_data_removed": [
            "user.name",
            "user_id",
            "flat_number",
            "registration_number",
            "phones_and_emails_in_description",
        ],
        "files": {
            "csv": str(CSV_PATH),
            "raw_jsonl": str(LISTINGS_PATH),
        },
    }
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def finish(saved: dict[int, dict], labels: dict, limit: int, available_count: int | None, pages_fetched: int) -> None:
    for record in saved.values():
        repair_record(record, labels)
    if saved:
        rewrite_listings(saved)
    selected = ordered_training(saved, limit)
    write_outputs(selected, available_count, pages_fetched)
    print(
        f"done training={len(selected)} target={limit} csv={CSV_PATH}",
        flush=True,
    )


def load_or_fetch_labels(api_key: str, min_interval: float) -> dict:
    if LABELS_PATH.exists() and OPTIONS_PATH.exists():
        return load_labels()
    options = fetch_json(
        "options",
        {"category": 1, "realty_type": 2, "operation_type": 1},
        api_key,
        min_interval,
    )
    if not isinstance(options, list):
        raise SystemExit("options endpoint returned an unexpected payload")
    OPTIONS_PATH.write_text(json.dumps(options, ensure_ascii=False, indent=2), encoding="utf-8")
    labels = build_labels(options)
    LABELS_PATH.write_text(json.dumps(labels, ensure_ascii=False, indent=2), encoding="utf-8")
    return labels


def collect(limit: int, min_interval: float) -> None:
    for directory in (REFERENCE_DIR, RAW_DIR, PROCESSED_DIR):
        directory.mkdir(parents=True, exist_ok=True)
    api_key = load_api_key()
    labels = load_or_fetch_labels(api_key, min_interval)
    saved, valid_count = load_saved()
    print(f"resume saved={len(saved)} valid={valid_count} target={limit}", flush=True)
    available_count = load_source_count()
    pages_fetched = 0
    empty_streak = 0
    stopped_on_limit = False

    page = 0
    try:
        while valid_count < limit and page < 99:
            payload = search_page(page, api_key, min_interval)
            pages_fetched += 1
            if available_count is None:
                available_count = int(payload.get("count") or 0)
                SOURCE_META_PATH.write_text(
                    json.dumps({"available_on_source": available_count, "city_id": CITY_ID}, ensure_ascii=False),
                    encoding="utf-8",
                )
                print(f"available={available_count}", flush=True)
            ids = [realty_id for realty_id in extract_ids(payload) if realty_id not in saved]
            if not ids:
                empty_streak += 1
                if empty_streak >= 3 or not payload.get("items"):
                    break
                page += 1
                continue
            empty_streak = 0
            for realty_id in ids:
                if valid_count >= limit:
                    break
                realty_id, info, error = fetch_one(realty_id, api_key, min_interval)
                if error or info is None:
                    append_jsonl(ERRORS_PATH, {"realty_id": realty_id, "error": error})
                    continue
                record = flatten(info, labels)
                reason = rejection_reason(record, info)
                record["include_in_training"] = reason is None
                record["reject_reason"] = reason
                append_jsonl(LISTINGS_PATH, record)
                saved[realty_id] = record
                if reason is None:
                    valid_count += 1
                    if valid_count % 50 == 0 or valid_count == limit:
                        print(f"valid={valid_count}/{limit} page={page}", flush=True)
            page += 1
    except HourlyLimitError as exc:
        stopped_on_limit = True
        print(f"stopped: hourly API limit. {exc}", flush=True)

    finish(saved, labels, limit, available_count, pages_fetched)
    if stopped_on_limit and valid_count < limit:
        print(
            "Free DIM.RIA package allows 30 requests/hour and 1000/month. "
            "Progress is saved. Re-run the same command after the limit resets, "
            "or after switching the key to a package with a higher hourly limit.",
            flush=True,
        )


def export_saved(limit: int) -> None:
    for directory in (REFERENCE_DIR, RAW_DIR, PROCESSED_DIR):
        directory.mkdir(parents=True, exist_ok=True)
    saved, valid_count = load_saved()
    print(f"export saved={len(saved)} valid={valid_count}", flush=True)
    finish(saved, load_labels(), limit, load_source_count(), 0)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect Kyiv apartment sales from DIM.RIA")
    parser.add_argument("--limit", type=int, default=TARGET_DEFAULT)
    parser.add_argument(
        "--min-interval",
        type=float,
        default=2.0,
        help="Seconds between API calls. 2.0 stays under a 2000 requests/hour package.",
    )
    parser.add_argument("--export-only", action="store_true", help="Rewrite CSV from listings already saved")
    return parser.parse_args()


if __name__ == "__main__":
    configure_stdout()
    args = parse_args()
    if args.export_only:
        export_saved(args.limit)
    else:
        collect(args.limit, args.min_interval)

from pathlib import Path

import catboost  # потрібен, щоб joblib відкрив збережену модель
import joblib
import numpy as np
import pandas as pd
import shap
import streamlit as st

BUNDLE_PATH = Path(__file__).resolve().parents[1] / "models" / "kyiv_model.joblib"
bundle = joblib.load(BUNDLE_PATH)


def haversine_km(lat1, lon1, lat2, lon2):
    # Та сама формула, що в ноутбуці: відстань по дузі Землі, радіус 6371 км.
    lat1 = np.radians(np.asarray(lat1, dtype=float))
    lon1 = np.radians(np.asarray(lon1, dtype=float))
    lat2 = np.radians(np.asarray(lat2, dtype=float))
    lon2 = np.radians(np.asarray(lon2, dtype=float))
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = np.sin(dlat / 2.0) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2.0) ** 2
    return 6371.0 * 2.0 * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def geo_for_point(lat, lon):
    center_lat, center_lon = bundle["center"]
    osm = bundle["osm"]
    row = {"dist_center_km": float(np.ravel(haversine_km(lat, lon, center_lat, center_lon))[0])}
    metro = np.asarray(osm["metro"], dtype=float)
    row["dist_metro_km"] = float(haversine_km(lat, lon, metro[:, 0], metro[:, 1]).min())
    for kind, column in (("school", "schools_500m"), ("shop", "shops_500m"), ("park", "parks_500m")):
        points = np.asarray(osm[kind], dtype=float)
        distance = haversine_km(lat, lon, points[:, 0], points[:, 1])
        row[column] = int((distance <= 0.5).sum())
    return row


def build_frame(values):
    frame = pd.DataFrame([values])
    for column in bundle["cat_columns"]:
        frame[column] = frame[column].fillna("невідомо").astype(str)
    return frame[bundle["columns"]]


def interval_dollars(frame):
    raw = np.column_stack(
        [
            bundle["q10"].predict(frame),
            bundle["q50"].predict(frame),
            bundle["q90"].predict(frame),
        ]
    )
    # Три моделі навчаються окремо, тож інколи квантилі перетинаються.
    ordered = np.sort(np.exp(raw), axis=1)[0]
    pad = float(bundle.get("conformal_pad_usd", 0.0))
    ordered[0] -= pad
    ordered[2] += pad
    return ordered


def explain(frame):
    explainer = shap.TreeExplainer(bundle["q50"])
    values = np.ravel(np.asarray(explainer.shap_values(frame)))
    labels = bundle["labels"]
    lines = []
    for idx in np.argsort(np.abs(values))[::-1][:5]:
        effect = float(np.exp(values[idx]) - 1.0)
        verb = "піднімає" if effect >= 0 else "знижує"
        name = labels.get(frame.columns[idx], frame.columns[idx])
        lines.append(f"{name}: {verb} орієнтир приблизно на {abs(effect) * 100:.1f}%")
    return lines


st.set_page_config(page_title="Ціна квартири в Києві", layout="centered")
st.title("Прогноз ціни квартири в Києві")
st.caption(
    "Орієнтир — ціна оголошення, якої модель очікує за схожими картками листопада 2026 року. "
    "Це не ціна угоди і не порада купувати."
)
st.caption(
    "У таблиці порівняння найменшу помилку крос-валідації дав "
    + bundle["winner_display"]
    + ". Число на екрані — медіана квантильного CatBoost, щоб інтервал і пояснення належали одній моделі."
)

district = st.selectbox("Район", bundle["districts"])
default_lat, default_lon = bundle["district_centers"][district]
left, right = st.columns(2)
with left:
    rooms = st.number_input("Кімнати", min_value=1, max_value=10, value=2, step=1)
    area = st.number_input("Загальна площа, м²", min_value=10.0, max_value=400.0, value=60.0, step=1.0)
    living = st.number_input("Житлова площа, м². 0 означає «не вказано»", min_value=0.0, max_value=300.0, value=0.0, step=1.0)
    kitchen = st.number_input("Кухня, м². 0 означає «не вказано»", min_value=0.0, max_value=80.0, value=0.0, step=1.0)
    floor = st.number_input("Поверх", min_value=1, max_value=50, value=5, step=1)
    floors = st.number_input("Поверховість будинку", min_value=1, max_value=50, value=16, step=1)
with right:
    wall = st.selectbox("Стіни", bundle["walls"])
    year = st.selectbox("Період побудови", bundle["years"])
    offer = st.selectbox("Хто продає", bundle["offers"])
    is_newbuild = st.checkbox("Новобудова за карткою оголошення")
    text_has_repair = st.checkbox("У тексті є ремонт", value=True)
    text_euro_repair = st.checkbox("Євроремонт")
    text_needs_repair = st.checkbox("Без ремонту або потребує ремонту")
    text_has_furniture = st.checkbox("У тексті є меблі")
    text_no_furniture = st.checkbox("Без меблів")
    text_newbuild = st.checkbox("У тексті згадано ЖК або новобудову")
    text_rough_finish = st.checkbox("Чорнове оздоблення")

st.caption("Координати за замовчуванням — типова точка обраного району у вибірці. Для конкретної адреси замініть їх.")
lat = st.number_input("Широта", value=float(default_lat), format="%.5f", step=0.0001, key="lat-" + district)
lon = st.number_input("Довгота", value=float(default_lon), format="%.5f", step=0.0001, key="lon-" + district)

if floors < floor:
    st.warning("Поверх більший за поверховість. Таких оголошень у навчанні не було.")

if st.button("Порахувати ціну"):
    geo = geo_for_point(float(lat), float(lon))
    values = {
        "rooms_count": int(rooms),
        "total_area_m2": float(area),
        "living_area_m2": float(living) if living > 0 else np.nan,
        "kitchen_area_m2": float(kitchen) if kitchen > 0 else np.nan,
        "floor": int(floor),
        "floors_count": int(floors),
        "floor_ratio": float(floor) / float(floors),
        "living_missing": int(living <= 0),
        "kitchen_missing": int(kitchen <= 0),
        "is_newbuild": int(bool(is_newbuild)),
        "district_official": district,
        "wall_type": wall,
        "year_built_group": year,
        "offer_type": offer,
        "text_has_repair": int(bool(text_has_repair) and not bool(text_needs_repair)),
        "text_euro_repair": int(bool(text_euro_repair)),
        "text_needs_repair": int(bool(text_needs_repair)),
        "text_has_furniture": int(bool(text_has_furniture) and not bool(text_no_furniture)),
        "text_no_furniture": int(bool(text_no_furniture)),
        "text_newbuild": int(bool(text_newbuild)),
        "text_rough_finish": int(bool(text_rough_finish)),
    }
    values.update(geo)
    frame = build_frame(values)
    low, mid, high = interval_dollars(frame)
    st.subheader(f"{mid:,.0f} $".replace(",", " "))
    st.write(("Інтервал моделі: {:,.0f} – {:,.0f} $".format(low, high)).replace(",", " "))
    st.caption("Межі квантилів 0.1 і 0.9 розширені на суму, підібрану так, щоб у навчальних блоках усередині було близько 80% цін.")
    try:
        for line in explain(frame):
            st.write("- " + line)
    except Exception as exc:
        st.info("Інтервал пораховано. Пояснення внесків зараз не відкрилось: " + type(exc).__name__)
    st.caption(
        "Відсотки переказують внесок ознаки з логарифма ціни. Вони пояснюють цю модель, а не причинний вплив ознаки на ринок."
    )

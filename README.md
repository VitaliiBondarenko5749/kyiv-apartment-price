# Прогноз ціни квартири в Києві

Код магістерського дослідження: збір оголошень про продаж квартир у Києві, очищення, ознаки, порівняння моделей і вікно з орієнтиром ціни.

Тема роботи: «Прогнозування вартості житлової нерухомості методами машинного навчання з оцінюванням невизначеності прогнозу».

Орієнтир у вікні — очікувана ціна оголошення за схожими картками листопада 2026 року. Це не ціна договору і не порада купувати.

## Структура

```
code/collect_kyiv_apartments.py   збір через офіційний API DIM.RIA
code/analyze_listings.py          швидка перевірка зібраної таблиці
code/notebooks/01_ochyshchennia_ta_analiz.ipynb
                                  очищення, ознаки, моделі, інтервал
code/app/streamlit_app.py         вікно прогнозу
code/models/kyiv_model.joblib     збережені моделі для вікна
code/data/reference/              довідники карток і збережена карта OSM
config/domria_api_key.txt         ключ API, лише локально
```

## Встановлення

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## Вікно прогнозу

Із кореня репозиторію:

```bash
python -m streamlit run code/app/streamlit_app.py
```

Адреса: http://localhost:8501

Вікно читає `code/models/kyiv_model.joblib` і не звертається до API.

## Ноутбук

Ноутбук шукає файл `code/data/processed/kyiv_apartments_sale.csv`, піднімаючись від поточної папки до кореня репозиторію. Його відкривають із кореня або з `code/notebooks`. Рисунки він записує в `report/figures`, таблиці метрик — у `report/tables`.

Три таблиці оголошень у репозиторій не входять: `kyiv_apartments_sale.csv`, `kyiv_apartments_clean.csv`, `kyiv_apartments_features.csv`. Це масив карток DIM.RIA. Доступ за ключем не дає права викладати його публічно. Локально файли лежать у `code/data/processed/` і перелічені в `.gitignore`.

## Повторний збір

Ключ кладуть одним рядком у `config/domria_api_key.txt`. Зразок імені файлу — `config/domria_api_key.example.txt`. Сам ключ у git не потрапляє.

```bash
python code/collect_kyiv_apartments.py
```

Скрипт не зберігає імена продавців, номери квартир, телефони й адреси електронної пошти з описів. Повторний запуск продовжує вже збережені картки.

## Карта

Файл `code/data/reference/osm_kyiv_elements.json` зібрано з OpenStreetMap. Дані OSM ліцензовано на умовах ODbL 1.0: https://www.openstreetmap.org/copyright

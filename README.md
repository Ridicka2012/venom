# HVAC CAD MVP — Проектирование систем вентиляции

Настольная инженерная CAD-система на **Python 3.12 + PySide6 (Qt)** для проектирования и аэродинамического расчёта приточно-вытяжной вентиляции круглого сечения по нормам **СП 60.13330.2020**, **ГОСТ Р 21.101-2020**, **ГОСТ 21.110-2013** и каталогу **«Арктос»** (Ø100…Ø1250 мм).

---

## Скачать готовую программу одним файлом (Windows)

Готовая переносимая сборка со встроенным Python и всеми библиотеками (ничего устанавливать не нужно) публикуется **одним файлом `HVAC_CAD_MVP.zip`** в разделе **Releases**:

- **Прямая ссылка на скачивание актуальной версии (1 файл):**
  [`https://github.com/Ridicka2012/venom/releases/latest/download/HVAC_CAD_MVP.zip`](https://github.com/Ridicka2012/venom/releases/latest/download/HVAC_CAD_MVP.zip)
- Страница всех сборок: [`Releases`](https://github.com/Ridicka2012/venom/releases)

### Как запустить на Windows
1. Скачайте файл `HVAC_CAD_MVP.zip` по ссылке выше.
2. Полностью распакуйте архив в любую отдельную папку («Извлечь всё...»).
3. Запустите **`HVAC_CAD_MVP.vbs`** (тихий запуск без чёрного окна консоли) или **`HVAC_CAD_MVP.bat`**.
   Для отладки предусмотрен **`HVAC_CAD_MVP_console.bat`**.

---

## Структура репозитория

```text
.
├── app/
│   ├── assets/                 # Шрифты (DejaVuSans) и иконки приложения
│   └── src/hvac_cad/           # Исходный код программы
│       ├── calc/               # Воздухообмен, аэродинамика (СП 60.13330 / Идельчик), подбор вентиляторов
│       ├── db/                 # SQLite-схемы и репозитории (catalog.db и файлы проектов *.hvac.sqlite)
│       ├── domain/             # Доменные модели, перечисления и таблицы каталога «Арктос»
│       ├── export/             # Векторный PDF, PNG, Excel (.xlsx), DXF и спецификация по ГОСТ
│       └── gui/                # Интерфейс PySide6: сцена плана, умная трассировка, панели и диалоги
├── scripts/
│   └── build_portable_zip.py   # Сборка единого архива dist/HVAC_CAD_MVP.zip (с runtime) и загрузка в Releases
├── tests/
│   └── test_smoke.py           # Автотесты расчётов, БД, экспорта и запуска GUI
├── .github/workflows/
│   └── release.yml             # Автопроверка и публикация HVAC_CAD_MVP.zip через GitHub Actions
├── HVAC_CAD_MVP.bat            # Скрипт запуска на Windows
├── HVAC_CAD_MVP_console.bat    # Скрипт запуска с консолью
├── HVAC_CAD_MVP.vbs            # Запуск без консольного окна
├── pyproject.toml              # Метаданные пакета и настройки pytest
└── requirements.txt            # Python-зависимости
```

---

## Локальная разработка и пересборка архива

Запуск автотестов:
```bash
pip install -r requirements.txt pytest
QT_QPA_PLATFORM=offscreen pytest -v
```

Сборка единого портативного архива `dist/HVAC_CAD_MVP.zip` (со встроенным `runtime` для Windows):
```bash
python scripts/build_portable_zip.py
```

Сборка и обновление единого файла в GitHub Releases:
```bash
python scripts/build_portable_zip.py --upload-release
```

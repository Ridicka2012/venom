"""Initial catalog seeding with Arktos round ducts, fittings, terminals, fans and silencers."""
from __future__ import annotations
import sqlite3
from hvac_cad.config import DEFAULT_STEEL_ROUGHNESS_MM, STANDARD_ROUND_DIAMETERS_MM
from hvac_cad.db.connection import transaction
from hvac_cad.domain.arktos_data import (
    REDUCER_LENGTH_MM,
    TEE_DIMENSIONS_MM,
    steel_thickness_mm,
)
# Диаметры и длины типовых трубчатых шумоглушителей
SILENCER_DIAMETERS_MM: tuple[int, ...] = (125, 160, 200, 250, 315, 400)
# (длина, мм; КМС; затухание, дБ) — ориентировочные значения, правятся в редакторе базы
SILENCER_LENGTH_SPECS: tuple[tuple[int, float, float], ...] = (
    (600, 0.35, 6.0),
    (900, 0.45, 9.0),
    (1200, 0.55, 12.0),
)
OLD_MAKER_NAME = "Урал-Вент (ГОСТ)"
ARKTOS_MAKER_NAME = "Арктос"
ARKTOS_CHECK_DIAMETER_MM = 1250  # если такого воздуховода нет, каталог ещё старый

# Стандартные отводы Арктос: (kind, угол°, базовый КМС ζ при R/D=1.0)
ARKTOS_ELBOW_SPECS: tuple[tuple[str, int, float], ...] = (
    ("elbow_90", 90, 0.24),
    ("elbow_60", 60, 0.19),
    ("elbow_45", 45, 0.15),
    ("elbow_30", 30, 0.11),
    ("elbow_15", 15, 0.06),
)

# Стандартные приточные и вытяжные решётки с адаптером под круглый воздуховод:
# (model_name, mounting_type, diam_mm, min_flow, max_flow, face_area_m2, zeta, noise_dba, maker_name)
STANDARD_GRILLE_SPECS: tuple[tuple[str, str, int, float, float, float, float, float, str], ...] = (
    # Приточные однорядные регулируемые решётки Арктос
    ("Решётка приточная АМН-К 100", "Стеновой / воздуховод", 100, 35.0, 130.0, 0.0065, 1.9, 23.0, "Арктос"),
    ("Решётка приточная АМН-К 125", "Стеновой / воздуховод", 125, 55.0, 200.0, 0.0098, 1.9, 24.0, "Арктос"),
    ("Решётка приточная АМН-К 160", "Стеновой / воздуховод", 160, 90.0, 360.0, 0.0155, 1.8, 26.0, "Арктос"),
    ("Решётка приточная АМН-К 200", "Стеновой / воздуховод", 200, 150.0, 560.0, 0.0245, 1.8, 28.0, "Арктос"),
    ("Решётка приточная АМН-К 250", "Стеновой / воздуховод", 250, 250.0, 900.0, 0.0380, 1.7, 30.0, "Арктос"),
    # Приточные двухрядные регулируемые решётки Арктос
    ("Решётка приточная двухрядная АДН-К 125", "Стеновой / воздуховод", 125, 60.0, 220.0, 0.0102, 2.0, 24.0, "Арктос"),
    ("Решётка приточная двухрядная АДН-К 160", "Стеновой / воздуховод", 160, 100.0, 380.0, 0.0160, 2.0, 26.0, "Арктос"),
    ("Решётка приточная двухрядная АДН-К 200", "Стеновой / воздуховод", 200, 160.0, 600.0, 0.0250, 2.0, 28.0, "Арктос"),
    ("Решётка приточная двухрядная АДН-К 250", "Стеновой / воздуховод", 250, 260.0, 950.0, 0.0390, 1.9, 30.0, "Арктос"),
    ("Решётка приточная двухрядная АДН-К 315", "Стеновой / воздуховод", 315, 400.0, 1450.0, 0.0620, 1.9, 32.0, "Арктос"),
    # Наружные воздухозаборные приточные решётки Арктос
    ("Решётка наружная приточная АРН-К 160", "Фасадный / наружный", 160, 80.0, 320.0, 0.0140, 2.6, 27.0, "Арктос"),
    ("Решётка наружная приточная АРН-К 200", "Фасадный / наружный", 200, 130.0, 500.0, 0.0220, 2.5, 29.0, "Арктос"),
    ("Решётка наружная приточная АРН-К 250", "Фасадный / наружный", 250, 210.0, 800.0, 0.0350, 2.5, 31.0, "Арктос"),
    ("Решётка наружная приточная АРН-К 315", "Фасадный / наружный", 315, 350.0, 1250.0, 0.0560, 2.4, 33.0, "Арктос"),
    # Вытяжные решётки Лиссант
    ("Решётка вытяжная АМР-К 100", "Стеновой / воздуховод", 100, 30.0, 120.0, 0.0060, 2.2, 23.0, "Лиссант"),
    ("Решётка вытяжная АМР-К 160", "Стеновой / воздуховод", 160, 85.0, 330.0, 0.0148, 2.1, 26.0, "Лиссант"),
    ("Решётка вытяжная АМР-К 200", "Стеновой / воздуховод", 200, 140.0, 520.0, 0.0235, 2.0, 28.0, "Лиссант"),
    ("Решётка вытяжная АМР-К 250", "Стеновой / воздуховод", 250, 230.0, 850.0, 0.0365, 2.0, 30.0, "Лиссант"),
    # Круглые вытяжные зонты (на конец воздуховода / местная вытяжка)
    ("Зонт вытяжной круглый ЗК-125", "Воздуховод / местный отсос", 125, 60.0, 260.0, 0.0123, 1.3, 24.0, "Арктос"),
    ("Зонт вытяжной круглый ЗК-160", "Воздуховод / местный отсос", 160, 100.0, 430.0, 0.0201, 1.3, 26.0, "Арктос"),
    ("Зонт вытяжной круглый ЗК-200", "Воздуховод / местный отсос", 200, 160.0, 680.0, 0.0314, 1.3, 28.0, "Арктос"),
    ("Зонт вытяжной круглый ЗК-250", "Воздуховод / местный отсос", 250, 260.0, 1080.0, 0.0491, 1.3, 30.0, "Арктос"),
    ("Зонт вытяжной круглый ЗК-315", "Воздуховод / местный отсос", 315, 420.0, 1750.0, 0.0779, 1.3, 32.0, "Арктос"),
)

# Центробежные радиальные («улитки») вентиляторы для вытяжных систем:
# (model_name, conn_diam_mm, min_flow, max_flow, nom_flow, min_dp, max_dp, nom_dp, power_w, voltage_v, noise_dba, weight_kg, maker)
STANDARD_RADIAL_FAN_SPECS: tuple[tuple[str, int, float, float, float, float, float, float, float, int, float, float, str], ...] = (
    ("ВР 80-75-2.0 (улитка 0,37 кВт)", 200, 350.0, 1450.0, 950.0, 140.0, 540.0, 340.0, 370.0, 380, 56.0, 19.0, "NED"),
    ("ВР 80-75-2.5 (улитка 0,55 кВт)", 250, 600.0, 2200.0, 1500.0, 160.0, 680.0, 420.0, 550.0, 380, 59.0, 24.0, "NED"),
    ("ВЦ 14-46-2.5 (улитка 1,1 кВт)", 250, 850.0, 2900.0, 1950.0, 320.0, 1150.0, 760.0, 1100.0, 380, 65.0, 31.0, "NED"),
    ("ВЦ 14-46-3.15 (улитка 1,5 кВт)", 315, 1300.0, 4200.0, 2800.0, 380.0, 1350.0, 880.0, 1500.0, 380, 68.0, 42.0, "NED"),
    ("ВР 80-75-5.0 (улитка 2,2 кВт)", 500, 2800.0, 9200.0, 6200.0, 260.0, 1180.0, 760.0, 2200.0, 380, 70.0, 68.0, "NED"),
)


def seed_catalog_if_empty(conn: sqlite3.Connection) -> bool:
    """Populate catalog.db with baseline HVAC data where tables are empty.
    Returns True if anything was seeded, False if all data already existed.
    """
    seeded = False
    existing = conn.execute("SELECT COUNT(*) FROM manufacturers").fetchone()[0]
    if existing == 0:
        _seed_base_catalog(conn)
        seeded = True
    if _seed_silencers_if_empty(conn):
        seeded = True
    if _upgrade_to_arktos_if_needed(conn):
        seeded = True
    if _seed_missing_elbows(conn):
        seeded = True
    if _seed_missing_grilles(conn):
        seeded = True
    if _seed_missing_radial_fans(conn):
        seeded = True
    return seeded


def _seed_missing_radial_fans(conn: sqlite3.Connection) -> bool:
    """Дозаполнить линейку центробежных радиальных вентиляторов («улиток») в catalog.db."""
    existing_names = {
        str(r[0]).lower().replace("ё", "е")
        for r in conn.execute("SELECT model_name FROM fan_catalog").fetchall()
    }
    missing = [
        spec
        for spec in STANDARD_RADIAL_FAN_SPECS
        if spec[0].lower().replace("ё", "е") not in existing_names
    ]
    if not missing:
        return False
    with transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO manufacturers (name, country, website) VALUES (?, ?, ?)",
            ("NED", "Россия", "https://ned.ru"),
        )
        maker_ids = {
            str(r[1]): int(r[0])
            for r in conn.execute("SELECT id, name FROM manufacturers").fetchall()
        }
        conn.executemany(
            """
            INSERT INTO fan_catalog
                (model_name, fan_type, connection_diameter_mm, min_flow_m3h, max_flow_m3h, nominal_flow_m3h,
                 min_pressure_pa, max_pressure_pa, nominal_pressure_pa, power_w, voltage_v, noise_dba,
                 weight_kg, manufacturer_id)
            VALUES (?, 'radial', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    model_name,
                    diam,
                    min_q,
                    max_q,
                    nom_q,
                    min_dp,
                    max_dp,
                    nom_dp,
                    pwr,
                    volt,
                    noise,
                    wt,
                    maker_ids[maker],
                )
                for (
                    model_name,
                    diam,
                    min_q,
                    max_q,
                    nom_q,
                    min_dp,
                    max_dp,
                    nom_dp,
                    pwr,
                    volt,
                    noise,
                    wt,
                    maker,
                ) in missing
            ],
        )
    return True


def _seed_missing_grilles(conn: sqlite3.Connection) -> bool:
    """Дозаполнить приточные и вытяжные решётки в существующем catalog.db."""
    existing_names = {
        str(r[0]).lower().replace("ё", "е")
        for r in conn.execute("SELECT model_name FROM terminal_catalog").fetchall()
    }
    missing = [
        spec
        for spec in STANDARD_GRILLE_SPECS
        if spec[0].lower().replace("ё", "е") not in existing_names
    ]
    if not missing:
        return False
    with transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO manufacturers (name, country, website) VALUES (?, ?, ?)",
            ("Арктос", "Россия", "https://arktika.ru"),
        )
        conn.execute(
            "INSERT OR IGNORE INTO manufacturers (name, country, website) VALUES (?, ?, ?)",
            ("Лиссант", "Россия", "https://lissant.ru"),
        )
        maker_ids = {
            str(r[1]): int(r[0])
            for r in conn.execute("SELECT id, name FROM manufacturers").fetchall()
        }
        conn.executemany(
            """
            INSERT INTO terminal_catalog
                (kind, model_name, mounting_type, connection_diameter_mm, min_flow_m3h, max_flow_m3h,
                 face_area_m2, default_zeta, noise_dba_nom, manufacturer_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "grille",
                    model_name,
                    mounting,
                    diam,
                    min_f,
                    max_f,
                    area,
                    zeta,
                    noise,
                    maker_ids[maker],
                )
                for model_name, mounting, diam, min_f, max_f, area, zeta, noise, maker in missing
            ],
        )
    return True


def _seed_missing_elbows(conn: sqlite3.Connection) -> bool:
    """Дозаполнить отсутствующие отводы 15°, 30°, 45°, 60°, 90° в существующем catalog.db."""
    existing_pairs = {
        (str(r[0]), int(r[1]))
        for r in conn.execute(
            "SELECT kind, diameter_mm FROM fitting_catalog WHERE kind LIKE 'elbow_%'"
        ).fetchall()
    }
    needed: list[tuple[str, int, float, int]] = []
    for kind, angle, zeta in ARKTOS_ELBOW_SPECS:
        for diam in STANDARD_ROUND_DIAMETERS_MM:
            if (kind, diam) not in existing_pairs:
                needed.append((kind, angle, zeta, diam))
    if not needed:
        return False
    with transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO manufacturers (name, country, website) VALUES (?, ?, ?)",
            (ARKTOS_MAKER_NAME, "Россия", "https://arktika.ru"),
        )
        arktos_id = conn.execute(
            "SELECT id FROM manufacturers WHERE name = ?", (ARKTOS_MAKER_NAME,)
        ).fetchone()[0]
        conn.executemany(
            """
            INSERT INTO fitting_catalog
                (kind, name, diameter_mm, diameter2_mm, angle_deg, radius_ratio, default_zeta, manufacturer_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (kind, f"Отвод {angle}° Ø{diam}", diam, None, float(angle), 1.0, zeta, arktos_id)
                for kind, angle, zeta, diam in needed
            ],
        )
    return True
def _upgrade_to_arktos_if_needed(conn: sqlite3.Connection) -> bool:
    """Заменить старые воздуховоды и фасонные части (Урал-Вент) на каталог Арктос."""
    try:
        has_new = conn.execute(
            "SELECT COUNT(*) FROM duct_catalog WHERE diameter_mm = ?",
            (ARKTOS_CHECK_DIAMETER_MM,),
        ).fetchone()[0]
        if has_new:
            return False
        with transaction(conn):
            conn.execute(
                "INSERT OR IGNORE INTO manufacturers (name, country, website) VALUES (?, ?, ?)",
                (ARKTOS_MAKER_NAME, "Россия", "https://arktika.ru"),
            )
            arktos_id = conn.execute(
                "SELECT id FROM manufacturers WHERE name = ?", (ARKTOS_MAKER_NAME,)
            ).fetchone()[0]
            old_row = conn.execute(
                "SELECT id FROM manufacturers WHERE name = ?", (OLD_MAKER_NAME,)
            ).fetchone()
            if old_row is not None:
                old_id = old_row[0]
                conn.execute("DELETE FROM duct_catalog WHERE manufacturer_id = ?", (old_id,))
                conn.execute("DELETE FROM fitting_catalog WHERE manufacturer_id = ?", (old_id,))
            _insert_arktos_round_catalog(conn, arktos_id)
        return True
    except sqlite3.IntegrityError:
        return False
def _insert_arktos_round_catalog(conn: sqlite3.Connection, maker_id: int) -> None:
    """Воздуховоды и фасонные части по каталогу Арктос (вызывать внутри транзакции)."""
    existing_diameters = {
        int(row[0]) for row in conn.execute("SELECT diameter_mm FROM duct_catalog").fetchall()
    }
    duct_rows = []
    for diam in STANDARD_ROUND_DIAMETERS_MM:
        if diam in existing_diameters:
            continue
        duct_rows.append((
            diam,
            steel_thickness_mm(diam),
            DEFAULT_STEEL_ROUGHNESS_MM,
            "Оцинкованная сталь",
            "Каталог Арктос (КВ)",
            maker_id,
        ))
    conn.executemany(
        """
        INSERT INTO duct_catalog
            (diameter_mm, wall_thickness_mm, roughness_mm, material, standard, manufacturer_id)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        duct_rows,
    )
    existing_elbows = {
        (str(r[0]), int(r[1]))
        for r in conn.execute(
            "SELECT kind, diameter_mm FROM fitting_catalog WHERE kind LIKE 'elbow_%'"
        ).fetchall()
    }
    fitting_rows = []
    # Отводы 90°, 60°, 45°, 30°, 15°
    for diam in STANDARD_ROUND_DIAMETERS_MM:
        for kind, angle, zeta in ARKTOS_ELBOW_SPECS:
            if (kind, diam) in existing_elbows:
                continue
            fitting_rows.append((
                kind, f"Отвод {angle}° Ø{diam}", diam, None, float(angle), 1.0, zeta, maker_id,
            ))
    # Тройники: все пары диаметров из каталога
    for (d_main, d_branch) in sorted(TEE_DIMENSIONS_MM):
        if d_main == d_branch:
            fitting_rows.append((
                "tee", f"Тройник прямой Ø{d_main}/{d_branch}",
                d_main, d_branch, 90.0, 1.0, 0.65, maker_id,
            ))
        else:
            fitting_rows.append((
                "tee", f"Тройник переходный Ø{d_main}/{d_branch}",
                d_main, d_branch, 90.0, 1.0, 0.55, maker_id,
            ))
    # Переходы: все пары диаметров из каталога
    for (d_big, d_small) in sorted(REDUCER_LENGTH_MM):
        fitting_rows.append((
            "reducer", f"Переход концентрический Ø{d_big}→Ø{d_small}",
            d_big, d_small, 0.0, 1.0, 0.12, maker_id,
        ))
    conn.executemany(
        """
        INSERT INTO fitting_catalog
            (kind, name, diameter_mm, diameter2_mm, angle_deg, radius_ratio, default_zeta, manufacturer_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        fitting_rows,
    )
def _seed_silencers_if_empty(conn: sqlite3.Connection) -> bool:
    """Add baseline round silencers (works for already existing catalog.db too)."""
    count = conn.execute("SELECT COUNT(*) FROM silencer_catalog").fetchone()[0]
    if count > 0:
        return False
    maker_name = OLD_MAKER_NAME
    with transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO manufacturers (name, country, website) VALUES (?, ?, ?)",
            (maker_name, "Россия", "https://example.local/gost"),
        )
        maker_id = conn.execute(
            "SELECT id FROM manufacturers WHERE name = ?", (maker_name,)
        ).fetchone()[0]
        rows = []
        for diam in SILENCER_DIAMETERS_MM:
            for length_mm, zeta, att_db in SILENCER_LENGTH_SPECS:
                rows.append((
                    f"Шумоглушитель трубчатый ШТК-{diam}/{length_mm}",
                    diam,
                    length_mm,
                    zeta,
                    att_db,
                    maker_id,
                ))
        conn.executemany(
            """
            INSERT INTO silencer_catalog
                (model_name, connection_diameter_mm, length_mm, default_zeta,
                 attenuation_db, manufacturer_id)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    return True
def _seed_base_catalog(conn: sqlite3.Connection) -> None:
    with transaction(conn):
        # 1. Manufacturers
        manufacturers = [
            ("Урал-Вент (ГОСТ)", "Россия", "https://example.local/gost"),
            ("Арктос", "Россия", "https://arktika.ru"),
            ("Лиссант", "Россия", "https://lissant.ru"),
            ("Systemair", "Швеция", "https://systemair.com"),
            ("Вентс (Vents)", "Украина / ЕС", "https://vents.ua"),
            ("NED", "Россия", "https://ned.ru"),
        ]
        conn.executemany(
            "INSERT INTO manufacturers (name, country, website) VALUES (?, ?, ?)",
            manufacturers,
        )
        m_map = {
            row["name"]: row["id"]
            for row in conn.execute("SELECT id, name FROM manufacturers").fetchall()
        }
        # 2-3. Воздуховоды, отводы, тройники и переходы по каталогу Арктос
        _insert_arktos_round_catalog(conn, m_map["Арктос"])
        # 4. Terminals (diffusers, grilles, valves)
        terminal_rows = [
            ("diffuser", "Анемостат АПН-100", "Потолочный", 100, 30, 120, 0.0055, 2.8, 24.0, m_map["Арктос"]),
            ("diffuser", "Анемостат АПН-125", "Потолочный", 125, 50, 180, 0.0085, 2.6, 25.0, m_map["Арктос"]),
            ("diffuser", "Анемостат АПН-160", "Потолочный", 160, 80, 320, 0.0140, 2.4, 27.0, m_map["Арктос"]),
            ("diffuser", "Анемостат АПН-200", "Потолочный", 200, 140, 500, 0.0220, 2.3, 29.0, m_map["Арктос"]),
            ("diffuser", "Диффузор круглоканальный ДПУ-К 250", "Потолочный", 250, 220, 800, 0.0350, 2.2, 31.0, m_map["Арктос"]),
            ("grille", "Решетка АМН-К 160 (круглая врезка)", "Стеновой / воздуховод", 160, 90, 360, 0.0155, 2.1, 26.0, m_map["Арктос"]),
            ("grille", "Решетка АМН-К 200 (круглая врезка)", "Стеновой / воздуховод", 200, 150, 560, 0.0245, 2.0, 28.0, m_map["Арктос"]),
            ("grille", "Решетка АМН-К 250 (круглая врезка)", "Стеновой / воздуховод", 250, 250, 900, 0.0380, 2.0, 30.0, m_map["Арктос"]),
            ("grille", "Решетка вытяжная АМР-К 125", "Стеновой", 125, 45, 190, 0.0092, 2.2, 24.0, m_map["Лиссант"]),
            ("valve", "Клапан ирисовый регулирующий КИР-160", "Канальный", 160, 50, 450, 0.0201, 1.5, 25.0, m_map["NED"]),
            ("valve", "Клапан ирисовый регулирующий КИР-200", "Канальный", 200, 100, 750, 0.0314, 1.5, 27.0, m_map["NED"]),
        ]
        conn.executemany(
            """
            INSERT INTO terminal_catalog
                (kind, model_name, mounting_type, connection_diameter_mm, min_flow_m3h, max_flow_m3h,
                 face_area_m2, default_zeta, noise_dba_nom, manufacturer_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            terminal_rows,
        )
        # 5. Fans (round duct & radial fans across realistic operating envelopes)
        fan_rows = [
            ("K 100 M", "duct_round", 100, 50, 260, 180, 40, 310, 180, 32, 230, 38.0, 2.1, m_map["Systemair"]),
            ("K 125 M", "duct_round", 125, 80, 350, 250, 50, 330, 200, 34, 230, 39.0, 2.3, m_map["Systemair"]),
            ("K 160 XL", "duct_round", 160, 150, 720, 500, 60, 450, 260, 96, 230, 44.0, 3.3, m_map["Systemair"]),
            ("K 200 XL", "duct_round", 200, 250, 1020, 750, 80, 520, 320, 145, 230, 47.0, 4.1, m_map["Systemair"]),
            ("K 250 L", "duct_round", 250, 350, 1300, 950, 80, 560, 340, 175, 230, 49.0, 4.8, m_map["Systemair"]),
            ("K 315 L", "duct_round", 315, 500, 1850, 1350, 100, 660, 410, 285, 230, 52.0, 6.2, m_map["Systemair"]),
            ("ВКП-К 160", "duct_round", 160, 120, 650, 440, 50, 390, 230, 82, 230, 43.0, 3.2, m_map["Лиссант"]),
            ("ВКП-К 200", "duct_round", 200, 200, 920, 680, 60, 460, 280, 130, 230, 46.0, 4.0, m_map["Лиссант"]),
            ("ВКП-К 250", "duct_round", 250, 300, 1200, 880, 70, 520, 310, 165, 230, 48.0, 4.9, m_map["Лиссант"]),
            ("ВКМ 315", "duct_round", 315, 450, 1700, 1250, 90, 620, 380, 260, 230, 51.0, 6.0, m_map["Вентс (Vents)"]),
            ("ВКМ 355", "duct_round", 355, 800, 2850, 2100, 120, 720, 460, 480, 230, 56.0, 9.5, m_map["Вентс (Vents)"]),
            ("ВР 80-75-3.15", "radial", 315, 900, 3600, 2500, 180, 880, 540, 750, 380, 62.0, 32.0, m_map["NED"]),
            ("ВР 80-75-4.0", "radial", 400, 1500, 5800, 4200, 220, 1050, 680, 1100, 380, 66.0, 48.0, m_map["NED"]),
        ]
        conn.executemany(
            """
            INSERT INTO fan_catalog
                (model_name, fan_type, connection_diameter_mm, min_flow_m3h, max_flow_m3h, nominal_flow_m3h,
                 min_pressure_pa, max_pressure_pa, nominal_pressure_pa, power_w, voltage_v, noise_dba,
                 weight_kg, manufacturer_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            fan_rows,
        )

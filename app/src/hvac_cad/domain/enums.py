"""Domain enumerations for HVAC CAD MVP."""
from __future__ import annotations
from enum import StrEnum
class SystemType(StrEnum):
    SUPPLY = "supply"    # Приточная система (П)
    EXHAUST = "exhaust"  # Вытяжная система (В)
class DuctRenderMode(StrEnum):
    SINGLE_LINE = "single_line"  # Однолинейная схема
    DOUBLE_LINE = "double_line"  # Двухлинейное отображение в масштабе


class DuctShape(StrEnum):
    ROUND = "round"  # Круглый воздуховод (ØD)
    RECT = "rect"    # Прямоугольный воздуховод (A × B)
class FittingKind(StrEnum):
    ELBOW_90 = "elbow_90"  # Отвод 90°
    ELBOW_60 = "elbow_60"  # Отвод 60°
    ELBOW_45 = "elbow_45"  # Отвод 45°
    ELBOW_30 = "elbow_30"  # Отвод 30°
    ELBOW_15 = "elbow_15"  # Отвод 15°
    TEE = "tee"            # Тройник
    REDUCER = "reducer"    # Переход концентрический
class TerminalKind(StrEnum):
    GRILLE = "grille"      # Вентиляционная решетка
    DIFFUSER = "diffuser"  # Диффузор / анемостат
    VALVE = "valve"        # Клапан / дроссель
class FanType(StrEnum):
    DUCT_ROUND = "duct_round"  # Канальный круглый
    RADIAL = "radial"          # Радиальный (улитка)
    ROOF = "roof"              # Крышный
class NodeType(StrEnum):
    FAN = "fan"            # Вентилятор / корень сети
    JUNCTION = "junction"  # Узел разветвления (тройник)
    ELBOW = "elbow"        # Поворот (отвод)
    REDUCER = "reducer"    # Переход диаметра
    TERMINAL = "terminal"  # Воздухораспределитель (решетка / диффузор)
    OPEN_END = "open_end"  # Свободный конец / забор или выброс
    SILENCER = "silencer"  # Шумоглушитель на прямом участке
    COLLECTOR = "collector"        # Вытяжной коллектор (прямоугольный бокс)
    ERV = "erv"                    # ПВУ (приточно-вытяжная установка с рекуперацией)
    SUPPLY_UNIT = "supply_unit"    # Приточная установка
    CROSS = "cross"                # Крестовина (четыре трубы)
    DAMPER = "damper"              # Дроссель-клапан на прямом участке
    UMBRELLA = "umbrella"          # Зонт вентиляционный (прямоугольный значок)
    RADIAL_FAN = "radial_fan"      # Центробежный радиальный вытяжной вентилятор (улитка)


class DischargeCapType(StrEnum):
    """Оформление оголовка вертикального выбросного стояка «улитки»."""

    CAP_UMBRELLA = "umbrella"   # Зонт крышный вытяжной (ЗК), ζ ≈ 1.3
    DEFLECTOR = "deflector"     # Дефлектор вентиляционный (ДФ), ζ ≈ 0.6
    TORCH = "torch"             # Факельный выброс вверх (открытый), ζ ≈ 1.0
    ELBOW_OUT = "elbow_out"     # Отвод 90° наружу с защитной сеткой, ζ ≈ 1.45


# Узлы, которые рисуются прямоугольным боксом (трубы подходят к краю бокса)
BOX_NODE_TYPES = frozenset(
    {NodeType.COLLECTOR, NodeType.ERV, NodeType.SUPPLY_UNIT, NodeType.UMBRELLA, NodeType.RADIAL_FAN}
)
# Узлы-установки (с потерей давления и нагревателем)
UNIT_NODE_TYPES = frozenset({NodeType.ERV, NodeType.SUPPLY_UNIT})
# Боксы с именованными патрубками подключения (box_ports)
PORTED_BOX_TYPES = frozenset({NodeType.ERV, NodeType.SUPPLY_UNIT, NodeType.RADIAL_FAN})
class ReducerType(StrEnum):
    """Тип перехода по каталогу Арктос."""
    CENTRAL = "central"  # Тип 1: центральный (концентрический)
    SIDE = "side"        # Тип 2: односторонний (одна стенка прямая)
class ReducerFlatSide(StrEnum):
    """У одностороннего перехода: с какой стороны прямая стенка (по ходу потока от большого Ø к малому)."""
    LEFT = "left"
    RIGHT = "right"
class HeaterType(StrEnum):
    WATER = "water"        # Водяной нагреватель
    ELECTRIC = "electric"  # Электрический нагреватель
class UnitPort(StrEnum):
    """Патрубок установки, к которому подключена труба."""
    SUPPLY = "supply"        # Приток (в сторону помещений)
    EXHAUST = "exhaust"      # Вытяжка (из помещений)
    INTAKE = "intake"        # Забор наружного воздуха (открытый)
    DISCHARGE = "discharge"  # Выброс (открытый)
class AirCalcMethod(StrEnum):
    BY_EXCHANGE_RATE = "by_rate"            # По кратности воздухообмена
    BY_OCCUPANTS = "by_people"              # По норме на 1 человека
    MAX_OF_RATE_AND_PEOPLE = "max_rate_people"  # По нормам СП (макс. из кратности, людей, площади и мин. вытяжки)
    MANUAL = "manual"                       # Ручной ввод


class RoomType(StrEnum):
    """Типы помещений по СП 60.13330.2020, СП 54.13330.2022 и СП 118.13330.2022."""

    BEDROOM = "bedroom"                      # Спальня / детская
    LIVING_ROOM = "living_room"              # Гостиная / жилая комната
    KITCHEN_ELECTRIC = "kitchen_electric"    # Кухня с электроплитой
    KITCHEN_GAS = "kitchen_gas"              # Кухня с газовой плитой
    BATHROOM = "bathroom"                    # Ванная / туалет (раздельный)
    COMBINED_BATHROOM = "combined_bathroom"  # Санузел совмещённый / душевая
    CORRIDOR_STORAGE = "corridor_storage"    # Коридор / гардеробная / кладовая
    OFFICE = "office"                        # Офис / рабочий кабинет
    MEETING_CLASSROOM = "meeting_classroom"  # Переговорная / учебный класс
    RETAIL_CAFE = "retail_cafe"              # Торговый зал / зал кафе
    PRODUCTION = "production"                # Производственное помещение / цех
    PRODUCTION_HOT = "production_hot"        # Горячий цех / мастерская с вредностями
    WAREHOUSE = "warehouse"                  # Складское / техническое помещение
    CUSTOM = "custom"                        # Прочее помещение (свои параметры)
class SheetFormat(StrEnum):
    A3 = "A3"  # 420 x 297 мм (альбомная)
    A2 = "A2"  # 594 x 420 мм (альбомная)
    A1 = "A1"  # 841 x 594 мм (альбомная)

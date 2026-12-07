"""按本团同档同类旧单等权估算每张待修单的物料需求与可修件数。

「等权」即对同一损坏档、同一加急类别的历史维修单取算术平均单耗，
每张待修单都套用该平均单耗；库存能凑齐几套，就估能修几张。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from fractions import Fraction


@dataclass(frozen=True)
class MaterialLine:
    """一张维修单对某种布料的用量。"""

    material: str
    quantity: int

    def __post_init__(self) -> None:
        if not isinstance(self.material, str) or not self.material:
            raise ValueError("物料名称不能为空。")
        if not isinstance(self.quantity, int) or self.quantity <= 0:
            raise ValueError("物料用量必须为正整数。")


@dataclass(frozen=True)
class HistoricalOrder:
    """同档同类的旧单，记录实际耗用的物料。"""

    order_id: str
    damage_grade: str
    urgent: bool
    materials: tuple[MaterialLine, ...]

    def __post_init__(self) -> None:
        if not self.order_id:
            raise ValueError("旧单编号不能为空。")
        if not self.damage_grade:
            raise ValueError("损坏档不能为空。")
        if not self.materials:
            raise ValueError("旧单至少要耗用一种物料。")
        names = [line.material for line in self.materials]
        if len(names) != len(set(names)):
            raise ValueError("同一张旧单里同一物料只能出现一次。")


@dataclass(frozen=True)
class RepairOrder:
    """本次出巡登记的待修单。"""

    order_id: str
    damage_grade: str
    urgent: bool


@dataclass(frozen=True)
class AverageRecipe:
    """同档同类旧单的等权平均单耗（精确分数，避免浮点误差）。"""

    damage_grade: str
    urgent: bool
    sample_size: int
    average_need: dict[str, Fraction] = field(default_factory=dict)


def _group_key(damage_grade: str, urgent: bool) -> tuple[str, bool]:
    return damage_grade, urgent


def build_recipes(history: list[HistoricalOrder]) -> dict[tuple[str, bool], AverageRecipe]:
    """把旧单按（损坏档、加急类）分组，等权求每种物料的平均单耗。"""

    grouped: dict[tuple[str, bool], list[HistoricalOrder]] = defaultdict(list)
    for old_order in history:
        grouped[_group_key(old_order.damage_grade, old_order.urgent)].append(old_order)

    recipes: dict[tuple[str, bool], AverageRecipe] = {}
    for key, old_orders in grouped.items():
        totals: dict[str, Fraction] = defaultdict(lambda: Fraction(0))
        for old_order in old_orders:
            for line in old_order.materials:
                totals[line.material] += Fraction(line.quantity)
        sample_size = len(old_orders)
        recipes[key] = AverageRecipe(
            damage_grade=key[0],
            urgent=key[1],
            sample_size=sample_size,
            average_need={material: total / sample_size for material, total in totals.items()},
        )
    return recipes


def order_material_need(
    order: RepairOrder, recipes: dict[tuple[str, bool], AverageRecipe]
) -> dict[str, Fraction]:
    """查一张待修单所属档类的等权平均单耗。没有旧单可参照则无法估料。"""

    recipe = recipes.get(_group_key(order.damage_grade, order.urgent))
    if recipe is None:
        raise ValueError(
            f"待修单 {order.order_id} 的档类 "
            f"({order.damage_grade}, {'加急' if order.urgent else '普通'}) 没有同档同类旧单可估。"
        )
    return dict(recipe.average_need)


def estimate_capacity(
    stock: dict[str, int],
    order: RepairOrder,
    recipes: dict[tuple[str, bool], AverageRecipe],
) -> int:
    """估当前库存能修该档类几张单：每种物料 ``库存 // 平均单耗`` 取最小。

    平均单耗是分数，结果向下取整；任一物料凑不齐一件即返回 0。
    """

    need = order_material_need(order, recipes)
    capacity: int | None = None
    for material, average_quantity in need.items():
        available = stock.get(material, 0)
        if available <= 0:
            return 0
        # floor(available / average_quantity)，用分数精确计算。
        fits = available // average_quantity
        capacity = fits if capacity is None else min(capacity, fits)
    return int(capacity or 0)

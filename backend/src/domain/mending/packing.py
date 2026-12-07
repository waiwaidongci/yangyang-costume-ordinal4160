"""限重料袋打包：逐单试装、料齐才算，按包签做帕累托改进。

包签两项：总件数（装入的维修单数）与加急件数。案台先尽量多修，
同时担心加急缺料误场，因此换包规则是：

* 加急件数变少 -> 不换（亏了加急这一头）；
* 加急件数相同、总件数也相同 -> 不换（没有改善）；
* 加急件数不降且总件数更多 -> 换（多顾总件数一头，不亏加急一头）。
"""

from __future__ import annotations

from dataclasses import dataclass

from src.domain.mending.estimation import (
    AverageRecipe,
    RepairOrder,
    order_material_need,
)

# 待修单不超过该数时做精确子集搜索，保证拿到帕累托最优包；超过则退回贪心。
# 2^16 子集在毫秒级可完成；更大规模的组合爆炸交给加急优先的贪心。
EXHAUSTIVE_LIMIT = 16


@dataclass(frozen=True)
class MaterialStock:
    """料柜中一种物料的库存数量与单位重量。"""

    quantity: int
    unit_weight: int

    def __post_init__(self) -> None:
        if self.quantity < 0:
            raise ValueError("库存数量不能为负。")
        if self.unit_weight <= 0:
            raise ValueError("单位重量必须为正整数。")


@dataclass(frozen=True)
class Bag:
    """一包补衣料及其包签。"""

    orders: tuple[RepairOrder, ...]
    consumed: dict[str, int]
    total_weight: int

    @property
    def total_count(self) -> int:
        return len(self.orders)

    @property
    def urgent_count(self) -> int:
        return sum(1 for order in self.orders if order.urgent)

    @property
    def label(self) -> dict[str, int]:
        """包签：总件数与加急件数。"""

        return {"total_count": self.total_count, "urgent_count": self.urgent_count}


def _remaining_stock(stock: dict[str, MaterialStock], consumed: dict[str, int]) -> dict[str, int]:
    return {
        material: item.quantity - consumed.get(material, 0)
        for material, item in stock.items()
    }


def _can_fit(
    order: RepairOrder,
    consumed: dict[str, int],
    stock: dict[str, MaterialStock],
    recipes: dict[tuple[str, bool], AverageRecipe],
    weight_left: int,
) -> bool:
    """逐单核验：该单所有物料按等权单耗扣减后仍料齐，且不超限重。"""

    need = order_material_need(order, recipes)
    added_weight = 0
    for material, average_quantity in need.items():
        item = stock.get(material)
        if item is None:
            return False
        # 平均单耗为分数；逐单试装按「单张保守用量向上取整」处理，保证料齐判定不留欠料。
        take = (
            average_quantity.numerator + average_quantity.denominator - 1
        ) // average_quantity.denominator  # ceil(average_quantity)
        if item.quantity - consumed.get(material, 0) < take:
            return False
        added_weight += take * item.unit_weight
    return added_weight <= weight_left


def _apply(
    order: RepairOrder,
    consumed: dict[str, int],
    stock: dict[str, MaterialStock],
    recipes: dict[tuple[str, bool], AverageRecipe],
) -> int:
    """把一张单装入，返回新增重量。调用前须先通过 _can_fit。"""

    need = order_material_need(order, recipes)
    added_weight = 0
    for material, average_quantity in need.items():
        take = (
            average_quantity.numerator + average_quantity.denominator - 1
        ) // average_quantity.denominator  # ceil(average_quantity)
        consumed[material] = consumed.get(material, 0) + take
        added_weight += take * stock[material].unit_weight
    return added_weight


def _is_better(candidate: tuple[int, int], current: tuple[int, int]) -> bool:
    """帕累托改进：加序数不降且总件数更多才换。

    比较键为 (加急件数, 总件数)。候选在加急上严格更优，或加急持平而总数更多，
    都满足「多顾一头又不亏另一头」。
    """

    candidate_urgent, candidate_total = candidate
    current_urgent, current_total = current
    if candidate_urgent < current_urgent:
        return False
    if candidate_urgent > current_urgent:
        return True
    return candidate_total > current_total


def _greedy_pack(
    orders: list[RepairOrder],
    stock: dict[str, MaterialStock],
    recipes: dict[tuple[str, bool], AverageRecipe],
    weight_limit: int,
) -> Bag:
    """加急优先、再按档类等权可修容量升序（越稀缺越先占料）逐单试装。"""

    def sort_key(order: RepairOrder) -> tuple[int, int, str]:
        remaining = _remaining_stock(stock, {})
        capacity = _capacity_of(order, remaining, recipes)
        # 加急排前（urgent=True -> 0），容量小的稀缺档类排前，最后按编号稳定排序。
        return (0 if order.urgent else 1, capacity, order.order_id)

    consumed: dict[str, int] = {}
    picked: list[RepairOrder] = []
    weight = 0
    for order in sorted(orders, key=sort_key):
        if _can_fit(order, consumed, stock, recipes, weight_limit - weight):
            weight += _apply(order, consumed, stock, recipes)
            picked.append(order)
    return _build_bag(picked, consumed, weight)


def _capacity_of(
    order: RepairOrder,
    remaining: dict[str, int],
    recipes: dict[tuple[str, bool], AverageRecipe],
) -> int:
    need = order_material_need(order, recipes)
    capacity: int | None = None
    for material, average_quantity in need.items():
        available = remaining.get(material, 0)
        fits = available // average_quantity
        capacity = fits if capacity is None else min(capacity, fits)
    return int(capacity or 0)


def _build_bag(picked: list[RepairOrder], consumed: dict[str, int], weight: int) -> Bag:
    return Bag(
        orders=tuple(picked),
        consumed=dict(consumed),
        total_weight=weight,
    )


def _exhaustive_pack(
    orders: list[RepairOrder],
    stock: dict[str, MaterialStock],
    recipes: dict[tuple[str, bool], AverageRecipe],
    weight_limit: int,
) -> Bag:
    """小规模精确搜索：枚举子集，按 (加急件数, 总件数) 取帕累托最优可行包。

    不能在首个可行尺寸提前收敛：更小的子集可能含更多加急单，
    按字典序 (加急, 总数) 反而更优，因此必须枚举全部子集。
    """

    best: Bag | None = None
    best_key = (-1, -1)
    for subset in range(1, 1 << len(orders)):
        indices = [i for i in range(len(orders)) if subset & (1 << i)]
        consumed: dict[str, int] = {}
        weight = 0
        feasible = True
        for index in indices:
            order = orders[index]
            if not _can_fit(order, consumed, stock, recipes, weight_limit - weight):
                feasible = False
                break
            weight += _apply(order, consumed, stock, recipes)
        if not feasible:
            continue
        candidate = _build_bag([orders[i] for i in indices], consumed, weight)
        key = (candidate.urgent_count, candidate.total_count)
        if best is None or _is_better(key, best_key):
            best, best_key = candidate, key
    if best is not None:
        return best
    return _build_bag([], {}, 0)


def pack_bag(
    orders: list[RepairOrder],
    stock: dict[str, MaterialStock],
    recipes: dict[tuple[str, bool], AverageRecipe],
    weight_limit: int,
) -> Bag:
    """为本团这趟出巡打一包料。

    :param orders: 本团本次各破损档的普通、加急待修单。
    :param stock: 可动用的共享料柜库存（含单位重量）。
    :param recipes: 同档同类旧单等权平均单耗。
    :param weight_limit: 每包限重。
    :return: 装入订单、实耗物料与总重量；无单可装时返回空包。
    """

    if weight_limit <= 0:
        raise ValueError("每包限重必须为正整数。")
    if not orders:
        return _build_bag([], {}, 0)

    missing = [
        order.order_id
        for order in orders
        if (order.damage_grade, order.urgent) not in recipes
    ]
    if missing:
        raise ValueError(f"以下待修单没有同档同类旧单可估：{', '.join(sorted(missing))}。")

    if len(orders) <= EXHAUSTIVE_LIMIT:
        return _exhaustive_pack(orders, stock, recipes, weight_limit)
    return _greedy_pack(orders, stock, recipes, weight_limit)

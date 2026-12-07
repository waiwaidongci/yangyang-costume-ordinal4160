"""等权估料与可修容量的单元测试。"""

import pytest

from src.domain.mending.estimation import (
    HistoricalOrder,
    MaterialLine,
    RepairOrder,
    build_recipes,
    estimate_capacity,
    order_material_need,
)


def line(material, quantity):
    return MaterialLine(material=material, quantity=quantity)


def history_basic():
    # 档 A 普通：旧单 1 用绸 2、棉 1；旧单 2 用绸 4、棉 3。
    # 等权平均单耗：绸 3、棉 2。
    return [
        HistoricalOrder("h1", "A", False, (line("silk", 2), line("cotton", 1))),
        HistoricalOrder("h2", "A", False, (line("silk", 4), line("cotton", 3))),
    ]


def test_recipes_are_equal_weight_averages():
    recipes = build_recipes(history_basic())
    recipe = recipes[("A", False)]
    assert recipe.sample_size == 2
    assert float(recipe.average_need["silk"]) == 3.0
    assert float(recipe.average_need["cotton"]) == 2.0


def test_estimate_capacity_floors_per_material_and_takes_minimum():
    recipes = build_recipes(history_basic())
    order = RepairOrder("o1", "A", False)
    # 绸 10 -> 10//3 = 3；棉 5 -> 5//2 = 2；取最小 = 2。
    stock = {"silk": 10, "cotton": 5}
    assert estimate_capacity(stock, order, recipes) == 2


def test_estimate_capacity_zero_when_one_material_missing():
    recipes = build_recipes(history_basic())
    order = RepairOrder("o1", "A", False)
    assert estimate_capacity({"silk": 100, "cotton": 0}, order, recipes) == 0
    assert estimate_capacity({"silk": 100}, order, recipes) == 0


def test_fractional_average_uses_exact_arithmetic():
    # 两张旧单绸耗 1 和 2，平均 1.5；库存 2 只能修 1 张（2//1.5=1）。
    history = [
        HistoricalOrder("h1", "B", True, (line("silk", 1),)),
        HistoricalOrder("h2", "B", True, (line("silk", 2),)),
    ]
    recipes = build_recipes(history)
    order = RepairOrder("u1", "B", True)
    assert estimate_capacity({"silk": 2}, order, recipes) == 1
    assert estimate_capacity({"silk": 3}, order, recipes) == 2


def test_missing_recipe_raises():
    recipes = build_recipes(history_basic())
    order = RepairOrder("x", "Z", True)
    with pytest.raises(ValueError):
        order_material_need(order, recipes)


def test_duplicate_material_in_history_rejected():
    with pytest.raises(ValueError):
        HistoricalOrder("h", "A", False, (line("silk", 1), line("silk", 2)))

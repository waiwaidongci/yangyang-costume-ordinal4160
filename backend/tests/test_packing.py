"""限重打包、逐单试装与帕累托换包规则的单元测试。"""

import pytest

from src.domain.mending.estimation import (
    HistoricalOrder,
    MaterialLine,
    RepairOrder,
    build_recipes,
)
from src.domain.mending.packing import EXHAUSTIVE_LIMIT, Bag, MaterialStock, pack_bag


def line(material, quantity):
    return MaterialLine(material=material, quantity=quantity)


def make_recipes():
    # 档 A 普通单耗：绸 2（单位重 1）。
    # 档 A 加急单耗：绸 2。
    # 档 B 普通单耗：棉 1（单位重 10）。
    history = [
        HistoricalOrder("ha-r", "A", False, (line("silk", 2),)),
        HistoricalOrder("ha-u", "A", True, (line("silk", 2),)),
        HistoricalOrder("hb-r", "B", False, (line("cotton", 1),)),
    ]
    return build_recipes(history)


def stock(silk=100, cotton=100):
    return {
        "silk": MaterialStock(quantity=silk, unit_weight=1),
        "cotton": MaterialStock(quantity=cotton, unit_weight=10),
    }


def orders(*specs):
    return [RepairOrder(oid, grade, urgent) for oid, grade, urgent in specs]


def test_pack_respects_weight_limit():
    recipes = make_recipes()
    pending = orders(
        ("r1", "A", False), ("r2", "A", False), ("r3", "A", False),
    )
    # 每张绸 2、单位重 1 -> 每张 2 重；限重 5 只能装 2 张。
    bag = pack_bag(pending, stock(), recipes, weight_limit=5)
    assert bag.total_count == 2
    assert bag.total_weight == 4
    assert bag.label == {"total_count": 2, "urgent_count": 0}


def test_pack_stops_when_material_runs_out():
    recipes = make_recipes()
    pending = orders(*[(f"r{i}", "A", False) for i in range(10)])
    # 只有绸 5，每张 2 -> ceil 后 2，最多装 2 张（耗 4），第 3 张料不齐。
    bag = pack_bag(pending, stock(silk=5, cotton=0), recipes, weight_limit=10_000)
    assert bag.total_count == 2
    assert bag.consumed == {"silk": 4}


def test_urgent_orders_preferred_and_label_counts_them():
    recipes = make_recipes()
    # 绸 4 只够两张；三普通一加急，加急必须进包。
    pending = orders(
        ("r1", "A", False), ("r2", "A", False),
        ("r3", "A", False), ("u1", "A", True),
    )
    bag = pack_bag(pending, stock(silk=4, cotton=0), recipes, weight_limit=10_000)
    assert bag.total_count == 2
    assert bag.urgent_count == 1
    assert any(order.order_id == "u1" for order in bag.orders)


def test_pareto_swap_keeps_urgent_when_trading_off():
    recipes = make_recipes()
    # 限重 4、每单重 2，最多装 2 张。候选包：
    #   两张普通（总数2、加急0） vs 一加急一普通（总数2、加急1）。
    # 总数持平，加急一头更优 -> 选含加急的包，验证「多顾加急又不亏总数」。
    pending = orders(
        ("r1", "A", False), ("r2", "A", False), ("u1", "A", True),
    )
    bag = pack_bag(pending, stock(silk=100), recipes, weight_limit=4)
    assert (bag.urgent_count, bag.total_count) == (1, 2)

    # 限重收紧到 2：只能装一张，加急优先（加急1、总数1）。
    tight = pack_bag(pending, stock(silk=100), recipes, weight_limit=2)
    assert tight.label == {"total_count": 1, "urgent_count": 1}


def test_equal_label_does_not_swap():
    recipes = make_recipes()
    pending = orders(("r1", "A", False), ("r2", "A", False))
    bag = pack_bag(pending, stock(), recipes, weight_limit=10_000)
    assert isinstance(bag, Bag)
    assert bag.label == {"total_count": 2, "urgent_count": 0}


def test_empty_orders_returns_empty_bag():
    recipes = make_recipes()
    bag = pack_bag([], stock(), recipes, weight_limit=10)
    assert bag.total_count == 0
    assert bag.label == {"total_count": 0, "urgent_count": 0}


def test_unknown_grade_raises():
    recipes = make_recipes()
    with pytest.raises(ValueError):
        pack_bag(orders(("x", "Z", False)), stock(), recipes, weight_limit=10)


def test_invalid_weight_limit():
    recipes = make_recipes()
    with pytest.raises(ValueError):
        pack_bag(orders(("r1", "A", False)), stock(), recipes, weight_limit=0)


def test_greedy_and_exhaustive_agree_on_small_case():
    recipes = make_recipes()
    pending = orders(
        ("u1", "A", True), ("u2", "A", True),
        ("r1", "A", False), ("r2", "A", False),
        ("b1", "B", False),
    )
    small = pack_bag(pending, stock(silk=8, cotton=3), recipes, weight_limit=30)

    # 强制走贪心分支：临时抬高精确搜索门槛不可行，改为直接调用贪心。
    from src.domain.mending.packing import _greedy_pack

    greedy = _greedy_pack(pending, stock(silk=8, cotton=3), recipes, 30)
    assert small.label == greedy.label


def test_exhaustive_limit_constant_is_sane():
    assert EXHAUSTIVE_LIMIT >= 1


def test_smaller_subset_with_more_urgent_wins():
    # 回归：不能因大件数子集先出现就提前收敛。
    # 限重 4、每单重 2，最多 2 张。两普通可凑 2 张（加急0），
    # 但加急单只有一张且与普通单料冲突时，含加急的 2 张包仍应胜出；
    # 若加急单本身占 4 重，则只能 1 张加急（加急1、总数1）也压过 2 张普通。
    recipes = make_recipes()
    # 加急单耗绸 4（新档类 C），普通档 A 每单绸 2，限重 4。
    from src.domain.mending.estimation import HistoricalOrder, build_recipes
    custom = build_recipes([
        HistoricalOrder("ha", "A", False, (line("silk", 2),)),
        HistoricalOrder("hc", "C", True, (line("silk", 4),)),
    ])
    pending = orders(("r1", "A", False), ("r2", "A", False), ("u1", "C", True))
    bag = pack_bag(pending, stock(silk=100), custom, weight_limit=4)
    assert bag.label == {"total_count": 1, "urgent_count": 1}


def test_greedy_fallback_beyond_exhaustive_limit():
    recipes = make_recipes()
    pending = orders(*[(f"r{i}", "A", i % 3 == 0) for i in range(EXHAUSTIVE_LIMIT + 5)])
    bag = pack_bag(pending, stock(silk=40, cotton=0), recipes, weight_limit=10_000)
    # 绸 40、每单 2 -> 最多 20 张；加急优先入包。
    assert bag.total_count == 20
    urgent_available = sum(1 for order in pending if order.urgent)
    assert bag.urgent_count == urgent_available
    assert bag.total_weight <= 10_000

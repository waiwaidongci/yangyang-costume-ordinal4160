"""端到端走查：两团共用料柜补衣料的完整领包流程（对应需求暗语）。

直接运行：python -m scripts.mending_demo
"""

from src.domain.mending import (
    ClaimResult,
    HistoricalOrder,
    MaterialCabinet,
    MaterialLine,
    MaterialStock,
    RepairOrder,
)
from src.domain.mending.cabinet import ClaimRequest


def line(material, quantity):
    return MaterialLine(material=material, quantity=quantity)


def build_cabinet():
    # 旧单（同档同类等权估料的依据）：
    # 档 stitch 普通：两张旧单，绸耗 (2,4)、棉耗 (1,1) -> 平均绸 3、棉 1
    # 档 stitch 加急：一张旧单，绸 3
    # 档 rebuild 普通：一张旧单，棉 2
    history = [
        HistoricalOrder("old-1", "stitch", False, (line("silk", 2), line("cotton", 1))),
        HistoricalOrder("old-2", "stitch", False, (line("silk", 4), line("cotton", 1))),
        HistoricalOrder("old-3", "stitch", True, (line("silk", 3),)),
        HistoricalOrder("old-4", "rebuild", False, (line("cotton", 2),)),
    ]
    stock = {
        # 单位重量仅用于限重计算。
        "silk": MaterialStock(quantity=12, unit_weight=2),
        "cotton": MaterialStock(quantity=6, unit_weight=3),
    }
    return MaterialCabinet(stock=stock, history=history)


def show(title, result: ClaimResult):
    print(f"\n[{title}] 团={result.troupe_id} 状态={result.status}")
    if result.bag is None:
        print(f"  等待原因：{result.reason}")
        return
    print(f"  包签：总数={result.label['total_count']} 加急={result.label['urgent_count']}")
    print(f"  装单：{[o.order_id for o in result.bag.orders]}")
    print(f"  实耗：{result.bag.consumed} 总重：{result.bag.total_weight}")


def main():
    cabinet = build_cabinet()

    # 甲团这趟：stitch 普通两张、加急一张。
    troupe_a = ClaimRequest(
        troupe_id="troupe-a",
        claim_key="claim-a-001",
        orders=(
            RepairOrder("a-r1", "stitch", False),
            RepairOrder("a-r2", "stitch", False),
            RepairOrder("a-u1", "stitch", True),
        ),
        bag_weight_limit=30,
    )
    # 乙团这趟：rebuild 普通两张（每张棉 2），至少要留 2 棉给它修一张。
    troupe_b = ClaimRequest(
        troupe_id="troupe-b",
        claim_key="claim-b-001",
        orders=(
            RepairOrder("b-r1", "rebuild", False),
            RepairOrder("b-r2", "rebuild", False),
        ),
        bag_weight_limit=30,
    )

    print("== 1) 甲团先领，须给乙团留够修一张旧单的料 ==")
    first = cabinet.claim(troupe_a, troupe_b)
    show("甲团首领", first)
    print("  柜内余料：", {k: v.quantity for k, v in cabinet.stock_snapshot().items()})

    print("\n== 2) 乙团领取（对家已入账，不再重复留料） ==")
    second = cabinet.claim(troupe_b, troupe_a)
    show("乙团领取", second)
    print("  柜内余料：", {k: v.quantity for k, v in cabinet.stock_snapshot().items()})

    print("\n== 3) 甲团照原签重试：回放原包签，不重复扣料 ==")
    retry = cabinet.claim(troupe_a, troupe_b)
    show("甲团重试", retry)
    print("  台账条数：", len(cabinet.ledger()), "（重试不新增）")

    print("\n== 4) 库存不足时配不出两包就等，且不扣料 ==")
    lean = MaterialCabinet(
        stock={"silk": MaterialStock(1, 1), "cotton": MaterialStock(1, 1)},
        history=[
            HistoricalOrder("h1", "stitch", False, (line("silk", 3), line("cotton", 1))),
        ],
    )
    ra = ClaimRequest("x", "k1", (RepairOrder("x1", "stitch", False),), 100)
    rb = ClaimRequest("y", "k2", (RepairOrder("y1", "stitch", False),), 100)
    waiting = lean.claim(ra, rb)
    show("缺料等待", waiting)
    print("  库存未动：", {k: v.quantity for k, v in lean.stock_snapshot().items()})
    print("  等待不入台账：", lean.ledger())


if __name__ == "__main__":
    main()

"""两团并发领包、留料约束、等待与幂等重试的单元测试。"""

import threading

import pytest

from src.domain.mending.cabinet import ClaimRequest, MaterialCabinet
from src.domain.mending.estimation import (
    HistoricalOrder,
    MaterialLine,
    RepairOrder,
)
from src.domain.mending.packing import MaterialStock


def line(material, quantity):
    return MaterialLine(material=material, quantity=quantity)


def history():
    # 两团都修档 A 普通：单耗绸 2；加急：绸 2。
    return [
        HistoricalOrder("h-r", "A", False, (line("silk", 2),)),
        HistoricalOrder("h-u", "A", True, (line("silk", 2),)),
    ]


def cabinet(silk):
    return MaterialCabinet(
        stock={"silk": MaterialStock(quantity=silk, unit_weight=1)},
        history=history(),
    )


def req(troupe, key, *urgent_flags):
    orders = tuple(
        RepairOrder(f"{troupe}-{i}", "A", urgent)
        for i, urgent in enumerate(urgent_flags)
    )
    return ClaimRequest(
        troupe_id=troupe,
        claim_key=key,
        orders=orders,
        bag_weight_limit=1_000,
    )


def test_first_claim_must_leave_enough_for_peer_at_least_one_order():
    # 绸 4、每单耗 2。先领团想要 3 张：给后团预留 2 后只剩 2，本团只能装 1 张。
    cab = cabinet(silk=4)
    first = req("t1", "k1", False, False, False)
    peer = req("t2", "k2", False, False)
    result = cab.claim(first, peer)
    assert result.status == "claimed"
    assert result.label == {"total_count": 1, "urgent_count": 0}

    # 后团领取时对家已入账，不再重复留料，余料正好修一张。
    second = cab.claim(peer, first)
    assert second.status == "claimed"
    assert second.label == {"total_count": 1, "urgent_count": 0}
    assert cab.stock_snapshot()["silk"].quantity == 0


def test_wait_when_two_bags_cannot_be_built():
    # 绸 2 只够一张单，无法同时配出两包，先领团应等待且不扣料。
    cab = cabinet(silk=2)
    first = req("t1", "k1", False)
    peer = req("t2", "k2", False)
    result = cab.claim(first, peer)
    assert result.status == "waiting"
    assert result.bag is None
    assert result.reason
    assert cab.stock_snapshot()["silk"].quantity == 2
    # 等待未发签、不入账：查无此签，补料后可用同签重新领取。
    assert cab.replay("t1", "k1") is None
    assert cab.ledger() == []


def test_waiting_request_can_retry_with_same_key_after_restock():
    cab = cabinet(silk=2)
    first = req("t1", "k1", False)
    peer = req("t2", "k2", False)
    assert cab.claim(first, peer).status == "waiting"

    # 模拟补料：把库存补到 8，同签重试应成功且只扣一次料。
    cab.restock({"silk": 6})
    result = cab.claim(first, peer)
    assert result.status == "claimed"
    assert result.label == {"total_count": 1, "urgent_count": 0}
    assert cab.stock_snapshot()["silk"].quantity == 6
    # 再次重试仍回放原签，不重复扣料。
    assert cab.claim(first, peer).label == result.label
    assert cab.stock_snapshot()["silk"].quantity == 6


def test_retry_with_same_key_is_idempotent_and_does_not_double_consume():
    cab = cabinet(silk=8)
    first = req("t1", "k1", False, False)
    peer = req("t2", "k2", False, False)

    first_result = cab.claim(first, peer)
    stock_after_first = cab.stock_snapshot()["silk"].quantity
    assert first_result.status == "claimed"

    # 照原签重试：回放首次包签，库存不变。
    retry = cab.claim(first, peer)
    assert retry is first_result or retry.label == first_result.label
    assert cab.stock_snapshot()["silk"].quantity == stock_after_first
    assert len(cab.ledger()) == 1


def test_peer_can_still_claim_after_first_holds_back():
    cab = cabinet(silk=6)
    first = req("t1", "k1", False, False, False)
    peer = req("t2", "k2", False, False)

    r1 = cab.claim(first, peer)
    # 给后团预留 2 后余 4：先领团可装 2 张（耗 4），柜中剩预留的 2。
    assert r1.label == {"total_count": 2, "urgent_count": 0}
    r2 = cab.claim(peer, first)
    # 对家已领、不再重复留料，余 2 正好修一张。
    assert r2.status == "claimed"
    assert r2.label == {"total_count": 1, "urgent_count": 0}


def test_concurrent_claims_are_serialized():
    cab = cabinet(silk=20)
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    # 两团互为对家：各自都需要给对方留一张单的料。
    t1 = req("t1", "key-t1", False, False, False, False)
    t2 = req("t2", "key-t2", False, False, False, False)

    def worker(request, peer):
        barrier.wait()
        result = cab.claim(request, peer)
        outcomes.append(result.status)

    threads = [
        threading.Thread(target=worker, args=(t1, t2)),
        threading.Thread(target=worker, args=(t2, t1)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # 锁内串行，两个线程都拿到确定结果，库存不会超扣。
    assert outcomes.count("claimed") + outcomes.count("waiting") == 2
    assert cab.stock_snapshot()["silk"].quantity >= 0


def test_duplicate_claim_key_within_same_troupe_rejected_at_api_level():
    cab = cabinet(silk=8)
    same = req("t1", "k", False)
    with pytest.raises(ValueError):
        cab.claim(same, same)


def test_ledger_records_labels():
    cab = cabinet(silk=8)
    first = req("t1", "k1", True, False)
    peer = req("t2", "k2", False)
    cab.claim(first, peer)
    entries = cab.ledger()
    # 给后团预留 2 后余 6，先领团两张单（4 绸）都料齐：总数 2、加急 1。
    assert entries == [
        {
            "troupe_id": "t1",
            "claim_key": "k1",
            "status": "claimed",
            "label": {"total_count": 2, "urgent_count": 1},
        }
    ]

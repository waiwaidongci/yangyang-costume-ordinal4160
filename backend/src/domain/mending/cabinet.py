"""共享料柜与两团并发领包。

并发规则（对应需求末两句）：

1. 两团并发领包，先领者拿到料袋后，必须给后团留够一包料——
   余料在本趟档类里至少能修一张旧单（即还能打出非空包）。
2. 配不出两包就等：任何一团若无法在满足留料约束下打出有效包，
   返回等待结果，本团不扣任何物料。
3. 重试照原签取、不重复扣料：同一 ``claim_key`` 重试直接回放首次结果，
   库存只在首次成功领取时扣减一次。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

from src.domain.mending.estimation import (
    AverageRecipe,
    HistoricalOrder,
    RepairOrder,
    build_recipes,
    order_material_need,
)
from src.domain.mending.packing import Bag, MaterialStock, pack_bag


@dataclass(frozen=True)
class ClaimRequest:
    """一个戏团的一次领包请求。"""

    troupe_id: str
    claim_key: str
    orders: tuple[RepairOrder, ...]
    bag_weight_limit: int


@dataclass(frozen=True)
class ClaimResult:
    """领包结果。``status`` 为 ``claimed`` 或 ``waiting``。"""

    status: str
    troupe_id: str
    claim_key: str
    bag: Bag | None
    reason: str | None = None

    @property
    def label(self) -> dict[str, int] | None:
        """包签：总件数与加急件数估算结果；等待中为 ``None``。"""

        return None if self.bag is None else self.bag.label


@dataclass
class _LedgerEntry:
    result: ClaimResult
    snapshot: dict[str, MaterialStock]


class MaterialCabinet:
    """线程安全的共享料柜，内置旧单配方与已领包台账。"""

    def __init__(
        self,
        stock: dict[str, MaterialStock],
        history: list[HistoricalOrder],
    ) -> None:
        self._stock = dict(stock)
        self._recipes: dict[tuple[str, bool], AverageRecipe] = build_recipes(history)
        self._ledger: dict[tuple[str, str], _LedgerEntry] = {}
        self._lock = threading.RLock()

    @property
    def recipes(self) -> dict[tuple[str, bool], AverageRecipe]:
        return dict(self._recipes)

    def stock_snapshot(self) -> dict[str, MaterialStock]:
        """只读库存快照。"""

        with self._lock:
            return dict(self._stock)

    def restock(self, additions: dict[str, int]) -> None:
        """补料：对已存在的物料追加数量（等待重试前使用）。"""

        with self._lock:
            for material, added in additions.items():
                if added < 0:
                    raise ValueError("补料数量不能为负。")
                item = self._stock.get(material)
                if item is None:
                    raise ValueError(f"料柜中没有物料 {material}，无法补料。")
                self._stock[material] = MaterialStock(
                    quantity=item.quantity + added,
                    unit_weight=item.unit_weight,
                )

    def _consume(self, bag: Bag) -> None:
        for material, quantity in bag.consumed.items():
            item = self._stock[material]
            if item.quantity < quantity:
                raise RuntimeError("料柜库存不足以扣减，出现了超领。")
            self._stock[material] = MaterialStock(
                quantity=item.quantity - quantity,
                unit_weight=item.unit_weight,
            )

    def _pack_for(
        self, request: ClaimRequest, stock: dict[str, MaterialStock]
    ) -> Bag:
        return pack_bag(
            orders=list(request.orders),
            stock=stock,
            recipes=self._recipes,
            weight_limit=request.bag_weight_limit,
        )

    def _reservation_for_peer(self, peer: ClaimRequest) -> dict[str, int]:
        """后团至少修一张旧单所需的最小物料预留量。

        在后团各档类待修单里，选总重量最轻的一张所需的整数用量作为预留。
        平均单耗是分数，逐单实耗按向上取整保守计料。
        """

        best: dict[str, int] | None = None
        best_weight: int | None = None
        for order in peer.orders:
            need = order_material_need(order, self._recipes)
            take_per_material = {
                material: (
                    average_quantity.numerator + average_quantity.denominator - 1
                ) // average_quantity.denominator
                for material, average_quantity in need.items()
            }
            weight = sum(
                take * item.unit_weight
                for material, take in take_per_material.items()
                if (item := self._stock.get(material)) is not None
            )
            if best is None or (best_weight is not None and weight < best_weight):
                best, best_weight = take_per_material, weight
        assert best is not None
        return best

    @staticmethod
    def _reserve(
        stock: dict[str, MaterialStock], reservation: dict[str, int]
    ) -> dict[str, MaterialStock] | None:
        """从库存里划出预留料；任一物料不足则返回 ``None`` 表示配不出两包。"""

        available = dict(stock)
        for material, reserved_quantity in reservation.items():
            item = available.get(material)
            if item is None or item.quantity < reserved_quantity:
                return None
            available[material] = MaterialStock(
                quantity=item.quantity - reserved_quantity,
                unit_weight=item.unit_weight,
            )
        return available

    def _waiting(self, request: ClaimRequest, reason: str) -> ClaimResult:
        return ClaimResult(
            status="waiting",
            troupe_id=request.troupe_id,
            claim_key=request.claim_key,
            bag=None,
            reason=reason,
        )

    def claim(self, request: ClaimRequest, peer: ClaimRequest) -> ClaimResult:
        """两团并发领包的入口。

        :param request: 当前先领团的请求。
        :param peer: 后团请求，用于校验留料约束（其档类、限重与待修单）。
        :returns: 成功领取的 :class:`ClaimResult`，或状态为 ``waiting`` 的结果。
        """

        if not request.orders:
            raise ValueError("领包请求至少要带一张待修单。")
        if not peer.orders:
            raise ValueError("后团请求至少要带一张待修单。")
        if request.claim_key == peer.claim_key and request.troupe_id == peer.troupe_id:
            raise ValueError("两团的领包签号不能相同。")

        with self._lock:
            # 重试照原签取：已成功领取过的签号直接回放，绝不重复扣料。
            ledger_key = (request.troupe_id, request.claim_key)
            settled = self._ledger.get(ledger_key)
            if settled is not None:
                return settled.result

            current_stock = dict(self._stock)

            # 对家若已成功领取，其料已在首团领取前预留并留在柜中，本次不再重复留料；
            # 否则先领者必须给后团留够「至少修一张旧单」的料。
            peer_served = (peer.troupe_id, peer.claim_key) in self._ledger
            reservable_stock = current_stock
            if not peer_served:
                reservation = self._reservation_for_peer(peer)
                reservable_stock = self._reserve(current_stock, reservation)
                if reservable_stock is None:
                    # 等待不入账：未发签、未扣料，重试时按当下库存重新评估。
                    return self._waiting(
                        request,
                        "库存连后团修一张旧单的预留料都凑不齐，配不出两包，按例等料。",
                    )

            # 在（预留后的）余量上给本团试打一包（不动真实库存）。
            own_bag = self._pack_for(request, reservable_stock)
            if own_bag.total_count == 0:
                return self._waiting(
                    request, "给后团留料后本团这趟档类无单可料齐，按例等料。"
                )

            # 配得出两包：正式扣料并登记包签（预留料仍留在柜中供后团领取）。
            self._consume(own_bag)
            result = ClaimResult(
                status="claimed",
                troupe_id=request.troupe_id,
                claim_key=request.claim_key,
                bag=own_bag,
            )
            self._ledger[ledger_key] = _LedgerEntry(result, dict(self._stock))
            return result

    def replay(self, troupe_id: str, claim_key: str) -> ClaimResult | None:
        """按团号与签号查首次领包结果（重试时由调用方使用）。"""

        with self._lock:
            entry = self._ledger.get((troupe_id, claim_key))
            return None if entry is None else entry.result

    def ledger(self) -> list[dict[str, Any]]:
        """导出已登记的包签，便于审计。"""

        with self._lock:
            return [
                {
                    "troupe_id": entry.result.troupe_id,
                    "claim_key": entry.result.claim_key,
                    "status": entry.result.status,
                    "label": entry.result.label,
                }
                for entry in self._ledger.values()
            ]

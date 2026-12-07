"""两团共用料柜的补衣料打包与并发领取算法。

暗语对照（见需求原文）：

- 两团            -> 两个并发领包的戏团 ``troupe_id``
- 一柜补衣料      -> 共享料柜 :class:`MaterialCabinet`
- 每包限重        -> 料袋重量上限 ``bag_weight_limit``
- 破损档          -> 损坏等级 ``damage_grade``；普通/加急 -> ``urgent`` 标记
- 同档同类旧单    -> 历史维修单 :class:`HistoricalOrder`
- 等权估能修几件  -> 同档同类旧单单耗取算术平均后按库存取整
- 逐单试，料齐才算 -> 逐单扣减，任一物料不足即拒装
- 包签            -> 料袋标签（总件数、加急件数）
- 能多顾一头又不亏另一头就换 -> 帕累托改进：加序数不降且总件数增加才换包
- 先领得给后团留够一包料、至少能修一张旧单 -> 首团领取后余料仍须为后团打出有效包
- 配不出两包就等  -> 库存不足时返回等待状态，不扣料
- 重试照原签取，不重复扣料 -> 同一签号重试幂等
"""

from src.domain.mending.estimation import (
    HistoricalOrder,
    MaterialLine,
    RepairOrder,
    estimate_capacity,
    order_material_need,
)
from src.domain.mending.packing import Bag, MaterialStock, pack_bag
from src.domain.mending.cabinet import ClaimResult, MaterialCabinet

__all__ = [
    "Bag",
    "ClaimResult",
    "HistoricalOrder",
    "MaterialCabinet",
    "MaterialLine",
    "MaterialStock",
    "RepairOrder",
    "estimate_capacity",
    "order_material_need",
    "pack_bag",
]

# TEST多期主题卡描述摘要

完全虚构 TEST；一个主题、一个对象、一个虚构同源。L UNKNOWN、主题未评估；无产业判断、收益回测或预测。

| cutoff | 当前槽 | 截至当前选入/预期槽 | 质量/历史 | 价格变化/率 | 成交量变化/率 |
|---|---|---|---|---|---|
| [C1](card_C1.md) 2026-10-01 | P1 | 1/1 | partial/UNKNOWN | first_period_insufficient | first_period_insufficient |
| [C2](card_C2.md) 2026-10-02 | P2 | 1/2 | partial/BACKFILLED | adjacent_slot_insufficient | adjacent_slot_insufficient |
| [C3](card_C3.md) 2026-10-03 | P3 | 2/3 | partial/BACKFILLED | adjacent_slot_insufficient | adjacent_slot_insufficient |
| [C4](card_C4.md) 2026-10-04 | P4 | 4/4 | partial/BACKFILLED | 1.5000 / 14.2857% (ok) | 600.0000 / 66.6667% (ok) |
| [C5](card_C5.md) 2026-10-05 | P5 | 5/5 | partial/BACKFILLED | 0.0000 / 0.0000% (ok) | 0.0000 / 0.0000% (ok) |
| [C6](card_C6.md) 2026-10-06 | P6 | 6/6 | partial/BACKFILLED | 0.6000 / 5.0000% (ok) | 300.0000 / 20.0000% (ok) |

相邻仅指固定槽位表的直接前驱；缺期/缺值不跨越。每卡保留全部成员的选入/排除及原因。变化只描述输入、算术和质量，不表示强弱或投资意义。

[原始行](../../fixtures/delivery_f6b865d4470c464482b98b2359f41c5c_backfilled/rows.jsonl) · [输入清单](../../fixtures/delivery_f6b865d4470c464482b98b2359f41c5c_backfilled/manifest.json) · [索引](index.json) · [外部审计](../../../evidence/coordinator_final_19a95c9ec6814cf8a2cf0790a6b6f6fd_backfilled.json)

技术元数据：

```json
{
  "attempt_id": "865304bcb8a545a8b3aacbd4099314ec",
  "collection_id": "delivery_f6b865d4470c464482b98b2359f41c5c_backfilled",
  "collection_kind": "fixture",
  "generated_at": {
    "precision": "second",
    "value": "2026-10-18T09:00:17+00:00"
  },
  "input_local_created_at": {
    "precision": "second",
    "value": "2026-10-16T06:54:49+00:00"
  },
  "input_local_saved_at": {
    "precision": "second",
    "value": "2026-10-16T06:54:49+00:00"
  },
  "input_version": "fixture_delivery_f6b865d4470c464482b98b2359f41c5c_backfilled",
  "output_collection_id": "coordinator_final_19a95c9ec6814cf8a2cf0790a6b6f6fd_backfilled",
  "time_origin": "OUTER_REAL_CLOCK"
}
```

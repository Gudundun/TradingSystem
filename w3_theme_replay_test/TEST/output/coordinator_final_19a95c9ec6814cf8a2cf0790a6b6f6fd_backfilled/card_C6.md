# TEST虚构青色六边形主题｜C6

完全虚构 TEST；L UNKNOWN（缺产业证据），主题未评估。M仅有限算术，累计历史标记：BACKFILLED；逐行UNKNOWN与已知后补缺口分别保留，真实历史可得性未获验证，不是Strict PIT。

[原始行](../../fixtures/delivery_f6b865d4470c464482b98b2359f41c5c_backfilled/rows.jsonl) · [输入清单](../../fixtures/delivery_f6b865d4470c464482b98b2359f41c5c_backfilled/manifest.json) · [集合摘要](summary.md) · [外部审计](../../../evidence/coordinator_final_19a95c9ec6814cf8a2cf0790a6b6f6fd_backfilled.json)

cutoff：**2026-10-06**（date）；当前槽位 **P6**，前驱槽位 **P5**。

历史缺口：已知期末后补 **TEST-RP2**；时间/后补关系UNKNOWN **TEST-RP1, TEST-RP3, TEST-RP4, TEST-RP5, TEST-RP6**。已知后补行达到可得cutoff后可参与TEST观察，后补身份不消失，较早cutoff仍不合格。

实际用于算术的行ID：**TEST-RP5 → TEST-RP6**。

仅使用下列直接相邻两槽的合格成员计算；来源未知仍保留，算术不构成历史可得性证明。

| 指标 | 前驱值/分母 | 当前值 | 精确变化量 / 四位显示 | 精确变化率 / 百分数显示 | 单位/原因 |
|---|---|---|---|---|---|
| 价格 | 12.0000 | 12.6000 | 3/5 / 0.6000 | 1/20 / 5.0000% | TEST_POINT; 合格相邻算术 |
| 成交量 | 1500 | 1800 | 300/1 / 300.0000 | 1/5 / 20.0000% | TEST_UNIT; 合格相邻算术 |

计算窗口：`[  "P5",  "P6"]`。变化量=current−previous；变化率=变化量/previous，百分数=变化率×100。

| 原始行ID | 槽位/物理行 | 选入或排除 | 历史资格 / 期末后补身份 |
|---|---|---|---|
| TEST-RP1 | P1 / 1 | selected | UNKNOWN / UNKNOWN |
| TEST-RP2 | P2 / 2 | selected | BACKFILLED / BACKFILLED |
| TEST-RP3 | P3 / 3 | selected | UNKNOWN / UNKNOWN |
| TEST-RP4 | P4 / 4 | selected | UNKNOWN / UNKNOWN |
| TEST-RP5 | P5 / 5 | selected | UNKNOWN / UNKNOWN |
| TEST-RP6 | P6 / 6 | selected | UNKNOWN / UNKNOWN |

逐cutoff确定性业务结果（含实际选入、相关排除、窗口/分母/单位/精确值）：

```json
{
  "L": "UNKNOWN",
  "L_reason": "缺产业证据",
  "actual_selected": [
    {
      "backfill_identity": {
        "known_late_fields": [],
        "period_end": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "reference": "period_end",
        "status": "UNKNOWN"
      },
      "definite_future": false,
      "historical_qualification": "UNKNOWN",
      "observation_semantics": "TEST_OBSERVATION_ONLY",
      "reasons": [],
      "reference": {
        "line": 1,
        "row_id": "TEST-RP1",
        "sha256": "adc195ba0b403d38d12b9c23dd7b4fded8c711e4c6f39699ad041de10f248346"
      },
      "row": {
        "accessed_at": {
          "precision": null,
          "value": null
        },
        "available_at": {
          "precision": null,
          "value": null
        },
        "conflict": false,
        "conflict_reason": "none",
        "member_since": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
        "observed_at": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "period_end": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "period_start": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "price": "10.0000",
        "price_basis": "synthetic_close_unadjusted",
        "price_unit": "TEST_POINT",
        "row_id": "TEST-RP1",
        "slot_id": "P1",
        "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
        "source_timestamp": {
          "precision": null,
          "value": null
        },
        "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
        "volume": "1000",
        "volume_basis": "synthetic_period_total",
        "volume_unit": "TEST_UNIT"
      },
      "selected": true
    },
    {
      "backfill_identity": {
        "known_late_fields": [
          "available_at",
          "accessed_at"
        ],
        "period_end": {
          "precision": "date",
          "value": "2026-10-02"
        },
        "reference": "period_end",
        "status": "BACKFILLED"
      },
      "definite_future": false,
      "historical_qualification": "BACKFILLED",
      "observation_semantics": "TEST_ASSUMPTION_ONLY",
      "reasons": [],
      "reference": {
        "line": 2,
        "row_id": "TEST-RP2",
        "sha256": "eb393469c036347a35db7cd752699f86066fd56fa49a1ffc96e2f775ea73b932"
      },
      "row": {
        "accessed_at": {
          "precision": "date",
          "value": "2026-10-04"
        },
        "available_at": {
          "precision": "date",
          "value": "2026-10-04"
        },
        "conflict": false,
        "conflict_reason": "none",
        "member_since": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
        "observed_at": {
          "precision": "date",
          "value": "2026-10-02"
        },
        "period_end": {
          "precision": "date",
          "value": "2026-10-02"
        },
        "period_start": {
          "precision": "date",
          "value": "2026-10-02"
        },
        "price": "11.0000",
        "price_basis": "synthetic_close_unadjusted",
        "price_unit": "TEST_POINT",
        "row_id": "TEST-RP2",
        "slot_id": "P2",
        "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
        "source_timestamp": {
          "precision": "date",
          "value": "2026-10-02"
        },
        "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
        "volume": "1200",
        "volume_basis": "synthetic_period_total",
        "volume_unit": "TEST_UNIT"
      },
      "selected": true
    },
    {
      "backfill_identity": {
        "known_late_fields": [],
        "period_end": {
          "precision": "date",
          "value": "2026-10-03"
        },
        "reference": "period_end",
        "status": "UNKNOWN"
      },
      "definite_future": false,
      "historical_qualification": "UNKNOWN",
      "observation_semantics": "TEST_OBSERVATION_ONLY",
      "reasons": [],
      "reference": {
        "line": 3,
        "row_id": "TEST-RP3",
        "sha256": "b5772c71c02d059d628709ebb5cddb1687050a912668013b9cbe13244b155d12"
      },
      "row": {
        "accessed_at": {
          "precision": null,
          "value": null
        },
        "available_at": {
          "precision": null,
          "value": null
        },
        "conflict": false,
        "conflict_reason": "none",
        "member_since": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
        "observed_at": {
          "precision": "date",
          "value": "2026-10-03"
        },
        "period_end": {
          "precision": "date",
          "value": "2026-10-03"
        },
        "period_start": {
          "precision": "date",
          "value": "2026-10-03"
        },
        "price": "10.5000",
        "price_basis": "synthetic_close_unadjusted",
        "price_unit": "TEST_POINT",
        "row_id": "TEST-RP3",
        "slot_id": "P3",
        "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
        "source_timestamp": {
          "precision": null,
          "value": null
        },
        "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
        "volume": "900",
        "volume_basis": "synthetic_period_total",
        "volume_unit": "TEST_UNIT"
      },
      "selected": true
    },
    {
      "backfill_identity": {
        "known_late_fields": [],
        "period_end": {
          "precision": "date",
          "value": "2026-10-04"
        },
        "reference": "period_end",
        "status": "UNKNOWN"
      },
      "definite_future": false,
      "historical_qualification": "UNKNOWN",
      "observation_semantics": "TEST_OBSERVATION_ONLY",
      "reasons": [],
      "reference": {
        "line": 4,
        "row_id": "TEST-RP4",
        "sha256": "c9d81b6d68fead2d57c5f2e8886e9e0bedf23394993e901a19a47cdce1f09550"
      },
      "row": {
        "accessed_at": {
          "precision": null,
          "value": null
        },
        "available_at": {
          "precision": null,
          "value": null
        },
        "conflict": false,
        "conflict_reason": "none",
        "member_since": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
        "observed_at": {
          "precision": "date",
          "value": "2026-10-04"
        },
        "period_end": {
          "precision": "date",
          "value": "2026-10-04"
        },
        "period_start": {
          "precision": "date",
          "value": "2026-10-04"
        },
        "price": "12.0000",
        "price_basis": "synthetic_close_unadjusted",
        "price_unit": "TEST_POINT",
        "row_id": "TEST-RP4",
        "slot_id": "P4",
        "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
        "source_timestamp": {
          "precision": null,
          "value": null
        },
        "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
        "volume": "1500",
        "volume_basis": "synthetic_period_total",
        "volume_unit": "TEST_UNIT"
      },
      "selected": true
    },
    {
      "backfill_identity": {
        "known_late_fields": [],
        "period_end": {
          "precision": "date",
          "value": "2026-10-05"
        },
        "reference": "period_end",
        "status": "UNKNOWN"
      },
      "definite_future": false,
      "historical_qualification": "UNKNOWN",
      "observation_semantics": "TEST_OBSERVATION_ONLY",
      "reasons": [],
      "reference": {
        "line": 5,
        "row_id": "TEST-RP5",
        "sha256": "062736d0cf575a947d14d6a4023fe033e23088f29c42d681f0d542d4f805fd66"
      },
      "row": {
        "accessed_at": {
          "precision": null,
          "value": null
        },
        "available_at": {
          "precision": null,
          "value": null
        },
        "conflict": false,
        "conflict_reason": "none",
        "member_since": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
        "observed_at": {
          "precision": "date",
          "value": "2026-10-05"
        },
        "period_end": {
          "precision": "date",
          "value": "2026-10-05"
        },
        "period_start": {
          "precision": "date",
          "value": "2026-10-05"
        },
        "price": "12.0000",
        "price_basis": "synthetic_close_unadjusted",
        "price_unit": "TEST_POINT",
        "row_id": "TEST-RP5",
        "slot_id": "P5",
        "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
        "source_timestamp": {
          "precision": null,
          "value": null
        },
        "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
        "volume": "1500",
        "volume_basis": "synthetic_period_total",
        "volume_unit": "TEST_UNIT"
      },
      "selected": true
    },
    {
      "backfill_identity": {
        "known_late_fields": [],
        "period_end": {
          "precision": "date",
          "value": "2026-10-06"
        },
        "reference": "period_end",
        "status": "UNKNOWN"
      },
      "definite_future": false,
      "historical_qualification": "UNKNOWN",
      "observation_semantics": "TEST_OBSERVATION_ONLY",
      "reasons": [],
      "reference": {
        "line": 6,
        "row_id": "TEST-RP6",
        "sha256": "d11274cfd12a23cad4774c9ebbed45bc7ca0d33d098d269fbc5b9e95229186de"
      },
      "row": {
        "accessed_at": {
          "precision": null,
          "value": null
        },
        "available_at": {
          "precision": null,
          "value": null
        },
        "conflict": false,
        "conflict_reason": "none",
        "member_since": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
        "observed_at": {
          "precision": "date",
          "value": "2026-10-06"
        },
        "period_end": {
          "precision": "date",
          "value": "2026-10-06"
        },
        "period_start": {
          "precision": "date",
          "value": "2026-10-06"
        },
        "price": "12.6000",
        "price_basis": "synthetic_close_unadjusted",
        "price_unit": "TEST_POINT",
        "row_id": "TEST-RP6",
        "slot_id": "P6",
        "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
        "source_timestamp": {
          "precision": null,
          "value": null
        },
        "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
        "volume": "1800",
        "volume_basis": "synthetic_period_total",
        "volume_unit": "TEST_UNIT"
      },
      "selected": true
    }
  ],
  "calculation": {
    "members": [
      {
        "line": 5,
        "row_id": "TEST-RP5",
        "sha256": "062736d0cf575a947d14d6a4023fe033e23088f29c42d681f0d542d4f805fd66"
      },
      {
        "line": 6,
        "row_id": "TEST-RP6",
        "sha256": "d11274cfd12a23cad4774c9ebbed45bc7ca0d33d098d269fbc5b9e95229186de"
      }
    ],
    "periods": [
      {
        "end": {
          "precision": "date",
          "value": "2026-10-05"
        },
        "slot_id": "P5",
        "start": {
          "precision": "date",
          "value": "2026-10-05"
        }
      },
      {
        "end": {
          "precision": "date",
          "value": "2026-10-06"
        },
        "slot_id": "P6",
        "start": {
          "precision": "date",
          "value": "2026-10-06"
        }
      }
    ],
    "price": {
      "current": "12.6000",
      "delta": {
        "display": "0.6000",
        "exact": "3/5"
      },
      "denominator": "12.0000",
      "formula": "delta=current-previous; rate=delta/previous; percent=rate*100",
      "previous": "12.0000",
      "rate": {
        "exact": "1/20",
        "percent_display": "5.0000",
        "percent_exact": "5/1"
      },
      "reason": "ok"
    },
    "reason": "adjacent_pair",
    "units": {
      "price": "TEST_POINT",
      "volume": "TEST_UNIT"
    },
    "volume": {
      "current": "1800",
      "delta": {
        "display": "300.0000",
        "exact": "300/1"
      },
      "denominator": "1500",
      "formula": "delta=current-previous; rate=delta/previous; percent=rate*100",
      "previous": "1500",
      "rate": {
        "exact": "1/5",
        "percent_display": "20.0000",
        "percent_exact": "20/1"
      },
      "reason": "ok"
    },
    "window": [
      "P5",
      "P6"
    ]
  },
  "confidence": "UNKNOWN",
  "contract": "w3-replay-contract-v2",
  "coverage": [
    {
      "candidates": [
        {
          "line": 1,
          "row_id": "TEST-RP1",
          "sha256": "adc195ba0b403d38d12b9c23dd7b4fded8c711e4c6f39699ad041de10f248346"
        }
      ],
      "slot_id": "P1",
      "status": "selected"
    },
    {
      "candidates": [
        {
          "line": 2,
          "row_id": "TEST-RP2",
          "sha256": "eb393469c036347a35db7cd752699f86066fd56fa49a1ffc96e2f775ea73b932"
        }
      ],
      "slot_id": "P2",
      "status": "selected"
    },
    {
      "candidates": [
        {
          "line": 3,
          "row_id": "TEST-RP3",
          "sha256": "b5772c71c02d059d628709ebb5cddb1687050a912668013b9cbe13244b155d12"
        }
      ],
      "slot_id": "P3",
      "status": "selected"
    },
    {
      "candidates": [
        {
          "line": 4,
          "row_id": "TEST-RP4",
          "sha256": "c9d81b6d68fead2d57c5f2e8886e9e0bedf23394993e901a19a47cdce1f09550"
        }
      ],
      "slot_id": "P4",
      "status": "selected"
    },
    {
      "candidates": [
        {
          "line": 5,
          "row_id": "TEST-RP5",
          "sha256": "062736d0cf575a947d14d6a4023fe033e23088f29c42d681f0d542d4f805fd66"
        }
      ],
      "slot_id": "P5",
      "status": "selected"
    },
    {
      "candidates": [
        {
          "line": 6,
          "row_id": "TEST-RP6",
          "sha256": "d11274cfd12a23cad4774c9ebbed45bc7ca0d33d098d269fbc5b9e95229186de"
        }
      ],
      "slot_id": "P6",
      "status": "selected"
    }
  ],
  "cutoff": {
    "at": {
      "precision": "date",
      "value": "2026-10-06"
    },
    "cutoff_id": "C6",
    "slot_id": "P6"
  },
  "expected_slots": [
    {
      "end": {
        "precision": "date",
        "value": "2026-10-01"
      },
      "slot_id": "P1",
      "start": {
        "precision": "date",
        "value": "2026-10-01"
      }
    },
    {
      "end": {
        "precision": "date",
        "value": "2026-10-02"
      },
      "slot_id": "P2",
      "start": {
        "precision": "date",
        "value": "2026-10-02"
      }
    },
    {
      "end": {
        "precision": "date",
        "value": "2026-10-03"
      },
      "slot_id": "P3",
      "start": {
        "precision": "date",
        "value": "2026-10-03"
      }
    },
    {
      "end": {
        "precision": "date",
        "value": "2026-10-04"
      },
      "slot_id": "P4",
      "start": {
        "precision": "date",
        "value": "2026-10-04"
      }
    },
    {
      "end": {
        "precision": "date",
        "value": "2026-10-05"
      },
      "slot_id": "P5",
      "start": {
        "precision": "date",
        "value": "2026-10-05"
      }
    },
    {
      "end": {
        "precision": "date",
        "value": "2026-10-06"
      },
      "slot_id": "P6",
      "start": {
        "precision": "date",
        "value": "2026-10-06"
      }
    }
  ],
  "historical_gaps": {
    "UNKNOWN_rows": [
      {
        "line": 1,
        "row_id": "TEST-RP1",
        "sha256": "adc195ba0b403d38d12b9c23dd7b4fded8c711e4c6f39699ad041de10f248346"
      },
      {
        "line": 3,
        "row_id": "TEST-RP3",
        "sha256": "b5772c71c02d059d628709ebb5cddb1687050a912668013b9cbe13244b155d12"
      },
      {
        "line": 4,
        "row_id": "TEST-RP4",
        "sha256": "c9d81b6d68fead2d57c5f2e8886e9e0bedf23394993e901a19a47cdce1f09550"
      },
      {
        "line": 5,
        "row_id": "TEST-RP5",
        "sha256": "062736d0cf575a947d14d6a4023fe033e23088f29c42d681f0d542d4f805fd66"
      },
      {
        "line": 6,
        "row_id": "TEST-RP6",
        "sha256": "d11274cfd12a23cad4774c9ebbed45bc7ca0d33d098d269fbc5b9e95229186de"
      }
    ],
    "backfilled_rows": [
      {
        "line": 2,
        "row_id": "TEST-RP2",
        "sha256": "eb393469c036347a35db7cd752699f86066fd56fa49a1ffc96e2f775ea73b932"
      }
    ]
  },
  "historical_qualification": "BACKFILLED",
  "industry_support_counterevidence": "UNKNOWN",
  "logicBroken": "UNKNOWN",
  "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
  "quality": "partial",
  "relevant_excluded": [],
  "rule": "replay-adjacent-v1",
  "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
  "template": "replay-card-v1",
  "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
  "theme_state": "未评估"
}
```

完整集合视图（包括确定未来成员及逐项排除；此层可随追加变化）：

```json
{
  "all_decisions": [
    {
      "backfill_identity": {
        "known_late_fields": [],
        "period_end": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "reference": "period_end",
        "status": "UNKNOWN"
      },
      "definite_future": false,
      "historical_qualification": "UNKNOWN",
      "observation_semantics": "TEST_OBSERVATION_ONLY",
      "reasons": [],
      "reference": {
        "line": 1,
        "row_id": "TEST-RP1",
        "sha256": "adc195ba0b403d38d12b9c23dd7b4fded8c711e4c6f39699ad041de10f248346"
      },
      "row": {
        "accessed_at": {
          "precision": null,
          "value": null
        },
        "available_at": {
          "precision": null,
          "value": null
        },
        "conflict": false,
        "conflict_reason": "none",
        "member_since": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
        "observed_at": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "period_end": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "period_start": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "price": "10.0000",
        "price_basis": "synthetic_close_unadjusted",
        "price_unit": "TEST_POINT",
        "row_id": "TEST-RP1",
        "slot_id": "P1",
        "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
        "source_timestamp": {
          "precision": null,
          "value": null
        },
        "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
        "volume": "1000",
        "volume_basis": "synthetic_period_total",
        "volume_unit": "TEST_UNIT"
      },
      "selected": true
    },
    {
      "backfill_identity": {
        "known_late_fields": [
          "available_at",
          "accessed_at"
        ],
        "period_end": {
          "precision": "date",
          "value": "2026-10-02"
        },
        "reference": "period_end",
        "status": "BACKFILLED"
      },
      "definite_future": false,
      "historical_qualification": "BACKFILLED",
      "observation_semantics": "TEST_ASSUMPTION_ONLY",
      "reasons": [],
      "reference": {
        "line": 2,
        "row_id": "TEST-RP2",
        "sha256": "eb393469c036347a35db7cd752699f86066fd56fa49a1ffc96e2f775ea73b932"
      },
      "row": {
        "accessed_at": {
          "precision": "date",
          "value": "2026-10-04"
        },
        "available_at": {
          "precision": "date",
          "value": "2026-10-04"
        },
        "conflict": false,
        "conflict_reason": "none",
        "member_since": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
        "observed_at": {
          "precision": "date",
          "value": "2026-10-02"
        },
        "period_end": {
          "precision": "date",
          "value": "2026-10-02"
        },
        "period_start": {
          "precision": "date",
          "value": "2026-10-02"
        },
        "price": "11.0000",
        "price_basis": "synthetic_close_unadjusted",
        "price_unit": "TEST_POINT",
        "row_id": "TEST-RP2",
        "slot_id": "P2",
        "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
        "source_timestamp": {
          "precision": "date",
          "value": "2026-10-02"
        },
        "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
        "volume": "1200",
        "volume_basis": "synthetic_period_total",
        "volume_unit": "TEST_UNIT"
      },
      "selected": true
    },
    {
      "backfill_identity": {
        "known_late_fields": [],
        "period_end": {
          "precision": "date",
          "value": "2026-10-03"
        },
        "reference": "period_end",
        "status": "UNKNOWN"
      },
      "definite_future": false,
      "historical_qualification": "UNKNOWN",
      "observation_semantics": "TEST_OBSERVATION_ONLY",
      "reasons": [],
      "reference": {
        "line": 3,
        "row_id": "TEST-RP3",
        "sha256": "b5772c71c02d059d628709ebb5cddb1687050a912668013b9cbe13244b155d12"
      },
      "row": {
        "accessed_at": {
          "precision": null,
          "value": null
        },
        "available_at": {
          "precision": null,
          "value": null
        },
        "conflict": false,
        "conflict_reason": "none",
        "member_since": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
        "observed_at": {
          "precision": "date",
          "value": "2026-10-03"
        },
        "period_end": {
          "precision": "date",
          "value": "2026-10-03"
        },
        "period_start": {
          "precision": "date",
          "value": "2026-10-03"
        },
        "price": "10.5000",
        "price_basis": "synthetic_close_unadjusted",
        "price_unit": "TEST_POINT",
        "row_id": "TEST-RP3",
        "slot_id": "P3",
        "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
        "source_timestamp": {
          "precision": null,
          "value": null
        },
        "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
        "volume": "900",
        "volume_basis": "synthetic_period_total",
        "volume_unit": "TEST_UNIT"
      },
      "selected": true
    },
    {
      "backfill_identity": {
        "known_late_fields": [],
        "period_end": {
          "precision": "date",
          "value": "2026-10-04"
        },
        "reference": "period_end",
        "status": "UNKNOWN"
      },
      "definite_future": false,
      "historical_qualification": "UNKNOWN",
      "observation_semantics": "TEST_OBSERVATION_ONLY",
      "reasons": [],
      "reference": {
        "line": 4,
        "row_id": "TEST-RP4",
        "sha256": "c9d81b6d68fead2d57c5f2e8886e9e0bedf23394993e901a19a47cdce1f09550"
      },
      "row": {
        "accessed_at": {
          "precision": null,
          "value": null
        },
        "available_at": {
          "precision": null,
          "value": null
        },
        "conflict": false,
        "conflict_reason": "none",
        "member_since": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
        "observed_at": {
          "precision": "date",
          "value": "2026-10-04"
        },
        "period_end": {
          "precision": "date",
          "value": "2026-10-04"
        },
        "period_start": {
          "precision": "date",
          "value": "2026-10-04"
        },
        "price": "12.0000",
        "price_basis": "synthetic_close_unadjusted",
        "price_unit": "TEST_POINT",
        "row_id": "TEST-RP4",
        "slot_id": "P4",
        "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
        "source_timestamp": {
          "precision": null,
          "value": null
        },
        "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
        "volume": "1500",
        "volume_basis": "synthetic_period_total",
        "volume_unit": "TEST_UNIT"
      },
      "selected": true
    },
    {
      "backfill_identity": {
        "known_late_fields": [],
        "period_end": {
          "precision": "date",
          "value": "2026-10-05"
        },
        "reference": "period_end",
        "status": "UNKNOWN"
      },
      "definite_future": false,
      "historical_qualification": "UNKNOWN",
      "observation_semantics": "TEST_OBSERVATION_ONLY",
      "reasons": [],
      "reference": {
        "line": 5,
        "row_id": "TEST-RP5",
        "sha256": "062736d0cf575a947d14d6a4023fe033e23088f29c42d681f0d542d4f805fd66"
      },
      "row": {
        "accessed_at": {
          "precision": null,
          "value": null
        },
        "available_at": {
          "precision": null,
          "value": null
        },
        "conflict": false,
        "conflict_reason": "none",
        "member_since": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
        "observed_at": {
          "precision": "date",
          "value": "2026-10-05"
        },
        "period_end": {
          "precision": "date",
          "value": "2026-10-05"
        },
        "period_start": {
          "precision": "date",
          "value": "2026-10-05"
        },
        "price": "12.0000",
        "price_basis": "synthetic_close_unadjusted",
        "price_unit": "TEST_POINT",
        "row_id": "TEST-RP5",
        "slot_id": "P5",
        "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
        "source_timestamp": {
          "precision": null,
          "value": null
        },
        "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
        "volume": "1500",
        "volume_basis": "synthetic_period_total",
        "volume_unit": "TEST_UNIT"
      },
      "selected": true
    },
    {
      "backfill_identity": {
        "known_late_fields": [],
        "period_end": {
          "precision": "date",
          "value": "2026-10-06"
        },
        "reference": "period_end",
        "status": "UNKNOWN"
      },
      "definite_future": false,
      "historical_qualification": "UNKNOWN",
      "observation_semantics": "TEST_OBSERVATION_ONLY",
      "reasons": [],
      "reference": {
        "line": 6,
        "row_id": "TEST-RP6",
        "sha256": "d11274cfd12a23cad4774c9ebbed45bc7ca0d33d098d269fbc5b9e95229186de"
      },
      "row": {
        "accessed_at": {
          "precision": null,
          "value": null
        },
        "available_at": {
          "precision": null,
          "value": null
        },
        "conflict": false,
        "conflict_reason": "none",
        "member_since": {
          "precision": "date",
          "value": "2026-10-01"
        },
        "object_id": "TEST_OBJECT_REPLAY_NEVER_TRADED_001",
        "observed_at": {
          "precision": "date",
          "value": "2026-10-06"
        },
        "period_end": {
          "precision": "date",
          "value": "2026-10-06"
        },
        "period_start": {
          "precision": "date",
          "value": "2026-10-06"
        },
        "price": "12.6000",
        "price_basis": "synthetic_close_unadjusted",
        "price_unit": "TEST_POINT",
        "row_id": "TEST-RP6",
        "slot_id": "P6",
        "source_id": "TEST_FABRICATED_REPLAY_SOURCE_001",
        "source_timestamp": {
          "precision": null,
          "value": null
        },
        "theme_id": "TEST_THEME_REPLAY_HEXAGON_001",
        "volume": "1800",
        "volume_basis": "synthetic_period_total",
        "volume_unit": "TEST_UNIT"
      },
      "selected": true
    }
  ],
  "input_version": "fixture_delivery_f6b865d4470c464482b98b2359f41c5c_backfilled",
  "known_backfilled_excluded": [],
  "material_sha256": "6ca0496555322eede0564e09aec6ebb536f4e5a36a160e3e30129c05ff19581e",
  "total_rows": 6
}
```

业务指纹：`a1d03249121d7137d42c51a6cf281bcd48fbdc7b9ae4459cdc2e0be8f2498703`

技术元数据（不参与业务指纹）：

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

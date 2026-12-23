"""Eastmoney F10 on-demand fetcher for any A-share stock (V2 diagnosis).

Pure standard library (``urllib`` / ``gzip`` / ``json``).  The network entry
point is injectable via ``http_get(url, timeout_s) -> bytes`` so the entire
module can be unit-tested offline without touching the network.

Honesty / PIT contract:
* Datacenter business codes: ``0=OK``, ``9201=EMPTY`` (legitimate empty data,
  not an error), ``9501=SCHEMA_ERROR`` (no retry, recorded as warning).
* Every endpoint returns a structured status (``OK`` / ``EMPTY`` / ``ERROR`` /
  ``SCHEMA_ERROR``) and the bundle keeps per-endpoint metadata.
* Supply events carry their PIT mode explicitly:
  ``PIT_STRICT_NOTICE_DATE`` (has announcement date) vs
  ``PIT_LIMITED_NO_ANNOUNCE_DATE`` (schedule/observation date only).
* ``EM2016_TO_TDX30_V1`` is an explicit, versioned mapping; unknown EM2016
  classifications honestly return ``(None, None)`` instead of guessing.
"""

from __future__ import annotations

import gzip
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, cast

F10_BUNDLE_SCHEMA = "stock.diagnosis.f10_bundle@1"
EM2016_MAPPING_VERSION = "EM2016_TO_TDX30_V1"

TDX30_INDUSTRIES: tuple[str, ...] = (
    "计算机",
    "机械设备",
    "社会服务",
    "食品饮料",
    "有色",
    "纺织服饰",
    "汽车",
    "轻工制造",
    "化工",
    "医药医疗",
    "建筑",
    "商贸",
    "国防军工",
    "综合",
    "房地产",
    "煤炭",
    "环保",
    "家电",
    "通信",
    "建材",
    "石油",
    "交通运输",
    "电子",
    "钢铁",
    "传媒",
    "农林牧渔",
    "电力设备",
    "公用事业",
    "非银金融",
    "银行",
)

PILOT_SUPPLY_INDUSTRIES: tuple[str, ...] = ("通信", "半导体", "化工", "银行")

# Explicit EM2016 third-level industry name -> TDX 30 standard industry name.
# Only names listed here are mapped; anything else returns (None, None).
EM2016_TO_TDX30_V1: dict[str, str] = {
    # 计算机
    "软件开发": "计算机",
    "计算机设备": "计算机",
    "IT服务": "计算机",
    "互联网服务": "计算机",
    "计算机应用": "计算机",
    "计算机软件": "计算机",
    "系统集成": "计算机",
    # 机械设备
    "通用设备": "机械设备",
    "专用设备": "机械设备",
    "工程机械": "机械设备",
    "自动化设备": "机械设备",
    "仪器仪表": "机械设备",
    "机械行业": "机械设备",
    "机床工具": "机械设备",
    "金属制品": "机械设备",
    "机器人": "机械设备",
    "激光设备": "机械设备",
    "制冷空调设备": "机械设备",
    # 社会服务
    "教育": "社会服务",
    "旅游酒店": "社会服务",
    "酒店餐饮": "社会服务",
    "旅游景区": "社会服务",
    "旅游服务": "社会服务",
    "餐饮": "社会服务",
    "专业服务": "社会服务",
    "体育": "社会服务",
    "社会服务": "社会服务",
    "人力资源服务": "社会服务",
    "会展服务": "社会服务",
    # 食品饮料
    "白酒": "食品饮料",
    "啤酒": "食品饮料",
    "非白酒": "食品饮料",
    "饮料乳品": "食品饮料",
    "休闲食品": "食品饮料",
    "调味发酵品": "食品饮料",
    "食品加工": "食品饮料",
    "食品饮料": "食品饮料",
    "乳品": "食品饮料",
    "肉制品": "食品饮料",
    "软饮料": "食品饮料",
    "食品制造业": "食品饮料",
    # 有色
    "工业金属": "有色",
    "小金属": "有色",
    "能源金属": "有色",
    "贵金属": "有色",
    "有色金属": "有色",
    "稀有金属": "有色",
    "稀土": "有色",
    # 纺织服饰
    "纺织制造": "纺织服饰",
    "服装家纺": "纺织服饰",
    "饰品": "纺织服饰",
    "纺织服装": "纺织服饰",
    "服装": "纺织服饰",
    "家纺": "纺织服饰",
    "纺织": "纺织服饰",
    "鞋帽": "纺织服饰",
    # 汽车
    "汽车整车": "汽车",
    "汽车零部件": "汽车",
    "汽车服务": "汽车",
    "摩托车及其他": "汽车",
    "汽车": "汽车",
    "乘用车": "汽车",
    "商用车": "汽车",
    "汽车电子": "汽车",
    # 轻工制造
    "家用轻工": "轻工制造",
    "造纸印刷": "轻工制造",
    "包装材料": "轻工制造",
    "文娱用品": "轻工制造",
    "轻工制造": "轻工制造",
    "造纸": "轻工制造",
    "包装印刷": "轻工制造",
    "家居用品": "轻工制造",
    "文具": "轻工制造",
    # 化工
    "化学制品": "化工",
    "化学原料": "化工",
    "化纤行业": "化工",
    "塑料制品": "化工",
    "橡胶制品": "化工",
    "农药兽药": "化工",
    "非金属材料": "化工",
    "化工行业": "化工",
    "化学纤维": "化工",
    "塑料": "化工",
    "橡胶": "化工",
    "化肥": "化工",
    "涂料油墨": "化工",
    "民爆制品": "化工",
    "氟化工": "化工",
    "磷化工": "化工",
    "有机硅": "化工",
    # 医药医疗
    "化学制药": "医药医疗",
    "中药": "医药医疗",
    "生物制品": "医药医疗",
    "医药商业": "医药医疗",
    "医疗器械": "医药医疗",
    "医疗服务": "医药医疗",
    "医药医疗": "医药医疗",
    "医药生物": "医药医疗",
    "生物医药": "医药医疗",
    "原料药": "医药医疗",
    "医疗设备": "医药医疗",
    "医疗耗材": "医药医疗",
    "体外诊断": "医药医疗",
    # 建筑
    "工程咨询服务": "建筑",
    "工程建设": "建筑",
    "装修装饰": "建筑",
    "专业工程": "建筑",
    "建筑装饰": "建筑",
    "房屋建设": "建筑",
    "基础建设": "建筑",
    "建筑行业": "建筑",
    "土木工程": "建筑",
    # 商贸
    "商业百货": "商贸",
    "贸易行业": "商贸",
    "互联网电商": "商贸",
    "商贸零售": "商贸",
    "百货": "商贸",
    "超市": "商贸",
    "专业连锁": "商贸",
    "贸易": "商贸",
    "电商": "商贸",
    "商业贸易": "商贸",
    # 国防军工
    "航天航空": "国防军工",
    "船舶制造": "国防军工",
    "军工电子": "国防军工",
    "国防军工": "国防军工",
    "航空装备": "国防军工",
    "航天装备": "国防军工",
    "地面兵装": "国防军工",
    "军工": "国防军工",
    "船舶": "国防军工",
    "航空航天": "国防军工",
    # 综合
    "综合行业": "综合",
    "综合": "综合",
    # 房地产
    "房地产开发": "房地产",
    "房地产服务": "房地产",
    "房地产": "房地产",
    "园区开发": "房地产",
    "商业地产": "房地产",
    "住宅开发": "房地产",
    # 煤炭
    "煤炭开采": "煤炭",
    "焦炭": "煤炭",
    "煤炭行业": "煤炭",
    "煤炭": "煤炭",
    "焦煤": "煤炭",
    "动力煤": "煤炭",
    # 环保
    "环保行业": "环保",
    "环保": "环保",
    "环保设备": "环保",
    "环境治理": "环保",
    "固废治理": "环保",
    "污水处理": "环保",
    "大气治理": "环保",
    "节能环保": "环保",
    # 家电
    "家电行业": "家电",
    "小家电": "家电",
    "厨卫电器": "家电",
    "照明设备": "家电",
    "家用电器": "家电",
    "白色家电": "家电",
    "黑色家电": "家电",
    "家电零部件": "家电",
    # 通信
    "通信设备": "通信",
    "通信服务": "通信",
    "通信行业": "通信",
    "通信": "通信",
    "通信运营": "通信",
    "光模块": "通信",
    # 建材
    "水泥": "建材",
    "玻璃玻纤": "建材",
    "装修建材": "建材",
    "水泥建材": "建材",
    "建材": "建材",
    "建筑材料": "建材",
    "玻璃制造": "建材",
    "水泥制造": "建材",
    "管材": "建材",
    "耐火材料": "建材",
    "防水材料": "建材",
    # 石油
    "石油行业": "石油",
    "油服工程": "石油",
    "石油": "石油",
    "石油化工": "石油",
    "油气开采": "石油",
    "炼油化工": "石油",
    "油气服务": "石油",
    "石油天然气": "石油",
    # 交通运输
    "航运港口": "交通运输",
    "航空机场": "交通运输",
    "铁路公路": "交通运输",
    "物流": "交通运输",
    "交通运输": "交通运输",
    "航运": "交通运输",
    "港口": "交通运输",
    "航空": "交通运输",
    "机场": "交通运输",
    "铁路": "交通运输",
    "公路": "交通运输",
    "快递": "交通运输",
    "公交": "交通运输",
    # 电子
    "电子元件": "电子",
    "消费电子": "电子",
    "电子化学品": "电子",
    "光学光电子": "电子",
    "半导体": "电子",
    "元件": "电子",
    "其他电子": "电子",
    "电子行业": "电子",
    "电子": "电子",
    "集成电路": "电子",
    "芯片": "电子",
    "印制电路板": "电子",
    "面板": "电子",
    "LED": "电子",
    "被动元件": "电子",
    "电子制造": "电子",
    # 钢铁
    "钢铁行业": "钢铁",
    "钢铁": "钢铁",
    "普钢": "钢铁",
    "特钢": "钢铁",
    "冶钢原料": "钢铁",
    "钢材": "钢铁",
    # 传媒
    "广告营销": "传媒",
    "文化传媒": "传媒",
    "游戏": "传媒",
    "影视院线": "传媒",
    "出版": "传媒",
    "传媒": "传媒",
    "影视": "传媒",
    "营销服务": "传媒",
    "数字媒体": "传媒",
    "院线": "传媒",
    # 农林牧渔
    "农产品加工": "农林牧渔",
    "农牧饲渔": "农林牧渔",
    "种植业": "农林牧渔",
    "养殖业": "农林牧渔",
    "渔业": "农林牧渔",
    "饲料": "农林牧渔",
    "动物保健": "农林牧渔",
    "林业": "农林牧渔",
    "农林牧渔": "农林牧渔",
    "农业": "农林牧渔",
    "畜牧养殖": "农林牧渔",
    "种子": "农林牧渔",
    "粮食": "农林牧渔",
    "水产养殖": "农林牧渔",
    "禽畜养殖": "农林牧渔",
    # 电力设备
    "电池": "电力设备",
    "光伏设备": "电力设备",
    "风电设备": "电力设备",
    "电源设备": "电力设备",
    "电机": "电力设备",
    "电网设备": "电力设备",
    "电力设备": "电力设备",
    "新能源设备": "电力设备",
    "储能设备": "电力设备",
    "锂电池": "电力设备",
    "太阳能": "电力设备",
    "风电": "电力设备",
    "充电桩": "电力设备",
    "输变电设备": "电力设备",
    "电气设备": "电力设备",
    # 公用事业
    "电力行业": "公用事业",
    "电力": "公用事业",
    "燃气": "公用事业",
    "水务": "公用事业",
    "公用事业": "公用事业",
    "供热": "公用事业",
    "火电": "公用事业",
    "水电": "公用事业",
    "核电": "公用事业",
    "新能源发电": "公用事业",
    # 非银金融
    "证券": "非银金融",
    "保险": "非银金融",
    "多元金融": "非银金融",
    "非银金融": "非银金融",
    "期货": "非银金融",
    "信托": "非银金融",
    "券商": "非银金融",
    "金融控股": "非银金融",
    "租赁": "非银金融",
    # 银行
    "银行": "银行",
    "国有大型银行": "银行",
    "股份制银行": "银行",
    "城商行": "银行",
    "农商行": "银行",
    "银行业": "银行",
}

_ROMAN_SUFFIXES = ("Ⅲ", "Ⅱ", "I", "II", "III")

_STY_MAIN_INDICATORS = (
    "SECUCODE,SECURITY_NAME_ABBR,REPORT_DATE,REPORT_TYPE,REPORT_DATE_NAME,NOTICE_DATE,"
    "UPDATE_DATE,TOTALOPERATEREVE,PARENTNETPROFIT,KCFJCXSYJLR,EPSJB,BPS,ROEJQ,XSMLL,ZCFZL,"
    "MGJYXJJE,TOTAL_SHARE,TOTALOPERATEREVETZ,PARENTNETPROFITTZ,KCFJCXSYJLRTZ"
)
_STY_BANK_INDICATORS = (
    "SECUCODE,REPORT_DATE,NOTICE_DATE,NONPERLOAN,NON_PERFORMING_LOAN,BLDKBBL,"
    "LOAN_PROVISION_RATIO,NET_INTEREST_MARGIN,NET_INTEREST_SPREAD,HXYJBCZL,"
    "FIRST_ADEQUACY_RATIO,NEWCAPITALADER,LTDRR"
)
_STY_GBALANCE = (
    "SECUCODE,SECURITY_NAME_ABBR,REPORT_DATE,REPORT_TYPE,NOTICE_DATE,GOODWILL,TOTAL_ASSETS,"
    "TOTAL_LIABILITIES,TOTAL_PARENT_EQUITY,TOTAL_EQUITY,MONETARYFUNDS,INVENTORY,"
    "NOTE_ACCOUNTS_RECE"
)
_STY_BBALANCE = (
    "SECUCODE,SECURITY_NAME_ABBR,REPORT_DATE,REPORT_TYPE,NOTICE_DATE,GOODWILL,TOTAL_ASSETS,"
    "TOTAL_LIABILITIES,TOTAL_PARENT_EQUITY,TOTAL_EQUITY,LOAN_ADVANCE,ACCEPT_DEPOSIT"
)
_STY_GINCOME = (
    "SECUCODE,SECURITY_NAME_ABBR,REPORT_DATE,REPORT_TYPE,NOTICE_DATE,OPERATE_INCOME,"
    "TOTAL_OPERATE_INCOME,OPERATE_COST,PARENT_NETPROFIT,NETPROFIT,BASIC_EPS"
)
_STY_BINCOME = (
    "SECUCODE,SECURITY_NAME_ABBR,REPORT_DATE,REPORT_TYPE,NOTICE_DATE,OPERATE_INCOME,"
    "INTEREST_NI,FEE_COMMISSION_NI,PARENT_NETPROFIT,NETPROFIT,BASIC_EPS"
)
_STY_GCASHFLOW = (
    "SECUCODE,SECURITY_NAME_ABBR,REPORT_DATE,REPORT_TYPE,NOTICE_DATE,NETCASH_OPERATE,"
    "NETCASH_INVEST,NETCASH_FINANCE,END_CCE,CONSTRUCT_LONG_ASSET"
)
_STY_BCASHFLOW = (
    "SECUCODE,SECURITY_NAME_ABBR,REPORT_DATE,REPORT_TYPE,NOTICE_DATE,NETCASH_OPERATE,"
    "NETCASH_INVEST,NETCASH_FINANCE,END_CCE"
)

DATACENTER_WEB_BASE = "https://datacenter-web.eastmoney.com/api/data/v1/get"
DATACENTER_SECURITIES_BASE = "https://datacenter.eastmoney.com/securities/api/data/get"
EMWEB_BASE = "https://emweb.securities.eastmoney.com/PC_HSF10/BusinessAnalysis/PageAjax"

HttpGet = Callable[[str, float], bytes]


# --------------------------------------------------------------------------- #
# Code conversion & industry mapping
# --------------------------------------------------------------------------- #
def normalize_code(code: str) -> str:
    """Extract the 6-digit A-share code or raise ``ValueError``."""

    digits = "".join(ch for ch in str(code) if ch.isdigit())
    if len(digits) < 6:
        raise ValueError(f"invalid A-share code: {code!r}")
    return digits[:6]


def to_secucode(code: str) -> str | None:
    """Convert any 6-digit A-share code to Eastmoney ``SECUCODE``."""

    try:
        six = normalize_code(code)
    except ValueError:
        return None
    if six[:2] in {"60", "68", "69", "90"}:
        return f"{six}.SH"
    if six[:2] in {"00", "30"}:
        return f"{six}.SZ"
    if six[:2] in {"43", "83", "87", "88", "92"}:
        return f"{six}.BJ"
    return None


def to_emweb_code(code: str) -> str | None:
    """Convert any 6-digit A-share code to emweb code (``SH600519``)."""

    secucode = to_secucode(code)
    if secucode is None:
        return None
    six, market = secucode.split(".")
    return f"{market}{six}"


def _clean_em2016(em2016: str | None) -> str | None:
    if em2016 is None:
        return None
    text = str(em2016).strip()
    if not text:
        return None
    return text


def _lookup_tdx30(em2016: str) -> str | None:
    candidates: list[str] = [em2016]
    if "-" in em2016:
        parts = [part.strip() for part in em2016.split("-") if part.strip()]
        candidates.extend(reversed(parts))
    for candidate in candidates:
        if candidate in EM2016_TO_TDX30_V1:
            return EM2016_TO_TDX30_V1[candidate]
        for suffix in _ROMAN_SUFFIXES:
            if candidate.endswith(suffix):
                base = candidate[: -len(suffix)].strip()
                if base in EM2016_TO_TDX30_V1:
                    return EM2016_TO_TDX30_V1[base]
    return None


def _map_pilot_industry(em2016: str) -> str | None:
    if "半导体" in em2016 or "集成电路" in em2016:
        return "半导体"
    if "通信" in em2016:
        return "通信"
    if "银行" in em2016:
        return "银行"
    if any(
        token in em2016
        for token in (
            "化工",
            "化学",
            "化纤",
            "塑料",
            "橡胶",
            "农药",
            "化肥",
            "涂料",
            "油墨",
            "民爆",
        )
    ):
        return "化工"
    return None


def map_em2016_to_tdx30(em2016: str | None) -> tuple[str | None, str | None]:
    """Map Eastmoney EM2016 third-level industry to (TDX30, pilot supply industry).

    Unknown classifications honestly return ``(None, None)``.
    """

    cleaned = _clean_em2016(em2016)
    if cleaned is None:
        return None, None
    tdx30 = _lookup_tdx30(cleaned)
    if tdx30 is None:
        return None, None
    return tdx30, _map_pilot_industry(cleaned)


def detect_is_bank(em2016: str | None, industry_csrc1: str | None) -> bool:
    """Bank / non-bank financial detection used to switch statement templates."""

    text = f"{em2016 or ''} {industry_csrc1 or ''}"
    return any(token in text for token in ("银行", "非银金融", "保险", "证券"))


# --------------------------------------------------------------------------- #
# Small parsing helpers
# --------------------------------------------------------------------------- #
def _to_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        result = float(value)
        return result if math.isfinite(result) else None
    if isinstance(value, str):
        text = value.strip().replace(",", "").replace("%", "")
        if not text or text in {"-", "--", "None", "null"}:
            return None
        try:
            result = float(text)
        except ValueError:
            return None
        return result if math.isfinite(result) else None
    return None


def _pct_to_ratio(value: Any) -> float | None:
    pct = _to_float(value)
    return None if pct is None else pct / 100.0


def _norm_date(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) >= 10:
        candidate = text[:10].replace("/", "-")
        try:
            return date.fromisoformat(candidate).isoformat()
        except ValueError:
            pass
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 8:
        try:
            return date(int(digits[:4]), int(digits[4:6]), int(digits[6:8])).isoformat()
        except ValueError:
            return None
    return None


def _normalize_report_type(raw: Any, report_date: str | None) -> str | None:
    if isinstance(raw, str):
        text = raw.strip()
        if text in {"一季报", "中报", "三季报", "年报"}:
            return text
        upper = text.upper()
        mapping = {
            "1": "一季报",
            "Q1": "一季报",
            "一季": "一季报",
            "2": "中报",
            "Q2": "中报",
            "半年报": "中报",
            "3": "三季报",
            "Q3": "三季报",
            "三季": "三季报",
            "4": "年报",
            "Q4": "年报",
            "年度": "年报",
        }
        if upper in mapping:
            return mapping[upper]
        if text in mapping:
            return mapping[text]
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        mapping_num = {1: "一季报", 2: "中报", 3: "三季报", 4: "年报"}
        return mapping_num.get(int(raw))
    if report_date is not None and len(report_date) >= 10:
        month = report_date[5:7]
        by_month = {"03": "一季报", "06": "中报", "09": "三季报", "12": "年报"}
        return by_month.get(month)
    return None


def _first_value(row: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        value = row.get(key)
        if value is not None and value != "":
            return value
    return None


def _normalize_main_indicator_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    report_date = _norm_date(_first_value(raw, "REPORT_DATE", "report_date"))
    notice_date = _norm_date(_first_value(raw, "NOTICE_DATE", "notice_date"))
    row: dict[str, Any] = dict(raw)
    row.update(
        {
            "report_date": report_date,
            "notice_date": notice_date,
            "update_date": _norm_date(_first_value(raw, "UPDATE_DATE", "update_date")),
            "report_type": _normalize_report_type(
                _first_value(raw, "REPORT_TYPE", "report_type"), report_date
            ),
            "report_date_name": _first_value(raw, "REPORT_DATE_NAME", "report_date_name"),
            "security_name_abbr": _first_value(raw, "SECURITY_NAME_ABBR", "security_name_abbr"),
            "revenue": _to_float(_first_value(raw, "TOTALOPERATEREVE", "revenue")),
            "parent_net_profit": _to_float(
                _first_value(raw, "PARENTNETPROFIT", "parent_net_profit")
            ),
            "net_profit_adjusted": _to_float(
                _first_value(raw, "KCFJCXSYJLR", "net_profit_adjusted")
            ),
            "eps_basic": _to_float(_first_value(raw, "EPSJB", "eps_basic")),
            "bps": _to_float(_first_value(raw, "BPS", "bps")),
            "roe_weighted": _to_float(_first_value(raw, "ROEJQ", "roe_weighted")),
            "gross_margin": _to_float(_first_value(raw, "XSMLL", "gross_margin")),
            "debt_ratio": _to_float(_first_value(raw, "ZCFZL", "debt_ratio")),
            "cash_per_share": _to_float(_first_value(raw, "MGJYXJJE", "cash_per_share")),
            "total_shares": _to_float(_first_value(raw, "TOTAL_SHARE", "total_shares")),
            "revenue_yoy": _pct_to_ratio(_first_value(raw, "TOTALOPERATEREVETZ", "revenue_yoy")),
            "parent_net_profit_yoy": _pct_to_ratio(
                _first_value(raw, "PARENTNETPROFITTZ", "parent_net_profit_yoy")
            ),
            "net_profit_adjusted_yoy": _pct_to_ratio(
                _first_value(raw, "KCFJCXSYJLRTZ", "net_profit_adjusted_yoy")
            ),
        }
    )
    return row


def _normalize_bank_indicator_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    report_date = _norm_date(_first_value(raw, "REPORT_DATE", "report_date"))
    notice_date = _norm_date(_first_value(raw, "NOTICE_DATE", "notice_date"))
    row: dict[str, Any] = dict(raw)
    row.update(
        {
            "report_date": report_date,
            "notice_date": notice_date,
            "non_performing_loan_ratio": _to_float(
                _first_value(raw, "NONPERLOAN", "NON_PERFORMING_LOAN", "non_performing_loan")
            ),
            "provision_coverage_ratio": _to_float(
                _first_value(raw, "BLDKBBL", "LOAN_PROVISION_RATIO", "provision_coverage_ratio")
            ),
            "loan_provision_ratio": _to_float(
                _first_value(raw, "LOAN_PROVISION_RATIO", "loan_provision_ratio")
            ),
            "net_interest_margin": _to_float(
                _first_value(raw, "NET_INTEREST_MARGIN", "net_interest_margin")
            ),
            "net_interest_spread": _to_float(
                _first_value(raw, "NET_INTEREST_SPREAD", "net_interest_spread")
            ),
            "core_tier1_capital_ratio": _to_float(
                _first_value(raw, "HXYJBCZL", "core_tier1_capital_ratio")
            ),
            "tier1_capital_ratio": _to_float(
                _first_value(raw, "FIRST_ADEQUACY_RATIO", "tier1_capital_ratio")
            ),
            "capital_adequacy_ratio": _to_float(
                _first_value(raw, "NEWCAPITALADER", "capital_adequacy_ratio")
            ),
            "loan_deposit_ratio": _to_float(_first_value(raw, "LTDRR", "loan_deposit_ratio")),
        }
    )
    return row


def _normalize_balance_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    report_date = _norm_date(_first_value(raw, "REPORT_DATE", "report_date"))
    notice_date = _norm_date(_first_value(raw, "NOTICE_DATE", "notice_date"))
    row: dict[str, Any] = dict(raw)
    row.update(
        {
            "report_date": report_date,
            "notice_date": notice_date,
            "report_type": _normalize_report_type(
                _first_value(raw, "REPORT_TYPE", "report_type"), report_date
            ),
            "goodwill": _to_float(_first_value(raw, "GOODWILL", "goodwill")),
            "total_assets": _to_float(_first_value(raw, "TOTAL_ASSETS", "total_assets")),
            "total_liabilities": _to_float(
                _first_value(raw, "TOTAL_LIABILITIES", "total_liabilities")
            ),
            "equity_parent": _to_float(_first_value(raw, "TOTAL_PARENT_EQUITY", "equity_parent")),
            "equity_total": _to_float(_first_value(raw, "TOTAL_EQUITY", "equity_total")),
            "monetary_funds": _to_float(_first_value(raw, "MONETARYFUNDS", "monetary_funds")),
            "inventory": _to_float(_first_value(raw, "INVENTORY", "inventory")),
            "notes_and_accounts_receivable": _to_float(
                _first_value(raw, "NOTE_ACCOUNTS_RECE", "notes_and_accounts_receivable")
            ),
            "loans_advances": _to_float(_first_value(raw, "LOAN_ADVANCE", "loans_advances")),
            "customer_deposits": _to_float(
                _first_value(raw, "ACCEPT_DEPOSIT", "customer_deposits")
            ),
        }
    )
    return row


def _normalize_income_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    report_date = _norm_date(_first_value(raw, "REPORT_DATE", "report_date"))
    notice_date = _norm_date(_first_value(raw, "NOTICE_DATE", "notice_date"))
    row: dict[str, Any] = dict(raw)
    row.update(
        {
            "report_date": report_date,
            "notice_date": notice_date,
            "report_type": _normalize_report_type(
                _first_value(raw, "REPORT_TYPE", "report_type"), report_date
            ),
            "operating_revenue": _to_float(
                _first_value(raw, "OPERATE_INCOME", "operating_revenue")
            ),
            "total_operating_revenue": _to_float(
                _first_value(raw, "TOTAL_OPERATE_INCOME", "total_operating_revenue")
            ),
            "operating_cost": _to_float(_first_value(raw, "OPERATE_COST", "operating_cost")),
            "net_profit_parent": _to_float(
                _first_value(raw, "PARENT_NETPROFIT", "net_profit_parent")
            ),
            "net_profit": _to_float(_first_value(raw, "NETPROFIT", "net_profit")),
            "eps_basic": _to_float(_first_value(raw, "BASIC_EPS", "eps_basic")),
            "interest_net_income": _to_float(
                _first_value(raw, "INTEREST_NI", "interest_net_income")
            ),
            "fee_commission_net_income": _to_float(
                _first_value(raw, "FEE_COMMISSION_NI", "fee_commission_net_income")
            ),
        }
    )
    return row


def _normalize_cashflow_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    report_date = _norm_date(_first_value(raw, "REPORT_DATE", "report_date"))
    notice_date = _norm_date(_first_value(raw, "NOTICE_DATE", "notice_date"))
    row: dict[str, Any] = dict(raw)
    row.update(
        {
            "report_date": report_date,
            "notice_date": notice_date,
            "report_type": _normalize_report_type(
                _first_value(raw, "REPORT_TYPE", "report_type"), report_date
            ),
            "operating_cashflow": _to_float(
                _first_value(raw, "NETCASH_OPERATE", "operating_cashflow")
            ),
            "investing_cashflow": _to_float(
                _first_value(raw, "NETCASH_INVEST", "investing_cashflow")
            ),
            "financing_cashflow": _to_float(
                _first_value(raw, "NETCASH_FINANCE", "financing_cashflow")
            ),
            "ending_cash_equivalents": _to_float(
                _first_value(raw, "END_CCE", "ending_cash_equivalents")
            ),
            "capex": _to_float(_first_value(raw, "CONSTRUCT_LONG_ASSET", "capex")),
        }
    )
    return row


def _normalize_profile_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    em2016 = _first_value(raw, "EM2016", "em2016")
    industry_csrc1 = _first_value(raw, "INDUSTRYCSRC1", "industry_csrc1")
    em2016_text = str(em2016).strip() if em2016 is not None else None
    industry_csrc1_text = str(industry_csrc1).strip() if industry_csrc1 is not None else None
    tdx30, pilot = map_em2016_to_tdx30(em2016_text)
    row: dict[str, Any] = dict(raw)
    row.update(
        {
            "org_name": _first_value(raw, "ORG_NAME", "org_name"),
            "em2016": em2016_text,
            "industry_csrc1": industry_csrc1_text,
            "main_business": _first_value(raw, "MAIN_BUSINESS", "main_business"),
            "business_scope": _first_value(raw, "BUSINESS_SCOPE", "business_scope"),
            "org_profile": _first_value(raw, "ORG_PROFILE", "org_profile"),
            "province": _first_value(raw, "PROVINCE", "province"),
            "reg_capital": _to_float(_first_value(raw, "REG_CAPITAL", "reg_capital")),
            "listing_date": _norm_date(_first_value(raw, "LISTING_DATE", "listing_date")),
            "is_bank": detect_is_bank(em2016_text, industry_csrc1_text),
            "tdx30_industry": tdx30,
            "pilot_supply_industry": pilot,
            "mapping_version": EM2016_MAPPING_VERSION,
        }
    )
    return row


def _normalize_main_business_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = dict(raw)
    row.update(
        {
            "report_date": _norm_date(_first_value(raw, "REPORT_DATE", "report_date")),
            "mainop_type": _first_value(raw, "MAINOP_TYPE", "mainop_type"),
            "item_name": _first_value(raw, "ITEM_NAME", "item_name"),
            "income": _to_float(_first_value(raw, "MAIN_BUSINESS_INCOME", "income")),
            "ratio": _to_float(_first_value(raw, "MBI_RATIO", "ratio")),
            "gross_profit_ratio": _to_float(
                _first_value(raw, "GROSS_RPOFIT_RATIO", "GROSS_PROFIT_RATIO", "gross_profit_ratio")
            ),
            "rank": _to_float(_first_value(raw, "RANK", "rank")),
        }
    )
    return row


def _normalize_unlock_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = dict(raw)
    row.update(
        {
            "free_date": _norm_date(_first_value(raw, "FREE_DATE", "free_date")),
            "total_shares_ratio": _to_float(
                _first_value(raw, "TOTALSHARES_RATIO", "total_shares_ratio")
            ),
            "free_ratio": _to_float(_first_value(raw, "FREE_RATIO", "free_ratio")),
            "lift_shares": _to_float(_first_value(raw, "LIFT_NUM", "LIFT_SHARES", "lift_shares")),
            "holder_name": _first_value(raw, "HOLDER_NAME", "holder_name"),
            "share_type": _first_value(raw, "SHARE_TYPE", "share_type"),
        }
    )
    return row


def _normalize_holder_change_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = dict(raw)
    row.update(
        {
            "notice_date": _norm_date(_first_value(raw, "NOTICE_DATE", "notice_date")),
            "direction": _first_value(raw, "DIRECTION", "CHANGE_DIRECTION", "direction"),
            "holder_name": _first_value(raw, "HOLDER_NAME", "SHAREHOLDER_NAME", "holder_name"),
            "change_shares": _to_float(
                _first_value(raw, "CHANGE_SHARES", "CHANGE_NUM", "change_shares")
            ),
            "change_ratio": _to_float(
                _first_value(raw, "CHANGE_RATIO", "CHANGE_RATIO_TOTAL", "change_ratio")
            ),
            "begin_date": _norm_date(_first_value(raw, "BEGIN_DATE", "begin_date")),
            "end_date": _norm_date(_first_value(raw, "END_DATE", "end_date")),
        }
    )
    return row


def _normalize_pledge_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = dict(raw)
    row.update(
        {
            "trade_date": _norm_date(_first_value(raw, "TRADE_DATE", "trade_date")),
            "pledge_ratio": _to_float(_first_value(raw, "PLEDGE_RATIO", "pledge_ratio")),
            "pledge_shares": _to_float(_first_value(raw, "PLEDGE_SHARES", "pledge_shares")),
            "holder_name": _first_value(raw, "HOLDER_NAME", "holder_name"),
        }
    )
    return row


def _normalize_forecast_row(raw: Mapping[str, Any]) -> dict[str, Any]:
    forecast_type = _first_value(
        raw,
        "FORECAST_TYPE",
        "PREDICT_TYPE",
        "PREDICT_FINANCE_CODE",
        "forecast_type",
    )
    forecast_content = _first_value(
        raw,
        "PREDICT_CONTENT",
        "FORECAST_CONTENT",
        "forecast_content",
    )
    row: dict[str, Any] = dict(raw)
    row.update(
        {
            "notice_date": _norm_date(_first_value(raw, "NOTICE_DATE", "notice_date")),
            "report_date": _norm_date(_first_value(raw, "REPORT_DATE", "report_date")),
            "forecast_type": forecast_type,
            "forecast_content": forecast_content,
            "forecast_indicator": _first_value(
                raw, "PREDICT_INDICATOR", "FORECAST_INDICATOR", "forecast_indicator"
            ),
            "change_reason": _first_value(
                raw, "CHANGE_REASON_EXPLAIN", "FORECAST_REASON", "change_reason"
            ),
        }
    )
    return row


def top_main_products(
    main_business: Mapping[str, Any] | None, limit: int = 5
) -> list[dict[str, Any]]:
    """Return the top main-business product rows (by rank, then income)."""

    if not main_business:
        return []
    raw_items = main_business.get("items")
    if not isinstance(raw_items, Sequence):
        return []
    rows = [dict(cast(Mapping[str, Any], item)) for item in raw_items if isinstance(item, Mapping)]
    if not rows:
        return []
    product_rows = [
        row for row in rows if "产品" in str(row.get("mainop_type") or row.get("MAINOP_TYPE") or "")
    ]
    pool = product_rows if product_rows else rows
    latest_dates = sorted({str(row.get("report_date")) for row in pool if row.get("report_date")})
    if latest_dates:
        latest = latest_dates[-1]
        latest_pool = [row for row in pool if str(row.get("report_date")) == latest]
        if latest_pool:
            pool = latest_pool

    def _sort_key(row: Mapping[str, Any]) -> tuple[float, float, str]:
        rank = _to_float(row.get("rank"))
        income = _to_float(row.get("income")) or 0.0
        return (
            rank if rank is not None else 1e9,
            -abs(income),
            str(row.get("item_name") or ""),
        )

    pool.sort(key=_sort_key)
    selected: list[dict[str, Any]] = []
    for row in pool[: max(0, limit)]:
        selected.append(
            {
                "report_date": row.get("report_date"),
                "mainop_type": row.get("mainop_type"),
                "item_name": row.get("item_name"),
                "income": row.get("income"),
                "ratio": row.get("ratio"),
                "gross_profit_ratio": row.get("gross_profit_ratio"),
                "rank": row.get("rank"),
            }
        )
    return selected


def _build_standard_facts(bundle: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Build IDEA-001 compatible ``standard_facts`` rows from normalized rows."""

    facts: list[dict[str, Any]] = []

    def _emit(
        *,
        secucode: str,
        dataset: str,
        row: Mapping[str, Any],
        account: str,
        value: Any,
    ) -> None:
        report_date = row.get("report_date")
        notice_date = row.get("notice_date")
        if not report_date or value is None:
            return
        facts.append(
            {
                "secucode": secucode,
                "report_date": report_date,
                "notice_date": notice_date,
                "standard_account": account,
                "value_text": str(value),
                "status": "MAPPED",
                "source_dataset": dataset,
            }
        )

    secucode = str(bundle.get("secucode") or "")
    is_bank = bool(bundle.get("is_bank"))
    main_dataset = "RPT_F10_FINANCE_MAINFINADATA"
    main_map: tuple[tuple[str, str], ...] = (
        ("net_profit_adjusted", "net_profit_adjusted"),
        ("roe_weighted", "roe_weighted"),
        ("gross_margin", "gross_margin"),
        ("debt_ratio", "debt_ratio"),
        ("cash_per_share", "cash_per_share"),
        ("eps_basic", "eps_basic"),
    )
    for row in cast(list[Mapping[str, Any]], bundle.get("main_indicators") or []):
        for account, key in main_map:
            _emit(
                secucode=secucode,
                dataset=main_dataset,
                row=row,
                account=account,
                value=row.get(key),
            )

    balance_dataset = "RPT_F10_FINANCE_BBALANCE" if is_bank else "RPT_F10_FINANCE_GBALANCE"
    balance_map: tuple[tuple[str, str], ...] = (
        ("goodwill", "goodwill"),
        ("total_assets", "total_assets"),
        ("total_liabilities", "total_liabilities"),
        ("equity_parent", "equity_parent"),
        ("equity_total", "equity_total"),
        ("monetary_funds", "monetary_funds"),
        ("inventory", "inventory"),
        ("notes_and_accounts_receivable", "notes_and_accounts_receivable"),
        ("loans_advances", "loans_advances"),
        ("customer_deposits", "customer_deposits"),
    )
    for row in cast(list[Mapping[str, Any]], bundle.get("balance_sheet") or []):
        for account, key in balance_map:
            _emit(
                secucode=secucode,
                dataset=balance_dataset,
                row=row,
                account=account,
                value=row.get(key),
            )

    income_dataset = "RPT_F10_FINANCE_BINCOME" if is_bank else "RPT_F10_FINANCE_GINCOME"
    income_map: tuple[tuple[str, str], ...] = (
        ("total_operating_revenue", "total_operating_revenue"),
        ("operating_revenue", "operating_revenue"),
        ("operating_cost", "operating_cost"),
        ("net_profit", "net_profit"),
        ("net_profit_parent", "net_profit_parent"),
        ("eps_basic", "eps_basic"),
        ("interest_net_income", "interest_net_income"),
        ("fee_commission_net_income", "fee_commission_net_income"),
    )
    for row in cast(list[Mapping[str, Any]], bundle.get("income_statement") or []):
        for account, key in income_map:
            _emit(
                secucode=secucode,
                dataset=income_dataset,
                row=row,
                account=account,
                value=row.get(key),
            )

    cash_dataset = "RPT_F10_FINANCE_BCASHFLOW" if is_bank else "RPT_F10_FINANCE_GCASHFLOW"
    cash_map: tuple[tuple[str, str], ...] = (
        ("operating_cashflow", "operating_cashflow"),
        ("capex", "capex"),
        ("investing_cashflow", "investing_cashflow"),
        ("financing_cashflow", "financing_cashflow"),
        ("ending_cash_equivalents", "ending_cash_equivalents"),
    )
    for row in cast(list[Mapping[str, Any]], bundle.get("cashflow_statement") or []):
        for account, key in cash_map:
            _emit(
                secucode=secucode,
                dataset=cash_dataset,
                row=row,
                account=account,
                value=row.get(key),
            )
    return facts


# --------------------------------------------------------------------------- #
# Default HTTP transport
# --------------------------------------------------------------------------- #
def default_http_get(url: str, timeout_s: float) -> bytes:
    """Minimal stdlib GET returning raw bytes (raises on HTTP/network errors)."""

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
            ),
            "Accept": "application/json,text/plain,*/*",
            "Referer": "https://data.eastmoney.com/",
        },
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=timeout_s) as response:  # noqa: S310
        data: bytes = response.read()
    return data


# --------------------------------------------------------------------------- #
# Fetcher
# --------------------------------------------------------------------------- #
class EastmoneyF10Fetcher:
    """Serial, rate-limited Eastmoney F10 fetcher with injectable transport."""

    def __init__(
        self,
        *,
        http_get: HttpGet | None = None,
        timeout_s: float = 15.0,
        min_interval_s: float = 0.35,
        max_retries: int = 2,
        backoff_base_s: float = 0.5,
        max_consecutive_failures: int = 5,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.http_get: HttpGet = http_get if http_get is not None else default_http_get
        self.timeout_s = timeout_s
        self.min_interval_s = min_interval_s
        self.max_retries = max(0, max_retries)
        self.backoff_base_s = backoff_base_s
        self.max_consecutive_failures = max(1, max_consecutive_failures)
        self.sleep_fn = sleep_fn
        self.monotonic_fn = monotonic_fn
        self._last_request_at: float | None = None
        self._consecutive_failures = 0

    # ---- low-level transport ------------------------------------------- #
    def _throttle(self) -> None:
        if self.min_interval_s <= 0:
            self._last_request_at = self.monotonic_fn()
            return
        now = self.monotonic_fn()
        if self._last_request_at is not None:
            elapsed = now - self._last_request_at
            remaining = self.min_interval_s - elapsed
            if remaining > 0:
                self.sleep_fn(remaining)
        self._last_request_at = self.monotonic_fn()

    def _circuit_open(self) -> bool:
        return self._consecutive_failures >= self.max_consecutive_failures

    def _request_bytes(self, url: str) -> tuple[bytes | None, str | None, int | None]:
        if self._circuit_open():
            return None, "CIRCUIT_OPEN", None
        last_error: str | None = None
        last_status: int | None = None
        for attempt in range(self.max_retries + 1):
            self._throttle()
            try:
                data = self.http_get(url, self.timeout_s)
                self._consecutive_failures = 0
                return data, None, None
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                last_status = status
                last_error = f"HTTP_{status}"
                retryable = status == 429 or status >= 500
                if retryable and attempt < self.max_retries:
                    self.sleep_fn(self.backoff_base_s * (2**attempt))
                    continue
                self._consecutive_failures += 1
                return None, last_error, last_status
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < self.max_retries:
                    self.sleep_fn(self.backoff_base_s * (2**attempt))
                    continue
                self._consecutive_failures += 1
                return None, last_error, None
            except Exception as exc:  # noqa: BLE001 - injected transports may raise anything
                last_error = f"{type(exc).__name__}: {exc}"
                self._consecutive_failures += 1
                return None, last_error, None
        return None, last_error, last_status

    # ---- endpoint helpers ---------------------------------------------- #
    @staticmethod
    def _meta(
        status: str,
        *,
        business_code: int | None = None,
        message: str | None = None,
        rows: int = 0,
        error: str | None = None,
        http_status: int | None = None,
    ) -> dict[str, Any]:
        meta: dict[str, Any] = {"status": status, "rows": rows}
        if business_code is not None:
            meta["business_code"] = business_code
        if message:
            meta["message"] = message
        if error:
            meta["error"] = error
        if http_status is not None:
            meta["http_status"] = http_status
        return meta

    def _datacenter_get(self, url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        raw, error, http_status = self._request_bytes(url)
        if raw is None:
            return [], self._meta("ERROR", error=error, http_status=http_status)
        try:
            payload: Any = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return [], self._meta("SCHEMA_ERROR", error=f"JSON_DECODE: {exc}")
        if not isinstance(payload, Mapping):
            return [], self._meta("SCHEMA_ERROR", error="PAYLOAD_NOT_OBJECT")
        payload_map = cast(Mapping[str, Any], payload)
        raw_code = payload_map.get("code")
        business_code: int | None
        if raw_code is None:
            business_code = 0 if payload_map.get("success") is True else None
        else:
            try:
                business_code = int(raw_code)
            except TypeError, ValueError:
                business_code = None
        message_raw = payload_map.get("message")
        message = str(message_raw) if message_raw is not None else None
        if business_code == 9501:
            return [], self._meta(
                "SCHEMA_ERROR",
                business_code=9501,
                message=message or "SCHEMA_ERROR",
            )
        if business_code == 9201:
            return [], self._meta("EMPTY", business_code=9201, message=message or "EMPTY")
        if business_code != 0:
            return [], self._meta(
                "ERROR",
                business_code=business_code,
                message=message,
                error=f"BUSINESS_CODE_{business_code}",
            )
        result = payload_map.get("result")
        if result is None:
            return [], self._meta("EMPTY", business_code=0, message=message or "NO_RESULT")
        if not isinstance(result, Mapping):
            return [], self._meta("SCHEMA_ERROR", business_code=0, error="RESULT_NOT_OBJECT")
        result_map = cast(Mapping[str, Any], result)
        data = result_map.get("data")
        if data is None:
            return [], self._meta("EMPTY", business_code=0, message=message or "NO_DATA")
        if not isinstance(data, list):
            return [], self._meta("SCHEMA_ERROR", business_code=0, error="DATA_NOT_LIST")
        rows = [dict(cast(Mapping[str, Any], item)) for item in data if isinstance(item, Mapping)]
        status = "OK" if rows else "EMPTY"
        return rows, self._meta(status, business_code=0, rows=len(rows), message=message)

    def _emweb_get(self, url: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        raw, error, http_status = self._request_bytes(url)
        if raw is None:
            return None, self._meta("ERROR", error=error, http_status=http_status)
        if raw[:2] == b"\x1f\x8b":
            try:
                raw = gzip.decompress(raw)
            except OSError as exc:
                return None, self._meta("SCHEMA_ERROR", error=f"GZIP_DECODE: {exc}")
        try:
            payload: Any = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return None, self._meta("SCHEMA_ERROR", error=f"JSON_DECODE: {exc}")
        if not isinstance(payload, Mapping):
            return None, self._meta("SCHEMA_ERROR", error="PAYLOAD_NOT_OBJECT")
        payload_map = dict(cast(Mapping[str, Any], payload))
        if not payload_map:
            return payload_map, self._meta("EMPTY", rows=0)
        return payload_map, self._meta("OK", rows=len(payload_map))

    # ---- URL builders --------------------------------------------------- #
    @staticmethod
    def _datacenter_web_url(
        report_name: str,
        *,
        filter_expr: str,
        page_size: int,
        sort_columns: str | None = None,
        sort_types: str | None = None,
    ) -> str:
        encoded_filter = urllib.parse.quote(filter_expr, safe="()=")
        url = (
            f"{DATACENTER_WEB_BASE}?reportName={report_name}&columns=ALL"
            f"&filter={encoded_filter}&pageNumber=1&pageSize={page_size}"
        )
        if sort_columns:
            url += f"&sortColumns={sort_columns}"
        if sort_types:
            url += f"&sortTypes={sort_types}"
        url += "&source=WEB&client=WEB"
        return url

    @staticmethod
    def _securities_url(report_type: str, sty: str, secucode: str, page_size: int) -> str:
        encoded_filter = urllib.parse.quote(f'(SECUCODE="{secucode}")', safe="()=")
        return (
            f"{DATACENTER_SECURITIES_BASE}?type={report_type}&sty={sty}"
            f"&filter={encoded_filter}&p=1&ps={page_size}&sr=-1&st=REPORT_DATE"
        )

    # ---- individual endpoints ------------------------------------------ #
    def _fetch_company_profile(self, secucode: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        url = self._datacenter_web_url(
            "RPT_F10_BASIC_ORGINFO",
            filter_expr=f'(SECUCODE="{secucode}")',
            page_size=1,
        )
        rows, meta = self._datacenter_get(url)
        if not rows:
            return None, meta
        return _normalize_profile_row(rows[0]), meta

    def _fetch_main_indicators(self, secucode: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        url = self._securities_url(
            "RPT_F10_FINANCE_MAINFINADATA", _STY_MAIN_INDICATORS, secucode, 16
        )
        rows, meta = self._datacenter_get(url)
        return [_normalize_main_indicator_row(row) for row in rows], meta

    def _fetch_bank_indicators(self, secucode: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        url = self._securities_url(
            "RPT_F10_FINANCE_MAINFINADATA", _STY_BANK_INDICATORS, secucode, 16
        )
        rows, meta = self._datacenter_get(url)
        return [_normalize_bank_indicator_row(row) for row in rows], meta

    def _fetch_statement(
        self,
        report_type: str,
        sty: str,
        secucode: str,
        normalizer: Callable[[Mapping[str, Any]], dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        url = self._securities_url(report_type, sty, secucode, 16)
        rows, meta = self._datacenter_get(url)
        return [normalizer(row) for row in rows], meta

    def _fetch_main_business(self, emweb_code: str) -> tuple[dict[str, Any], dict[str, Any]]:
        url = f"{EMWEB_BASE}?code={emweb_code}"
        payload, meta = self._emweb_get(url)
        if payload is None:
            return {"items": [], "latest_commentary": None, "latest_commentary_text": None}, meta
        raw_zygcfx = payload.get("zygcfx")
        items: list[dict[str, Any]] = []
        if isinstance(raw_zygcfx, list):
            items = [
                _normalize_main_business_row(cast(Mapping[str, Any], item))
                for item in raw_zygcfx
                if isinstance(item, Mapping)
            ]
        raw_jyps = payload.get("jyps")
        commentary: dict[str, Any] | None = None
        commentary_candidates: list[Mapping[str, Any]] = []
        if isinstance(raw_jyps, Mapping):
            commentary_candidates = [cast(Mapping[str, Any], raw_jyps)]
        elif isinstance(raw_jyps, list):
            commentary_candidates = [
                cast(Mapping[str, Any], item) for item in raw_jyps if isinstance(item, Mapping)
            ]
        if commentary_candidates:
            commentary_candidates_sorted = sorted(
                commentary_candidates,
                key=lambda item: str(item.get("REPORT_DATE") or item.get("report_date") or ""),
            )
            commentary = dict(commentary_candidates_sorted[-1])
        commentary_text = None
        if commentary is not None:
            for key in ("BUSINESS_REVIEW", "MAIN_BUSINESS", "BUSINESS_ANALYSIS", "REVIEW"):
                value = commentary.get(key)
                if isinstance(value, str) and value.strip():
                    commentary_text = value.strip()
                    break
        if meta["status"] == "OK" and not items and commentary is None:
            meta = dict(meta)
            meta["status"] = "EMPTY"
            meta["rows"] = 0
        else:
            meta = dict(meta)
            meta["rows"] = len(items)
        return {
            "items": items,
            "latest_commentary": commentary,
            "latest_commentary_text": commentary_text,
        }, meta

    def _fetch_supply_endpoint(
        self,
        *,
        report_name: str,
        code6: str,
        page_size: int,
        sort_columns: str,
        normalizer: Callable[[Mapping[str, Any]], dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        url = self._datacenter_web_url(
            report_name,
            filter_expr=f'(SECURITY_CODE="{code6}")',
            page_size=page_size,
            sort_columns=sort_columns,
            sort_types="-1",
        )
        rows, meta = self._datacenter_get(url)
        return [normalizer(row) for row in rows], meta

    # ---- public API ----------------------------------------------------- #
    def fetch(self, code: str, *, now: datetime | None = None) -> dict[str, Any]:
        """Fetch the full F10 bundle for one A-share code."""

        code6 = normalize_code(code)
        secucode = to_secucode(code6)
        emweb_code = to_emweb_code(code6)
        if secucode is None or emweb_code is None:
            raise ValueError(f"unsupported A-share code prefix: {code!r}")

        fetched_dt = now if now is not None else datetime.now(UTC)
        if fetched_dt.tzinfo is None:
            fetched_dt = fetched_dt.replace(tzinfo=UTC)
        fetched_at = fetched_dt.isoformat(timespec="seconds")
        observed_at = fetched_dt.date().isoformat()

        endpoint_status: dict[str, dict[str, Any]] = {}
        warnings: list[str] = []

        profile, profile_meta = self._fetch_company_profile(secucode)
        endpoint_status["company_profile"] = profile_meta
        if profile_meta["status"] == "SCHEMA_ERROR":
            warnings.append(f"company_profile SCHEMA_ERROR: {profile_meta.get('error')}")
        is_bank = bool(profile.get("is_bank")) if profile is not None else False

        main_rows, main_meta = self._fetch_main_indicators(secucode)
        endpoint_status["main_indicators"] = main_meta
        if main_meta["status"] == "SCHEMA_ERROR":
            warnings.append(f"main_indicators SCHEMA_ERROR: {main_meta.get('error')}")

        bank_rows: list[dict[str, Any]] = []
        if is_bank:
            bank_rows, bank_meta = self._fetch_bank_indicators(secucode)
            endpoint_status["bank_indicators"] = bank_meta
            if bank_meta["status"] == "SCHEMA_ERROR":
                warnings.append(f"bank_indicators SCHEMA_ERROR: {bank_meta.get('error')}")
        else:
            endpoint_status["bank_indicators"] = self._meta("SKIPPED_NOT_BANK")

        if is_bank:
            balance_meta_pair = self._fetch_statement(
                "RPT_F10_FINANCE_BBALANCE",
                _STY_BBALANCE,
                secucode,
                _normalize_balance_row,
            )
            income_meta_pair = self._fetch_statement(
                "RPT_F10_FINANCE_BINCOME",
                _STY_BINCOME,
                secucode,
                _normalize_income_row,
            )
            cash_meta_pair = self._fetch_statement(
                "RPT_F10_FINANCE_BCASHFLOW",
                _STY_BCASHFLOW,
                secucode,
                _normalize_cashflow_row,
            )
        else:
            balance_meta_pair = self._fetch_statement(
                "RPT_F10_FINANCE_GBALANCE",
                _STY_GBALANCE,
                secucode,
                _normalize_balance_row,
            )
            income_meta_pair = self._fetch_statement(
                "RPT_F10_FINANCE_GINCOME",
                _STY_GINCOME,
                secucode,
                _normalize_income_row,
            )
            cash_meta_pair = self._fetch_statement(
                "RPT_F10_FINANCE_GCASHFLOW",
                _STY_GCASHFLOW,
                secucode,
                _normalize_cashflow_row,
            )
        balance_rows, balance_meta = balance_meta_pair
        income_rows, income_meta = income_meta_pair
        cash_rows, cash_meta = cash_meta_pair
        endpoint_status["balance_sheet"] = balance_meta
        endpoint_status["income_statement"] = income_meta
        endpoint_status["cashflow_statement"] = cash_meta
        for label, meta in (
            ("balance_sheet", balance_meta),
            ("income_statement", income_meta),
            ("cashflow_statement", cash_meta),
        ):
            if meta["status"] == "SCHEMA_ERROR":
                warnings.append(f"{label} SCHEMA_ERROR: {meta.get('error')}")

        main_business, main_business_meta = self._fetch_main_business(emweb_code)
        endpoint_status["main_business"] = main_business_meta
        if main_business_meta["status"] == "SCHEMA_ERROR":
            warnings.append(f"main_business SCHEMA_ERROR: {main_business_meta.get('error')}")

        unlocks_rows, unlocks_meta = self._fetch_supply_endpoint(
            report_name="RPT_LIFT_STAGE",
            code6=code6,
            page_size=20,
            sort_columns="FREE_DATE",
            normalizer=_normalize_unlock_row,
        )
        holder_rows, holder_meta = self._fetch_supply_endpoint(
            report_name="RPT_SHARE_HOLDER_INCREASE",
            code6=code6,
            page_size=20,
            sort_columns="NOTICE_DATE",
            normalizer=_normalize_holder_change_row,
        )
        pledge_rows, pledge_meta = self._fetch_supply_endpoint(
            report_name="RPT_CSDC_LIST",
            code6=code6,
            page_size=8,
            sort_columns="TRADE_DATE",
            normalizer=_normalize_pledge_row,
        )
        forecast_rows, forecast_meta = self._fetch_supply_endpoint(
            report_name="RPT_PUBLIC_OP_NEWPREDICT",
            code6=code6,
            page_size=12,
            sort_columns="NOTICE_DATE",
            normalizer=_normalize_forecast_row,
        )
        endpoint_status["unlocks"] = unlocks_meta
        endpoint_status["holder_changes"] = holder_meta
        endpoint_status["pledges"] = pledge_meta
        endpoint_status["forecasts"] = forecast_meta
        for label, meta in (
            ("unlocks", unlocks_meta),
            ("holder_changes", holder_meta),
            ("pledges", pledge_meta),
            ("forecasts", forecast_meta),
        ):
            if meta["status"] == "SCHEMA_ERROR":
                warnings.append(f"{label} SCHEMA_ERROR: {meta.get('error')}")

        bundle: dict[str, Any] = {
            "schema": F10_BUNDLE_SCHEMA,
            "code": code6,
            "secucode": secucode,
            "emweb_code": emweb_code,
            "fetched_at": fetched_at,
            "observed_at": observed_at,
            "mapping_version": EM2016_MAPPING_VERSION,
            "is_bank": is_bank,
            "endpoint_status": endpoint_status,
            "company_profile": profile,
            "main_business": main_business,
            "main_indicators": main_rows,
            "bank_indicators": bank_rows,
            "balance_sheet": balance_rows,
            "income_statement": income_rows,
            "cashflow_statement": cash_rows,
            "supply_events": {
                "unlocks": {
                    "pit_mode": "PIT_LIMITED_NO_ANNOUNCE_DATE",
                    "rows": unlocks_rows,
                    "endpoint_status": unlocks_meta["status"],
                    "endpoint_meta": unlocks_meta,
                    "observed_at": observed_at,
                },
                "holder_changes": {
                    "pit_mode": "PIT_STRICT_NOTICE_DATE",
                    "rows": holder_rows,
                    "endpoint_status": holder_meta["status"],
                    "endpoint_meta": holder_meta,
                    "observed_at": observed_at,
                },
                "pledges": {
                    "pit_mode": "PIT_LIMITED_NO_ANNOUNCE_DATE",
                    "rows": pledge_rows,
                    "endpoint_status": pledge_meta["status"],
                    "endpoint_meta": pledge_meta,
                    "observed_at": observed_at,
                },
                "forecasts": {
                    "pit_mode": "PIT_STRICT_NOTICE_DATE",
                    "rows": forecast_rows,
                    "endpoint_status": forecast_meta["status"],
                    "endpoint_meta": forecast_meta,
                    "observed_at": observed_at,
                },
            },
            "warnings": warnings,
        }
        bundle["standard_facts"] = _build_standard_facts(bundle)
        return bundle


__all__ = [
    "DATACENTER_SECURITIES_BASE",
    "DATACENTER_WEB_BASE",
    "EM2016_MAPPING_VERSION",
    "EM2016_TO_TDX30_V1",
    "EMWEB_BASE",
    "F10_BUNDLE_SCHEMA",
    "PILOT_SUPPLY_INDUSTRIES",
    "TDX30_INDUSTRIES",
    "EastmoneyF10Fetcher",
    "default_http_get",
    "detect_is_bank",
    "map_em2016_to_tdx30",
    "normalize_code",
    "to_emweb_code",
    "to_secucode",
    "top_main_products",
]

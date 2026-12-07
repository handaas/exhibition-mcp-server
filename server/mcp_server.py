# 全局导入
import json
import os
import re
import sys
import time
from datetime import date, datetime
from hashlib import md5
from typing import Annotated, Any, Optional

import requests
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from pydantic import Field
import threading
from requests.adapters import HTTPAdapter

load_dotenv()

INSTRUCTIONS = """展会行业情报服务。

工具选择：
- 按企业名称/品牌/产品/行业找企业：exhibition_bigdata_fuzzy_search
- 查某企业参加过哪些展会：exhibition_bigdata_exhibition_participation
- 按城市/展馆找场馆：exhibition_bigdata_exhibition_venue_search
- 按展会名称/展品范围找展会；按城市找展会时使用 region 参数：exhibition_bigdata_exhibition_search
- 按地区/行业/参展次数筛选参展商：exhibition_bigdata_exhibitor_search
- 已知展会ID，查该展会参展企业：exhibition_bigdata_exhibition_exhibitors

通用约定：
- pageIndex/pageSize 都是整数；pageIndex 从1开始，pageSize 是“每页返回条数”（1-50），不是结束位置或偏移量。
- total 若达到上游显示上限（企业模糊搜索1000、展会搜索10000、参展商搜索100001），只代表“至少这么多”，不代表精确总数；以 meta.returnedCount、meta.hasMore 和分页结果为准。
- 城市名不要直接塞进企业/展会搜索的 matchKeyword；展会按城市检索请用 region 参数。
- 错误返回包含 code、error、field、allowed、hint、meta.upstreamRequestId；EMPTY_RESULT 表示无数据，不是服务异常；
  PERMISSION_DENIED 表示 HTTP 401/403 凭证或产品权限不足。"""

mcp = FastMCP("展会行业情报", instructions=INSTRUCTIONS, dependencies=["python-dotenv", "requests"])

INTEGRATOR_ID = os.environ.get("INTEGRATOR_ID")
SECRET_ID = os.environ.get("SECRET_ID")
SECRET_KEY = os.environ.get("SECRET_KEY")

MAX_PAGE_SIZE = 50
REQUEST_TIMEOUT_SECONDS = 30
RETRY_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 0.5
MAX_RESPONSE_CHARS = 48_000
FAIR_TOTAL_CAP = 10_000
FUZZY_TOTAL_CAP = 1_000
EXHIBITOR_TOTAL_CAP = 100_001

PRODUCT_PARTICIPATION = "66a26918ff3066996ecc6471"
PRODUCT_FUZZY_SEARCH = "675cea1f0e009a9ea37edaa1"
PRODUCT_VENUE_SEARCH = "66e2d2ca428a1f4cd69c1083"
PRODUCT_FAIR_SEARCH = "66a0f6ca477cbe5f7605973f"
PRODUCT_EXHIBITORS = "66a2684651cde0f1e3aeff5a"
PRODUCT_EXHIBITOR_SEARCH = "66d5b7e0537c3f61d646c473"

ERROR_CODES = {
    "CONFIG_ERROR",
    "PARAM_INVALID",
    "UPSTREAM_PARAM_INVALID",
    "UPSTREAM_ERROR",
    "UPSTREAM_INVALID_RESPONSE",
    "NETWORK_ERROR",
    "HTTP_ERROR",
    "PERMISSION_DENIED",
    "PRODUCT_UNAVAILABLE",
}
RETRYABLE_HTTP_STATUS = {429, 500, 502, 503, 504}

FAIR_FILTER_VALUES = ["5场以下", "5-10场", "10-20场", "20-50场", "50-100场", "100场以上"]
KEYWORD_TYPE_VALUES = ["name", "nameId", "regNumber", "socialCreditCode"]

# 纯地区关键词会被上游按“参数错误”拒绝；这里仅用于提前给出可修正的提示。
PROVINCE_NAMES = {
    "北京", "上海", "天津", "重庆", "河北", "山西", "辽宁", "吉林", "黑龙江",
    "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南",
    "广东", "海南", "四川", "贵州", "云南", "陕西", "甘肃", "青海", "台湾",
    "内蒙古", "广西", "西藏", "宁夏", "新疆", "香港", "澳门",
}
COMMON_CITY_NAMES = {
    "厦门", "宁德", "深圳", "广州", "杭州", "南京", "苏州", "成都", "武汉",
    "西安", "青岛", "宁波", "大连", "无锡", "佛山", "东莞", "珠海", "福州",
    "泉州", "漳州", "南昌", "长沙", "郑州", "济南", "合肥", "昆明", "贵阳",
    "南宁", "海口", "三亚", "石家庄", "太原", "沈阳", "长春", "哈尔滨",
    "兰州", "西宁", "银川", "乌鲁木齐", "呼和浩特", "拉萨",
}
REGION_SUFFIXES = ("省", "市", "自治区", "特别行政区", "地区", "自治州", "盟")


def _error(
    code: str,
    message: str,
    *,
    field: Optional[str] = None,
    allowed: Any = None,
    hint: Optional[str] = None,
    retryable: bool = False,
    upstream_code: Optional[str] = None,
    upstream_message: Optional[str] = None,
    request_id: Optional[str] = None,
    request_params: Optional[dict] = None,
    attempts: Optional[int] = None,
    extra: Optional[dict] = None,
) -> dict:
    """构造带字段定位、合法取值和上游请求ID的结构化错误。"""
    result: dict[str, Any] = {"code": code, "error": message}
    if field:
        result["field"] = field
    if allowed is not None:
        result["allowed"] = allowed
    if hint:
        result["hint"] = hint
    if retryable:
        result["retryable"] = True

    meta: dict[str, Any] = {}
    if upstream_code is not None:
        meta["upstreamCode"] = upstream_code
    if upstream_message:
        meta["upstreamMessage"] = upstream_message
    if request_id:
        meta["upstreamRequestId"] = request_id
    if request_params is not None:
        meta["requestParams"] = request_params
    if attempts is not None:
        meta["attempts"] = attempts
    if meta:
        result["meta"] = meta
    if extra:
        result.update(extra)
    return result


def _empty_result(
    message: str = "查询数据为空",
    *,
    upstream_code: Optional[str] = None,
    request_id: Optional[str] = None,
    meta: Optional[dict] = None,
) -> dict:
    """空结果是成功语义，不能和参数错误/服务异常混为一谈。"""
    result_meta = {"empty": True}
    if upstream_code:
        result_meta["upstreamCode"] = upstream_code
    if request_id:
        result_meta["upstreamRequestId"] = request_id
    if meta:
        result_meta.update(meta)
    return {
        "total": 0,
        "resultList": [],
        "code": "EMPTY_RESULT",
        "message": message or "查询数据为空",
        "meta": result_meta,
    }


def _is_error(result: Any) -> bool:
    return isinstance(result, dict) and (
        result.get("code") in ERROR_CODES
        or ("error" in result and "resultList" not in result)
    )


def _coerce_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        return int(value.strip())
    return None


def _validate_pagination(page_index: Any, page_size: Any) -> tuple[Optional[int], Optional[int], Optional[dict]]:
    """pageIndex/pageSize 都是整数；pageSize 是每页条数，不是结束位置。"""
    index = _coerce_int(page_index)
    size = _coerce_int(page_size)
    if index is None or index < 1:
        return None, None, _error(
            "PARAM_INVALID",
            "pageIndex 必须为从1开始的整数页码",
            field="pageIndex",
            allowed=">=1 的整数",
            hint="pageIndex 是页码，不是偏移量；第一页传 1。",
        )
    if size is None or not 1 <= size <= MAX_PAGE_SIZE:
        return None, None, _error(
            "PARAM_INVALID",
            f"pageSize 必须为1到{MAX_PAGE_SIZE}之间的整数",
            field="pageSize",
            allowed=f"1-{MAX_PAGE_SIZE} 的整数",
            hint="pageSize 是每页返回条数，不是分页结束位置；需要更多数据请增大 pageIndex。",
        )
    return index, size, None


def _validate_required_text(value: Any, field: str, *, min_length: int = 1, hint: Optional[str] = None) -> tuple[Optional[str], Optional[dict]]:
    if not isinstance(value, str) or not value.strip():
        return None, _error(
            "PARAM_INVALID",
            f"{field} 必须为非空字符串",
            field=field,
            hint=hint,
        )
    text = value.strip()
    if len(text) < min_length:
        return None, _error(
            "PARAM_INVALID",
            f"{field} 至少需要 {min_length} 个字符",
            field=field,
            allowed=f"长度 >= {min_length}",
            hint=hint,
        )
    return text, None


def _looks_like_region_keyword(value: str) -> bool:
    text = value.strip()
    if not text:
        return False
    if text in PROVINCE_NAMES or text in COMMON_CITY_NAMES:
        return True
    if any(text.endswith(suffix) for suffix in REGION_SUFFIXES) and len(text) <= 10:
        return True
    parts = [part for part in re.split(r"[,，\s]+", text) if part]
    return len(parts) > 1 and all(
        part in PROVINCE_NAMES or part in COMMON_CITY_NAMES or any(part.endswith(s) for s in REGION_SUFFIXES)
        for part in parts
    )


def _parse_date(value: Any) -> Optional[date]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("/", "-")[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _validate_date(value: Any, field: str) -> tuple[Optional[date], Optional[dict]]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, None
    parsed = _parse_date(value)
    if parsed is None:
        return None, _error(
            "PARAM_INVALID",
            f"{field} 日期格式必须为 yyyy-mm-dd",
            field=field,
            allowed="yyyy-mm-dd，例如 2025-01-01",
        )
    return parsed, None


def _normalize_region(region: str) -> Optional[dict]:
    parts = [part.strip() for part in re.split(r"[,，\s]+", region.strip()) if part.strip()]
    if not parts:
        return None
    city = parts[-1]
    province = parts[0]
    city_core = re.sub(r"(市|地区|自治州|盟)$", "", city)
    province_core = re.sub(r"(省|市|自治区|特别行政区)$", "", province)
    terms = []
    for term in (city, city_core, province, province_core):
        if term and term not in terms:
            terms.append(term)
    # 同时给了省和市时，以市为准；否则“福建省,厦门市”会把福州企业也匹配进来。
    if len(parts) >= 2 and city_core != province_core:
        match_terms = [term for term in (city, city_core) if term]
    else:
        match_terms = terms
    return {
        "raw": ",".join(parts),
        "parts": parts,
        "city": city,
        "city_core": city_core,
        "province": province,
        "province_core": province_core,
        "terms": terms,
        "match_terms": match_terms,
    }


def _region_variants(region: str) -> list[str]:
    """上游对地区格式敏感；只在参数错误时按以下顺序尝试。"""
    info = _normalize_region(region)
    raw = region.strip()
    # 四个直辖市保留原有行为：优先传 "北京"/"上海"/"天津"/"重庆"，避免先撞一次 "北京市"。
    primary = raw.replace("市", "") if raw in {"北京市", "上海市", "天津市", "重庆市"} else raw
    variants: list[str] = [primary]
    if info:
        variants.extend([
            info["city"],
            info["city_core"],
            info["province"],
            info["province_core"],
            f'{info["province"]} {info["city"]}',
            f'{info["province_core"]},{info["city_core"]}',
        ])
    variants.append(raw.replace(",", " ").replace("，", " "))
    seen = set()
    ordered = []
    for variant in variants:
        variant = variant.strip()
        if variant and variant not in seen:
            seen.add(variant)
            ordered.append(variant)
    return ordered


def _collect_texts(value: Any, *, depth: int = 0, limit: int = 200) -> list[str]:
    texts: list[str] = []

    def walk(node: Any, current_depth: int) -> None:
        if len(texts) >= limit or current_depth > 6:
            return
        if isinstance(node, str):
            texts.append(node[:2000])
        elif isinstance(node, dict):
            for key, child in node.items():
                if key == "fairExhibitsRange":
                    continue
                walk(child, current_depth + 1)
        elif isinstance(node, list):
            for child in node[:50]:
                walk(child, current_depth + 1)

    walk(value, depth)
    return texts


def _contains_any(text: str, terms: list[str]) -> bool:
    lowered = text.lower()
    return any(term.lower() in lowered for term in terms if term)


def _fair_matches_region(item: dict, terms: list[str]) -> bool:
    # 优先用展会名称/展馆名称，避免描述中提到城市但展会在外地的误命中。
    text = " ".join(str(item.get(key) or "") for key in ("fairName", "fairPavilion"))
    return _contains_any(text, terms)


def _fair_in_range(item: dict, begin: Optional[date], end: Optional[date]) -> bool:
    fair_begin = _parse_date(item.get("fairBeginTime"))
    if fair_begin is None:
        return False
    fair_end = _parse_date(item.get("fairEndTime")) or fair_begin
    if begin is not None and fair_end < begin:
        return False
    if end is not None and fair_begin > end:
        return False
    return True


def _exhibitor_matches_keyword(item: dict, keyword: str) -> bool:
    # 企业名关键词只匹配企业信息，不用 latestFair 的展会名称，避免“参展过医疗器械展”被误判为医疗器械企业。
    enterprise_info = item.get("enterpriseInfo")
    source = enterprise_info if enterprise_info else {
        key: value for key, value in item.items() if key not in {"latestFair", "fairExhibitsRange"}
    }
    text = "\n".join(_collect_texts(source))
    return keyword.lower() in text.lower()


def _exhibitor_matches_region(item: dict, terms: list[str]) -> bool:
    enterprise_info = item.get("enterpriseInfo")
    source = enterprise_info if enterprise_info else {
        key: value for key, value in item.items() if key not in {"latestFair", "fairExhibitsRange"}
    }
    text = "\n".join(_collect_texts(source))
    return _contains_any(text, terms)


def _exhibitor_identity(item: dict) -> Any:
    info = item.get("enterpriseInfo")
    if isinstance(info, dict):
        return info.get("nameId") or info.get("name")
    if isinstance(info, list) and info and isinstance(info[0], dict):
        return info[0].get("nameId") or info[0].get("name")
    return item.get("nameId") or item.get("name")


def _trim_long_fields(value: Any, paths: set[str], depth: int = 0) -> None:
    limits = {"fairDesc": 240, "fairExhibitsRange": 160, "pavilionDesc": 240}
    if depth > 8:
        return
    if isinstance(value, dict):
        for key, child in list(value.items()):
            if isinstance(child, str) and key in limits and len(child) > limits[key]:
                value[key] = child[: limits[key]] + "…"
                paths.add(key)
            elif key == "catchReason" and isinstance(child, dict):
                for reason_key, reason_value in list(child.items()):
                    if isinstance(reason_value, list):
                        child[reason_key] = [str(entry)[:120] for entry in reason_value[:10]]
                        if len(reason_value) > 10:
                            paths.add(f"catchReason.{reason_key}")
            else:
                _trim_long_fields(child, paths, depth + 1)
    elif isinstance(value, list):
        for child in value[:50]:
            _trim_long_fields(child, paths, depth + 1)


def _truncate_strings(value: Any, limit: int = 120, depth: int = 0) -> None:
    if depth > 8:
        return
    if isinstance(value, dict):
        for key, child in list(value.items()):
            if key in {"code", "error", "message", "hint", "field", "allowed", "currency"}:
                continue
            if isinstance(child, str) and len(child) > limit:
                value[key] = child[:limit] + "…"
            else:
                _truncate_strings(child, limit, depth + 1)
    elif isinstance(value, list):
        for child in value[:50]:
            _truncate_strings(child, limit, depth + 1)


def _response_size(result: Any) -> int:
    return len(json.dumps(result, ensure_ascii=False, default=str))


def _limit_response_size(result: Any) -> Any:
    """裁掉超长描述并限制返回条数，避免宿主在 10 万字符处直接截断。"""
    if not isinstance(result, dict):
        return result
    paths: set[str] = set()
    _trim_long_fields(result, paths)
    meta = result.get("meta") if isinstance(result.get("meta"), dict) else {}
    if paths:
        meta["truncatedFields"] = sorted(paths)

    while _response_size(result) > MAX_RESPONSE_CHARS and isinstance(result.get("resultList"), list) and result["resultList"]:
        result["resultList"].pop()
        meta["resultListTruncated"] = True
        meta["returnedCount"] = len(result["resultList"])
        meta["hasMore"] = True

    if _response_size(result) > MAX_RESPONSE_CHARS:
        _truncate_strings(result, 80)
        meta["responseTruncated"] = True

    if _response_size(result) > MAX_RESPONSE_CHARS:
        result["resultList"] = []
        meta["responseTruncated"] = True
        meta["returnedCount"] = 0

    if meta:
        result["meta"] = meta
    return result


def _decorate_result(
    result: Any,
    *,
    page_index: int,
    page_size: int,
    total_cap: Optional[int] = None,
    extra_meta: Optional[dict] = None,
) -> Any:
    if not isinstance(result, dict):
        return result
    if _is_error(result):
        return result

    result_list = result.get("resultList")
    if not isinstance(result_list, list):
        result_list = []

    total = result.get("total")
    if total is None and result.get("code") == "EMPTY_RESULT":
        total = 0
        result["total"] = 0

    meta = result.get("meta") if isinstance(result.get("meta"), dict) else {}
    meta.update({
        "pageIndex": page_index,
        "pageSize": page_size,
        "returnedCount": len(result_list),
    })
    if isinstance(total, int):
        meta["upstreamTotal"] = total
        if total_cap is not None and total >= total_cap:
            meta["totalCapped"] = True
            meta["totalNote"] = (
                f"上游 total 达到显示上限 {total_cap}，不代表精确总数；"
                "请引用 meta.returnedCount 并按页继续查询，不要把它当成真实总量。"
            )
        if meta.get("totalCapped"):
            meta["hasMore"] = len(result_list) == page_size
        else:
            meta["hasMore"] = page_index * page_size < total
    else:
        meta["hasMore"] = len(result_list) == page_size

    if extra_meta:
        meta.update(extra_meta)
    result["meta"] = meta
    return result


def _with_tool_hint(result: Any, hints: dict[str, str]) -> Any:
    if isinstance(result, dict) and not result.get("hint"):
        hint = hints.get(str(result.get("code")))
        if hint:
            result["hint"] = hint
    return result


def _normalize_tool_result(result: Any) -> Any:
    """兼容旧版 call_api 返回的纯文本/无 code 错误，统一成结构化错误。"""
    if isinstance(result, str):
        return _error(
            "UPSTREAM_ERROR",
            result or "上游返回文本错误",
            upstream_message=result,
            hint="上游返回了非结构化错误文本；请检查 error 内容后重试或缩小查询范围。",
        )
    if isinstance(result, dict) and "error" in result and "code" not in result:
        return _error(
            "UPSTREAM_ERROR",
            str(result["error"]),
            upstream_message=str(result["error"]),
            extra={key: value for key, value in result.items() if key != "error"},
        )
    return result


def _call_api_tool(product_id: str, params: dict, max_attempts: Optional[int] = None) -> Any:
    if max_attempts is None:
        return _normalize_tool_result(call_api(product_id, params))
    return _normalize_tool_result(call_api(product_id, params, max_attempts=max_attempts))


def _normalize_payload(payload: Any, request_params: dict) -> Any:
    if isinstance(payload, str):
        return _error(
            "UPSTREAM_ERROR",
            payload or "上游返回文本错误",
            upstream_message=payload,
            request_params=request_params,
            hint="上游返回了非结构化错误文本；请根据 error 内容调整请求。",
        )
    if not isinstance(payload, dict):
        return payload

    code = str(payload.get("code", "")).strip()
    message = str(
        payload.get("msgCN")
        or payload.get("msgCn")
        or payload.get("msg")
        or payload.get("message")
        or ""
    ).strip()
    data = payload.get("data")
    req_info = payload.get("reqInfo") if isinstance(payload.get("reqInfo"), dict) else {}
    request_id = req_info.get("reqId")

    if code in {"10000", "0", "200"} or (not code and data is not None):
        if data is None or data == {} or data == []:
            if code in {"10001", "10002"} or "为空" in message or "无数据" in message:
                return _empty_result(message, upstream_code=code, request_id=request_id)
            return {} if data is None else data
        return data

    if code in {"10001", "10002"} or "为空" in message:
        return _empty_result(message, upstream_code=code, request_id=request_id)

    if code == "21008":
        return _error(
            "UPSTREAM_PARAM_INVALID",
            "上游拒绝了请求参数（code 21008 参数错误）",
            upstream_code=code,
            upstream_message=message or "参数错误",
            request_id=request_id,
            request_params=request_params,
            hint=(
                "请检查：matchKeyword 是否为纯省市名或少于2个字符；"
                "pageSize 是否在1-50；页面参数是否为整数。"
                "按城市找展会请改用 exhibition_bigdata_exhibition_search 的 region 参数。"
            ),
        )

    if code == "11014":
        return _error(
            "PRODUCT_UNAVAILABLE",
            "上游产品不存在或当前账号无权限（code 11014）",
            upstream_code=code,
            upstream_message=message or "产品不存在",
            request_id=request_id,
            request_params=request_params,
            hint="请确认该数据产品已开通，或联系平台管理员检查产品权限。",
        )

    if code.startswith("5"):
        return _error(
            "UPSTREAM_ERROR",
            "上游服务异常（已自动重试）",
            upstream_code=code,
            upstream_message=message or "请求异常",
            request_id=request_id,
            request_params=request_params,
            retryable=True,
            hint="上游返回 5xxxx/请求异常；工具已自动重试。若持续失败，请稍后再试或缩小查询范围。",
        )

    return _error(
        "UPSTREAM_ERROR",
        message or "上游返回未知错误",
        upstream_code=code,
        upstream_message=message,
        request_id=request_id,
        request_params=request_params,
        hint="请根据 meta.upstreamCode/upstreamMessage 判断；可携带 meta.upstreamRequestId 反馈给平台。",
    )


DEFAULT_PRODUCT_QPS = 5.0


def _resolve_product_qps(default: float = DEFAULT_PRODUCT_QPS) -> float:
    raw = os.environ.get("HANDAAS_PRODUCT_QPS")
    if raw is None or not str(raw).strip():
        return default
    try:
        val = float(str(raw).strip())
    except ValueError:
        return default
    if val != val or val == float("inf") or val == float("-inf"):
        return default
    return val


_RATE_LIMIT_SLEEP = time.sleep


class _ProductRateLimiter:
    """相同 product_id 的单机频率限制器（默认 5 QPS，不同商品互不阻塞）。"""

    def __init__(self, qps=None, sleep_fn=None):
        self._fixed_qps = qps
        self._sleep = sleep_fn or _RATE_LIMIT_SLEEP
        self._lock = threading.Lock()
        self._next_allowed = {}

    def _qps(self) -> float:
        return _resolve_product_qps() if self._fixed_qps is None else self._fixed_qps

    def acquire(self, product_id: str) -> float:
        qps = self._qps()
        if qps <= 0 or not product_id:
            return 0.0
        interval = 1.0 / qps
        with self._lock:
            now = time.monotonic()
            if len(self._next_allowed) > 1024:
                self._next_allowed = {k: v for k, v in self._next_allowed.items() if v > now}
            scheduled = self._next_allowed.get(product_id, now)
            if scheduled < now:
                scheduled = now
            self._next_allowed[product_id] = scheduled + interval
            wait = scheduled - now
        if wait > 0:
            self._sleep(wait)
        return wait

    def reset(self, product_id=None) -> None:
        with self._lock:
            if product_id is None:
                self._next_allowed.clear()
            else:
                self._next_allowed.pop(product_id, None)


_PRODUCT_RATE_LIMITER = _ProductRateLimiter()


_HTTP_SESSION_LOCK = threading.Lock()
_HTTP_SESSION = None


def _get_http_session():
    global _HTTP_SESSION
    if _HTTP_SESSION is None:
        with _HTTP_SESSION_LOCK:
            if _HTTP_SESSION is None:
                sess = requests.Session()
                adapter = HTTPAdapter(pool_connections=16, pool_maxsize=32)
                sess.mount("https://", adapter)
                sess.mount("http://", adapter)
                _HTTP_SESSION = sess
    return _HTTP_SESSION


def _is_unpatched_requests_post() -> bool:
    fn = getattr(requests, "post", None)
    return (
        callable(fn)
        and getattr(fn, "__module__", "") == "requests.api"
        and getattr(fn, "__name__", "") == "post"
    )


def _post_gateway(url, **kwargs):
    if not _is_unpatched_requests_post():
        return requests.post(url, **kwargs)
    return _get_http_session().post(url, **kwargs)


def call_api(product_id: str, params: dict, max_attempts: int = RETRY_ATTEMPTS) -> Any:
    """
    调用上游数据接口。

    - 对 5xx/429、网络超时和上游 5xxxx/请求异常做有限重试。
    - 成功返回 data；空结果返回 EMPTY_RESULT；错误返回带 code/field/allowed/hint 的结构化字典。
    - max_attempts 供地区格式回退使用：首个格式用完整重试，后续变体只尝试一次，避免放大调用量。
    """
    if not params:
        params = {}

    if not INTEGRATOR_ID:
        return _error("CONFIG_ERROR", "对接器ID不能为空（INTEGRATOR_ID）", field="INTEGRATOR_ID")
    if not SECRET_ID:
        return _error("CONFIG_ERROR", "密钥ID不能为空（SECRET_ID）", field="SECRET_ID")
    if not SECRET_KEY:
        return _error("CONFIG_ERROR", "密钥不能为空（SECRET_KEY）", field="SECRET_KEY")
    if not product_id:
        return _error("CONFIG_ERROR", "产品ID不能为空", field="product_id")

    call_params = {
        "product_id": product_id,
        "secret_id": SECRET_ID,
        "params": json.dumps(params, ensure_ascii=False),
    }
    keys = sorted(call_params.keys())
    params_str = "".join(str(call_params[key]) for key in keys)
    params_str += SECRET_KEY
    call_params["signature"] = md5(params_str.encode("utf-8")).hexdigest()

    url = f"https://console.handaas.com/api/v1/integrator/call_api/{INTEGRATOR_ID}"
    last_error: Any = None

    for attempt in range(1, max_attempts + 1):
        try:
            _PRODUCT_RATE_LIMITER.acquire(product_id)
            response = _post_gateway(url, data=call_params, timeout=REQUEST_TIMEOUT_SECONDS)
        except requests.RequestException as exc:
            last_error = _error(
                "NETWORK_ERROR",
                "上游网络请求失败（超时或连接异常，已自动重试）",
                upstream_message=type(exc).__name__,
                retryable=True,
                attempts=attempt,
                request_params=params,
                hint="请稍后重试；若持续超时，请缩小 pageSize 或减少过滤条件。",
            )
            if attempt < max_attempts:
                time.sleep(RETRY_BACKOFF_SECONDS * attempt)
                continue
            return last_error
        except Exception as exc:
            return _error(
                "NETWORK_ERROR",
                "上游请求发生未预期异常",
                upstream_message=type(exc).__name__,
                request_params=params,
                attempts=attempt,
            )

        if response.status_code == 200:
            try:
                payload = response.json()
            except ValueError:
                last_error = _error(
                    "UPSTREAM_INVALID_RESPONSE",
                    "上游返回了非JSON响应",
                    upstream_code="invalid_json",
                    retryable=True,
                    attempts=attempt,
                    request_params=params,
                    hint="可能是上游网关异常；工具已自动重试。",
                )
                if attempt < max_attempts:
                    time.sleep(RETRY_BACKOFF_SECONDS * attempt)
                    continue
                return last_error

            result = _normalize_payload(payload, params)
            if _is_error(result) and result.get("retryable") and attempt < max_attempts:
                last_error = result
                result.setdefault("meta", {})["attempts"] = attempt
                time.sleep(RETRY_BACKOFF_SECONDS * attempt)
                continue
            if _is_error(result):
                result.setdefault("meta", {})["attempts"] = attempt
            return result

        if response.status_code in {401, 403}:
            return _error(
                "PERMISSION_DENIED",
                f"上游拒绝访问（HTTP {response.status_code}），请检查凭证或产品权限",
                upstream_code=str(response.status_code),
                attempts=attempt,
                request_params=params,
                hint="请检查 INTEGRATOR_ID/SECRET_ID/SECRET_KEY 是否正确，以及当前账号是否已开通该数据产品。",
            )
        retryable = response.status_code in RETRYABLE_HTTP_STATUS
        last_error = _error(
            "HTTP_ERROR",
            f"上游接口返回 HTTP {response.status_code}",
            upstream_code=str(response.status_code),
            retryable=retryable,
            attempts=attempt,
            request_params=params,
            hint="4xx 通常为参数问题；5xx/429 工具已自动重试。",
        )
        if retryable and attempt < max_attempts:
            time.sleep(RETRY_BACKOFF_SECONDS * attempt)
            continue
        return last_error

    return last_error


@mcp.tool()
def exhibition_bigdata_exhibition_participation(
    matchKeyword: Annotated[str, Field(description="企业名称/注册号/统一社会信用代码/企业ID；没有企业全称时先调用 exhibition_bigdata_fuzzy_search 补全")],
    pageIndex: Annotated[int, Field(description="页码，从1开始；不是偏移量", json_schema_extra={"minimum": 1})] = 1,
    pageSize: Annotated[int, Field(description="每页返回条数，范围1-50；不是结束位置", json_schema_extra={"minimum": 1, "maximum": MAX_PAGE_SIZE})] = 10,
    keywordType: Annotated[Optional[str], Field(description="主体类型枚举：name=企业名称，nameId=企业ID，regNumber=注册号，socialCreditCode=统一社会信用代码", json_schema_extra={"enum": KEYWORD_TYPE_VALUES})] = None,
) -> dict:
    """查询企业参展记录。

    请求参数:
    - matchKeyword (string, 必填): 企业名称/注册号/统一社会信用代码/企业ID。
    - pageIndex (integer, 可选): 页码，从1开始，默认1。
    - pageSize (integer, 可选): 每页返回条数，1-50，默认10；不是分页结束位置。
    - keywordType (string enum, 可选): name/nameId/regNumber/socialCreditCode；不传时上游默认按企业名称。

    返回:
    - total (integer): 参展记录总数（真实总数，不是分页条数）。
    - resultList (array<object>): 当前页记录，含 fairName/fairBeginTime/fairEndTime/fairPavilion/fairDesc/fairLogo/isOpen。
    - meta (object): pageIndex/pageSize/returnedCount/hasMore/truncatedFields 等诊断信息。
    - code/error (string): 仅失败时返回。

    错误码:
    - PARAM_INVALID: 本地参数校验失败，含 field/allowed/hint。
    - EMPTY_RESULT: 查询成功但无记录，不是错误。
    - UPSTREAM_PARAM_INVALID: 上游 21008，通常为关键词、keywordType 或 pageSize 不合法。
    - UPSTREAM_ERROR: 上游 5xxxx/请求异常，已自动重试。
    - NETWORK_ERROR: 网络超时/连接失败，已自动重试。
    - PRODUCT_UNAVAILABLE: 产品未开通或无权限。
    """
    keyword, error = _validate_required_text(
        matchKeyword,
        "matchKeyword",
        hint="请传企业全称/注册号/统一社会信用代码/企业ID；不要传展会名称。",
    )
    if error:
        return error
    index, size, error = _validate_pagination(pageIndex, pageSize)
    if error:
        return error
    if keywordType is not None and keywordType not in KEYWORD_TYPE_VALUES:
        return _error(
            "PARAM_INVALID",
            "keywordType 不在枚举范围内",
            field="keywordType",
            allowed=KEYWORD_TYPE_VALUES,
            hint="不传 keywordType 时上游默认按企业名称查询。",
        )

    params = {
        "matchKeyword": keyword,
        "pageIndex": index,
        "pageSize": size,
        "keywordType": keywordType,
    }
    params = {key: value for key, value in params.items() if value is not None}

    result = _call_api_tool(PRODUCT_PARTICIPATION, params)
    result = _with_tool_hint(result, {
        "UPSTREAM_PARAM_INVALID": "请检查 matchKeyword（纯省市名/过短关键词会被拒绝）、keywordType 枚举和 pageSize（1-50）。",
    })
    if _is_error(result):
        return result
    result = _decorate_result(result, page_index=index, page_size=size)
    return _limit_response_size(result)


@mcp.tool()
def exhibition_bigdata_fuzzy_search(
    matchKeyword: Annotated[str, Field(description="企业名称、品牌、产品、行业等关键词；至少2个字符；不要传纯省市名（如 厦门/上海/宁德），按城市找展会请改用 exhibition_bigdata_exhibition_search 的 region 参数")],
    pageIndex: Annotated[int, Field(description="页码，从1开始；不是偏移量", json_schema_extra={"minimum": 1})] = 1,
    pageSize: Annotated[int, Field(description="每页返回条数，范围1-50；不是结束位置", json_schema_extra={"minimum": 1, "maximum": MAX_PAGE_SIZE})] = 50,
) -> dict:
    """企业关键词模糊查询。

    请求参数:
    - matchKeyword (string, 必填): 企业名称、品牌、产品、行业等关键词；至少2个字符。
      注意：上游会拒绝“厦门”“上海”“宁德”“福建省”这类纯地区关键词（code 21008 参数错误）。
      若用户要按城市找展会，请用 exhibition_bigdata_exhibition_search 的 region 参数，而不是把城市名塞进这里。
    - pageIndex (integer, 可选): 页码，从1开始，默认1。
    - pageSize (integer, 可选): 每页返回条数，1-50，默认50；不是分页结束位置。

    返回:
    - total (integer): 上游显示总数。该接口上游把 total 固定封顶为1000；total=1000 只表示“至少1000”，
      不代表真实总量。请引用 meta.totalCapped/totalNote/returnedCount，并按页继续查询。
    - resultList (array<object>): 企业列表，含 name/nameId/address/foundTime/enterpriseType/legalRepresentative/operStatus/regCapital*/homepage/catchReason。
    - meta (object): pageIndex/pageSize/returnedCount/hasMore/totalCapped/truncatedFields 等诊断信息。
    - code/error (string): 仅失败时返回。

    错误码:
    - PARAM_INVALID: 本地参数校验失败，含 field/allowed/hint。
    - EMPTY_RESULT: 无匹配企业，不是错误。
    - UPSTREAM_PARAM_INVALID: 上游 21008；最常见原因是 matchKeyword 为纯省市名或少于2个字符，pageSize 超50。
    - UPSTREAM_ERROR: 上游 5xxxx/请求异常，已自动重试。
    - NETWORK_ERROR: 网络超时/连接失败，已自动重试。
    """
    keyword, error = _validate_required_text(
        matchKeyword,
        "matchKeyword",
        min_length=2,
        hint="请传企业名称/品牌/产品/行业关键词；纯省市名会被上游拒绝。按城市找展会请用 exhibition_bigdata_exhibition_search 的 region 参数。",
    )
    if error:
        return error
    if _looks_like_region_keyword(keyword):
        return _error(
            "PARAM_INVALID",
            "matchKeyword 不能是纯省市名（上游会返回 21008 参数错误）",
            field="matchKeyword",
            allowed="企业名称/品牌/产品/行业关键词，至少2个字符",
            hint="按城市找展会请使用 exhibition_bigdata_exhibition_search(region='厦门') 或 venue_search；按城市找企业可先补充行业/品牌词。",
        )
    index, size, error = _validate_pagination(pageIndex, pageSize)
    if error:
        return error

    params = {"matchKeyword": keyword, "pageIndex": index, "pageSize": size}
    result = _call_api_tool(PRODUCT_FUZZY_SEARCH, params)
    result = _with_tool_hint(result, {
        "UPSTREAM_PARAM_INVALID": "上游 21008：请确认 matchKeyword 不是纯省市名、长度至少2；pageSize 在1-50；pageIndex 从1开始。",
        "EMPTY_RESULT": "未找到匹配企业；请检查关键词是否为纯省市名或过短，或换用品牌/产品/行业关键词。",
    })
    if _is_error(result):
        return result
    result = _decorate_result(result, page_index=index, page_size=size, total_cap=FUZZY_TOTAL_CAP)
    return _limit_response_size(result)


@mcp.tool()
def exhibition_bigdata_exhibition_venue_search(
    pavilionRegion: Annotated[str, Field(description="场馆所在省市，例如 '福建省,厦门市' 或 '厦门'；本工具会自动尝试地区格式变体")],
    matchKeyword: Annotated[Optional[str], Field(description="场馆名称或简介关键词；不传则按地区返回")] = None,
    pageIndex: Annotated[int, Field(description="页码，从1开始；不是偏移量", json_schema_extra={"minimum": 1})] = 1,
    pageSize: Annotated[int, Field(description="每页返回条数，范围1-50；不是结束位置", json_schema_extra={"minimum": 1, "maximum": MAX_PAGE_SIZE})] = 10,
) -> dict:
    """搜索展会场馆。

    请求参数:
    - pavilionRegion (string, 必填): 场馆所在省市；推荐格式 '福建省,厦门市'，直辖市可传 '北京'/'上海'。
      上游对格式敏感：若文档格式返回 21008 参数错误，本工具会自动尝试 '厦门'、'福建'、'福建,厦门' 等变体，
      并在 meta.regionFormatUsed/triedRegionFormats 中说明实际使用的格式。
    - matchKeyword (string, 可选): 场馆名称或简介关键词。
    - pageIndex (integer, 可选): 页码，从1开始，默认1。
    - pageSize (integer, 可选): 每页返回条数，1-50，默认10；不是分页结束位置。

    返回:
    - total (integer): 场馆总数。
    - resultList (array<object>): 场馆列表，含 _id/pavilionName/pavilionAddress/pavilionScale/pavilionHomepage/pavilionContact/fairCount。
    - meta (object): 分页、地区格式尝试和截断诊断。
    - code/error (string): 仅失败时返回。

    错误码:
    - PARAM_INVALID: 地区为空或分页参数不合法。
    - EMPTY_RESULT: 该地区无场馆，不是错误。
    - UPSTREAM_PARAM_INVALID: 所有地区格式都被上游拒绝（21008）。
    - UPSTREAM_ERROR: 上游 5xxxx/请求异常，已自动重试。
    """
    region, error = _validate_required_text(
        pavilionRegion,
        "pavilionRegion",
        hint="推荐格式 '福建省,厦门市'；直辖市可传 '北京'。若上游拒绝，本工具会自动尝试城市名/省份名。",
    )
    if error:
        return error
    index, size, error = _validate_pagination(pageIndex, pageSize)
    if error:
        return error

    variants = _region_variants(region)
    tried: list[str] = []
    last_error: Any = None
    for position, variant in enumerate(variants):
        tried.append(variant)
        params = {
            "matchKeyword": matchKeyword.strip() if isinstance(matchKeyword, str) and matchKeyword.strip() else None,
            "pavilionRegion": variant,
            "pageIndex": index,
            "pageSize": size,
        }
        params = {key: value for key, value in params.items() if value is not None}
        # 首个格式用完整重试；后续变体只尝试一次，避免上游故障时放大调用量。
        result = _call_api_tool(
            PRODUCT_VENUE_SEARCH,
            params,
            max_attempts=RETRY_ATTEMPTS if position == 0 else 1,
        )
        if _is_error(result):
            last_error = result
            # 21008 和 51000 都可能是地区格式导致的；换变体再试。HTTP/网络错误不换格式。
            if result.get("code") in {"UPSTREAM_PARAM_INVALID", "UPSTREAM_ERROR"} and position < len(variants) - 1:
                continue
            break
        result = _with_tool_hint(result, {
            "EMPTY_RESULT": "该地区暂未查到场馆；请检查地区写法，或换用城市名/省份名重试。",
        })
        result = _decorate_result(
            result,
            page_index=index,
            page_size=size,
            extra_meta={
                "regionFormatUsed": variant,
                "triedRegionFormats": tried,
            },
        )
        return _limit_response_size(result)

    if last_error is None:
        last_error = _error("UPSTREAM_ERROR", "场馆查询失败", field="pavilionRegion")
    last_error.setdefault("meta", {})["triedRegionFormats"] = tried
    last_error.setdefault("hint", "已自动尝试地区格式变体仍失败；请稍后重试，或联系平台确认该产品权限。")
    return last_error


@mcp.tool()
def exhibition_bigdata_exhibition_search(
    matchKeyword: Annotated[Optional[str], Field(description="展会名称或展品范围关键词，至少2个字符；不要只传城市名，按城市检索请用 region 参数")] = None,
    region: Annotated[Optional[str], Field(description="省市地区，例如 '福建省,厦门市' 或 '上海'；上游无地区字段，本工具用“城市+展览/博览会”关键词并本地过滤，meta 会标注扫描范围")] = None,
    fairBeginTimes: Annotated[Optional[str], Field(description="开展日期下限 yyyy-mm-dd；本地过滤，不传给上游")] = None,
    fairEndTimes: Annotated[Optional[str], Field(description="开展日期上限 yyyy-mm-dd；本地过滤，不传给上游")] = None,
    pageIndex: Annotated[int, Field(description="页码，从1开始；使用 region/时间过滤时表示本地命中结果的页码", json_schema_extra={"minimum": 1})] = 1,
    pageSize: Annotated[int, Field(description="每页返回条数，范围1-50；不是结束位置", json_schema_extra={"minimum": 1, "maximum": MAX_PAGE_SIZE})] = 50,
    maxScanPages: Annotated[int, Field(description="使用 region/时间过滤时最多扫描的上游页数，1-20，默认3；越大覆盖越全但调用越多", json_schema_extra={"minimum": 1, "maximum": 20})] = 3,
) -> dict:
    """搜索展会。

    请求参数:
    - matchKeyword (string, 可选): 展会名称或展品范围关键词，至少2个字符。纯城市名会被上游拒绝。
    - region (string, 可选): 省市地区，例如 '福建省,厦门市' 或 '上海'。
      上游展会搜索没有地区字段；本工具会把地区转成“厦门展览”“厦门博览会”等关键词扫描，
      再按展会名称/展馆名称本地过滤。meta 中会标注扫描页数和覆盖范围。
    - fairBeginTimes (string, 可选): 开展日期下限 yyyy-mm-dd，本地过滤。
    - fairEndTimes (string, 可选): 开展日期上限 yyyy-mm-dd，本地过滤。
    - pageIndex (integer, 可选): 页码，从1开始，默认1；有 region/时间过滤时是本地命中结果的页码。
    - pageSize (integer, 可选): 每页返回条数，1-50，默认50；不是分页结束位置。
    - maxScanPages (integer, 可选): 本地过滤时每个关键词最多扫描的上游页数，1-20，默认3。

    返回:
    - total (integer): 无本地过滤时是上游总数（上游封顶10000）；有本地过滤时是扫描范围内命中数，不是全库总数。
    - resultList (array<object>): 展会列表，含 _id/fairName/fairBeginTime/fairEndTime/fairPavilion/fairDesc/fairLogo。
    - meta (object): 分页、过滤口径、扫描页数、上游总数、totalScope、truncatedFields 等。
    - code/error (string): 仅失败时返回。

    调用示例:
    - 按城市找展会: {"region":"上海","fairBeginTimes":"2025-01-01","fairEndTimes":"2025-12-31"}
    - 按关键词找展会: {"matchKeyword":"人工智能"}
    - 城市+关键词: {"region":"福建省,厦门市","matchKeyword":"医疗器械"}

    错误码:
    - PARAM_INVALID: 未提供 matchKeyword/region、关键词是纯城市名、日期格式错误或分页不合法。
    - EMPTY_RESULT: 扫描范围内无命中，不是错误；可增大 maxScanPages 或放宽条件。
    - UPSTREAM_PARAM_INVALID: 上游 21008；通常是关键词过短/纯地区。
    - UPSTREAM_ERROR: 上游 5xxxx/请求异常，已自动重试。
    """
    keyword = None
    if isinstance(matchKeyword, str) and matchKeyword.strip():
        keyword = matchKeyword.strip()
        if len(keyword) < 2:
            return _error(
                "PARAM_INVALID",
                "matchKeyword 至少需要2个字符",
                field="matchKeyword",
                allowed="长度 >= 2",
                hint="按城市找展会请用 region 参数，不要只传城市名。",
            )
        if _looks_like_region_keyword(keyword):
            return _error(
                "PARAM_INVALID",
                "matchKeyword 不能只传城市/省份名（上游会返回 21008 参数错误）",
                field="matchKeyword",
                allowed="展会名称或展品范围关键词",
                hint=f"按城市检索请改用 region 参数，例如 region='{keyword}'。",
            )

    region_info = None
    if isinstance(region, str) and region.strip():
        region_info = _normalize_region(region)
    elif region is not None:
        return _error("PARAM_INVALID", "region 必须为省份/城市字符串", field="region", allowed="例如 福建省,厦门市 或 上海")

    begin, error = _validate_date(fairBeginTimes, "fairBeginTimes")
    if error:
        return error
    end, error = _validate_date(fairEndTimes, "fairEndTimes")
    if error:
        return error
    if begin and end and begin > end:
        return _error("PARAM_INVALID", "fairBeginTimes 不能晚于 fairEndTimes", field="fairBeginTimes", allowed="yyyy-mm-dd 且开始日期 <= 结束日期")

    index, size, error = _validate_pagination(pageIndex, pageSize)
    if error:
        return error
    scan_pages = _coerce_int(maxScanPages)
    if scan_pages is None or not 1 <= scan_pages <= 20:
        return _error("PARAM_INVALID", "maxScanPages 必须为1到20之间的整数", field="maxScanPages", allowed="1-20 的整数")

    if not keyword and not region_info and not begin and not end:
        return _error(
            "PARAM_INVALID",
            "请至少提供 matchKeyword、region、fairBeginTimes/fairEndTimes 之一",
            field="matchKeyword/region",
            hint="上游展会搜索必须有关键词；按城市检索请用 region；浏览全部展会可传 matchKeyword='展览' 或 '博览会'。",
        )

    if not region_info and not begin and not end:
        params = {"matchKeyword": keyword, "pageIndex": index, "pageSize": size}
        result = _call_api_tool(PRODUCT_FAIR_SEARCH, params)
        result = _with_tool_hint(result, {
            "UPSTREAM_PARAM_INVALID": "上游 21008：matchKeyword 至少2个字符且不能只是省市名；pageSize 1-50；pageIndex 从1开始。",
            "EMPTY_RESULT": "没有匹配的展会；请换展会名称/展品范围关键词，或使用 region 按城市检索。",
        })
        if _is_error(result):
            return result
        result = _decorate_result(result, page_index=index, page_size=size, total_cap=FAIR_TOTAL_CAP)
        return _limit_response_size(result)

    return _limit_response_size(_search_fairs_with_filters(
        keyword=keyword,
        region_info=region_info,
        begin=begin,
        end=end,
        page_index=index,
        page_size=size,
        max_scan_pages=scan_pages,
    ))


def _build_fair_scan_keywords(
    keyword: Optional[str],
    region_info: Optional[dict],
    begin: Optional[date],
    end: Optional[date],
) -> list[str]:
    city = region_info["city_core"] if region_info else None
    year = begin.year if begin and end and begin.year == end.year else None
    keywords: list[str] = []

    if city and year:
        keywords.append(f"{year}{city}")

    generic = {"展会", "展览", "博览会", "会展", "展"}
    if keyword:
        if city:
            if keyword in generic:
                keywords.extend([f"{city}展览", f"{city}博览会"])
            else:
                keywords.append(f"{city}{keyword}")
        keywords.append(keyword)
    elif city:
        keywords.extend([f"{city}展览", f"{city}博览会"])
    else:
        keywords.append("展览")

    ordered: list[str] = []
    seen = set()
    for item in keywords:
        item = item.strip()
        if len(item) >= 2 and item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def _search_fairs_with_filters(
    *,
    keyword: Optional[str],
    region_info: Optional[dict],
    begin: Optional[date],
    end: Optional[date],
    page_index: int,
    page_size: int,
    max_scan_pages: int,
) -> dict:
    keywords = _build_fair_scan_keywords(keyword, region_info, begin, end)
    matches: list[dict] = []
    seen: set = set()
    scanned_count = 0
    scan_pages: dict[str, int] = {}
    upstream_totals: dict[str, int] = {}
    errors: list[dict] = []
    successful_calls = 0

    for scan_keyword in keywords:
        for upstream_page in range(1, max_scan_pages + 1):
            params = {"matchKeyword": scan_keyword, "pageIndex": upstream_page, "pageSize": MAX_PAGE_SIZE}
            result = _call_api_tool(PRODUCT_FAIR_SEARCH, params)
            scan_pages[scan_keyword] = scan_pages.get(scan_keyword, 0) + 1

            if _is_error(result):
                errors.append(result)
                break
            if not isinstance(result, dict):
                break
            total = result.get("total")
            if isinstance(total, int):
                upstream_totals[scan_keyword] = total
            successful_calls += 1
            items = result.get("resultList") or []
            if not items:
                break

            scanned_count += len(items)
            for item in items:
                if not isinstance(item, dict):
                    continue
                if region_info and not _fair_matches_region(item, region_info["match_terms"]):
                    continue
                if (begin or end) and not _fair_in_range(item, begin, end):
                    continue
                key = item.get("_id") or (item.get("fairName"), item.get("fairBeginTime"))
                if key in seen:
                    continue
                seen.add(key)
                matches.append(item)

            if len(items) < MAX_PAGE_SIZE:
                break
            if isinstance(total, int) and upstream_page * MAX_PAGE_SIZE >= total:
                break

        # 已经收集到当前页所需的两倍数据时，不再为后续同义词关键词重复扫描。
        if len(matches) >= page_index * page_size + page_size:
            break

    start = (page_index - 1) * page_size
    page_items = matches[start:start + page_size]
    meta = {
        "totalScope": "matched_within_scanned_results",
        "scannedCount": scanned_count,
        "scanPages": scan_pages,
        "keywords": list(scan_pages.keys()),
        "keywordsPlanned": keywords,
        "upstreamTotals": upstream_totals,
        "pageIndex": page_index,
        "pageSize": page_size,
        "returnedCount": len(page_items),
        "hasMore": start + len(page_items) < len(matches),
        "totalNote": (
            "上游展会搜索没有地区/时间字段；本结果是在扫描范围内按地区/时间过滤后的命中数，"
            "不是全库总数。可增大 maxScanPages 扩大覆盖。"
        ),
    }
    if region_info:
        meta["region"] = region_info["raw"]
        meta["regionFilter"] = "local"
    if begin or end:
        meta["timeRange"] = {
            "begin": begin.isoformat() if begin else None,
            "end": end.isoformat() if end else None,
        }
        meta["timeFilter"] = "local"
    if errors:
        meta["partialErrors"] = [
            {"code": error.get("code"), "upstreamCode": (error.get("meta") or {}).get("upstreamCode")}
            for error in errors[:5]
        ]

    if not matches:
        if errors and successful_calls == 0:
            first_error = errors[0]
            first_error.setdefault("meta", {})["scanPages"] = scan_pages
            first_error.setdefault("meta", {})["keywords"] = keywords
            return _with_tool_hint(first_error, {
                "UPSTREAM_PARAM_INVALID": "城市关键词组合被上游拒绝；请尝试更短的城市名，或先调用 venue_search 获取场馆后再用场馆名搜索。",
            })
        return {
            "total": 0,
            "resultList": [],
            "code": "EMPTY_RESULT",
            "message": "扫描范围内没有符合地区/时间条件的展会",
            "hint": "可增大 maxScanPages、放宽时间范围，或先调用 exhibition_bigdata_exhibition_venue_search 确认城市场馆。",
            "meta": meta,
        }

    if not page_items:
        return {
            "total": len(matches),
            "resultList": [],
            "code": "EMPTY_PAGE",
            "message": f"该页无数据；本地过滤共命中 {len(matches)} 条，请检查 pageIndex。",
            "meta": meta,
        }

    return {
        "total": len(matches),
        "resultList": page_items,
        "meta": meta,
    }


@mcp.tool()
def exhibition_bigdata_exhibition_exhibitors(
    matchKeyword: Annotated[str, Field(description="展会ID（不是展会名称或企业ID）；先用 exhibition_bigdata_exhibition_search 获取 _id")],
    pageIndex: Annotated[int, Field(description="页码，从1开始；不是偏移量", json_schema_extra={"minimum": 1})] = 1,
    pageSize: Annotated[int, Field(description="每页返回条数，范围1-50；不是结束位置", json_schema_extra={"minimum": 1, "maximum": MAX_PAGE_SIZE})] = 50,
) -> dict:
    """查询展会参展企业。

    请求参数:
    - matchKeyword (string, 必填): 展会ID。先用 exhibition_bigdata_exhibition_search 获取 _id；不要传展会名称或企业ID。
    - pageIndex (integer, 可选): 页码，从1开始，默认1。
    - pageSize (integer, 可选): 每页返回条数，1-50，默认50；不是分页结束位置。

    返回:
    - total (integer): 参展企业总数。
    - resultList (array<object>): 当前页企业，含 name/nameId。
    - meta (object): 分页、返回条数、截断诊断。
    - code/error (string): 仅失败时返回。

    错误码:
    - PARAM_INVALID: 展会ID为空、pageIndex/pageSize 不合法。
    - EMPTY_RESULT: 该展会暂无参展企业，不是错误。
    - UPSTREAM_PARAM_INVALID: 展会ID格式不被上游接受（应传 _id，不是展会名称）。
    - UPSTREAM_ERROR: 上游 5xxxx/请求异常，已自动重试。
    """
    fair_id, error = _validate_required_text(
        matchKeyword,
        "matchKeyword",
        hint="请先调用 exhibition_bigdata_exhibition_search 获取展会 _id，再将该ID传入；不要传展会名称。",
    )
    if error:
        return error
    index, size, error = _validate_pagination(pageIndex, pageSize)
    if error:
        return error

    params = {"matchKeyword": fair_id, "pageIndex": index, "pageSize": size}
    result = _call_api_tool(PRODUCT_EXHIBITORS, params)
    result = _with_tool_hint(result, {
        "UPSTREAM_PARAM_INVALID": "上游 21008：matchKeyword 必须是展会 _id（不是展会名称）；pageSize 1-50；pageIndex 从1开始。",
        "EMPTY_RESULT": "该展会暂无参展企业记录，或展会ID不正确；请先用展会搜索确认 _id。",
    })
    if _is_error(result):
        return result
    result = _decorate_result(result, page_index=index, page_size=size)
    return _limit_response_size(result)


def _call_exhibitor_page(
    base_params: dict,
    region_variants: list[str],
    page_index: int,
) -> tuple[Any, Optional[str], list[str]]:
    last_error: Any = None
    tried: list[str] = []
    for position, variant in enumerate(region_variants or [None]):
        if variant is not None:
            tried.append(variant)
        params = dict(base_params)
        if variant is not None:
            params["fairRegion"] = variant
        params["pageIndex"] = page_index
        result = _call_api_tool(
            PRODUCT_EXHIBITOR_SEARCH,
            params,
            max_attempts=RETRY_ATTEMPTS if position == 0 else 1,
        )
        if _is_error(result):
            last_error = result
            if (
                result.get("code") in {"UPSTREAM_PARAM_INVALID", "UPSTREAM_ERROR"}
                and position < len(region_variants or [None]) - 1
            ):
                continue
            return result, variant, tried
        return result, variant, tried
    return last_error, None, tried


@mcp.tool()
def exhibition_bigdata_exhibitor_search(
    fairRegion: Annotated[Optional[str], Field(description="展商所在省市，例如 '福建省,厦门市' 或 '厦门'；上游格式敏感，本工具会自动尝试变体并本地校验企业地址")] = None,
    matchKeyword: Annotated[Optional[str], Field(description="企业名称关键词；上游可能不生效，本工具会在扫描结果上本地过滤并在 meta 中标注")] = None,
    fairIndustries: Annotated[Optional[str], Field(description="单个展会专题，例如 '教育/职业培训/商业'；不可多选")] = None,
    fairBeginTimes: Annotated[Optional[str], Field(
        description="参展时间区间起始日（yyyy-mm-dd）；由对接器按区间内是否参过展筛选企业",
    )] = None,
    fairEndTimes: Annotated[Optional[str], Field(
        description="参展时间区间结束日（yyyy-mm-dd）；由对接器按区间内是否参过展筛选企业",
    )] = None,
    pageIndex: Annotated[int, Field(description="页码，从1开始；有关键词/地区本地过滤时表示本地命中结果页码", json_schema_extra={"minimum": 1})] = 1,
    fairFilter: Annotated[Optional[str], Field(description="参展次数档位：5场以下、5-10场、10-20场、20-50场、50-100场、100场以上；对应上游 fairCount 字段", json_schema_extra={"enum": FAIR_FILTER_VALUES})] = None,
    pageSize: Annotated[int, Field(description="每页返回条数，范围1-50；不是结束位置", json_schema_extra={"minimum": 1, "maximum": MAX_PAGE_SIZE})] = 10,
    maxScanPages: Annotated[int, Field(description="关键词/地区本地过滤时最多扫描的上游页数，1-10，默认3；越大覆盖越全但调用越多", json_schema_extra={"minimum": 1, "maximum": 10})] = 3,
) -> dict:
    """筛选参展商。

    请求参数:
    - fairRegion (string, 可选): 展商所在省市，例如 '福建省,厦门市'；直辖市可传 '北京'。
      上游对格式敏感：若文档格式返回 21008，本工具会自动尝试 '厦门'/'福建' 等变体；
      同时会按企业地址做本地校验，避免上游静默忽略地区。
    - matchKeyword (string, 可选): 企业名称关键词。上游当前可能静默忽略该参数；本工具会在扫描结果上本地过滤，
      并在 meta 中明确标注关键词过滤是否生效。
    - fairIndustries (string, 可选): 单个展会专题，例如 '教育/职业培训/商业'；不可多选。
    - fairBeginTimes / fairEndTimes (string, 可选): yyyy-mm-dd，可以只传一侧日期。
      日期直接传给对接器，按企业在区间内是否参加过至少一场展会筛选。
    - pageIndex (integer, 可选): 页码，从1开始，默认1；有关键词/地区本地过滤时表示命中结果页码。
    - fairFilter (string enum, 可选): 5场以下/5-10场/10-20场/20-50场/50-100场/100场以上；
      对应上游 fairCount 字段，不是返回字段 fairCount。
    - pageSize (integer, 可选): 每页返回条数，1-50，默认10；不是分页结束位置。
      响应超过约4.8万字符时会裁剪返回条目；meta 会说明实际返回条数。
    - maxScanPages (integer, 可选): 关键词/地区本地过滤时最多扫描的上游页数，1-10，默认3。

    返回:
    - total (integer): 无本地过滤时是上游总数（上游封顶100001）；有本地过滤时是扫描范围内命中数。
    - resultList (array<object>): 当前页参展商，含 nameId/enterpriseInfo/fairCount/latestFair/latestFairBeginTime/entityType。
      latestFair/latestFairBeginTime 展示企业最近一次参展及其开展日期；这场展会不一定在请求区间内。
    - meta (object): totalScope/scannedCount/scanPages/upstreamTotal/upstreamTotalCapped/
      keywordFilter/regionFilter/truncatedFields/triedRegionFormats 等诊断信息。
      传入日期时，timeFilter=upstream，timeRange 记录查询区间。
    - code/error (string): 仅失败时返回。

    错误码:
    - PARAM_INVALID: 地区为空、fairFilter 不在枚举、日期格式错误或分页不合法。
    - EMPTY_RESULT: 无命中，不是错误；可放宽条件，或在使用本地过滤时增大 maxScanPages。
    - UPSTREAM_PARAM_INVALID: 上游 21008；通常是地区格式或 fairFilter/fairCount 取值不被接受。
    - UPSTREAM_ERROR: 上游 5xxxx/请求异常，已自动重试。
    - PRODUCT_UNAVAILABLE: 产品未开通或无权限。
    """
    index, size, error = _validate_pagination(pageIndex, pageSize)
    if error:
        return error
    scan_pages = _coerce_int(maxScanPages)
    if scan_pages is None or not 1 <= scan_pages <= 10:
        return _error("PARAM_INVALID", "maxScanPages 必须为1到10之间的整数", field="maxScanPages", allowed="1-10 的整数")

    if fairFilter is not None and fairFilter not in FAIR_FILTER_VALUES:
        return _error(
            "PARAM_INVALID",
            "fairFilter 不在参展次数档位枚举内",
            field="fairFilter",
            allowed=FAIR_FILTER_VALUES,
            hint="参数名是 fairFilter；对应上游 fairCount 字段，例如 '10-20场'。",
        )

    keyword = matchKeyword.strip() if isinstance(matchKeyword, str) and matchKeyword.strip() else None
    if matchKeyword is not None and isinstance(matchKeyword, str) and matchKeyword.strip() and len(keyword) < 2:
        return _error("PARAM_INVALID", "matchKeyword 至少需要2个字符", field="matchKeyword", allowed="长度 >= 2")

    region_info = None
    if fairRegion is not None:
        if not isinstance(fairRegion, str) or not fairRegion.strip():
            return _error("PARAM_INVALID", "fairRegion 必须为非空字符串", field="fairRegion", allowed="例如 福建省,厦门市 或 厦门")
        region_info = _normalize_region(fairRegion)

    begin, error = _validate_date(fairBeginTimes, "fairBeginTimes")
    if error:
        return error
    end, error = _validate_date(fairEndTimes, "fairEndTimes")
    if error:
        return error
    if begin and end and begin > end:
        return _error("PARAM_INVALID", "fairBeginTimes 不能晚于 fairEndTimes", field="fairBeginTimes", allowed="yyyy-mm-dd 且开始日期 <= 结束日期")

    begin_date = begin.isoformat() if begin else None
    end_date = end.isoformat() if end else None
    date_meta = {}
    if begin_date or end_date:
        date_meta = {
            "timeFilter": "upstream",
            "timeRange": {"begin": begin_date, "end": end_date},
        }

    base_params: dict[str, Any] = {
        "matchKeyword": keyword,
        "fairIndustries": fairIndustries.strip() if isinstance(fairIndustries, str) and fairIndustries.strip() else None,
        "fairCount": fairFilter,
        # 对接器按历史参展记录筛选，不能再用结果中的 latestFair 判断是否在区间内。
        "fairBeginTimes": begin_date,
        "fairEndTimes": end_date,
    }
    base_params = {key: value for key, value in base_params.items() if value is not None}

    if not keyword and not region_info:
        base_params["pageSize"] = size
        result, _, _ = _call_exhibitor_page(base_params, [], index)
        result = _with_tool_hint(result, {
            "UPSTREAM_PARAM_INVALID": "上游 21008：请检查日期、fairIndustries 和 fairFilter 的取值。",
            "EMPTY_RESULT": "没有符合条件的参展商；请放宽日期、展会专题或参展次数条件。",
            "PRODUCT_UNAVAILABLE": "参展商搜索产品未开通或当前账号无权限。",
        })
        if _is_error(result):
            return result
        result = _decorate_result(
            result, page_index=index, page_size=size,
            total_cap=EXHIBITOR_TOTAL_CAP, extra_meta=date_meta,
        )
        return _limit_response_size(result)

    region_variants = _region_variants(fairRegion) if region_info else []
    tried_variants: list[str] = []
    scanned_items: list[dict] = []
    errors: list[dict] = []
    upstream_total: Optional[int] = None
    used_region: Optional[str] = None
    pages_scanned = 0

    for upstream_page in range(1, scan_pages + 1):
        params = dict(base_params)
        params["pageSize"] = MAX_PAGE_SIZE
        variants_for_page = [used_region] if used_region is not None else region_variants
        result, variant, tried = _call_exhibitor_page(params, variants_for_page, upstream_page)
        for attempted in tried:
            if attempted not in tried_variants:
                tried_variants.append(attempted)
        if _is_error(result):
            errors.append(result)
            break
        if not isinstance(result, dict):
            break
        if used_region is None:
            used_region = variant
        pages_scanned = upstream_page
        total = result.get("total")
        if isinstance(total, int):
            upstream_total = total
        items = result.get("resultList") or []
        if not items:
            break
        scanned_items.extend(item for item in items if isinstance(item, dict))
        if len(items) < MAX_PAGE_SIZE:
            break
        if isinstance(total, int) and upstream_page * MAX_PAGE_SIZE >= total:
            break

    if not scanned_items and errors:
        first_error = errors[0]
        first_error.setdefault("meta", {})["triedRegionFormats"] = tried_variants
        first_error.setdefault("meta", {})["scanPages"] = pages_scanned
        return _with_tool_hint(first_error, {
            "PRODUCT_UNAVAILABLE": "参展商搜索产品未开通或当前账号无权限。",
            "UPSTREAM_PARAM_INVALID": "所有地区格式都被上游拒绝；请稍后重试，或先不传 fairRegion、改用 fairIndustries/fairFilter 缩小范围。",
        })

    matches: list[dict] = []
    seen: set = set()
    keyword_local_matches = 0
    for item in scanned_items:
        if keyword and not _exhibitor_matches_keyword(item, keyword):
            continue
        keyword_local_matches += 1
        if region_info and not _exhibitor_matches_region(item, region_info["match_terms"]):
            continue
        key = _exhibitor_identity(item)
        if key in seen:
            continue
        seen.add(key)
        matches.append(item)

    start = (index - 1) * size
    page_items = matches[start:start + size]
    meta: dict[str, Any] = {
        "totalScope": "matched_within_scanned_results",
        "scannedCount": len(scanned_items),
        "scanPages": pages_scanned,
        "pageIndex": index,
        "pageSize": size,
        "returnedCount": len(page_items),
        "hasMore": start + len(page_items) < len(matches),
        "upstreamTotal": upstream_total,
        "totalNote": (
            "有关键词/地区本地过滤时，total 是扫描范围内命中数，不是全库总数；"
            "可增大 maxScanPages 扩大覆盖。"
        ),
        **date_meta,
    }
    if upstream_total is not None and upstream_total >= EXHIBITOR_TOTAL_CAP:
        # 本地过滤后 total 是命中数，不是上游总数；用 upstreamTotalCapped 区分，避免误导。
        meta["upstreamTotalCapped"] = True
        meta["totalNote"] += " 上游 total 达到显示上限 100001。"
    if keyword:
        meta["keywordFilter"] = "local"
        meta["keywordLocalMatches"] = keyword_local_matches
        if keyword_local_matches == 0:
            meta["keywordFilterIneffective"] = True
            meta["hint"] = (
                "matchKeyword 在扫描结果中没有命中。上游可能未应用该过滤条件；"
                "请增大 maxScanPages、缩小 fairRegion/fairIndustries，或先用 fuzzy_search 确认企业全称。"
            )
    if region_info:
        meta["region"] = region_info["raw"]
        meta["regionFilter"] = "local"
        meta["regionFormatUsed"] = used_region
        meta["triedRegionFormats"] = tried_variants
    if errors:
        meta["partialErrors"] = [
            {"code": error.get("code"), "upstreamCode": (error.get("meta") or {}).get("upstreamCode")}
            for error in errors[:5]
        ]

    if not matches:
        return {
            "total": 0,
            "resultList": [],
            "code": "EMPTY_RESULT",
            "message": "扫描范围内没有符合条件的参展商",
            "hint": "可增大 maxScanPages 或放宽关键词、地区、日期等条件。",
            "meta": meta,
        }

    if not page_items:
        return {
            "total": len(matches),
            "resultList": [],
            "code": "EMPTY_PAGE",
            "message": f"该页无数据；本地过滤共命中 {len(matches)} 条，请检查 pageIndex。",
            "meta": meta,
        }

    return _limit_response_size({"total": len(matches), "resultList": page_items, "meta": meta})


@mcp.tool()
def exhibition_bigdata_similar_exhibitions(
    matchKeyword: Annotated[str, Field(description="目标展会名称或展会ID")],
    pageIndex: Annotated[int, Field(description="页码，从1开始；不是偏移量", json_schema_extra={"minimum": 1})] = 1,
    pageSize: Annotated[int, Field(description="每页返回条数，范围1-50；不是结束位置", json_schema_extra={"minimum": 1, "maximum": MAX_PAGE_SIZE})] = 10,
) -> dict:
    """查询与指定展会同行业或主题相近的相似展会列表。

    请求参数:
    - matchKeyword (string, 必填): 展会名称或展会标识。
    - pageIndex (integer, 可选): 页码，从1开始，默认1。
    - pageSize (integer, 可选): 每页返回条数，1-50，默认10；不是分页结束位置。

    返回:
    - total (integer): 相似展会数量。
    - resultList (array<object>): 相似展会列表，含 _id/fairName/fairBeginTime/fairEndTime/fairIndustries/fairOrganizers/fairCountDown。
    - meta (object): 分页与返回条数信息。
    - code/error (string): 仅失败时返回。
    """
    kw, error = _validate_required_text(matchKeyword, "matchKeyword", hint="请提供展会名称或展会ID。")
    if error:
        return error
    index, size, error = _validate_pagination(pageIndex, pageSize)
    if error:
        return error
    result = _call_api_tool("66d5b7e1537c3f61d646c510", {"matchKeyword": kw, "pageIndex": index, "pageSize": size})
    if _is_error(result):
        return result
    result = _decorate_result(result, page_index=index, page_size=size)
    return _limit_response_size(result)




# =============================================================================
# 领域深度分析内化增强工具（原实验期跨源验证高价值工具合并入本服务，实现单 MCP 闭环）
# =============================================================================

@mcp.tool()
def exhibition_bigdata_bidding_info(matchKeyword: str, pageSize: int = 10, keywordType: str = None, pageIndex: int = 1) -> dict:
    """
    该接口的功能是根据输入的企业标识符（企业名称、注册号、统一社会信用代码或企业id）和主体类型，查询并返回该企业参与的招投标信息，包括招投标公告类型、项目地区、公告详情及与之相关的企业信息。此接口的用途主要是在招投标信息管理系统中，帮助用户获取特定企业的招投标参与记录和项目详情，可用于企业信用审查、合作伙伴评估、市场竞争分析等场景。如果没有企业全称则先调取fuzzy_search接口获取企业全称。


    请求参数:
    - matchKeyword: 匹配关键词 类型：string - 企业名称/注册号/统一社会信用代码/企业id
    - pageSize: 分页大小 类型：int - 一页最多获取50条数据
    - keywordType: 主体类型 类型：select - 主体类型枚举（name：企业名称，nameId：企业id，regNumber：注册号，socialCreditCode：统一社会信用代码）
    - pageIndex: 页码 类型：int - 默认从1开始

    返回参数:
    - total: 总数 类型：int
    - resultList: 结果列表 类型：list of dict
        - biddingId: 招投标Id 类型：string
        - infoType: 招投标公告类型 类型：string
        - projectAmount: 项目金额 类型：string
        - projectRegion: 项目地区 类型：dict
        - publishDate: 公告发布时间 类型：int
        - role: 招投标角色 类型：string - 招标，中标
        - title: 公告标题 类型：string
        - winningBidderList: 中标企业 类型：list of dict
            - name: 企业名称 类型：string
            - nameId: 企业ID 类型：string
        - subjectMatterList: 标的物 类型：list of string
        - purchasingBidderList: 招标企业 类型：list of dict
            - name: 企业名称 类型：string
            - nameId: 企业ID 类型：string
    """
    # 构建请求参数
    params = {
        'matchKeyword': matchKeyword,
        'pageSize': pageSize,
        'keywordType': keywordType,
        'pageIndex': pageIndex,
    }

    # 过滤None值
    params = {k: v for k, v in params.items() if v is not None}

    # 调用API
    return call_api('66bf124bf134a4c21b4fc2fa', params)

if __name__ == "__main__":
    print("正在启动MCP服务...", file=sys.stderr)
    if len(sys.argv) > 1:
        start_type = sys.argv[1]
    else:
        start_type = "stdio"

    print(f"启动方式: {start_type}", file=sys.stderr)
    if start_type == "stdio":
        print("正在使用stdio方式启动MCP服务器...", file=sys.stderr)
        mcp.run(transport="stdio")
    elif start_type == "sse":
        print("正在使用sse方式启动MCP服务器...", file=sys.stderr)
        mcp.run(transport="sse")
    elif start_type == "streamable-http":
        print("正在使用streamable-http方式启动MCP服务器...", file=sys.stderr)
        mcp.run(transport="streamable-http")
    else:
        print("请输入正确的启动方式: stdio 或 sse 或 streamable-http", file=sys.stderr)
        sys.exit(1)

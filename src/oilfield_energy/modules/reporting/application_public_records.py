"""Project public simulation records onto stable site codes without changing source files."""

import json
import re
from functools import lru_cache
from hashlib import sha256
from typing import cast, overload

from pydantic import JsonValue

# Feeder and connection names are identifiers too. Use the same mapping for
# topology keys, device references, chart axes and provenance descriptions.
ALIASES = {
    "山城": "SC",
    "shancheng": "SC",
    "shan cheng": "SC",
    "shan-cheng": "SC",
    "化子坪": "YA_B",
    "huaziping": "YA_B",
    "hua zi ping": "YA_B",
    "hua-zi-ping": "YA_B",
    "榆树": "YA_C",
    "yushu": "YA_C",
    "yu shu": "YA_C",
    "yu-shu": "YA_C",
    "杏河": "SITE_01",
    "xinghe": "SITE_01",
    "坪桥": "SITE_02",
    "pingqiao": "SITE_02",
    "沙集": "SITE_03",
    "shaji": "SITE_03",
    "新寨": "SITE_04",
    "xinzhai": "SITE_04",
    "化镰": "FDR_B02",
    "hualian": "FDR_B02",
    "油鲍": "FDR_B01",
    "youbao": "FDR_B01",
    "旦榆": "FDR_C01",
    "danyu": "FDR_C01",
    "西榆": "FDR_C02",
    "xiyu": "FDR_C02",
    "化140-265": "WT_B01",
    "山8增": "WT_C01",
    "西交大": "SRC01",
    "xjtu": "SRC01",
    "延安": "REGION_TBD",
    "yanan": "REGION_TBD",
    "yan'an": "REGION_TBD",
    "yan’an": "REGION_TBD",
    "yan-an": "REGION_TBD",
    "yan an": "REGION_TBD",
}
# Every qualified alias below contains a base alias, so the wire prefilter
# only needs the base vocabulary.
_NEEDLES = tuple(key.encode() for key in ALIASES)
for _area in ("B", "C"):
    for _pattern in ("延安（YA_{}）", "延安(YA_{})", "yan'an {}", "yan’an {}", "yanan {}"):
        ALIASES[_pattern.format(_area).lower()] = f"YA_{_area}"
    ALIASES[f"延安微网 {_area}（YA_{_area}）".lower()] = f"YA_{_area}"
    for _separator in ("", " ", "微网", "微网 ", "微电网", "微电网 ", "区域", "区域 "):
        ALIASES[f"延安{_separator}{_area}".lower()] = f"YA_{_area}"
ALIASES["山城参数化微网（sc）"] = "SC"
for _prefix in ("延安", "延安 ", "延安微网", "延安微网 ", "延安微电网", "延安区域", "延安区域 "):
    for _separator in ("、", "和", "与", "/", "及"):
        ALIASES[f"{_prefix}B{_separator}C".lower()] = "YA_B、YA_C"
for _group in ("延安两区", "延安两个区域", "延安两座微网", "延安两个微网"):
    ALIASES[_group] = "YA_B、YA_C"

_PATTERN = re.compile("|".join(map(re.escape, sorted(ALIASES, key=len, reverse=True))), re.I)


def public_text(text: str, region: str = "") -> str:
    if len(text) <= 160:
        return _short_text(text, region)
    return _substitute(text, region)


@lru_cache(maxsize=8192)
def _short_text(text: str, region: str) -> str:
    return _substitute(text, region)


def _substitute(text: str, region: str) -> str:
    def substitute(match: re.Match[str]) -> str:
        code = ALIASES[match[0].lower()]
        if code == "REGION_TBD" and region in ("YA_B", "YA_C"):
            return region
        return code

    return _PATTERN.sub(substitute, text)


def json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


@overload
def public_record(
    value: dict[str, JsonValue], region: str = "", *, digests: dict[str, str] | None = None
) -> dict[str, JsonValue]: ...


@overload
def public_record(
    value: JsonValue, region: str = "", *, digests: dict[str, str] | None = None
) -> JsonValue: ...


def public_record(
    value: JsonValue, region: str = "", *, digests: dict[str, str] | None = None
) -> JsonValue:
    """Build an independent JSON view. Reject ambiguous keys rather than merging equipment."""
    if isinstance(value, str):
        if digests and value in digests:
            return digests[value]
        return public_text(value, region)
    if isinstance(value, list):
        return [public_record(item, region, digests=digests) for item in value]
    if not isinstance(value, dict):
        return value
    local = value.get("region_id", value.get("region", value.get("name")))
    if isinstance(local, str) and local in ("SC", "YA_B", "YA_C"):
        region = local
    output: dict[str, JsonValue] = {}
    for key, item in value.items():
        public_key = public_text(key, region)
        if public_key in output:
            raise ValueError("代号转换后存在重复字段，需核对对象身份")
        if key in ("input_snapshot_json", "case_source_json") and isinstance(item, str):
            inside = cast(JsonValue, json.loads(item))
            projected = public_record(inside, region, digests=digests)
            output[public_key] = json_bytes(projected).decode() if projected != inside else item
        else:
            child_region = public_key if public_key in ("SC", "YA_B", "YA_C") else region
            output[public_key] = public_record(item, child_region, digests=digests)
        if key == "enum" and isinstance(item, list) and all(isinstance(v, str) for v in item):
            output[key] = list(dict.fromkeys(cast(list[str], output[key])))
    source = value.get("input_snapshot_json")
    if "input_sha256" in output and isinstance(source, str):
        if sha256(source.encode()).hexdigest() != value["input_sha256"]:
            raise ValueError("输入快照摘要不匹配")
        output["input_sha256"] = sha256(
            cast(str, output["input_snapshot_json"]).encode()
        ).hexdigest()
    return output


def public_json(raw: bytes) -> bytes:
    # Most large execution traces are already coded. Only parse if the wire
    # bytes contain an alias or an escaped Unicode sequence requiring decoding.
    folded = raw.lower()
    if b"\\u" not in folded and not any(token in folded for token in _NEEDLES):
        return raw
    return json_bytes(public_record(cast(JsonValue, json.loads(raw))))

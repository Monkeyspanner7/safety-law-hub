#!/usr/bin/env python3
"""
안전·건설 법령 및 판례·KOSHA 자료 자동 수집 스크립트
- 공공데이터포털 (DATA_GO_KR_KEY): 한국산업안전보건공단 안전보건법령 스마트검색 API
- 국가법령정보센터 (LAW_OC_KEY, 선택): 산안법·건설기술 진흥법·중대재해처벌법 법령/판례 API
- 출력: data/kosha.json, data/laws.json, data/cases.json, data/meta.json
- 외부 패키지 불필요 (Python 3 표준 라이브러리만 사용)
"""

import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
REQUEST_DELAY_SEC = 0.25

# ── 1. KOSHA 스마트검색 API 설정 ─────────────────────────────
KOSHA_URL = "https://apis.data.go.kr/B552468/srch/smartSearch"

KOSHA_CATEGORIES = {
    "1": "산업안전보건법",
    "2": "산업안전보건법 시행령",
    "3": "산업안전보건법 시행규칙",
    "4": "산업안전보건 기준에 관한 규칙",
    "5": "고시·훈령·예규",
    "6": "안전보건 미디어",
    "7": "KOSHA GUIDE",
    "8": "중대재해처벌법",
    "9": "중대재해처벌법 시행령",
    "11": "유해·위험작업 취업 제한 규칙",
}

# 초기 수집할 핵심 검색 키워드 (추후 자유롭게 추가/수정 가능)
KOSHA_KEYWORDS = [
    "안전보건대장",
    "중대재해",
    "안전보건관리책임자",
    "추락",
    "비계",
    "사다리",
    "거푸집",
    "굴착",
    "보호구",
    "도급",
    "위험성평가",
    "건설공사",
]

KOSHA_ROWS_PER_QUERY = 20

# ── 2. 국가법령정보센터 Open API 설정 ──────────────────────────
LAW_BASE_URL = "https://www.law.go.kr/DRF"

LAW_TARGETS = [
    {"category": "산안법", "law_query": "산업안전보건법", "prec_query": "산업안전보건법"},
    {"category": "건설진흥법", "law_query": "건설기술 진흥법", "prec_query": "건설기술 진흥법"},
    {"category": "중대재해처벌법", "law_query": "중대재해 처벌 등에 관한 법률", "prec_query": "중대재해"},
]

MAX_CASES_PER_CATEGORY = 15


def http_get_json(url: str, params: dict) -> dict:
    """URL + 쿼리 파라미터로 GET 요청 후 JSON 파싱"""
    query_string = urllib.parse.urlencode(params)
    full_url = f"{url}?{query_string}"
    req = urllib.request.Request(
        full_url,
        headers={"User-Agent": "SafetyLawHubCollector/1.0"},
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def ensure_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def strip_em_tags(text: str) -> str:
    """KOSHA 응답의 <em class='smart'>...</em> 태그 제거"""
    if not text or not isinstance(text, str):
        return ""
    return re.sub(r"</?em[^>]*>", "", text).strip()


def clean_html_breaks(text: str) -> str:
    if not text or not isinstance(text, str):
        return ""
    return re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE).strip()


def format_date(yyyymmdd: str) -> str:
    s = str(yyyymmdd or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


# ── KOSHA 수집 함수 ────────────────────────────────────────────
def fetch_kosha(service_key: str) -> list:
    collected = {}

    for keyword in KOSHA_KEYWORDS:
        print(f"[KOSHA 수집] 검색어: '{keyword}'")
        try:
            data = http_get_json(
                KOSHA_URL,
                {
                    "serviceKey": service_key,
                    "pageNo": 1,
                    "numOfRows": KOSHA_ROWS_PER_QUERY,
                    "searchValue": keyword,
                    "category": 0,  # 0: 전체
                },
            )
        except Exception as exc:
            print(f"  [오류] KOSHA API 호출 실패 ({keyword}): {exc}")
            continue

        header = data.get("response", {}).get("header", {})
        if header.get("resultCode") != "00":
            print(f"  [경고] 응답 오류 ({keyword}): {header}")
            continue

        body = data.get("response", {}).get("body", {})
        items = ensure_list(body.get("items", {}).get("item"))

        for item in items:
            doc_id = str(item.get("doc_id", "")).strip()
            if not doc_id:
                continue

            cat_code = str(item.get("category", "")).strip()
            cat_name = KOSHA_CATEGORIES.get(cat_code, f"기타({cat_code})")

            if doc_id in collected:
                if keyword not in collected[doc_id]["matched_keywords"]:
                    collected[doc_id]["matched_keywords"].append(keyword)
                continue

            content_clean = strip_em_tags(item.get("content", ""))
            collected[doc_id] = {
                "id": f"kosha-{doc_id}",
                "source": "KOSHA",
                "type": cat_name,
                "category_code": cat_code,
                "category": cat_name,
                "doc_id": doc_id,
                "title": strip_em_tags(item.get("title", "제목 없음")),
                "content": content_clean[:2000],
                "highlight_content": item.get("highlight_content", "")[:1000],
                "keywords": item.get("keyword", ""),
                "media_style": item.get("media_style", ""),
                "score": item.get("score", 0),
                "source_url": item.get("filepath", ""),
                "matched_keywords": [keyword],
            }

        time.sleep(REQUEST_DELAY_SEC)

    result = sorted(
        collected.values(),
        key=lambda x: (x.get("category_code", ""), -(x.get("score") or 0)),
    )
    print(f"-> KOSHA 총 {len(result)}건 수집 완료\n")
    return result


# ── 국가법령정보센터 수집 함수 ─────────────────────────────────
def fetch_law_detail(oc_key: str, mst: str) -> dict:
    try:
        data = http_get_json(
            f"{LAW_BASE_URL}/lawService.do",
            {"OC": oc_key, "target": "law", "MST": mst, "type": "JSON"},
        )
        reason_lines = ensure_list(
            data.get("법령", {}).get("제개정이유", {}).get("제개정이유내용")
        )
        flattened = []
        for item in reason_lines:
            if isinstance(item, list):
                flattened.extend(str(x) for x in item if x)
            elif item:
                flattened.append(str(item))
        return {"revision_reason": "\n".join(flattened).strip()[:1500]}
    except Exception as exc:
        print(f"  [경고] 법령 상세 조회 실패 (MST={mst}): {exc}")
        return {"revision_reason": ""}


def fetch_laws(oc_key: str) -> list:
    collected = {}
    for target in LAW_TARGETS:
        category = target["category"]
        query = target["law_query"]
        print(f"[법령 수집] {category} (검색어: {query})")
        try:
            data = http_get_json(
                f"{LAW_BASE_URL}/lawSearch.do",
                {
                    "OC": oc_key,
                    "target": "law",
                    "type": "JSON",
                    "query": query,
                    "display": 20,
                    "page": 1,
                },
            )
        except Exception as exc:
            print(f"  [오류] 법령 목록 조회 실패 ({query}): {exc}")
            continue

        for item in ensure_list(data.get("LawSearch", {}).get("law")):
            law_name = item.get("법령명한글", "")
            if query.replace(" ", "") not in law_name.replace(" ", ""):
                continue
            mst = str(item.get("법령일련번호", "")).strip()
            if not mst or mst in collected:
                continue

            time.sleep(REQUEST_DELAY_SEC)
            detail = fetch_law_detail(oc_key, mst)
            collected[mst] = {
                "id": f"law-{mst}",
                "source": "국가법령정보센터",
                "type": "법령",
                "category": category,
                "mst": mst,
                "law_id": str(item.get("법령ID", "")),
                "title": law_name,
                "short_name": item.get("법령약칭명", ""),
                "law_type": item.get("법령구분명", ""),
                "ministry": item.get("소관부처명", ""),
                "revision_type": item.get("제개정구분명", ""),
                "promulgation_date": format_date(item.get("공포일자", "")),
                "effective_date": format_date(item.get("시행일자", "")),
                "revision_reason": detail["revision_reason"],
                "source_url": f"https://www.law.go.kr/법령/{urllib.parse.quote(law_name)}",
            }
        time.sleep(REQUEST_DELAY_SEC)

    result = sorted(
        collected.values(),
        key=lambda x: x.get("effective_date") or x.get("promulgation_date") or "",
        reverse=True,
    )
    print(f"-> 법령 총 {len(result)}건 수집 완료\n")
    return result


def fetch_case_detail(oc_key: str, prec_id: str) -> dict:
    try:
        data = http_get_json(
            f"{LAW_BASE_URL}/lawService.do",
            {"OC": oc_key, "target": "prec", "ID": prec_id, "type": "JSON"},
        )
        body = data.get("PrecService", {})
        return {
            "holdings": clean_html_breaks(body.get("판시사항", "")),
            "summary": clean_html_breaks(body.get("판결요지", "")),
            "ref_articles": clean_html_breaks(body.get("참조조문", "")),
            "case_type": body.get("사건종류명", ""),
        }
    except Exception as exc:
        print(f"  [경고] 판례 상세 조회 실패 (ID={prec_id}): {exc}")
        return {"holdings": "", "summary": "", "ref_articles": "", "case_type": ""}


def fetch_cases(oc_key: str) -> list:
    collected = {}
    for target in LAW_TARGETS:
        category = target["category"]
        query = target["prec_query"]
        print(f"[판례 수집] {category} (검색어: {query})")
        try:
            data = http_get_json(
                f"{LAW_BASE_URL}/lawSearch.do",
                {
                    "OC": oc_key,
                    "target": "prec",
                    "type": "JSON",
                    "query": query,
                    "search": 2,
                    "sort": "ddes",
                    "display": MAX_CASES_PER_CATEGORY,
                    "page": 1,
                },
            )
        except Exception as exc:
            print(f"  [오류] 판례 목록 조회 실패 ({query}): {exc}")
            continue

        root = data.get("PrecSearch") or data.get("PrecSearchResults") or {}
        for item in ensure_list(root.get("prec")):
            prec_id = str(item.get("판례일련번호", "")).strip()
            if not prec_id:
                continue
            if prec_id in collected:
                if category not in collected[prec_id]["categories"]:
                    collected[prec_id]["categories"].append(category)
                continue

            time.sleep(REQUEST_DELAY_SEC)
            detail = fetch_case_detail(oc_key, prec_id)
            collected[prec_id] = {
                "id": f"prec-{prec_id}",
                "source": "국가법령정보센터",
                "type": "판례",
                "category": category,
                "categories": [category],
                "prec_id": prec_id,
                "title": item.get("사건명", "제목 없음"),
                "case_number": item.get("사건번호", ""),
                "court": item.get("법원명", ""),
                "decision_date": format_date(item.get("선고일자", "")),
                "case_type": detail["case_type"] or item.get("사건종류명", ""),
                "holdings": detail["holdings"],
                "summary": detail["summary"],
                "ref_articles": detail["ref_articles"],
                "source_url": f"https://www.law.go.kr/판례/({item.get('사건번호', '')})",
            }
        time.sleep(REQUEST_DELAY_SEC)

    result = sorted(
        collected.values(),
        key=lambda x: x.get("decision_date") or "",
        reverse=True,
    )
    print(f"-> 판례 총 {len(result)}건 수집 완료\n")
    return result


def save_json(filepath: str, payload) -> None:
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def main() -> None:
    kosha_key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    law_oc_key = os.environ.get("LAW_OC_KEY", "").strip()

    if not kosha_key and not law_oc_key:
        print(
            "[오류] DATA_GO_KR_KEY 또는 LAW_OC_KEY 중 최소 1개를 환경변수로 설정해야 합니다.",
            file=sys.stderr,
        )
        sys.exit(1)

    now_kst = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    print(f"=== 법령·판례·KOSHA 데이터 자동 수집 시작 ({now_kst}) ===\n")

    kosha_items = fetch_kosha(kosha_key) if kosha_key else []
    if not kosha_key:
        print("[안내] DATA_GO_KR_KEY 미설정 -> KOSHA 수집 건너뜀\n")

    laws = fetch_laws(law_oc_key) if law_oc_key else []
    cases = fetch_cases(law_oc_key) if law_oc_key else []
    if not law_oc_key:
        print("[안내] LAW_OC_KEY 미설정 -> 국가법령정보센터(법령/판례) 수집 건너뜀\n")

    meta = {
        "updated_at": now_kst,
        "enabled_sources": [
            name
            for name, active in [
                ("KOSHA 스마트검색", bool(kosha_key)),
                ("국가법령정보센터", bool(law_oc_key)),
            ]
            if active
        ],
        "counts": {
            "kosha": len(kosha_items),
            "laws": len(laws),
            "cases": len(cases),
            "total": len(kosha_items) + len(laws) + len(cases),
        },
    }

    save_json("data/kosha.json", kosha_items)
    save_json("data/laws.json", laws)
    save_json("data/cases.json", cases)
    save_json("data/meta.json", meta)

    print("=== 저장 완료 ===")
    print(f"  - data/kosha.json ({len(kosha_items)}건)")
    print(f"  - data/laws.json  ({len(laws)}건)")
    print(f"  - data/cases.json ({len(cases)}건)")
    print(f"  - data/meta.json")


if __name__ == "__main__":
    main()

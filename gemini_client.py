"""Gemini-based recipe extraction from a YouTube video URL.

Uses structured output (response_schema) so the model returns JSON we can
trust to load directly into the database.

Token-saving choices:
  - ``media_resolution`` is set to LOW so that each video frame costs ~66
    tokens instead of ~258. Recipe videos don't need fine visual detail.
  - On 429 quota errors we honor the server's ``retryDelay`` and retry once.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass

from google import genai
from google.genai import types
from google.genai.errors import ClientError


RECIPE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "is_recipe": {
            "type": "BOOLEAN",
            "description": "True only if this video actually demonstrates a cooking recipe with steps. False for mukbang, reviews, vlogs, shorts that just show food, etc.",
        },
        "title": {"type": "STRING", "description": "요리 이름 (한국어). 예: 김치찌개"},
        "servings": {"type": "STRING", "description": "예: '2인분', '3~4인분'. 알 수 없으면 빈 문자열."},
        "total_time_minutes": {"type": "INTEGER", "description": "총 조리 시간(분). 알 수 없으면 0."},
        "summary": {"type": "STRING", "description": "1~2문장 요리 소개"},
        "ingredients": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "name": {"type": "STRING", "description": "재료 이름. 예: 신김치"},
                    "amount": {"type": "STRING", "description": "분량. 예: '300g', '1/2컵', '한 줌'"},
                    "category": {
                        "type": "STRING",
                        "enum": ["main", "seasoning", "garnish"],
                        "description": "main=주재료, seasoning=양념, garnish=고명. 모르면 이 필드를 생략.",
                        "nullable": True,
                    },
                },
                "required": ["name", "amount"],
            },
        },
        "steps": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "description": {"type": "STRING", "description": "한 문장 조리 설명"},
                    "timestamp": {"type": "STRING", "description": "영상 시작 시점 MM:SS. 모르면 빈 문자열."},
                },
                "required": ["description"],
            },
        },
        "tips": {
            "type": "ARRAY",
            "items": {"type": "STRING"},
            "description": "유튜버가 강조한 노하우/팁 0~5개",
        },
    },
    "required": ["is_recipe", "title", "ingredients", "steps"],
}


SYSTEM_PROMPT = """당신은 한국 요리 영상을 보고 레시피를 정리하는 전문가입니다.
영상의 음성, 화면, 자막을 모두 활용해 정확한 재료 분량과 조리 순서를 추출하세요.

규칙:
- 재료 분량은 영상에서 언급된 그대로 (예: '한 큰술', '300g'). 추측하지 마세요.
- 조리 단계는 명확한 한 문장씩, 순서대로.
- timestamp는 가능하면 채우되, 정확하지 않으면 빈 문자열로 두세요.
- 요리 영상이 아니면 (먹방/리뷰/브이로그) is_recipe=false 로 두고 나머지는 비워두세요.
- 모든 한국어 출력은 자연스러운 한국어로.
"""

USER_PROMPT = "이 영상의 레시피를 위 스키마에 맞게 JSON으로 정리해주세요."


@dataclass
class GeminiConfig:
    api_key: str
    model: str = "gemini-2.5-flash"


def load_config() -> GeminiConfig:
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY 환경변수가 설정되지 않았습니다. .env 파일을 확인하세요.")
    return GeminiConfig(
        api_key=api_key,
        model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"),
    )


def extract_recipe(video_url: str, cfg: GeminiConfig | None = None) -> dict:
    """Send a YouTube URL to Gemini and return the parsed recipe dict."""
    cfg = cfg or load_config()
    client = genai.Client(api_key=cfg.api_key)

    contents = types.Content(
        role="user",
        parts=[
            types.Part(file_data=types.FileData(file_uri=video_url)),
            types.Part(text=USER_PROMPT),
        ],
    )

    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        response_mime_type="application/json",
        response_schema=RECIPE_SCHEMA,
        temperature=0.2,
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW,
    )

    response = _call_with_quota_retry(client, cfg.model, contents, config)

    text = response.text or "{}"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Gemini가 JSON이 아닌 응답을 반환했습니다: {text[:500]}") from e

    return _normalize(data)


def _call_with_quota_retry(client, model, contents, config, max_attempts: int = 3):
    """Invoke generate_content; on 429 quota errors, sleep retryDelay and retry."""
    last_err: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return client.models.generate_content(
                model=model,
                contents=contents,
                config=config,
            )
        except ClientError as e:
            last_err = e
            status = getattr(e, "status_code", None) or getattr(e, "code", None)
            if status != 429 or attempt == max_attempts:
                raise
            delay = _parse_retry_delay(e) or 30
            print(f"  [quota] 분당 한도 초과 — {delay}초 대기 후 재시도 (attempt {attempt}/{max_attempts})")
            time.sleep(delay + 2)
    if last_err:
        raise last_err
    raise RuntimeError("unreachable")


def _parse_retry_delay(err: ClientError) -> int | None:
    """Pull retryDelay from the error message ('Please retry in 18.93s' or details)."""
    text = str(err)
    m = re.search(r"retry in (\d+(?:\.\d+)?)\s*s", text)
    if m:
        return int(float(m.group(1)) + 1)
    m = re.search(r"'retryDelay':\s*'(\d+)s'", text)
    if m:
        return int(m.group(1))
    return None


def _normalize(data: dict) -> dict:
    """Coerce empty strings to None so the DB stays clean."""
    def clean(v):
        if isinstance(v, str) and v.strip() == "":
            return None
        return v

    out = {
        "is_recipe": bool(data.get("is_recipe", False)),
        "title": clean(data.get("title")),
        "servings": clean(data.get("servings")),
        "total_time_minutes": data.get("total_time_minutes") or None,
        "summary": clean(data.get("summary")),
        "ingredients": [
            {
                "name": (i.get("name") or "").strip(),
                "amount": clean(i.get("amount")),
                "category": clean(i.get("category")),
            }
            for i in (data.get("ingredients") or [])
            if (i.get("name") or "").strip()
        ],
        "steps": [
            {
                "description": (s.get("description") or "").strip(),
                "timestamp": clean(s.get("timestamp")),
            }
            for s in (data.get("steps") or [])
            if (s.get("description") or "").strip()
        ],
        "tips": [t for t in (data.get("tips") or []) if isinstance(t, str) and t.strip()],
    }
    if out["total_time_minutes"] == 0:
        out["total_time_minutes"] = None
    return out

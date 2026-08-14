"""LLM 어댑터 — ANTHROPIC_API_KEY 있으면 anthropic SDK, 없으면 claude CLI.

토큰 절감:
- 모델 sonnet 고정 (사용자 지정)
- thinking disabled (분류/요약 작업에 사고 토큰 불필요)
- SDK 경로: system 프롬프트에 prompt caching 적용
- 모든 호출 토큰 사용량을 llm_usage 테이블에 기록
"""
import json
import logging
import os
import re
import shutil
import subprocess

from .. import db

log = logging.getLogger(__name__)


class LLMError(Exception):
    pass


class LLMClient:
    def __init__(self, cfg: dict):
        llm = cfg["llm"]
        self.model_sdk = llm.get("model_sdk", "claude-sonnet-5")
        self.model_cli = llm.get("model_cli", "sonnet")
        self.model_openrouter = llm.get("model_openrouter", "google/gemini-2.0-flash-lite-001:free")
        mode = llm.get("mode", "auto")
        if mode == "auto":
            if os.environ.get("OPENROUTER_API_KEY"):
                mode = "openrouter"
            elif os.environ.get("ANTHROPIC_API_KEY"):
                mode = "sdk"
            else:
                mode = "cli"
        self.mode = mode
        if self.mode == "cli" and not shutil.which("claude"):
            raise LLMError("claude CLI not found and no ANTHROPIC_API_KEY / OPENROUTER_API_KEY")
        if self.mode == "openrouter" and not os.environ.get("OPENROUTER_API_KEY"):
            raise LLMError("OPENROUTER_API_KEY environment variable is missing")

    def complete(self, stage: str, system: str, prompt: str, max_tokens: int = 4000) -> str:
        last_err = None
        for attempt in (1, 2):  # 실패 시 1회 재시도
            try:
                if self.mode == "sdk":
                    return self._sdk(stage, system, prompt, max_tokens)
                elif self.mode == "openrouter":
                    return self._openrouter(stage, system, prompt, max_tokens)
                return self._cli(stage, system, prompt)
            except Exception as e:
                last_err = e
                log.warning("LLM call failed (stage=%s attempt=%s): %s", stage, attempt, e)
        raise LLMError(f"LLM call failed after retry: {last_err}")

    def _sdk(self, stage: str, system: str, prompt: str, max_tokens: int) -> str:
        import anthropic
        client = anthropic.Anthropic()
        resp = client.messages.create(
            model=self.model_sdk,
            max_tokens=max_tokens,
            thinking={"type": "disabled"},
            system=[{"type": "text", "text": system,
                     "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": prompt}],
        )
        if resp.stop_reason == "refusal":
            raise LLMError("model refused")
        db.add_usage(stage, "sdk", self.model_sdk,
                     resp.usage.input_tokens
                     + (getattr(resp.usage, "cache_creation_input_tokens", 0) or 0)
                     + (getattr(resp.usage, "cache_read_input_tokens", 0) or 0),
                     resp.usage.output_tokens)
        return "".join(b.text for b in resp.content if b.type == "text")

    def _openrouter(self, stage: str, system: str, prompt: str, max_tokens: int) -> str:
        import requests
        api_key = os.environ.get("OPENROUTER_API_KEY")
        if not api_key:
            raise LLMError("OPENROUTER_API_KEY environment variable is missing")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/finance-wiki",
            "X-Title": "finance-wiki",
        }
        payload = {
            "model": self.model_openrouter,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        }

        res = requests.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=payload, timeout=120)
        if res.status_code != 200:
            raise LLMError(f"OpenRouter API error status={res.status_code}: {res.text[:500]}")

        data = res.json()
        if "error" in data:
            raise LLMError(f"OpenRouter API error: {data['error']}")

        choices = data.get("choices", [])
        if not choices:
            raise LLMError("OpenRouter API returned empty choices")

        content = choices[0].get("message", {}).get("content", "") or ""

        usage = data.get("usage") or {}
        in_tokens = usage.get("prompt_tokens") or usage.get("input_tokens") or 0
        out_tokens = usage.get("completion_tokens") or usage.get("output_tokens") or 0
        db.add_usage(stage, "openrouter", self.model_openrouter, in_tokens, out_tokens)

        return content

    def _cli(self, stage: str, system: str, prompt: str) -> str:
        # CLI 경로는 system 플래그 호환성 문제를 피해 프롬프트에 병합
        full = f"<system>\n{system}\n</system>\n\n{prompt}"
        proc = subprocess.run(
            ["claude", "-p", "--model", self.model_cli, "--output-format", "json"],
            input=full, capture_output=True, text=True, timeout=600,
        )
        if proc.returncode != 0:
            raise LLMError(f"claude CLI rc={proc.returncode}: {proc.stderr[:500]}")
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            raise LLMError(f"claude CLI non-json output: {proc.stdout[:300]}")
        if data.get("is_error"):
            raise LLMError(f"claude CLI error result: {str(data.get('result'))[:300]}")
        usage = data.get("usage") or {}
        db.add_usage(stage, "cli", data.get("model", self.model_cli),
                     (usage.get("input_tokens", 0) or 0)
                     + (usage.get("cache_creation_input_tokens", 0) or 0)
                     + (usage.get("cache_read_input_tokens", 0) or 0),
                     usage.get("output_tokens", 0) or 0)
        return data.get("result", "")


def extract_json(text: str):
    """모델 출력에서 JSON 배열/객체 추출 (코드펜스 등 방어적 처리)."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.M).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for open_ch, close_ch in (("[", "]"), ("{", "}")):
        start = text.find(open_ch)
        end = text.rfind(close_ch)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise LLMError(f"cannot parse JSON from model output: {text[:200]}")

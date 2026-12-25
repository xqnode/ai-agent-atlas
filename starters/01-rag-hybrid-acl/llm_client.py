"""零第三方依赖的 OpenAI 兼容模型客户端（统一读取 LLM_* / EMBEDDING_* 环境变量）。"""

from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.request
from dataclasses import dataclass

DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_LLM_MODEL = "qwen3.7-flash"
DEFAULT_EMBEDDING_MODEL = "qwen3.7-text-embedding-flash"


@dataclass(frozen=True)
class ChatReply:
    """结构化对话响应，显式保留结束原因以防把截断结果当完整回答。"""

    content: str
    finish_reason: str | None


class OpenAICompatibleClient:
    """使用标准库发起兼容接口的向量与对话请求（默认推荐阿里云百炼单供应商）。"""

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_LLM_MODEL,
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.embedding_model = embedding_model
        self.timeout_seconds = timeout_seconds

    @classmethod
    def from_env(cls, *, force_offline: bool = False) -> OpenAICompatibleClient | None:
        """从进程环境变量构建客户端；未配置有效密钥或显式离线时返回 None。"""
        if force_offline:
            return None
        api_key = os.getenv("LLM_API_KEY", "").strip()
        if not api_key or api_key == "your_api_key_here":
            return None
        base_url = os.getenv("LLM_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
        model = os.getenv("LLM_MODEL", DEFAULT_LLM_MODEL).strip() or DEFAULT_LLM_MODEL
        emb_model = (
            os.getenv("EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL).strip()
            or DEFAULT_EMBEDDING_MODEL
        )
        return cls(
            api_key=api_key,
            base_url=base_url,
            model=model,
            embedding_model=emb_model,
        )

    def _post_json(self, path: str, payload: dict[str, object]) -> dict[str, object]:
        """发起带显式超时的 JSON POST 请求并校验顶层为 JSON 对象。"""
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url=f"{self.base_url}{path}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        # 使用 add_unredirected_header 防止服务端返回跨域 302 时把密钥转发给其他域名
        req.add_unredirected_header("Authorization", f"Bearer {self.api_key}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            raise RuntimeError(f"模型接口返回 HTTP {exc.code}: {detail}") from exc
        if not isinstance(parsed, dict):
            raise TypeError("模型接口返回了非 JSON 对象响应")
        return parsed

    def embed(self, text: str) -> list[float]:
        """调用兼容接口生成文本向量，严格校验非空且全为有限数值。"""
        data = self._post_json(
            "/embeddings",
            {"model": self.embedding_model, "input": text},
        )
        items = data.get("data")
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            raise ValueError("Embedding 响应缺少有效 data[0] 对象")
        vec = items[0].get("embedding")
        if not isinstance(vec, list) or not vec:
            raise ValueError("Embedding 响应中的 embedding 必须为非空数值列表")
        result: list[float] = []
        for item in vec:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise TypeError("Embedding 向量包含非数值元素")
            val = float(item)
            if not math.isfinite(val):
                raise ValueError("Embedding 向量包含 NaN 或无穷大")
            result.append(val)
        return result

    def chat_with_meta(self, system_prompt: str, user_prompt: str) -> ChatReply:
        """调用兼容接口生成回答，并严格校验非空字符串正文与结束原因。"""
        data = self._post_json(
            "/chat/completions",
            {
                "model": self.model,
                "temperature": 0.1,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
        )
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ValueError("对话响应缺少有效 choices[0] 对象")
        first = choices[0]
        message = first.get("message")
        if not isinstance(message, dict):
            raise TypeError("对话响应缺少 message 对象")
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("对话响应缺少非空字符串 message.content")
        raw_reason = first.get("finish_reason")
        if raw_reason is not None and not isinstance(raw_reason, str):
            raise TypeError("对话响应中的 finish_reason 必须为字符串或 null")
        return ChatReply(content=content.strip(), finish_reason=raw_reason)

    def chat(self, system_prompt: str, user_prompt: str) -> str:
        """返回生成正文；若服务端报告按长度截断或异常结束，显式标注避免误当完整答案。"""
        reply = self.chat_with_meta(system_prompt=system_prompt, user_prompt=user_prompt)
        if reply.finish_reason == "length":
            return f"{reply.content}\n[注意：上游输出达到长度上限被截断，finish_reason=length]"
        if reply.finish_reason not in (None, "stop"):
            return f"{reply.content}\n[注意：上游非正常结束，finish_reason={reply.finish_reason}]"
        return reply.content

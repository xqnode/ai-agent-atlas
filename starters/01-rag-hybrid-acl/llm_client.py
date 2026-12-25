"""零第三方依赖的 OpenAI 兼容模型客户端（统一读取 LLM_* / EMBEDDING_* 环境变量）。"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_LLM_MODEL = "qwen3.7-flash"
DEFAULT_EMBEDDING_MODEL = "qwen3.7-text-embedding-flash"


class OpenAICompatibleClient:
    """使用标准库发起兼容接口的向量与对话请求，支持阿里云百炼、DeepSeek 等国内服务。"""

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
    def from_env(cls) -> OpenAICompatibleClient | None:
        """从环境变量构建客户端；未配置有效密钥时返回 None 并自动走离线演示。"""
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
        """发起带显式超时的 JSON POST 请求。"""
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url=f"{self.base_url}{path}",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            raise RuntimeError(f"模型接口返回 HTTP {exc.code}: {detail}") from exc

    def embed(self, text: str) -> list[float]:
        """调用兼容接口生成文本向量。"""
        data = self._post_json(
            "/embeddings",
            {"model": self.embedding_model, "input": text},
        )
        items = data.get("data")
        if not isinstance(items, list) or not items:
            raise RuntimeError("Embedding 响应缺少 data 字段")
        vec = items[0].get("embedding")
        if not isinstance(vec, list):
            raise TypeError("Embedding 响应中的 embedding 字段必须为列表")
        return [float(x) for x in vec]

    def chat(self, system_prompt: str, user_prompt: str) -> str:
        """调用兼容接口生成带引用约束的回答。"""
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
        if not isinstance(choices, list) or not choices:
            raise RuntimeError("对话响应缺少 choices 字段")
        message = choices[0].get("message", {})
        return str(message.get("content", "")).strip()

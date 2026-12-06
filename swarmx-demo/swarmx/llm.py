"""LLM planner 接入：OpenAI 兼容 /chat/completions，纯标准库实现。

可接的端点：
- 板端 hobot_llamacpp 起的本地服务
- 任意 OpenAI 兼容 HTTP 网关

密钥不进配置文件（项目要提交）：默认从环境变量 SWARMX_LLM_API_KEY 读取。
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Any, Dict

DEFAULT_TIMEOUT = 60.0


def chat(cfg: Dict[str, Any], prompt: str, timeout: float = DEFAULT_TIMEOUT) -> str:
    base = cfg.get("base_url") or os.environ.get("SWARMX_LLM_BASE_URL")
    if not base:
        raise ValueError("llm.base_url 未配置（config.json 或环境变量 SWARMX_LLM_BASE_URL）")
    api_key = os.environ.get(cfg.get("api_key_env", "SWARMX_LLM_API_KEY"), "") or cfg.get("api_key", "")
    payload = {
        "model": cfg.get("model", ""),
        "messages": [
            {"role": "system", "content": cfg.get("system", "你是一个任务编排助手，只输出 JSON。")},
            {"role": "user", "content": prompt},
        ],
        "temperature": float(cfg.get("temperature", 0.1)),
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


def make_llm_fn(cfg: Dict[str, Any]):
    """返回 planner.plan_with_llm 需要的 llm_fn(prompt)->str。"""

    def llm_fn(prompt: str) -> str:
        return chat(cfg, prompt)

    return llm_fn
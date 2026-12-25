"""视觉模型接口（可插拔）。

用途：当 OCR 不足以理解屏幕（图标、复杂布局、需要语义判断）时，
把当前截图交给多模态模型，让它返回结构化动作建议（JSON）。

默认关闭。启用方式：
  * settings.vision_enabled = True
  * 设置 vision_endpoint / vision_api_key / vision_model
  * 兼容 OpenAI Chat Completions 协议（含 /v1/chat/completions）

返回约定（模型被提示输出）：
  {"thought": "...", "action": {"type": "click", "x": 100, "y": 200}}
  或 action.type in {click,long_press,drag,hotkey,type,scroll,none}
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass

from ..config import settings


@dataclass
class VisionSuggestion:
    thought: str
    action: dict
    raw: str = ""

    def to_dict(self) -> dict:
        return {"thought": self.thought, "action": self.action, "raw": self.raw}


SYSTEM_PROMPT = """你是一个桌面自动化助手。用户会给你一张电脑屏幕截图和一个任务目标。
请分析截图，判断如何完成目标，并只输出 JSON（不要多余文字）：
{
  "thought": "简短说明你的判断",
  "action": {
    "type": "click|double_click|right_click|long_press|drag|scroll|hotkey|type|done|none",
    "x": 像素x, "y": 像素y,
    "x2": 拖动终点x, "y2": 拖动终点y,
    "keys": ["ctrl","l"],
    "text": "要输入的文本",
    "amount": 滚动量
  }
}
坐标基于图片原始像素。若已完成或无法判断，type 用 done 或 none。"""


class VisionClient:
    def __init__(self):
        self.enabled = settings.vision_enabled
        self.endpoint = settings.vision_endpoint.rstrip("/")
        self.key = settings.vision_api_key
        self.model = settings.vision_model

    def analyze(self, image_path: str, goal: str) -> VisionSuggestion:
        """把截图与目标发给视觉模型，返回结构化动作建议。"""
        if not self.enabled:
            raise RuntimeError("视觉模型未启用（settings.vision_enabled=False）")
        if not self.endpoint:
            raise RuntimeError("未配置 vision_endpoint")
        b64 = base64.b64encode(open(image_path, "rb").read()).decode()
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": [
                    {"type": "text", "text": f"任务目标：{goal}"},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ]},
            ],
            "temperature": 0,
        }
        try:
            import urllib.request
            req = urllib.request.Request(
                f"{self.endpoint}/chat/completions",
                data=json.dumps(payload).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = json.loads(resp.read().decode())
            content = body["choices"][0]["message"]["content"]
        except Exception as e:
            raise RuntimeError(f"视觉模型请求失败: {e}") from e
        return self._parse(content)

    @staticmethod
    def _parse(content: str) -> VisionSuggestion:
        text = content.strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:]
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            start, end = text.find("{"), text.rfind("}")
            obj = json.loads(text[start:end + 1]) if start >= 0 and end > start else {}
        return VisionSuggestion(
            thought=obj.get("thought", ""),
            action=obj.get("action", {"type": "none"}),
            raw=content,
        )


vision = VisionClient()

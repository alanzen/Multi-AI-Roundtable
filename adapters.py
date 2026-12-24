"""
adapters.py
统一封装各家AI的调用接口，屏蔽API格式差异。
OpenAI / DeepSeek / 通义千问(Qwen/DashScope) 都兼容 OpenAI 的 chat.completions 格式，
所以只需要一个 OpenAICompatibleAdapter，换 base_url 和 model 名字即可。
Claude 用 Anthropic 官方 SDK，格式略有不同，单独写一个 adapter。

多模态支持：
messages 里某条消息的 content 除了普通字符串，也可以是"中立格式"的内容块列表：
  [{"type": "text", "text": "..."}, {"type": "image", "media_type": "image/png", "data": "<base64>"}]
每个adapter的 chat() 在真正调用API前，会把这种中立格式转换成各家要求的具体格式。
注意：不是所有模型都支持图片输入，纯文本模型收到图片块会报错，但不影响其他模型继续工作
（safe_chat 会捕获异常，显示 [ERROR]，不会拖垮整个讨论流程）。
"""

import os
import asyncio
from dataclasses import dataclass


@dataclass
class ModelReply:
    name: str
    content: str
    error: str | None = None


def _convert_content_openai(content):
    """把中立格式的content块转换成OpenAI兼容格式。字符串content原样返回。"""
    if isinstance(content, str):
        return content
    blocks = []
    for block in content:
        if block["type"] == "text":
            blocks.append({"type": "text", "text": block["text"]})
        elif block["type"] == "image":
            blocks.append({
                "type": "image_url",
                "image_url": {"url": f"data:{block['media_type']};base64,{block['data']}"},
            })
    return blocks


def _convert_content_anthropic(content):
    """把中立格式的content块转换成Anthropic格式。字符串content原样返回。"""
    if isinstance(content, str):
        return content
    blocks = []
    for block in content:
        if block["type"] == "text":
            blocks.append({"type": "text", "text": block["text"]})
        elif block["type"] == "image":
            blocks.append({
                "type": "image",
                "source": {"type": "base64", "media_type": block["media_type"], "data": block["data"]},
            })
    return blocks


class ModelAdapter:
    """所有适配器的基类，子类只需要实现 chat()"""

    name: str = "base"

    async def chat(self, messages: list[dict]) -> str:
        """
        messages 格式统一为 OpenAI 风格：
        [{"role": "user", "content": "..."}, {"role": "assistant", "content": "..."}, ...]
        content 可以是字符串，也可以是上面说的中立格式内容块列表（图文混合）。
        """
        raise NotImplementedError

    async def safe_chat(self, messages: list[dict]) -> ModelReply:
        """带异常保护的调用，单个模型挂了不影响其他模型继续跑"""
        try:
            content = await self.chat(messages)
            return ModelReply(name=self.name, content=content)
        except Exception as e:
            return ModelReply(name=self.name, content="", error=str(e))


class OpenAICompatibleAdapter(ModelAdapter):
    """
    适用于: OpenAI (ChatGPT) / DeepSeek / 通义千问(DashScope兼容模式) / Kimi / 智谱GLM / Gemini
    这些都可以用 openai 官方 python sdk 调用，只是 base_url 和 model 不同。

    temperature 默认0.7，但不是所有厂商/模型都接受任意值——比如Kimi某些模型
    只允许 temperature=1，传别的值会报400错误，所以这里做成可配置的，
    按模型在 build_adapters_from_env() 里单独指定。
    """

    def __init__(self, name: str, api_key: str, base_url: str, model: str, temperature: float = 0.7):
        self.name = name
        self.model = model
        self.temperature = temperature
        # 延迟导入，避免用户没装某个包时其他模型也跑不了
        from openai import AsyncOpenAI

        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url)

    async def chat(self, messages: list[dict]) -> str:
        converted = [
            {"role": m["role"], "content": _convert_content_openai(m["content"])}
            for m in messages
        ]
        resp = await self.client.chat.completions.create(
            model=self.model,
            messages=converted,
            temperature=self.temperature,
        )
        return resp.choices[0].message.content


class ClaudeAdapter(ModelAdapter):
    def __init__(self, name: str, api_key: str, model: str):
        self.name = name
        self.model = model
        from anthropic import AsyncAnthropic

        self.client = AsyncAnthropic(api_key=api_key)

    async def chat(self, messages: list[dict]) -> str:
        # Anthropic API 的 system prompt 是单独字段，这里做个简单转换
        # 注意：没有system内容时，不能传 system=None ——Anthropic接口收到显式的null会校验报错，
        # 必须完全不传这个参数才行，所以用 kwargs 字典按需拼装。
        system_msgs = [m["content"] for m in messages if m["role"] == "system"]
        chat_msgs = [
            {"role": m["role"], "content": _convert_content_anthropic(m["content"])}
            for m in messages
            if m["role"] != "system"
        ]

        extra_kwargs = {}
        if system_msgs:
            extra_kwargs["system"] = "\n".join(system_msgs)

        resp = await self.client.messages.create(
            model=self.model,
            max_tokens=1500,
            messages=chat_msgs,
            **extra_kwargs,
        )
        return resp.content[0].text


class LanguageAdapter(ModelAdapter):
    """
    包装另一个 adapter，在每次调用时给最后一条用户消息末尾追加"请用某某语言回答"的指令。
    这样界面选了 English / 日本語 时，各模型（包括裁判的打分、澄清、仲裁）都用对应语言输出，
    不需要改动 orchestrator 里每一个提示词。中文（默认）不追加任何内容。
    """

    def __init__(self, inner: ModelAdapter, instruction: str):
        self.inner = inner
        self.name = inner.name
        self.instruction = instruction

    def _with_instruction(self, messages: list[dict]) -> list[dict]:
        msgs = [dict(m) for m in messages]
        for m in reversed(msgs):
            if m["role"] != "user":
                continue
            content = m["content"]
            if isinstance(content, str):
                m["content"] = content + self.instruction
            else:
                blocks = [dict(b) for b in content]
                for b in blocks:
                    if b["type"] == "text":
                        b["text"] = b["text"] + self.instruction
                        break
                else:
                    blocks.insert(0, {"type": "text", "text": self.instruction.strip()})
                m["content"] = blocks
            break
        return msgs

    async def chat(self, messages: list[dict]) -> str:
        return await self.inner.chat(self._with_instruction(messages))

    async def safe_chat(self, messages: list[dict]) -> ModelReply:
        return await self.inner.safe_chat(self._with_instruction(messages))


def wrap_language(adapter: ModelAdapter, lang: str) -> ModelAdapter:
    """按语言包装adapter；中文或不认识的语言原样返回"""
    from i18n import LANG_INSTRUCTION, norm
    instruction = LANG_INSTRUCTION.get(norm(lang), "")
    return LanguageAdapter(adapter, instruction) if instruction else adapter


def build_adapters_from_env() -> list[ModelAdapter]:
    """
    从环境变量读取各家API Key，自动构建可用的adapter列表。
    没配置key的模型会被自动跳过（不报错，方便你只测试手头有的模型）。
    """
    adapters: list[ModelAdapter] = []

    if os.getenv("OPENAI_API_KEY"):
        adapters.append(
            OpenAICompatibleAdapter(
                name="ChatGPT",
                api_key=os.getenv("OPENAI_API_KEY"),
                base_url="https://api.openai.com/v1",
                model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            )
        )

    if os.getenv("DEEPSEEK_API_KEY"):
        adapters.append(
            OpenAICompatibleAdapter(
                name="DeepSeek",
                api_key=os.getenv("DEEPSEEK_API_KEY"),
                base_url="https://api.deepseek.com/v1",
                model=os.getenv("DEEPSEEK_MODEL", "deepseek-flash"),
            )
        )

    if os.getenv("DASHSCOPE_API_KEY"):
        adapters.append(
            OpenAICompatibleAdapter(
                name="Qwen",
                api_key=os.getenv("DASHSCOPE_API_KEY"),
                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
                model=os.getenv("QWEN_MODEL", "qwen-plus"),
            )
        )

    if os.getenv("ANTHROPIC_API_KEY"):
        adapters.append(
            ClaudeAdapter(
                name="Claude",
                api_key=os.getenv("ANTHROPIC_API_KEY"),
                model=os.getenv("CLAUDE_MODEL", "claude-sonnet-4-6"),
            )
        )

    if os.getenv("MOONSHOT_API_KEY"):
        adapters.append(
            OpenAICompatibleAdapter(
                name="Kimi",
                api_key=os.getenv("MOONSHOT_API_KEY"),
                base_url="https://api.moonshot.cn/v1",
                model=os.getenv("KIMI_MODEL", "kimi-k3"),
                # Kimi部分模型只接受 temperature=1，传其他值会报400错误
                temperature=float(os.getenv("KIMI_TEMPERATURE", "1")),
            )
        )

    if os.getenv("ZHIPU_API_KEY"):
        adapters.append(
            OpenAICompatibleAdapter(
                name="智谱GLM",
                api_key=os.getenv("ZHIPU_API_KEY"),
                base_url="https://open.bigmodel.cn/api/paas/v4",
                model=os.getenv("GLM_MODEL", "glm-4-flash"),
            )
        )

    if os.getenv("GOOGLE_API_KEY"):
        adapters.append(
            OpenAICompatibleAdapter(
                name="Gemini",
                api_key=os.getenv("GOOGLE_API_KEY"),
                base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash"),
            )
        )

    return adapters

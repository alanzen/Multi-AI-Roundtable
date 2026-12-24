"""
app.py
Web版后端。用FastAPI包一层 DiscussionSession，提供分步式API：
  POST /api/session          创建会话，跑第0轮，返回状态
  POST /api/session/{id}/step   跑下一轮（可带人工反馈），返回状态
  POST /api/session/{id}/finalize  跑仲裁，返回最终结果
  GET  /api/session/{id}     查询当前状态（比如前端刷新页面用）
  POST /api/session/{id}/cancel     叫停正在进行的操作（回滚，不留痕迹）
  POST /api/session/{id}/terminate  终止整个讨论
  POST /api/session/{id}/exclude    踢出某个模型并立即重新打分
  POST /api/session/{id}/restore    恢复被踢出的模型
  POST /api/session/{id}/clarify    分层澄清（六顶思考帽）
  POST /api/session/{id}/adjudicate 人类裁定价值层争议

注意：session_id 由前端在开始讨论时生成并传入，这样第一轮回答进行中也能叫停。

会话状态存在内存里（dict），仅用于demo，重启服务会丢失，不做持久化。

访问控制：
如果 .env 里设置了 ACCESS_TOKEN，所有 /api/* 请求都必须在请求头里带
X-Access-Token，值匹配才放行，防止别人蹭你的API Key额度。
没设置 ACCESS_TOKEN 则不做校验（方便本机开发），但启动时会打印警告。
"""

import os
import uuid
import secrets
import asyncio
from fastapi import FastAPI, HTTPException, Depends, Header, APIRouter
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from dotenv import load_dotenv

from adapters import build_adapters_from_env, wrap_language
from i18n import t, norm
from orchestrator import (DiscussionSession, state_to_markdown, pick_judge,
                          SessionBusy, OperationCancelled, SessionStopped)
from web_fetch import fetch_url

load_dotenv()

ACCESS_TOKEN = os.getenv("ACCESS_TOKEN", "").strip()

app = FastAPI(title="多AI协作讨论")

# session_id -> DiscussionSession
SESSIONS: dict[str, DiscussionSession] = {}


async def verify_access(x_access_token: str | None = Header(default=None), x_lang: str | None = Header(default=None)):
    """校验访问密码。ACCESS_TOKEN 没配置时视为本地开发模式，直接放行。"""
    if not ACCESS_TOKEN:
        return
    if not x_access_token or not secrets.compare_digest(x_access_token, ACCESS_TOKEN):
        raise HTTPException(401, t(x_lang, "auth_bad"))


api = APIRouter(prefix="/api", dependencies=[Depends(verify_access)])


class AttachmentIn(BaseModel):
    type: str  # "text" 或 "image"
    filename: str = "未命名文件"
    text: str | None = None          # type=="text" 时必填
    media_type: str | None = None    # type=="image" 时必填，如 image/png
    data: str | None = None          # type=="image" 时必填，base64编码


class StartRequest(BaseModel):
    question: str
    max_rounds: int = 3
    human_threshold: int = 6
    converge_threshold: int = 3
    attachments: list[AttachmentIn] = []
    selected_models: list[str] = []  # 为空表示使用全部已配置的模型
    judge_model: str | None = None   # 指定用哪个模型当裁判；不指定则自动挑一个没参与讨论的模型
    session_id: str | None = None    # 前端生成的会话id（UUID），用于第一轮就能叫停
    language: str | None = None      # 模型回答语言（zh/en/ja），不传则用请求头 X-Lang


class StepRequest(BaseModel):
    human_feedback: str | None = None


class ExcludeRequest(BaseModel):
    model: str
    reason: str = ""


class RestoreRequest(BaseModel):
    model: str


class TerminateRequest(BaseModel):
    reason: str = ""


class AdjudicateRequest(BaseModel):
    rulings: dict[str, str] = {}


class FetchUrlRequest(BaseModel):
    url: str


@api.get("/models")
async def list_models(x_lang: str | None = Header(default=None)):
    """返回当前已配置API Key、可用的模型列表，前端用来提示用户"""
    adapters = build_adapters_from_env()
    return {"models": [a.name for a in adapters]}


@api.post("/fetch-url")
async def fetch_url_endpoint(req: FetchUrlRequest, x_lang: str | None = Header(default=None)):
    """
    抓取一个网页链接的正文，返回给前端预览。前端拿到结果后会把它当成一个
    "文本附件"加进 attachments 列表，跟上传文本文件走的是同一套后续流程。
    requests是同步阻塞调用，用 asyncio.to_thread 丢到线程池跑，不卡住事件循环。
    """
    try:
        result = await asyncio.to_thread(fetch_url, req.url, norm(x_lang))
        return result
    except ValueError as e:
        raise HTTPException(400, str(e))


@api.post("/session")
async def create_session(req: StartRequest, x_lang: str | None = Header(default=None)):
    all_adapters = build_adapters_from_env()
    if not all_adapters:
        raise HTTPException(400, t(x_lang, "no_keys"))

    participants = all_adapters
    if req.selected_models:
        participants = [a for a in all_adapters if a.name in req.selected_models]
        if not participants:
            raise HTTPException(400, t(x_lang, "no_selected_models"))

    if not req.question.strip() and not req.attachments:
        raise HTTPException(400, t(x_lang, "empty_question"))

    lang = norm(req.language or x_lang)
    question = req.question.strip() or t(lang, "default_question")

    judge, judge_is_independent = pick_judge(all_adapters, participants, req.judge_model)
    # 界面选了英文/日文时，让所有模型（含裁判）用对应语言回答；中文原样返回
    participants = [wrap_language(a, lang) for a in participants]
    judge = wrap_language(judge, lang)

    session = DiscussionSession(
        participants,
        question,
        judge_adapter=judge,
        judge_is_independent=judge_is_independent,
        human_trigger_threshold=req.human_threshold,
        convergence_threshold=req.converge_threshold,
        max_rounds=req.max_rounds,
        language=norm(x_lang or lang),
    )
    session_id = (req.session_id or "").strip() or str(uuid.uuid4())
    try:
        uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(400, t(x_lang, "bad_uuid"))
    if session_id in SESSIONS:
        raise HTTPException(409, t(x_lang, "sid_exists"))
    SESSIONS[session_id] = session   # 先登记再开始，这样第一轮进行中就能被 /cancel 找到

    attachments = [a.model_dump() for a in req.attachments]
    try:
        state = await session.start(attachments=attachments)
    except OperationCancelled:
        return {"session_id": session_id, "cancelled": True, **session.state()}
    return {"session_id": session_id, **state}


def _get(session_id: str, x_lang: str | None = None) -> DiscussionSession:
    session = SESSIONS.get(session_id)
    if not session:
        raise HTTPException(404, t(x_lang, "session_missing"))
    if x_lang:
        session.lang = norm(x_lang)   # 界面语言可以中途切换，之后的提示信息跟着换
    return session


async def _guarded(session_id: str, session: DiscussionSession, coro):
    """统一错误映射：忙→409，已终止→409，被叫停→返回 cancelled，其他业务错误→400"""
    try:
        state = await coro
    except OperationCancelled:
        return {"session_id": session_id, "cancelled": True, **session.state()}
    except SessionBusy as e:
        raise HTTPException(409, str(e))
    except SessionStopped as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"session_id": session_id, **state}


@api.post("/session/{session_id}/step")
async def step_session(session_id: str, req: StepRequest, x_lang: str | None = Header(default=None)):
    s = _get(session_id, x_lang)
    return await _guarded(session_id, s, s.step(human_feedback=req.human_feedback))


@api.post("/session/{session_id}/finalize")
async def finalize_session(session_id: str, x_lang: str | None = Header(default=None)):
    s = _get(session_id, x_lang)
    return await _guarded(session_id, s, s.finalize())


@api.post("/session/{session_id}/cancel")
async def cancel_session(session_id: str, x_lang: str | None = Header(default=None)):
    """叫停正在进行的操作。操作被回滚；原请求会收到 cancelled=true 的响应。"""
    s = _get(session_id, x_lang)
    return {"session_id": session_id, "was_busy": s.cancel()}


@api.post("/session/{session_id}/terminate")
async def terminate_session(session_id: str, req: TerminateRequest, x_lang: str | None = Header(default=None)):
    s = _get(session_id, x_lang)
    return await _guarded(session_id, s, s.terminate(req.reason))


@api.post("/session/{session_id}/exclude")
async def exclude_model(session_id: str, req: ExcludeRequest, x_lang: str | None = Header(default=None)):
    s = _get(session_id, x_lang)
    return await _guarded(session_id, s, s.exclude(req.model, req.reason))


@api.post("/session/{session_id}/restore")
async def restore_model(session_id: str, req: RestoreRequest, x_lang: str | None = Header(default=None)):
    s = _get(session_id, x_lang)
    return await _guarded(session_id, s, s.restore(req.model))


@api.post("/session/{session_id}/clarify")
async def clarify_session(session_id: str, x_lang: str | None = Header(default=None)):
    s = _get(session_id, x_lang)
    return await _guarded(session_id, s, s.clarify())


@api.post("/session/{session_id}/adjudicate")
async def adjudicate_session(session_id: str, req: AdjudicateRequest, x_lang: str | None = Header(default=None)):
    s = _get(session_id, x_lang)
    return await _guarded(session_id, s, s.adjudicate(req.rulings))


@api.get("/session/{session_id}")
async def get_session(session_id: str, x_lang: str | None = Header(default=None)):
    session = _get(session_id, x_lang)
    return {"session_id": session_id, **session.state()}


@api.get("/session/{session_id}/export")
async def export_session(session_id: str, format: str = "md", lang: str | None = None, x_lang: str | None = Header(default=None)):
    """导出讨论记录，format=md 或 json"""
    session = _get(session_id, x_lang)
    export_lang = norm(lang or x_lang)

    state = session.state()

    if format == "json":
        import json
        content = json.dumps(state, ensure_ascii=False, indent=2)
        media_type = "application/json"
        filename = f"discussion_{session_id[:8]}.json"
    else:
        content = state_to_markdown(state, export_lang)
        media_type = "text/markdown"
        filename = f"discussion_{session_id[:8]}.md"

    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


app.include_router(api)

# 静态前端
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
async def index():
    return FileResponse("static/index.html")


@app.on_event("startup")
async def startup_warning():
    if not ACCESS_TOKEN:
        print("=" * 60)
        print("⚠️  警告：未在 .env 中设置 ACCESS_TOKEN")
        print("   任何能访问这个地址的人都能调用你的API Key。")
        print("   仅建议在本机(127.0.0.1)测试时这样使用；")
        print("   如果要部署到公网/局域网内其他人也能访问，")
        print("   请务必在 .env 里设置 ACCESS_TOKEN=一个随机字符串")
        print("=" * 60)

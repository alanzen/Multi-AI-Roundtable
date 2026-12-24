"""
orchestrator.py (v3)
在 v2 基础上新增：
1. 叫停：cancel() 取消正在进行的调用并回滚（状态只在整步成功后一次性提交，取消=什么都没发生）；
         terminate() 在检查点彻底终止讨论（status=stopped）。
2. 踢出/恢复：exclude()/restore() 由真人决定哪些模型不再参与，踢出后立即用剩余模型重新打分。
3. 防"越讨论分歧越大"：
   - 互评改为"并行思考"提示词（先列认同点，只指出具体论点的问题，最后给出【最终立场】）；
   - 分歧只对"最终立场"打分，不再对论证过程打分；
   - 已澄清/已裁定的前提会注入后续每一轮，且打分时不再算作分歧；
   - 停滞规则：分歧不降反升时，强制暂停交给真人，而不是自动再吵一轮。
4. 分层澄清 + 六顶思考帽：clarify() 把分歧拆成 事实/推理/定义/价值 四层，
   事实层→白帽（只摆事实），推理层→黑帽（只查推理漏洞），定义层→裁判统一口径，
   价值层→红帽（交给真人裁定，adjudicate()），最后蓝帽整理。帽子是"阶段"，不是给某个模型固定人设。

状态机：
  not_started -> start() -> in_progress / awaiting_human / ready_to_finalize / stopped
  in_progress / awaiting_human -> step() -> (同上)
  awaiting_human / in_progress / ready_to_finalize -> clarify() -> awaiting_adjudication / in_progress
  awaiting_adjudication -> adjudicate() -> in_progress
  ready_to_finalize -> finalize() -> done
  任意非 done 状态 -> terminate() -> stopped
"""

import json
import re
import asyncio
from adapters import ModelAdapter
from i18n import t, norm, format_event


class SessionBusy(Exception):
    """上一个操作还没结束，不能同时发起第二个"""


class OperationCancelled(Exception):
    """当前操作被真人叫停，状态已回滚"""


class SessionStopped(Exception):
    """讨论已被终止，不能再继续操作"""


# ---------- 基础并行调用 ----------

async def call_all(adapters: list[ModelAdapter], messages: list[dict]) -> dict:
    tasks = [a.safe_chat(messages) for a in adapters]
    results = await asyncio.gather(*tasks)
    return {r.name: r for r in results}


def _plain(reply) -> str:
    return reply.content if not reply.error else f"[ERROR] {reply.error}"


# ---------- 交叉互评（并行思考版，支持注入人类反馈和已澄清前提） ----------

STANCE_TAG = "【最终立场】"


def build_cross_review_prompt(
    original_question: str,
    current_answers: dict,
    reviewer_name: str,
    human_feedback_log: list[str] | None = None,
    settled: list[str] | None = None,
) -> str:
    others = "\n\n".join(
        f"【{name} 的回答】\n{content}"
        for name, content in current_answers.items()
        if name != reviewer_name
    )

    settled_section = ""
    if settled:
        settled_section = "\n以下问题已经澄清或由人类裁定，请直接当作前提使用，不要再就这些点争论：\n" + \
            "\n".join(f"- {t}" for t in settled) + "\n"

    human_section = ""
    if human_feedback_log:
        feedback_text = "\n".join(f"- {fb}" for fb in human_feedback_log)
        human_section = f"""
一位真实的人类参与者提出了以下意见。请把它当作新增的信息或约束条件纳入考虑：
{feedback_text}
只有当它确实改变了你的判断时才调整立场；不要为了迎合而改变，也不要无视它。
"""

    return f"""原始问题：
{original_question}

以下是其他AI模型对同一问题的回答：

{others}
{settled_section}{human_section}
这不是辩论比赛，而是大家一起把问题想清楚。请按下面步骤作答：
1. 【认同】列出别人回答里你认为成立的要点
2. 【质疑】只针对具体论点提出问题（引用原话或概括该论点），说明依据，并标注类型：[事实] [推理] [定义] [价值观取舍]；不要笼统评价整份回答
3. 【修订】给出你修正后的完整回答
4. 最后单独一行以"{STANCE_TAG}"开头，用不超过100字写出你对原始问题的最终结论

不要为了礼貌而无原则附和；也不要为了显得有立场而硬找茬——没有问题就写"无"。
"""


async def run_cross_review_round(
    adapters: list[ModelAdapter],
    original_question: str,
    current_answers: dict,
    human_feedback_log: list[str] | None = None,
    settled: list[str] | None = None,
) -> dict:
    async def review_one(adapter: ModelAdapter):
        prompt = build_cross_review_prompt(
            original_question, current_answers, adapter.name, human_feedback_log, settled
        )
        return await adapter.safe_chat([{"role": "user", "content": prompt}])

    tasks = [review_one(a) for a in adapters]
    results = await asyncio.gather(*tasks)
    return {r.name: r for r in results}


# ---------- 分歧度自动打分（只看最终立场） ----------

def _extract_json(text: str) -> dict | None:
    """从模型输出中尽量鲁棒地提取JSON对象（模型经常会多说几句废话或加代码块标记）"""
    text = text.strip()
    text = re.sub(r"^```json\s*|\s*```$", "", text, flags=re.MULTILINE)
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None


def extract_stance(content: str) -> str:
    """取出回答里的【最终立场】；没有就取全文末尾一段，避免整篇论证过程都被拿去打分"""
    idx = content.rfind(STANCE_TAG)
    if idx >= 0:
        return content[idx + len(STANCE_TAG):].strip()[:400]
    return content.strip()[-600:]


async def compute_divergence(
    judge: ModelAdapter, question: str, round_answers: dict, settled: list[str] | None = None, lang: str = "zh"
) -> dict:
    """
    让裁判模型评估各模型"最终立场/结论"的分歧程度（不对论证过程打分）。
    返回 {"score": 0-10的整数, "summary": "一句话说明分歧在哪"}
    解析失败时保守返回 score=7（宁可多触发一次人工检查，也不要漏掉真实分歧）
    """
    stances = "\n\n".join(f"【{name}】\n{extract_stance(content)}" for name, content in round_answers.items())
    settled_text = ""
    if settled:
        settled_text = "\n以下点已澄清/裁定为共同前提，不要再把它们算作分歧：\n" + "\n".join(f"- {t}" for t in settled) + "\n"
    prompt = f"""原始问题：
{question}

以下是多个AI模型各自给出的最终结论/立场：
{stances}
{settled_text}
请只比较它们的"最终结论"是否一致（不要因为论证过程、措辞或侧重点不同而加分），
只输出一个JSON对象，不要输出任何其他文字、解释或代码块标记：
{{"score": <0到10的整数，0表示结论完全一致，10表示结论严重对立>, "summary": "<一句话说明主要分歧点，如果没有分歧就说明一致的结论是什么>"}}
"""
    reply = await judge.safe_chat([{"role": "user", "content": prompt}])
    if reply.error:
        return {"score": 7, "summary": t(lang, "score_failed", err=reply.error)}

    parsed = _extract_json(reply.content)
    if not parsed or "score" not in parsed:
        return {"score": 7, "summary": t(lang, "score_unparsed")}

    try:
        score = int(parsed["score"])
        score = max(0, min(10, score))
    except (ValueError, TypeError):
        score = 7

    return {"score": score, "summary": parsed.get("summary", "")}


# ---------- 仲裁 ----------

def build_judge_prompt(
    original_question: str,
    all_rounds: list[dict],
    excluded: dict | None = None,
    settled: list[str] | None = None,
) -> str:
    excluded = excluded or {}
    rounds_text = ""
    for i, round_answers in enumerate(all_rounds):
        label = "初次回答" if i == 0 else f"第{i}轮互评后的修正回答"
        rounds_text += f"\n=== {label} ===\n"
        for name, content in round_answers.items():
            if name in excluded:
                continue  # 被真人踢出的模型，其意见不再计入
            rounds_text += f"\n【{name}】\n{content}\n"

    notes = ""
    if excluded:
        notes += "\n注意：以下模型已被人类参与者移出讨论，其意见不再计入：" + \
            "；".join(f"{n}（{r or '未说明原因'}）" for n, r in excluded.items()) + "\n"
    if settled:
        notes += "\n讨论中已澄清/裁定的前提：\n" + "\n".join(f"- {t}" for t in settled) + "\n"

    return f"""原始问题：
{original_question}

以下是多个AI模型针对该问题的完整讨论过程：
{rounds_text}
{notes}
请你作为最终仲裁者：
1. 综合各方观点的优劣，给出一个最全面、准确、逻辑严谨的最终答案
2. 如果存在无法调和的分歧，单独列出"存在争议的点"及各方立场，不要强行制造虚假一致
3. 最终答案独立成段，不要写"综上所述大家都对"这类空话
"""


# ---------- 附件处理（图片/文本文件） ----------

def build_user_content(question: str, attachments: list[dict] | None = None):
    """
    把用户问题和附件组装成消息content。
    attachments 每项格式：
      文本类: {"type": "text", "filename": "x.txt", "text": "文件内容"}
      图片类: {"type": "image", "filename": "x.png", "media_type": "image/png", "data": "<base64>"}

    没有图片附件时返回纯字符串（文本附件内容直接拼进问题里，所有模型都能处理）；
    有图片附件时返回内容块列表（图文混合），只有支持视觉的模型才能正确理解图片部分。
    """
    if not attachments:
        return question

    text_parts = [question]
    image_blocks = []
    for att in attachments:
        if att["type"] == "text":
            text_parts.append(f"\n\n[附件: {att.get('filename', '未命名文件')}]\n{att['text']}")
        elif att["type"] == "image":
            image_blocks.append({
                "type": "image",
                "media_type": att["media_type"],
                "data": att["data"],
            })

    combined_text = "".join(text_parts)
    if not image_blocks:
        return combined_text
    return [{"type": "text", "text": combined_text}] + image_blocks


# ---------- 挑裁判（优先选没参与讨论的模型，保证中立） ----------

def pick_judge(
    all_adapters: list[ModelAdapter],
    participant_adapters: list[ModelAdapter],
    requested_name: str | None = None,
) -> tuple[ModelAdapter, bool]:
    """
    从"全部已配置的模型"里挑一个当裁判，优先选没有参与讨论的那个，避免"选手兼裁判"的偏见。

    requested_name: 用户明确指定要用哪个模型当裁判（不管它是不是参与者）。
    不指定的话，自动挑：优先选已配置但没参加这次讨论的模型；
    如果所有配置了的模型全都参与了讨论、没有多余的，退化成用第一个参与者兼任裁判
    （这种情况下 is_independent 返回 False，提醒调用方这不是真正中立的裁判）。

    返回 (裁判adapter, 是否是独立于讨论之外的中立裁判)
    """
    participant_names = {a.name for a in participant_adapters}

    if requested_name:
        for a in all_adapters:
            if a.name == requested_name:
                return a, a.name not in participant_names
        # 指定的名字没找到（比如没配Key），退回自动挑选逻辑

    candidates = [a for a in all_adapters if a.name not in participant_names]
    if candidates:
        return candidates[0], True

    return participant_adapters[0], False


# ---------- 分层澄清 + 六顶思考帽 ----------

# 事实→白帽（只摆事实） 推理→黑帽（只查漏洞） 定义→裁判整理（统一口径） 价值→红帽（交给真人裁定）
LAYER_KEYS = ("fact", "reasoning", "definition", "value")
MAX_DISPUTES = 4


async def extract_disputes(judge: ModelAdapter, question: str, answers: dict, settled: list[str],
                           lang: str = "zh") -> tuple[list[dict], tuple | None]:
    """第一层：裁判把分歧拆成若干争议点，并判断每个属于哪一层。返回 (争议点列表, (错误key, 详情) 或 None)"""
    stances = "\n\n".join(
        f"【{name}】\n{content[-1500:]}" for name, content in answers.items()
    )
    settled_text = ("\n已澄清的前提（不要再列为争议）：\n" + "\n".join(f"- {t}" for t in settled)) if settled else ""
    prompt = f"""原始问题：
{question}

各模型当前的回答：
{stances}
{settled_text}

请找出它们之间真正影响结论的分歧点（最多{MAX_DISPUTES}个，按对结论的影响从大到小），并判断每个分歧属于哪一层：
- fact：对客观事实/数据的说法不一致，原则上可以查证
- reasoning：事实一致，但推理过程、因果关系、论证有分歧
- definition：对关键概念、范围、前提假设的理解不同
- value：目标或价值观取舍不同（如"效率 vs 公平"），没有客观对错

只输出JSON，不要其他文字：
{{"disputes": [{{"title": "<10字内标题>", "layer": "fact|reasoning|definition|value", "detail": "<一句话说明分歧>", "positions": {{"<模型名>": "<该模型在此点上的立场，30字内>"}}}}]}}
没有实质分歧就返回 {{"disputes": []}}
"""
    reply = await judge.safe_chat([{"role": "user", "content": prompt}])
    if reply.error:
        return [], ("judge_failed", reply.error)
    parsed = _extract_json(reply.content)
    if not parsed or not isinstance(parsed.get("disputes"), list):
        return [], ("disputes_unparsable", None)

    disputes = []
    for i, d in enumerate(parsed["disputes"][:MAX_DISPUTES], start=1):
        if not isinstance(d, dict):
            continue
        layer = d.get("layer") if d.get("layer") in LAYER_KEYS else "value"  # 拿不准的一律交给真人
        positions = d.get("positions") if isinstance(d.get("positions"), dict) else {}
        disputes.append({
            "id": f"d{i}",
            "title": str(d.get("title", f"#{i}"))[:30],
            "layer": layer,
            "layer_label": t(lang, f"layer_{layer}"),
            "hat": t(lang, f"hat_{layer}"),
            "detail": str(d.get("detail", "")),
            "positions": {str(k): str(v) for k, v in positions.items()},
            "evidence": {},
            "resolved": False,
            "resolution": "",
            "options": [],
            "ruling": None,
        })
    return disputes, None


def _hat_prompt(dispute: dict, question: str) -> str | None:
    pos = "\n".join(f"- {n}: {t}" for n, t in dispute["positions"].items()) or "（无）"
    base = f"原始问题：{question}\n\n争议点：{dispute['title']}\n{dispute['detail']}\n各方立场：\n{pos}\n\n"
    if dispute["layer"] == "fact":
        return base + """你现在戴"白帽"：只讲事实与数据，不表态。
1. 列出你能确认的、与该争议相关的事实/数据/来源（不确定就直接写"不确定"）
2. 每条标注确定性：高/中/低
3. 不要给价值判断，不要给结论建议
200字以内。"""
    if dispute["layer"] == "reasoning":
        return base + """你现在戴"黑帽"：只检查推理，不评价哪个结论更好。
逐一检查上述各方立场背后的推理链条：前提是否成立、有无跳步、有无被忽略的反例。
只指出具体漏洞（指明是谁的哪一步），没有漏洞就写"未发现"。
200字以内。"""
    return None  # 定义层、价值层不需要各模型再发言


async def run_hat_phase(adapters: list[ModelAdapter], question: str, disputes: list[dict]) -> None:
    """白帽/黑帽：事实层和推理层的争议，让所有参与模型各自按帽子规则发言（并行）。就地写入 evidence。"""
    jobs = []
    for d in disputes:
        prompt = _hat_prompt(d, question)
        if prompt:
            for a in adapters:
                jobs.append((d, a, prompt))
    if not jobs:
        return
    replies = await asyncio.gather(*[a.safe_chat([{"role": "user", "content": p}]) for _, a, p in jobs])
    for (d, a, _), r in zip(jobs, replies):
        d["evidence"][a.name] = _plain(r)


async def blue_hat_wrap_up(judge: ModelAdapter, question: str, disputes: list[dict], lang: str = "zh") -> str:
    """蓝帽：裁判整理各争议的结果——能解决的给出共同前提，不能解决的给出供真人选择的取舍选项。就地更新 disputes，返回总结。"""
    blocks = []
    for d in disputes:
        ev = "\n".join(f"  · {n}: {t}" for n, t in d["evidence"].items()) or "  （无补充发言）"
        pos = "\n".join(f"  · {n}: {t}" for n, t in d["positions"].items())
        blocks.append(f"[{d['id']}] {d['title']}（{d['layer_label']} / {d['hat']}）\n  分歧: {d['detail']}\n  各方立场:\n{pos}\n  帽子阶段发言:\n{ev}")
    prompt = f"""原始问题：{question}

你现在戴"蓝帽"，负责整理流程。下面是各争议点的情况：

{chr(10).join(blocks)}

对每个争议点给出：
- resolved：事实层/推理层/定义层的争议，若证据足够能得出明确说法则为 true；价值取舍层一律为 false
- resolution：resolved 为 true 时，给出一句可作为各方共同前提的结论（40字内）；否则留空
- options：resolved 为 false 时，给出2-3个互斥的取舍选项供人类选择（每个40字内）；否则留空数组

只输出JSON：
{{"summary": "<一两句话总结本次澄清结果>", "disputes": [{{"id": "d1", "resolved": true, "resolution": "", "options": []}}]}}
"""
    reply = await judge.safe_chat([{"role": "user", "content": prompt}])
    parsed = _extract_json(reply.content) if not reply.error else None
    by_id = {}
    if parsed and isinstance(parsed.get("disputes"), list):
        by_id = {x.get("id"): x for x in parsed["disputes"] if isinstance(x, dict)}

    for d in disputes:
        x = by_id.get(d["id"])
        if x and x.get("resolved") is True and d["layer"] != "value" and str(x.get("resolution", "")).strip():
            d["resolved"] = True
            d["resolution"] = str(x["resolution"]).strip()
        else:
            d["resolved"] = False
            opts = x.get("options") if x and isinstance(x.get("options"), list) else []
            opts = [str(o) for o in opts if str(o).strip()][:3]
            # 裁判没给出选项时，退回用各方原始立场当选项，保证真人始终有得选
            d["options"] = opts or list(dict.fromkeys(d["positions"].values()))[:3]
    if reply.error:
        return t(lang, "blue_failed", err=reply.error)
    if not parsed:
        return t(lang, "blue_unparsed")
    return str(parsed.get("summary", ""))


# ---------- 会话式状态管理 ----------

ACTIVE_STATUSES = ("in_progress", "awaiting_human", "awaiting_adjudication", "ready_to_finalize")


class DiscussionSession:
    def __init__(
        self,
        adapters: list[ModelAdapter],
        question: str,
        judge_adapter: ModelAdapter | None = None,
        judge_is_independent: bool = False,
        human_trigger_threshold: int = 6,   # 分歧分数 >= 这个值，触发人工介入
        convergence_threshold: int = 3,     # 分歧分数 <= 这个值，认为已收敛，直接进入仲裁
        max_rounds: int = 3,                # 互评轮数上限，防止无限讨论
        language: str = "zh",               # 界面/提示信息语言（模型回答语言由 adapters.wrap_language 另外控制）
    ):
        self.lang = norm(language)
        if not adapters:
            raise ValueError(t(self.lang, "no_adapters"))
        self.adapters = adapters
        self.question = question
        self.judge = judge_adapter or adapters[0]
        self.judge_is_independent = judge_is_independent if judge_adapter else False
        self.human_trigger_threshold = human_trigger_threshold
        self.convergence_threshold = convergence_threshold
        self.max_rounds = max_rounds

        self.rounds: list[dict] = []
        self.divergence_history: list[dict] = []
        self.human_feedback_log: list[str] = []
        self.final_answer: str | None = None
        self.status: str = "not_started"

        self.excluded: dict[str, str] = {}          # 被真人踢出的模型 -> 原因
        self.events: list[dict] = []                # 审计记录：踢出/恢复/叫停/澄清/裁定
        self.clarification: dict | None = None      # 最近一次分层澄清的结果
        self.clarification_history: list[dict] = []
        self.clarify_count = 0
        self.settled: dict[str, str] = {}           # 已澄清/已裁定的前提，会注入后续每一轮
        self.stalled = False
        self.stop_reason: str = ""                  # 真人填写的终止原因（可为空）
        self.stop_kind: str | None = None           # "terminate" | "cancel_start"

        self._task: asyncio.Future | None = None
        self._cancel_requested = False

    # ----- 内部工具 -----

    def _to_plain(self, replies: dict) -> dict:
        return {name: _plain(r) for name, r in replies.items()}

    def _event(self, kind: str, **data):
        """结构化事件：网页端按当前界面语言渲染 data，text 是会话语言的备用文本"""
        e = {"type": kind, "data": data, "after_round": len(self.rounds) - 1}
        e["text"] = format_event(self.lang, e)
        self.events.append(e)

    def _active(self) -> list[ModelAdapter]:
        return [a for a in self.adapters if a.name not in self.excluded]

    def _settled_list(self) -> list[str]:
        return list(self.settled.values())

    def _latest_answers(self, names: set[str] | None = None) -> dict:
        """每个（在场）模型最近一次的回答。被恢复的模型会用它被踢出前的最后一次回答。"""
        want = names if names is not None else {a.name for a in self._active()}
        out = {}
        for a in self.adapters:
            if a.name not in want:
                continue
            for r in reversed(self.rounds):
                if a.name in r:
                    out[a.name] = r[a.name]
                    break
        return out

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _run(self, op_name: str, work):
        """
        统一的执行入口：同一时间只允许一个操作；可被 cancel() 取消。
        work 内部只在最后一段无 await 的代码里修改会话状态（原子提交），
        所以取消发生在任何调用中途，都等于"什么都没发生"，不需要手工回滚。
        """
        if self.status == "stopped":
            raise SessionStopped(t(self.lang, "stopped"))
        if self.busy:
            raise SessionBusy(t(self.lang, "busy"))
        self._cancel_requested = False
        self._task = asyncio.ensure_future(work())
        try:
            return await self._task
        except asyncio.CancelledError:
            if self._cancel_requested:
                self._cancel_requested = False
                self._event("cancel")
                raise OperationCancelled(op_name)
            raise  # 外层（比如客户端断开）导致的取消，原样向上抛
        finally:
            self._task = None

    def cancel(self) -> bool:
        """叫停正在进行的操作。返回是否真的有操作被取消。"""
        if self.busy:
            self._cancel_requested = True
            self._task.cancel()
            return True
        return False

    # ----- 流程操作 -----

    async def start(self, attachments: list[dict] | None = None) -> dict:
        if self.status != "not_started":
            raise ValueError(t(self.lang, "already_started"))

        async def work():
            content = build_user_content(self.question, attachments)
            round0 = await call_all(self.adapters, [{"role": "user", "content": content}])
            plain = self._to_plain(round0)
            div = await compute_divergence(self.judge, self.question, plain, None, self.lang)
            # —— 原子提交 ——
            self.rounds.append(plain)
            self.divergence_history.append(div)
            self._update_status()

        try:
            await self._run("第一轮独立回答", work)
        except OperationCancelled:
            self.status = "stopped"
            self.stop_kind = self.stop_kind or "cancel_start"
            raise
        return self.state()

    async def step(self, human_feedback: str | None = None) -> dict:
        if self.status == "done":
            return self.state()
        if self.status not in ("in_progress", "awaiting_human", "awaiting_adjudication"):
            if self.status == "ready_to_finalize":
                return self.state()
            raise ValueError(t(self.lang, "cannot_continue", status=self.status))

        if len(self.rounds) - 1 >= self.max_rounds:
            self.status = "ready_to_finalize"
            return self.state()

        async def work():
            fb_log = self.human_feedback_log + ([human_feedback] if human_feedback else [])
            settled = self._settled_list()
            r = await run_cross_review_round(
                self._active(), self.question, self._latest_answers(), fb_log, settled
            )
            plain = self._to_plain(r)
            div = await compute_divergence(self.judge, self.question, plain, settled, self.lang)
            # —— 原子提交 ——
            self.human_feedback_log = fb_log
            self.rounds.append(plain)
            self.divergence_history.append(div)
            self._update_status(check_stall=True)

        await self._run(f"第{len(self.rounds)}轮交叉互评", work)
        return self.state()

    def _update_status(self, check_stall: bool = False):
        score = self.divergence_history[-1]["score"]
        cross_review_rounds_done = len(self.rounds) - 1
        self.stalled = False

        if score <= self.convergence_threshold:
            self.status = "ready_to_finalize"          # 已收敛，直接可以仲裁
        elif cross_review_rounds_done >= self.max_rounds:
            self.status = "ready_to_finalize"          # 轮次用完，强制进入仲裁
        elif score >= self.human_trigger_threshold:
            self.status = "awaiting_human"             # 分歧太大，需要人来插一句
        elif check_stall and len(self.divergence_history) >= 2 and score >= self.divergence_history[-2]["score"]:
            self.status = "awaiting_human"             # 停滞规则：分歧没降，不再自动多吵一轮
            self.stalled = True
        else:
            self.status = "in_progress"                # 中等分歧，继续讨论

    async def exclude(self, name: str, reason: str = "") -> dict:
        """真人把某个模型移出后续讨论，并立即用剩下的模型重新给分歧度打分。"""
        if self.status not in ACTIVE_STATUSES:
            raise ValueError(t(self.lang, "cannot_exclude"))
        if name not in {a.name for a in self._active()}:
            raise ValueError(t(self.lang, "not_in_active", name=name))
        if len(self._active()) <= 2:
            raise ValueError(t(self.lang, "keep_two"))

        async def work():
            remaining = {a.name for a in self._active()} - {name}
            answers = self._latest_answers(remaining)
            div = await compute_divergence(self.judge, self.question, answers, self._settled_list(), self.lang)
            # —— 原子提交 ——
            old = self.divergence_history[-1]["score"]
            div.update({"rescored": True, "previous_score": old})
            self.excluded[name] = reason.strip()
            self.divergence_history[-1] = div
            self._event("exclude", name=name, reason=reason.strip(), old=old, new=div["score"])
            self._update_status()

        await self._run(f"踢出{name}并重新打分", work)
        return self.state()

    async def restore(self, name: str) -> dict:
        """把被踢出的模型请回来（用它被踢出前的最后一次回答参与下一轮）。"""
        if name not in self.excluded:
            raise ValueError(t(self.lang, "not_excluded", name=name))
        if self.status not in ACTIVE_STATUSES:
            raise ValueError(t(self.lang, "cannot_restore"))

        async def work():
            names = {a.name for a in self._active()} | {name}
            answers = self._latest_answers(names)
            div = await compute_divergence(self.judge, self.question, answers, self._settled_list(), self.lang)
            old = self.divergence_history[-1]["score"]
            div.update({"rescored": True, "previous_score": old})
            self.excluded.pop(name, None)
            self.divergence_history[-1] = div
            self._event("restore", name=name, old=old, new=div["score"])
            self._update_status()

        await self._run(f"恢复{name}并重新打分", work)
        return self.state()

    async def clarify(self) -> dict:
        """分层澄清：拆出争议点 → 按层分配帽子 → 蓝帽整理。能解决的变成共同前提，价值层交给真人。"""
        if self.status not in ACTIVE_STATUSES or not self.rounds:
            raise ValueError(t(self.lang, "cannot_clarify"))

        async def work():
            answers = self._latest_answers()
            disputes, err = await extract_disputes(self.judge, self.question, answers, self._settled_list(), self.lang)
            if err:
                raise ValueError(t(self.lang, err[0], err=err[1]) if err[1] else t(self.lang, err[0]))
            summary = ""
            if disputes:
                await run_hat_phase(self._active(), self.question, disputes)
                summary = await blue_hat_wrap_up(self.judge, self.question, disputes, self.lang)
            else:
                summary = t(self.lang, "no_real_disputes")
            # —— 原子提交 ——
            if self.clarification:
                self.clarification_history.append(self.clarification)
            self.clarify_count += 1
            self.clarification = {"index": self.clarify_count, "after_round": len(self.rounds) - 1,
                                  "disputes": disputes, "summary": summary}
            for d in disputes:
                if d["resolved"]:
                    self.settled[f"c{self.clarify_count}-{d['id']}"] = t(self.lang, "settled_resolved", layer=d["layer_label"], title=d["title"], text=d["resolution"])
            unresolved = [d for d in disputes if not d["resolved"]]
            self._event("clarify", n=self.clarify_count, total=len(disputes),
                        resolved=len(disputes) - len(unresolved), unresolved=len(unresolved))
            if len(self.rounds) - 1 >= self.max_rounds and disputes:
                self.max_rounds += 1   # 澄清之后补一轮，让澄清结果有机会真正用上
                self._event("extend")
            if unresolved:
                self.status = "awaiting_adjudication"
            elif disputes:
                self.status = "in_progress"

        await self._run("分层澄清", work)
        return self.state()

    async def adjudicate(self, rulings: dict[str, str]) -> dict:
        """真人对价值层争议的裁定。rulings: {争议id: 裁定内容}；留空的争议保持未裁定。"""
        if self.status == "stopped":
            raise SessionStopped(t(self.lang, "stopped"))
        if self.busy:
            raise SessionBusy(t(self.lang, "busy"))
        if self.status != "awaiting_adjudication" or not self.clarification:
            raise ValueError(t(self.lang, "no_pending"))
        done = 0
        for d in self.clarification["disputes"]:
            text = (rulings.get(d["id"]) or "").strip()
            if d["resolved"] or not text:
                continue
            d["ruling"] = text
            d["resolved"] = True
            self.settled[f"c{self.clarification['index']}-{d['id']}"] = t(self.lang, "settled_ruled", title=d["title"], text=text)
            done += 1
        self._event("adjudicate", n=done)
        self.status = "in_progress"
        return self.state()

    async def terminate(self, reason: str = "") -> dict:
        """彻底终止讨论。如果有操作正在进行，会先把它叫停回滚。"""
        if self.status in ("done", "stopped"):
            raise ValueError(t(self.lang, "already_ended"))
        self.cancel()
        self.status = "stopped"
        self.stop_kind = "terminate"
        self.stop_reason = reason.strip()
        self._event("terminate", reason=self.stop_reason)
        return self.state()

    async def finalize(self) -> dict:
        if self.status not in ACTIVE_STATUSES:
            raise ValueError(t(self.lang, "cannot_finalize", status=self.status))

        async def work():
            prompt = build_judge_prompt(self.question, self.rounds, self.excluded, self._settled_list())
            reply = await self.judge.safe_chat([{"role": "user", "content": prompt}])
            if reply.error:
                raise ValueError(t(self.lang, "judge_failed_retry", err=reply.error))
            self.final_answer = reply.content
            self.status = "done"

        await self._run("仲裁", work)
        return self.state()

    def state(self) -> dict:
        return {
            "question": self.question,
            "rounds": self.rounds,
            "divergence_history": self.divergence_history,
            "human_feedback_log": self.human_feedback_log,
            "status": self.status,
            "final_answer": self.final_answer,
            "judge_name": self.judge.name,
            "judge_is_independent": self.judge_is_independent,
            "models": [a.name for a in self.adapters],
            "active_models": [a.name for a in self._active()],
            "excluded": self.excluded,
            "events": self.events,
            "clarification": self.clarification,
            "clarification_history": self.clarification_history,
            "settled": self._settled_list(),
            "stalled": self.stalled,
            "stop_reason": self.stop_reason,
            "stop_kind": self.stop_kind,
            "busy": self.busy,
            "max_rounds": self.max_rounds,
        }


# ---------- 导出为可读文档（CLI和Web版共用） ----------

def state_to_markdown(state: dict, lang: str = "zh") -> str:
    """把一次讨论的完整状态渲染成可读的markdown文档（lang: zh/en/ja）"""
    L = lambda key, **kw: t(lang, key, **kw)
    colon = "：" if norm(lang) in ("zh", "ja") else ": "
    lines = [f"# {L('x_title')}\n", f"**{L('x_question')}{colon}** {state['question']}\n",
             f"**{L('x_models')}{colon}** {', '.join(state['models'])}\n"]

    if state.get("status") == "stopped":
        reason = state.get("stop_reason") or L("stop_cancel_start" if state.get("stop_kind") == "cancel_start" else "stop_user")
        lines.append(f"> {L('x_stopped', reason=reason)}\n")
    if state.get("excluded"):
        lines.append(f"**{L('x_excluded')}{colon}** " + "; ".join(
            f"{n} ({r or L('x_noreason')})" for n, r in state["excluded"].items()) + "\n")
        lines.append(f"> {L('x_exwarn')}\n")

    for i, round_answers in enumerate(state["rounds"]):
        label = L("x_round0") if i == 0 else L("x_roundn", n=i)
        lines.append(f"\n## {label}\n")
        for name, content in round_answers.items():
            lines.append(f"### {name}\n\n{content}\n")
        if i < len(state["divergence_history"]):
            div = state["divergence_history"][i]
            extra = L("x_rescored", prev=div["previous_score"]) if div.get("rescored") else ""
            lines.append(f"*{L('x_div')}: {div['score']}/10 — {div['summary']}{extra}*\n")

    if state["human_feedback_log"]:
        lines.append(f"\n## {L('x_human')}\n")
        for fb in state["human_feedback_log"]:
            lines.append(f"- {fb}")

    for c in (state.get("clarification_history") or []) + ([state["clarification"]] if state.get("clarification") else []):
        lines.append(f"\n## {L('x_clar', n=c['index'], r=c['after_round'])}\n")
        lines.append(f"{c['summary']}\n")
        for d in c["disputes"]:
            layer_label = L(f"layer_{d['layer']}")
            hat = L(f"hat_{d['layer']}")
            lines.append(f"### [{d['id']}] {d['title']} —— {layer_label} / {hat}\n")
            lines.append(f"{d['detail']}\n")
            for n, pos in d["positions"].items():
                lines.append(f"- {n}{colon}{pos}")
            if d["ruling"]:
                lines.append("\n" + L("x_ruling", text=d["ruling"]) + "\n")
            elif d["resolved"]:
                lines.append("\n" + L("x_resolved", text=d["resolution"]) + "\n")
            else:
                lines.append("\n" + L("x_unresolved") + "\n")

    if state.get("events"):
        lines.append(f"\n## {L('x_events')}\n")
        for e in state["events"]:
            lines.append(f"- [{L('x_after', r=e['after_round'])}] {format_event(lang, e)}")

    if state.get("final_answer"):
        tag = L("x_judge_indep") if state.get("judge_is_independent") else L("x_judge_part")
        lines.append(f"\n## {L('x_final', name=state['judge_name'], tag=tag)}\n\n{state['final_answer']}\n")

    return "\n".join(lines)

"""
main.py (v3)
命令行版本，接入新的 DiscussionSession。
用法：
    python main.py "你的问题"
    python main.py "你的问题" --max-rounds 3 --human-threshold 6

流程会自动跑，遇到"AI分歧太大"时会在终端暂停，等你输入一句话意见，
输完继续讨论，直到收敛或轮次用完，最后打印仲裁结果。

暂停时可以输入命令（以 / 开头）：
  /clarify            分层澄清分歧（事实→白帽 推理→黑帽 定义→裁判 价值→你来裁定）
  /exclude 模型 [原因]  踢出某个答得不好的模型，并立即重新打分
  /restore 模型        恢复被踢出的模型
  /final              不再讨论，直接仲裁
  /stop               终止整个讨论
任何时候按 Ctrl+C：如果有模型调用正在进行，会叫停并回滚这一步（回到暂停提示）。
"""

import sys
import signal
import base64
import mimetypes
import asyncio
import argparse
from pathlib import Path
from dotenv import load_dotenv

from adapters import build_adapters_from_env, wrap_language
from i18n import norm, t
from orchestrator import (DiscussionSession, state_to_markdown, pick_judge,
                          OperationCancelled, SessionStopped)


TEXT_EXTENSIONS = {".txt", ".md", ".json", ".csv", ".log", ".py", ".js", ".html", ".css"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def load_attachment(path_str: str) -> dict:
    """读取本地文件，构建成orchestrator能识别的附件格式"""
    path = Path(path_str)
    if not path.exists():
        raise FileNotFoundError(f"找不到文件: {path_str}")

    ext = path.suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        media_type = mimetypes.guess_type(path.name)[0] or "image/png"
        data = base64.b64encode(path.read_bytes()).decode("utf-8")
        return {"type": "image", "filename": path.name, "media_type": media_type, "data": data}
    elif ext in TEXT_EXTENSIONS:
        text = path.read_text(encoding="utf-8", errors="replace")
        return {"type": "text", "filename": path.name, "text": text}
    else:
        raise ValueError(f"暂不支持的文件类型: {ext}（目前支持图片: {IMAGE_EXTENSIONS} 和文本: {TEXT_EXTENSIONS}）")


def print_divider(title: str):
    print("\n" + "=" * 60)
    print(title)
    print("=" * 60)


def print_round(round_idx: int, round_answers: dict, divergence: dict):
    label = "初次独立回答" if round_idx == 0 else f"第 {round_idx} 轮交叉互评"
    print_divider(f"【{label}】")
    for name, content in round_answers.items():
        print(f"\n--- {name} ---")
        print(content)
    print_divergence(divergence)


def print_divergence(divergence: dict):
    tag = f"（重新打分，原 {divergence['previous_score']}）" if divergence.get("rescored") else ""
    print(f"\n[分歧度评分: {divergence['score']}/10]{tag}  {divergence['summary']}")


def print_clarification(c: dict):
    print_divider(f"【第 {c['index']} 次分层澄清】")
    print(c["summary"])
    for d in c["disputes"]:
        status = f"已裁定: {d['ruling']}" if d["ruling"] else (f"已澄清: {d['resolution']}" if d["resolved"] else "待你裁定")
        print(f"\n[{d['id']}] {d['title']} —— {d['layer_label']} / {d['hat']}  ({status})")
        print(f"    {d['detail']}")
        for n, t in d["positions"].items():
            print(f"    · {n}: {t}")


async def op(coro):
    """执行一个会话操作。被 Ctrl+C 叫停时返回 None（状态已回滚），业务错误打印后返回 None。"""
    try:
        return await coro
    except OperationCancelled:
        print("\n⏹  已叫停，这一步已回滚，没有留下任何记录。")
    except SessionStopped as e:
        print(f"\n{e}")
    except ValueError as e:
        print(f"\n[无法执行] {e}")
    return None


async def human_checkpoint(session: DiscussionSession, state: dict) -> tuple[dict, str | None, bool]:
    """
    awaiting_human 时的交互。返回 (最新state, 要提交的人工意见或None, 是否已经走完本轮检查点)。
    命令会更新状态后继续留在检查点；回车/输入意见则结束检查点去跑下一轮。
    """
    while True:
        print_divider("【需要你的判断】")
        why = "（分歧没有下降，已自动暂停）" if state.get("stalled") else ""
        print(f"AI们目前分歧较大{why}: {state['divergence_history'][-1]['summary']}")
        if state["excluded"]:
            print("已踢出: " + "；".join(f"{n}({r or '无原因'})" for n, r in state["excluded"].items()))
        print("在场模型: " + ", ".join(state["active_models"]))
        raw = input("输入你的看法，或命令 /clarify /exclude /restore /final /stop（直接回车=跳过）: ").strip()

        if not raw:
            return state, None, True
        if not raw.startswith("/"):
            return state, raw, True

        parts = raw.split(maxsplit=2)
        cmd = parts[0].lower()
        if cmd == "/clarify":
            new = await op(session.clarify())
            if new:
                state = new
                print_clarification(state["clarification"])
                return state, None, False   # 状态可能变成 awaiting_adjudication，交给外层处理
        elif cmd == "/exclude" and len(parts) >= 2:
            new = await op(session.exclude(parts[1], parts[2] if len(parts) > 2 else ""))
            if new:
                state = new
                print_divergence(state["divergence_history"][-1])
                if state["status"] != "awaiting_human":
                    return state, None, False
        elif cmd == "/restore" and len(parts) >= 2:
            new = await op(session.restore(parts[1]))
            if new:
                state = new
                print_divergence(state["divergence_history"][-1])
                if state["status"] != "awaiting_human":
                    return state, None, False
        elif cmd == "/final":
            new = await op(session.finalize())
            return (new or state), None, False
        elif cmd == "/stop":
            if input("确定终止整个讨论？(y/N) ").strip().lower() == "y":
                new = await op(session.terminate("真人在命令行终止了讨论"))
                return (new or state), None, False
        else:
            print("没认出这个命令，可用: /clarify /exclude 模型 [原因] /restore 模型 /final /stop")


async def adjudicate_checkpoint(session: DiscussionSession, state: dict, skip: bool) -> dict:
    """价值层争议：逐个让真人选择/输入。"""
    rulings = {}
    if not skip:
        print_divider("【红帽：需要你来裁定的价值取舍】")
        for d in state["clarification"]["disputes"]:
            if d["resolved"]:
                continue
            print(f"\n[{d['id']}] {d['title']}：{d['detail']}")
            for n, o in enumerate(d["options"], 1):
                print(f"   {n}. {o}")
            raw = input("输入编号选择，或直接写你的裁定（回车=不裁定）: ").strip()
            if raw.isdigit() and 1 <= int(raw) <= len(d["options"]):
                rulings[d["id"]] = d["options"][int(raw) - 1]
            elif raw:
                rulings[d["id"]] = raw
    return (await op(session.adjudicate(rulings))) or state


async def main():
    parser = argparse.ArgumentParser(description="多AI协作讨论demo（自动收敛判断 + 人工介入）")
    parser.add_argument("question", type=str, help="要提问的问题")
    parser.add_argument("--max-rounds", type=int, default=3, help="最大互评轮数，默认3")
    parser.add_argument("--human-threshold", type=int, default=6, help="分歧分数达到此值触发人工介入，默认6")
    parser.add_argument("--converge-threshold", type=int, default=3, help="分歧分数低于此值视为已收敛，默认3")
    parser.add_argument("--no-human", action="store_true", help="全自动模式，跳过人工介入环节")
    parser.add_argument("--save", type=str, default=None, help="讨论结束后保存到指定的markdown文件，例如 --save result.md")
    parser.add_argument("--attach", type=str, default=None, help="附加一个本地文件（图片或文本），例如 --attach photo.png")
    parser.add_argument("--url", type=str, default=None, help="附加一个网页链接，会抓取正文内容加入讨论，例如 --url https://example.com/article")
    parser.add_argument("--models", type=str, default=None, help="只用指定的几个模型参与讨论，逗号分隔，例如 --models ChatGPT,Claude（不填=用全部已配置的模型）")
    parser.add_argument("--judge", type=str, default=None, help="指定用哪个模型当裁判，例如 --judge Claude（不填=自动挑一个没参与讨论的模型当中立裁判）")
    parser.add_argument("--lang", type=str, default="zh", choices=["zh", "en", "ja"], help="让所有模型用哪种语言回答/输出：zh 中文（默认）、en English、ja 日本語。命令行界面本身仍是中文")
    args = parser.parse_args()

    load_dotenv()
    all_adapters = build_adapters_from_env()

    if not all_adapters:
        print("没有检测到任何可用的API Key。请复制 .env.example 为 .env，并至少填入一个模型的Key。")
        sys.exit(1)

    participants = all_adapters
    if args.models:
        wanted = {m.strip() for m in args.models.split(",") if m.strip()}
        participants = [a for a in all_adapters if a.name in wanted]
        if not participants:
            print(f"指定的模型都不可用: {args.models}（已配置的模型有: {', '.join(a.name for a in all_adapters)}）")
            sys.exit(1)

    judge, judge_is_independent = pick_judge(all_adapters, participants, args.judge)
    participants = [wrap_language(a, args.lang) for a in participants]
    judge = wrap_language(judge, args.lang)

    print(f"已启用模型: {', '.join(a.name for a in participants)}")
    print(f"裁判: {judge.name}{'（独立中立裁判）' if judge_is_independent else '（参与者兼任，注意可能存在偏见）'}")
    print(f"问题: {args.question}")

    attachments = []
    if args.attach:
        try:
            attachments.append(load_attachment(args.attach))
            print(f"已附加文件: {args.attach}")
        except (FileNotFoundError, ValueError) as e:
            print(f"附件加载失败: {e}")
            sys.exit(1)

    if args.url:
        from web_fetch import fetch_url
        try:
            result = fetch_url(args.url)
            attachments.append({"type": "text", "filename": result["title"], "text": result["text"]})
            note = "（内容较长，已截断）" if result["truncated"] else ""
            print(f"已抓取链接: {args.url}（标题: {result['title']}）{note}")
        except ValueError as e:
            print(f"链接抓取失败: {e}")
            sys.exit(1)

    session = DiscussionSession(
        participants,
        args.question,
        judge_adapter=judge,
        judge_is_independent=judge_is_independent,
        human_trigger_threshold=args.human_threshold,
        convergence_threshold=args.converge_threshold,
        max_rounds=args.max_rounds,
        language=args.lang,
    )

    # Ctrl+C：有调用在进行时=叫停并回滚；没有调用在进行时=正常中断程序
    loop = asyncio.get_running_loop()

    def on_sigint(signum, frame):
        if session.busy:
            loop.call_soon_threadsafe(session.cancel)
        else:
            raise KeyboardInterrupt

    signal.signal(signal.SIGINT, on_sigint)
    print("（按 Ctrl+C 可随时叫停正在进行的模型调用，这一步会回滚）")

    state = await op(session.start(attachments=attachments))
    if state is None:
        print("讨论在第一轮被终止，请修改问题后重新运行。")
        sys.exit(0)
    print_round(0, state["rounds"][0], state["divergence_history"][0])

    while state["status"] not in ("ready_to_finalize", "done", "stopped"):
        if state["status"] == "awaiting_adjudication":
            state = await adjudicate_checkpoint(session, state, skip=args.no_human)
            continue

        feedback = None
        if state["status"] == "awaiting_human":
            if args.no_human:
                print_divider("【需要你的判断】")
                print("(--no-human 模式，跳过人工输入，继续自动讨论)")
            else:
                state, feedback, proceed = await human_checkpoint(session, state)
                if not proceed:
                    continue

        new = await op(session.step(feedback))
        if new is None:
            continue   # 被叫停：状态没变，回到检查点
        state = new
        print_round(len(state["rounds"]) - 1, state["rounds"][-1], state["divergence_history"][-1])

    if state["status"] == "stopped":
        print_divider("【讨论已终止】")
        print(state.get("stop_reason") or "")
    elif state["status"] == "ready_to_finalize":
        judge_tag = "独立中立裁判" if state.get("judge_is_independent") else "参与者兼任"
        print_divider(f"【最终仲裁结果（裁判: {state['judge_name']}，{judge_tag}）】")
        state = await op(session.finalize()) or state
        if state.get("final_answer"):
            print(state["final_answer"])
            print()
    elif state["status"] == "done":
        print_divider("【最终仲裁结果】")
        print(state["final_answer"])

    if args.save:
        with open(args.save, "w", encoding="utf-8") as f:
            f.write(state_to_markdown(state, args.lang))
        print(f"已保存讨论记录到: {args.save}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n已退出。")

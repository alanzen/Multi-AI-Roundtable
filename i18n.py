"""
i18n.py
服务端多语言：错误信息、导出文档标签、事件记录、"让模型用哪种语言回答"的指令。
支持语言：zh（简体中文，默认）、en、ja。网页界面的文案在 static/index.html 里单独维护。
"""

LANGS = {"zh": "简体中文", "en": "English", "ja": "日本語"}
DEFAULT_LANG = "zh"


def norm(lang: str | None) -> str:
    """把 'en-US' / 'EN' / None 之类规范成支持的语言代码，不认识就回退中文"""
    if not lang:
        return DEFAULT_LANG
    code = lang.strip().lower().replace("_", "-").split("-")[0]
    return code if code in LANGS else DEFAULT_LANG


# 追加到发给模型的最后一条用户消息末尾，让它们用目标语言回答（提示词本身仍是中文，模型都能理解）。
# 注意保留 【最终立场】 标记不翻译，否则分歧打分取不到"最终立场"。
LANG_INSTRUCTION = {
    "zh": "",
    "en": "\n\n[Output language] Write your entire response in English. "
          "Keep the literal marker 【最终立场】 unchanged (write the stance itself in English after it). "
          "If a JSON object is requested, keep the JSON keys and enum values (such as fact/reasoning/definition/value) "
          "exactly as specified and write only the text values in English.",
    "ja": "\n\n【出力言語】回答はすべて日本語で書いてください。"
          "「【最终立场】」というマーカーは翻訳せずそのまま残してください（その後ろの立場の文は日本語で書く）。"
          "JSONを求められた場合は、キー名と列挙値（fact/reasoning/definition/value など）は指定どおりのままにし、"
          "テキストの値だけを日本語で書いてください。",
}

MSG = {
    # ---- 会话引擎 ----
    "no_adapters": {"zh": "没有可用的模型适配器，请检查API Key配置",
                    "en": "No model adapters available. Please check your API key configuration.",
                    "ja": "利用可能なモデルがありません。APIキーの設定を確認してください。"},
    "stopped": {"zh": "讨论已被终止，不能再继续操作",
                "en": "This discussion has been terminated and can no longer be operated on.",
                "ja": "このディスカッションは終了しており、これ以上操作できません。"},
    "busy": {"zh": "上一个操作还在进行中，请等它结束或先点“叫停”",
             "en": "The previous operation is still running. Wait for it to finish or click “Stop this step” first.",
             "ja": "前の操作がまだ実行中です。終了を待つか、先に「このステップを中止」を押してください。"},
    "already_started": {"zh": "讨论已经开始", "en": "The discussion has already started.", "ja": "ディスカッションはすでに開始されています。"},
    "cannot_continue": {"zh": "当前状态（{status}）不能继续讨论", "en": "Cannot continue the discussion in the current state ({status}).",
                        "ja": "現在の状態（{status}）ではディスカッションを続行できません。"},
    "cannot_exclude": {"zh": "当前状态不能踢出模型", "en": "Models cannot be removed in the current state.", "ja": "現在の状態ではモデルを除外できません。"},
    "not_in_active": {"zh": "{name} 不在当前参与的模型里", "en": "{name} is not among the participating models.", "ja": "{name} は現在の参加モデルに含まれていません。"},
    "keep_two": {"zh": "至少要保留2个模型继续讨论；如果不想继续，请点“终止讨论”或“直接仲裁”",
                 "en": "At least 2 models must remain. If you don't want to continue, use “Terminate” or “Go to arbitration”.",
                 "ja": "最低2つのモデルを残す必要があります。続けたくない場合は「終了」または「直接仲裁」を使ってください。"},
    "not_excluded": {"zh": "{name} 没有被踢出", "en": "{name} has not been removed.", "ja": "{name} は除外されていません。"},
    "cannot_restore": {"zh": "当前状态不能恢复模型", "en": "Models cannot be restored in the current state.", "ja": "現在の状態ではモデルを復帰できません。"},
    "cannot_clarify": {"zh": "当前状态不能做分歧澄清", "en": "Disagreement clarification is not available in the current state.",
                       "ja": "現在の状態では意見の相違の整理はできません。"},
    "no_pending": {"zh": "当前没有待裁定的争议", "en": "There are no disputes awaiting your ruling.", "ja": "裁定待ちの論点はありません。"},
    "already_ended": {"zh": "讨论已经结束", "en": "The discussion has already ended.", "ja": "ディスカッションはすでに終了しています。"},
    "cannot_finalize": {"zh": "当前状态（{status}）不能进入仲裁", "en": "Cannot go to arbitration in the current state ({status}).",
                        "ja": "現在の状態（{status}）では仲裁に進めません。"},
    "judge_failed": {"zh": "裁判调用失败: {err}", "en": "Judge call failed: {err}", "ja": "審判の呼び出しに失敗しました: {err}"},
    "judge_failed_retry": {"zh": "裁判调用失败: {err}（讨论状态未改变，可以重试）",
                           "en": "Judge call failed: {err} (the discussion state is unchanged; you can retry)",
                           "ja": "審判の呼び出しに失敗しました: {err}（状態は変わっていません。再試行できます）"},
    "disputes_unparsable": {"zh": "裁判返回的分歧清单无法解析，请重试",
                            "en": "The judge's list of disputes could not be parsed. Please retry.",
                            "ja": "審判が返した論点リストを解析できませんでした。もう一度お試しください。"},
    "no_real_disputes": {"zh": "没有发现影响结论的实质性分歧点，分歧可能主要来自措辞或侧重点不同。",
                         "en": "No substantive disagreement affecting the conclusion was found; the difference may come mainly from wording or emphasis.",
                         "ja": "結論に影響する実質的な意見の相違は見つかりませんでした。表現や重点の違いが主な原因かもしれません。"},
    "blue_failed": {"zh": "[蓝帽整理失败: {err}，所有争议点已转交人类裁定]",
                    "en": "[Blue-hat wrap-up failed: {err}. All disputes were passed to the human for ruling]",
                    "ja": "[青い帽子による整理に失敗: {err}。すべての論点を人間の裁定に回しました]"},
    "blue_unparsed": {"zh": "[蓝帽整理结果无法解析，所有争议点已转交人类裁定]",
                      "en": "[The blue-hat wrap-up could not be parsed. All disputes were passed to the human for ruling]",
                      "ja": "[青い帽子の整理結果を解析できませんでした。すべての論点を人間の裁定に回しました]"},
    "score_failed": {"zh": "[打分失败: {err}]", "en": "[Scoring failed: {err}]", "ja": "[採点に失敗: {err}]"},
    "score_unparsed": {"zh": "[分歧打分解析失败，保守起见按高分歧处理]",
                       "en": "[Could not parse the divergence score; conservatively treated as high divergence]",
                       "ja": "[相違度スコアを解析できなかったため、安全側で高い相違度として扱います]"},
    # ---- 层 / 帽子 ----
    "layer_fact": {"zh": "事实层", "en": "Facts", "ja": "事実レベル"},
    "layer_reasoning": {"zh": "推理层", "en": "Reasoning", "ja": "推論レベル"},
    "layer_definition": {"zh": "定义/前提层", "en": "Definitions / premises", "ja": "定義・前提レベル"},
    "layer_value": {"zh": "价值取舍层", "en": "Value trade-offs", "ja": "価値判断レベル"},
    "hat_fact": {"zh": "白帽", "en": "White Hat", "ja": "白い帽子"},
    "hat_reasoning": {"zh": "黑帽", "en": "Black Hat", "ja": "黒い帽子"},
    "hat_definition": {"zh": "裁判整理", "en": "Judge", "ja": "審判による整理"},
    "hat_value": {"zh": "红帽", "en": "Red Hat", "ja": "赤い帽子"},
    "settled_resolved": {"zh": "[{layer}已澄清] {title}：{text}", "en": "[{layer} – clarified] {title}: {text}", "ja": "[{layer}・整理済み] {title}：{text}"},
    "settled_ruled": {"zh": "[人类裁定] {title}：{text}", "en": "[Human ruling] {title}: {text}", "ja": "[人間の裁定] {title}：{text}"},
    "default_question": {"zh": "请描述/分析这个附件的内容。", "en": "Please describe / analyze the content of this attachment.",
                         "ja": "この添付ファイルの内容を説明・分析してください。"},
    # ---- 停止原因 / 事件 ----
    "stop_user": {"zh": "真人终止了讨论", "en": "Terminated by the human participant", "ja": "人間の参加者がディスカッションを終了しました"},
    "stop_cancel_start": {"zh": "第一轮回答期间被叫停（可修改问题后重新开始）",
                          "en": "Stopped during the first round (edit the question and start again if you like)",
                          "ja": "第1ラウンド中に中止されました（質問を修正してやり直せます）"},
    "ev_cancel": {"zh": "真人叫停了正在进行的操作，已回滚，该操作没有产生任何记录",
                  "en": "The human stopped the running operation; it was rolled back and left no record",
                  "ja": "人間が実行中の操作を中止しました。ロールバックされ、記録は残っていません"},
    "ev_exclude": {"zh": "踢出 {name}；分歧度 {old} → {new}", "en": "Removed {name}; divergence {old} → {new}", "ja": "{name} を除外；意見の相違度 {old} → {new}"},
    "ev_exclude_reason": {"zh": "踢出 {name}（原因：{reason}）；分歧度 {old} → {new}",
                          "en": "Removed {name} (reason: {reason}); divergence {old} → {new}",
                          "ja": "{name} を除外（理由：{reason}）；意見の相違度 {old} → {new}"},
    "ev_restore": {"zh": "恢复 {name}；分歧度 {old} → {new}", "en": "Restored {name}; divergence {old} → {new}", "ja": "{name} を復帰；意見の相違度 {old} → {new}"},
    "ev_clarify": {"zh": "第{n}次分层澄清：{total}个争议点，{resolved}个已澄清，{unresolved}个待人类裁定",
                   "en": "Clarification #{n}: {total} disputes, {resolved} clarified, {unresolved} awaiting human ruling",
                   "ja": "第{n}回の整理：論点{total}件、整理済み{resolved}件、人間の裁定待ち{unresolved}件"},
    "ev_extend": {"zh": "轮数已用完，澄清后自动补1轮", "en": "Rounds used up; one extra round added after clarification",
                  "ja": "ラウンド数を使い切ったため、整理後に1ラウンド追加しました"},
    "ev_adjudicate": {"zh": "人类裁定了 {n} 个争议点", "en": "The human ruled on {n} dispute(s)", "ja": "人間が{n}件の論点を裁定しました"},
    "ev_terminate": {"zh": "{reason}", "en": "{reason}", "ja": "{reason}"},
    # ---- 网页服务 ----
    "auth_bad": {"zh": "访问密码错误或缺失，请在页面顶部输入正确的访问密码",
                 "en": "Access password is wrong or missing. Enter the correct password at the top of the page.",
                 "ja": "アクセスパスワードが間違っているか未入力です。ページ上部で正しいパスワードを入力してください。"},
    "no_keys": {"zh": "没有检测到任何可用的API Key，请检查 .env 配置",
                "en": "No usable API key detected. Please check your .env configuration.",
                "ja": "利用可能なAPIキーが見つかりません。.env の設定を確認してください。"},
    "no_selected_models": {"zh": "选中的模型都不可用，请检查勾选的模型是否已配置API Key",
                           "en": "None of the selected models is available. Check that they have API keys configured.",
                           "ja": "選択したモデルはどれも利用できません。APIキーが設定されているか確認してください。"},
    "empty_question": {"zh": "问题不能为空", "en": "The question cannot be empty.", "ja": "質問を入力してください。"},
    "bad_uuid": {"zh": "session_id 必须是合法的UUID", "en": "session_id must be a valid UUID.", "ja": "session_id は有効なUUIDである必要があります。"},
    "sid_exists": {"zh": "这个会话id已经存在", "en": "This session id already exists.", "ja": "このセッションIDはすでに存在します。"},
    "session_missing": {"zh": "会话不存在或已过期", "en": "The session does not exist or has expired.", "ja": "セッションが存在しないか、期限切れです。"},
    # ---- 网页抓取 ----
    "wf_scheme": {"zh": "链接必须以 http:// 或 https:// 开头", "en": "The link must start with http:// or https://", "ja": "リンクは http:// または https:// で始まる必要があります"},
    "wf_blocked": {"zh": "出于安全考虑，不能抓取内网或本机地址", "en": "For security reasons, private or local network addresses cannot be fetched",
                   "ja": "セキュリティ上の理由により、内部ネットワークやローカルのアドレスは取得できません"},
    "wf_timeout": {"zh": "抓取超时（超过{n}秒），这个网页可能太慢或无法访问",
                   "en": "Fetch timed out (over {n}s). The page may be too slow or unreachable.",
                   "ja": "取得がタイムアウトしました（{n}秒超）。ページが遅いか、アクセスできない可能性があります。"},
    "wf_fail": {"zh": "抓取失败：{err}", "en": "Fetch failed: {err}", "ja": "取得に失敗しました：{err}"},
    "wf_status": {"zh": "抓取失败：网页返回状态码 {code}", "en": "Fetch failed: the page returned status code {code}", "ja": "取得に失敗しました：ステータスコード {code}"},
    "wf_too_big": {"zh": "页面内容过大（超过{mb}MB），暂不支持抓取", "en": "The page is too large (over {mb} MB) and is not supported.",
                   "ja": "ページが大きすぎます（{mb}MB超）。取得に対応していません。"},
    "wf_empty": {"zh": "没能从这个网页提取到有效文字内容（可能是纯图片页面或需要登录/JS渲染的页面）",
                 "en": "No usable text could be extracted (the page may be image-only, or require login / JS rendering).",
                 "ja": "有効なテキストを抽出できませんでした（画像のみ、またはログイン/JS描画が必要なページの可能性があります）。"},
    # ---- 导出文档 ----
    "x_title": {"zh": "讨论记录", "en": "Discussion Record", "ja": "ディスカッション記録"},
    "x_question": {"zh": "问题", "en": "Question", "ja": "質問"},
    "x_models": {"zh": "参与模型", "en": "Participating models", "ja": "参加モデル"},
    "x_stopped": {"zh": "⛔ **本次讨论已被终止**：{reason}", "en": "⛔ **This discussion was terminated**: {reason}", "ja": "⛔ **このディスカッションは終了されました**：{reason}"},
    "x_excluded": {"zh": "被人类移出讨论的模型", "en": "Models removed by the human", "ja": "人間により除外されたモデル"},
    "x_noreason": {"zh": "未说明原因", "en": "no reason given", "ja": "理由の記載なし"},
    "x_exwarn": {"zh": "⚠️ 移出模型会让剩余模型更容易达成一致，阅读结论时请注意这一点。",
                 "en": "⚠️ Removing models makes the remaining ones more likely to agree; keep this in mind when reading the conclusion.",
                 "ja": "⚠️ モデルを除外すると残りのモデルが合意しやすくなります。結論を読む際はこの点にご注意ください。"},
    "x_round0": {"zh": "初次独立回答", "en": "Initial independent answers", "ja": "最初の独立回答"},
    "x_roundn": {"zh": "第 {n} 轮交叉互评", "en": "Round {n}: cross-review", "ja": "第{n}ラウンド：相互レビュー"},
    "x_div": {"zh": "分歧度评分", "en": "Divergence score", "ja": "意見の相違度"},
    "x_rescored": {"zh": "（踢出/恢复模型后重新打分，原分数 {prev}）", "en": "(rescored after removing/restoring a model; previous score {prev})",
                   "ja": "（モデルの除外/復帰後に再採点；以前のスコア {prev}）"},
    "x_human": {"zh": "人工介入记录", "en": "Human input", "ja": "人間の介入記録"},
    "x_clar": {"zh": "第 {n} 次分层澄清（第 {r} 轮之后）", "en": "Layered clarification #{n} (after round {r})", "ja": "第{n}回 階層的整理（第{r}ラウンド後）"},
    "x_ruling": {"zh": "**人类裁定：** {text}", "en": "**Human ruling:** {text}", "ja": "**人間の裁定：** {text}"},
    "x_resolved": {"zh": "**已澄清：** {text}", "en": "**Clarified:** {text}", "ja": "**整理済み：** {text}"},
    "x_unresolved": {"zh": "**未解决（待人类裁定）**", "en": "**Unresolved (awaiting human ruling)**", "ja": "**未解決（人間の裁定待ち）**"},
    "x_events": {"zh": "操作记录", "en": "Operation log", "ja": "操作記録"},
    "x_after": {"zh": "第{r}轮后", "en": "after round {r}", "ja": "第{r}ラウンド後"},
    "x_final": {"zh": "最终结论（裁判: {name}，{tag}）", "en": "Final conclusion (judge: {name}, {tag})", "ja": "最終結論（審判：{name}、{tag}）"},
    "x_judge_indep": {"zh": "独立中立裁判", "en": "independent neutral judge", "ja": "独立した中立の審判"},
    "x_judge_part": {"zh": "参与者兼任裁判", "en": "a participant also acting as judge", "ja": "参加者が審判を兼任"},
}


def t(lang: str | None, key: str, **kw) -> str:
    entry = MSG[key]
    text = entry.get(norm(lang)) or entry[DEFAULT_LANG]
    return text.format(**kw) if kw else text


def format_event(lang: str | None, e: dict) -> str:
    """把结构化事件渲染成指定语言的一句话（导出文档用；网页端在浏览器里用自己的词典渲染同样的模板）"""
    d = e.get("data", {})
    kind = e["type"]
    if kind == "exclude":
        return t(lang, "ev_exclude_reason" if d.get("reason") else "ev_exclude", **{**d, "reason": d.get("reason", "")})
    if kind == "terminate":
        return d.get("reason") or t(lang, "stop_user")
    key = {"cancel": "ev_cancel", "restore": "ev_restore", "clarify": "ev_clarify",
           "extend": "ev_extend", "adjudicate": "ev_adjudicate"}.get(kind)
    return t(lang, key, **d) if key else e.get("text", "")

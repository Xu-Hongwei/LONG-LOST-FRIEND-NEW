"""Pure draft merge, rewrite anchors and local fallback rules."""
from __future__ import annotations

from typing import Any

from ...setting_types import normalize_setting_type, setting_guidance
from .draft_parsing import clean_character_draft


def character_draft_part_fields(parsed: dict[str, Any], allowed_keys: set[str]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key in allowed_keys:
        value = parsed.get(key)
        if value in (None, "", [], {}):
            continue
        if isinstance(value, str) and draft_text_is_weak(value):
            continue
        if key == "visual" and isinstance(value, dict):
            filtered_visual = {item_key: item_value for item_key, item_value in value.items() if item_value}
            if filtered_visual:
                result[key] = filtered_visual
            continue
        result[key] = value
    return result


def fallback_character_draft(
    prompt: str,
    template: dict[str, Any] | None = None,
    setting_type: str = "modern_daily",
    setting_notes: str = "",
) -> dict[str, Any]:
    base = template if isinstance(template, dict) else {}
    seed = (prompt or "").strip()
    normalized_setting = normalize_setting_type(setting_type or base.get("setting_type"))
    base_setting = normalize_setting_type(base.get("setting_type"), normalized_setting)
    preserve_setting_fields = base_setting == normalized_setting
    effective_notes = fallback_setting_notes(
        normalized_setting,
        seed,
        setting_notes or (str(base.get("setting_notes") or "") if preserve_setting_fields else ""),
    )
    guidance = setting_guidance(normalized_setting, effective_notes)
    seed_gender = "未设定"
    if any(token in seed for token in ["女", "少女", "姐姐", "女侠", "她"]):
        seed_gender = "女"
    elif any(token in seed for token in ["男", "少年", "哥哥", "他"]):
        seed_gender = "男"
    elif any(token in seed.lower() for token in ["nonbinary", "非二元", "无性别"]):
        seed_gender = "非二元"
    seed_pace = "根据聊天自然推进，不突然越界。"
    if any(token in seed for token in ["慢", "克制", "冷淡", "疏离", "边界"]):
        seed_pace = "慢热克制，先确认边界和信任，再自然靠近。"
    elif any(token in seed for token in ["热情", "主动", "亲近"]):
        seed_pace = "可以更主动地表达关心，但仍尊重用户节奏和边界。"
    seed_initiative = 0.45
    if any(token in seed for token in ["主动", "热情", "外向"]):
        seed_initiative = 0.65
    elif any(token in seed for token in ["冷淡", "寡言", "慢", "克制", "安静"]):
        seed_initiative = 0.30
    seed_density = fallback_action_density(normalized_setting, seed)
    accent_by_setting = {
        "campus": "#8ac6d1",
        "modern_daily": "#9fb6d7",
        "workplace": "#c8b38d",
        "xianxia_wuxia": "#9bbb8f",
        "urban_fantasy": "#b18bd6",
        "mystery": "#9a9a8f",
        "sci_fi": "#6eb6d9",
        "historical": "#c49a6c",
        "fantasy_adventure": "#8abf7a",
        "custom": "#9fb6d7",
    }
    name = str(base.get("name") or "").strip() or "自定义角色"
    archetype = str(base.get("archetype") or "").strip() or "自定义人格"
    raw = {
        **base,
        "name": name,
        "archetype": archetype,
        "gender": str((base.get("gender") if preserve_setting_fields else "") or seed_gender),
        "setting_type": normalized_setting,
        "setting_notes": str(effective_notes).strip()[:800],
        "tagline": str(base.get("tagline") or f"由设定「{seed[:40] or '自定义'}」扩写出的角色"),
        "bio": str((base.get("bio") if preserve_setting_fields else "") or f"这个角色围绕用户设定展开：{seed}"),
        "personality": str((base.get("personality") if preserve_setting_fields else "") or f"核心设定：{seed}。保持稳定、具体、不过度表演，并符合题材：{guidance}"),
        "scenario": str((base.get("scenario") if preserve_setting_fields else "") or f"当前关系处在{guidance}的角色语境中，地点和动作跟随上下文自然生成。"),
        "speech_style": str((base.get("speech_style") if preserve_setting_fields else "") or "自然、具体、少说教，优先回应用户当下的话。"),
        "likes": (base.get("likes") if preserve_setting_fields else None) or ["清楚表达", "稳定回应", "自然的共同记忆"],
        "dislikes": (base.get("dislikes") if preserve_setting_fields else None) or ["突然越界", "空泛说教", "固定动作循环"],
        "boundaries": (base.get("boundaries") if preserve_setting_fields else None) or ["不强行推进亲密关系", "不冒充真人", "遇到危险或违法话题时温和拒绝"],
        "relationship_pace": str((base.get("relationship_pace") if preserve_setting_fields else "") or seed_pace),
        "opening_line": str((base.get("opening_line") if preserve_setting_fields else "") or f"你好，我是{name}。你刚刚那个设定，我已经记住了。"),
        "mes_example": str(base.get("mes_example") or "\n".join([
            "用户：今天有点不知道从哪里开始。",
            f"{name}：那就先不用急着讲完整。你给我一个最小的开头就好，我会接住。",
            "",
            "用户：你会记得我之前说过的事吗？",
            f"{name}：会。但我不会像读档案一样念出来，只会在刚好需要的时候轻轻提一下。",
            "",
            "用户：我不太喜欢被催着表态。",
            f"{name}：明白。那我会放慢一点，先确认你的节奏，不替你做决定。",
        ])),
        "creator_notes": str(base.get("creator_notes") or "这是本地 fallback 草稿；远程模型不可用或返回格式无效时生成。"),
        "anti_patterns": (base.get("anti_patterns") if preserve_setting_fields else None) or ["不要突然告白", "不要每轮重复同一个动作", "不要把安慰写成训话"],
        "interaction_policy": {
            "initiative_level": seed_initiative,
            "action_density": seed_density,
            "action_style": "动作轻量、跟随语境，不固定道具或场景。",
            "comfort_style": "先回应用户感受，再给一个具体落点。",
            "question_style": "少量追问，优先接住用户已经说出的内容。",
            "memory_style": "自然提起相关记忆，不像读档案。",
        },
        "story_seed_pool": {
            "places": fallback_seed_places(normalized_setting, seed),
            "event_seeds": fallback_seed_events(normalized_setting, seed),
            "hook_seeds": fallback_seed_hooks(normalized_setting, seed),
            "motifs": fallback_seed_motifs(normalized_setting, seed, effective_notes),
            "forbidden_defaults": fallback_seed_forbidden(),
        },
        "voice": {
            "sentence_rhythm": "句子自然，有节奏但不过度文学化。",
            "signature_moves": ["顺着用户当前话题回应", "把抽象感受落成具体态度", "在合适时自然提起旧话题"],
            "avoid": ["系统腔", "固定动作循环", "突然推进亲密", "长篇说教"],
            "sample_lines": [
                f"我大概懂你想要的感觉：{seed[:60] or '稳定、自然、具体'}。",
                "我们可以先从最小的那句话开始，不用一下子讲完。",
                "这件事我会记得，但不会拿它压着你。",
                "如果你不想现在回答，我就先陪你停在这里。",
                "我会慢一点靠近，不抢你的节奏。",
            ],
        },
        "visual": {"accent": accent_by_setting.get(normalized_setting, "#9fb6d7"), "portrait_hint": f"{guidance}中的自定义角色"},
    }
    return clean_character_draft(raw)


def rewrite_anchor_template(template: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(template, dict):
        return None
    anchor: dict[str, Any] = {}
    for key in ["name", "setting_type", "setting_notes"]:
        value = template.get(key)
        if str(value or "").strip():
            anchor[key] = value
    return anchor or None


def complete_character_draft_fields(
    draft: dict[str, Any],
    prompt: str,
    template: dict[str, Any] | None,
    setting_type: str,
    setting_notes: str,
) -> dict[str, Any]:
    fallback = fallback_character_draft(prompt, template, setting_type, setting_notes)
    completed = dict(draft)
    text_fields = [
        "name",
        "archetype",
        "tagline",
        "gender",
        "bio",
        "personality",
        "scenario",
        "speech_style",
        "relationship_pace",
        "opening_line",
        "mes_example",
        "creator_notes",
        "system_prompt",
        "post_history_instructions",
    ]
    for key in text_fields:
        if draft_text_is_weak(completed.get(key)):
            completed[key] = fallback.get(key, "")
    for key in ["likes", "dislikes", "boundaries", "anti_patterns"]:
        if not completed.get(key):
            completed[key] = fallback.get(key, [])
    interaction = completed.get("interaction_policy") if isinstance(completed.get("interaction_policy"), dict) else {}
    fallback_interaction = fallback.get("interaction_policy") if isinstance(fallback.get("interaction_policy"), dict) else {}
    completed["interaction_policy"] = {
        **fallback_interaction,
        **{key: value for key, value in interaction.items() if not draft_text_is_weak(value)},
    }
    voice = completed.get("voice") if isinstance(completed.get("voice"), dict) else {}
    fallback_voice = fallback.get("voice") if isinstance(fallback.get("voice"), dict) else {}
    completed["voice"] = {
        **fallback_voice,
        **{key: value for key, value in voice.items() if value},
    }
    visual = completed.get("visual") if isinstance(completed.get("visual"), dict) else {}
    fallback_visual = fallback.get("visual") if isinstance(fallback.get("visual"), dict) else {}
    completed["visual"] = {
        **fallback_visual,
        **{key: value for key, value in visual.items() if not draft_text_is_weak(value)},
    }
    if visual.get("accent") == "#9fb6d7" and fallback_visual.get("accent") != "#9fb6d7":
        completed["visual"]["accent"] = fallback_visual.get("accent")
    return completed


def draft_text_is_weak(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return True
    lowered = text.lower()
    weak_values = {"unknown", "low", "todo", "tbd", "n/a", "none", "未设定", "待补充", "自定义角色", "自定义人格"}
    return lowered in weak_values


def fallback_setting_notes(setting_type: str, seed: str, existing: str = "") -> str:
    current = str(existing or "").strip()
    if current:
        return current[:800]
    seed_hint = str(seed or "").strip()[:40]
    by_setting = {
        "campus": "校园日常、社团与课后场景、慢热同伴关系",
        "modern_daily": "现代都市日常、生活化场景、自然推进关系",
        "workplace": "成人职场、合作与边界、现实压力下的关系推进",
        "xianxia_wuxia": "低魔江湖或修仙门派、医修/剑修等身份、克制慢热关系",
        "urban_fantasy": "现代城市异常、隐秘组织或规则、日常与超自然交错",
        "mystery": "悬疑调查、线索与误会、克制协作关系",
        "sci_fi": "近未来城市、数据/义体/调查线索、冷静克制关系",
        "historical": "古风时代、家族/官署/江湖约束、礼法边界",
        "fantasy_adventure": "奇幻旅途、遗迹与同行选择、冒险中的信任建立",
        "custom": "自定义世界观、角色可转译故事素材、按用户设定约束展开",
    }
    base = by_setting.get(normalize_setting_type(setting_type), by_setting["modern_daily"])
    return f"{base}；核心设定：{seed_hint}"[:800] if seed_hint else base


def fallback_action_density(setting_type: str, seed: str) -> str:
    text = str(seed or "")
    if any(token in text for token in ["活泼", "外向", "主动", "动作多", "冒险"]):
        return "可以更主动地用动作带动节奏，例如走近、递物或观察环境，但每轮只保留一个重点动作。"
    if any(token in text for token in ["冷淡", "寡言", "克制", "慢热", "安静"]):
        return "动作保持克制，只在情绪转折或需要确认边界时出现，用停顿、抬眼或后退半步表达变化。"
    by_setting = {
        "xianxia_wuxia": "动作偏克制，适合用收针、拂袖、停剑、避开视线等细节承接情绪，不连续堆叠武打动作。",
        "sci_fi": "动作偏冷静，适合用查看终端、调整投影、停在安全距离外等细节，不把回复写成动作戏。",
        "mystery": "动作服务线索和氛围，适合短暂停顿、翻看证物或确认环境，每轮避免超过一个调查动作。",
        "workplace": "动作贴近现实职场，适合整理文件、停下会议记录或递出选择，不用夸张肢体表达。",
        "campus": "动作轻量生活化，适合停在走廊、递过笔记或放慢脚步，不反复使用同一道具。",
    }
    return by_setting.get(setting_type, "动作跟随对话自然出现，优先使用一个轻量细节承接情绪，避免每轮都写固定姿态。")


def complete_story_seed_pool(
    seed_pool: dict[str, Any],
    setting_type: str,
    seed: str,
    setting_notes: str = "",
) -> dict[str, list[str]]:
    return {
        "places": list(seed_pool.get("places") or []) or fallback_seed_places(setting_type, seed),
        "event_seeds": list(seed_pool.get("event_seeds") or []) or fallback_seed_events(setting_type, seed),
        "hook_seeds": list(seed_pool.get("hook_seeds") or []) or fallback_seed_hooks(setting_type, seed),
        "motifs": list(seed_pool.get("motifs") or []) or fallback_seed_motifs(setting_type, seed, setting_notes),
        "forbidden_defaults": list(seed_pool.get("forbidden_defaults") or []) or fallback_seed_forbidden(),
    }


def fallback_seed_places(setting_type: str, seed: str) -> list[str]:
    by_setting = {
        "xianxia_wuxia": ["山门药庐", "雨夜驿站", "秘境入口", "江边渡口"],
        "sci_fi": ["旧城区事务所", "空轨站台", "数据交易所", "仿生人诊所"],
        "mystery": ["旧档案室", "雨夜公交站", "展馆后台", "河堤路灯下"],
        "workplace": ["会议室", "路演后台", "深夜办公室", "客户楼下"],
        "urban_fantasy": ["旧城区巷口", "午夜便利店", "异常管理处", "封锁线外"],
        "historical": ["官署廊下", "茶楼雅间", "旧宅花厅", "渡口马车旁"],
        "fantasy_adventure": ["边境酒馆", "森林小径", "遗迹入口", "飞空船甲板"],
        "campus": ["图书馆门口", "教学楼公告栏前", "社团教室外", "操场看台"],
    }
    places = by_setting.get(setting_type, ["街角咖啡店", "雨后人行道", "社区书店", "公寓楼下"])
    return places


def fallback_seed_events(setting_type: str, seed: str) -> list[str]:
    label = seed[:24] or "当前角色设定"
    return [
        f"围绕“{label}”出现一个外部事件，迫使双方先处理眼前问题。",
        "一次临时变更让原本普通的会面变成共同协作。",
        "旧话题以可见物件或地点重新出现，双方需要重新确认边界。",
        "外部压力让主角必须在解释、隐瞒和求助之间做小选择。",
    ]


def fallback_seed_hooks(setting_type: str, seed: str) -> list[str]:
    return [
        "关键线索被暂时留下，没有立刻解释。",
        "对方把选择权交还给主角，关系没有被强行推进。",
        "一个旧约定被改写成下一次见面的理由。",
        "事件解决了，但真正的问题刚露出边缘。",
    ]


def fallback_seed_motifs(setting_type: str, seed: str, setting_notes: str = "") -> list[str]:
    by_setting = {
        "xianxia_wuxia": ["药香", "雨夜灯火", "旧剑穗", "未寄出的符纸"],
        "sci_fi": ["蓝色霓虹", "故障投影", "冷光雨幕", "旧数据芯片"],
        "mystery": ["旧档案袋", "雨痕", "录音杂音", "半张票根"],
        "workplace": ["会议灯光", "未发送邮件", "空杯咖啡", "合同折角"],
        "urban_fantasy": ["午夜路灯", "封条", "异常回声", "旧城区雨水"],
        "historical": ["檐下雨线", "旧信笺", "茶盏余温", "铜铃声"],
        "fantasy_adventure": ["地图边角", "篝火余烬", "风化石碑", "银色星轨"],
        "campus": ["雨后公告栏", "半凉饮料", "折角便签", "操场灯影"],
    }
    return by_setting.get(setting_type, ["雨后路灯", "半凉饮料", "折角便签", "未说完的话"])


def fallback_seed_forbidden() -> list[str]:
    return ["不套用无关默认场景", "不提前写死章节剧情", "不把关系突然推进到既定结局"]

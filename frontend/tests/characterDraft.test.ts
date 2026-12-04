import { test } from "node:test";
import assert from "node:assert/strict";
import {
  cardToDraft, currentDraftTemplate, draftToWritePayload, prepareGeneratedCard, rewriteDraftTemplate,
} from "../src/features/characters/draft";
import type { CharacterCard } from "../src/types";

test("editable character fields survive card/form/save conversion without sharing lists", () => {
  const card: CharacterCard = {
    id: "custom", origin: "custom", owner_visitor_id: "old-owner",
    name: "林舟", archetype: "领航员", tagline: "看星图的人", gender: "女",
    setting_type: "sci_fi", setting_notes: "空间站", bio: "作者填写的经历",
    personality: "克制", scenario: "共同值班", speech_style: "简短", relationship_pace: "慢热",
    opening_line: "航线已经确认。", likes: ["星图", "旧日志"], dislikes: ["催促"], boundaries: ["尊重选择"],
    mes_example: "用户：航线？\n林舟：已经确认。", creator_notes: "作者说明", system_prompt: "固定设定",
    post_history_instructions: "按设定回应", anti_patterns: ["不重复台词"],
    interaction_policy: { initiative_level: 0, action_density: "少量轻动作", action_style: "查看星图",
      comfort_style: "先倾听", question_style: "一次一个问题", memory_style: "自然提及" },
    story_seed_pool: { places: ["空间站"], event_seeds: ["航线变化"], hook_seeds: ["未读日志"],
      motifs: ["星光"], forbidden_defaults: ["校园"] },
    voice: { sentence_rhythm: "短句", signature_moves: ["停顿"], avoid: ["说教"], sample_lines: ["先看坐标。"] },
    visual: { accent: "#123456" }
  };
  const before = structuredClone(card);
  const draft = cardToDraft(card);
  const { id, origin, owner_visitor_id, ...fields } = card;
  const payload = draftToWritePayload(draft, "current-owner");
  assert.deepEqual(payload, { ...fields, visitor_id: "current-owner" });
  payload.likes.push("new");
  assert.equal(draft.likes, "星图\n旧日志");
  assert.deepEqual(card, before);
  assert.equal(draft.initiative_level, 0);
});

test("save preserves explicit empty fields while complete omits defaults and rewrite keeps only anchors", () => {
  const draft = cardToDraft();
  assert.equal(currentDraftTemplate(draft), undefined);
  draft.name = " 林舟 "; draft.bio = "旧设定"; draft.setting_type = "sci_fi"; draft.setting_notes = " 空间站 ";
  draft.likes = " 星图， 日志\n  雨声 "; draft.gender = "未设定";
  const before = structuredClone(draft);
  const complete = currentDraftTemplate(draft)!;
  assert.equal(complete.bio, "旧设定");
  assert.deepEqual(complete.likes, ["星图", "日志", "雨声"]);
  assert.equal(complete.gender, undefined);
  assert.equal(complete.interaction_policy, undefined);
  assert.equal(complete.visual, undefined);
  assert.deepEqual(rewriteDraftTemplate(draft), { name: "林舟", setting_type: "sci_fi", setting_notes: "空间站" });
  const saved = draftToWritePayload(draft, "v");
  assert.equal(saved.gender, "未设定");
  assert.deepEqual(saved.dislikes, []);
  assert.equal(saved.interaction_policy?.initiative_level, 0.45);
  assert.deepEqual(draft, before);
});

test("generated partial cards use current setting without mutating the response or another draft", () => {
  const original = Object.freeze({ name: "新角色", gender: "female" });
  const draft = cardToDraft({ setting_type: "sci_fi", setting_notes: " 作者世界观 " });
  const prepared = prepareGeneratedCard(original, draft, "新设定");
  assert.equal(prepared.setting_type, "sci_fi");
  assert.equal(prepared.setting_notes, "作者世界观");
  assert.deepEqual(original, { name: "新角色", gender: "female" });
  const converted = cardToDraft(prepared);
  assert.equal(converted.gender, "女");
  converted.name = "手动修改";
  assert.equal(draft.name, "");
  assert.equal(prepared.name, "新角色");
  assert.notEqual(cardToDraft(), cardToDraft());
});

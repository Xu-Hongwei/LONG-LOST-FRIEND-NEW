import { afterEach, beforeEach, test } from "node:test";
import assert from "node:assert/strict";
import { effectScope, ref } from "vue";
import { useCharacterWorkshop } from "../src/features/characters/useCharacterWorkshop";
import { createSession } from "../src/features/chat/api";
import type { CharacterCard } from "../src/types";

const response = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });
function deferred() {
  let resolve!: (value: Response) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<Response>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
let scope: ReturnType<typeof effectScope>;
const originalFetch = globalThis.fetch;
beforeEach(() => { scope = effectScope(); });
afterEach(() => { scope.stop(); globalThis.fetch = originalFetch; });
function setup() {
  const visitor = ref("owner");
  const workshop = scope.run(() => useCharacterWorkshop(visitor, ref([])))!;
  workshop.draft.name = "作者角色";
  workshop.generationPrompt.value = "领航员";
  return { visitor, workshop };
}
const card = (id: string) => ({ id, name: id, origin: "custom" } as CharacterCard);

test("typing during generation wins and duplicate generation/save are blocked", async () => {
  const { workshop } = setup(); const pending = deferred(); let calls = 0;
  globalThis.fetch = async () => { calls++; return pending.promise; };
  const first = workshop.generateDraft();
  assert.equal(await workshop.generateDraft(), null);
  assert.equal(await workshop.save(), null);
  workshop.draft.bio = "生成期间的新输入";
  pending.resolve(response({ character: { name: "远程角色", bio: "旧输入结果" } }));
  assert.equal(await first, null);
  assert.equal(calls, 1);
  assert.equal(workshop.draft.name, "作者角色");
  assert.equal(workshop.draft.bio, "生成期间的新输入");
  assert.match(workshop.error.value, /保留当前输入/);
  assert.equal(workshop.busy.value, false);
  assert.equal(workshop.generating.value, false);
});

test("an old generation failure cannot change a new visitor's draft or release its request", async () => {
  const { visitor, workshop } = setup(); const a = deferred(), b = deferred(); let count = 0;
  globalThis.fetch = async () => ++count === 1 ? a.promise : b.promise;
  const first = workshop.generateDraft();
  visitor.value = "new-owner"; workshop.draft.name = "新身份草稿";
  const second = workshop.generateDraft();
  a.reject(new Error("old network failure")); await first;
  assert.equal(workshop.draft.name, "新身份草稿");
  assert.equal(workshop.error.value, "");
  assert.equal(workshop.busy.value, true);
  b.resolve(response({ character: { name: "新身份结果" } })); await second;
  assert.equal(workshop.draft.name, "新身份结果");
  assert.equal(workshop.busy.value, false);
});

test("a rejected save retains edits, blocks duplicate submission and allows explicit retry", async () => {
  const { workshop } = setup(); const pending = deferred(); let calls = 0;
  globalThis.fetch = async () => { calls++; return calls === 1 ? pending.promise : response(card("saved")); };
  const first = workshop.save();
  assert.equal(await workshop.save(), null);
  workshop.draft.bio = "等待期间继续编辑";
  pending.resolve(response({ detail: "invalid" }, 400));
  assert.equal(await first, null);
  assert.equal(workshop.draft.bio, "等待期间继续编辑");
  assert.equal(workshop.editingCharacterId.value, "");
  assert.ok(workshop.error.value);
  assert.equal((await workshop.save())?.id, "saved");
  assert.equal(calls, 2);
  assert.equal(workshop.draft.bio, "等待期间继续编辑");
});

test("late deletion cannot clear another character or unlock its pending save", async () => {
  const { workshop } = setup(); const remove = deferred(), save = deferred(); let calls = 0;
  globalThis.fetch = async () => ++calls === 1 ? remove.promise : save.promise;
  assert.equal(await workshop.remove({ ...card("builtin"), origin: "builtin" }), false);
  assert.equal(calls, 0);
  workshop.editCharacter(card("a"));
  const deletion = workshop.remove(card("a"));
  assert.equal(await workshop.remove(card("a")), false);
  workshop.editCharacter(card("b"));
  const saving = workshop.save();
  remove.resolve(response({ deleted: true }));
  assert.equal(await deletion, false);
  assert.equal(workshop.editingCharacterId.value, "b");
  assert.equal(workshop.busy.value, true);
  save.resolve(response(card("b"))); await saving;
  assert.equal(workshop.savedCharacterId.value, "b");
});

test("disposing the workshop invalidates pending generation", async () => {
  const { workshop } = setup(); const pending = deferred();
  globalThis.fetch = async () => pending.promise;
  const generation = workshop.generateDraft(); scope.stop();
  pending.resolve(response({ character: { name: "迟到结果" } }));
  assert.equal(await generation, null);
  assert.equal(workshop.draft.name, "作者角色");
  assert.equal(workshop.generating.value, false);
  assert.equal(workshop.busy.value, false);
});

test("generated and edited fields are saved before opening a chat with the saved ID", async () => {
  const { workshop } = setup();
  let saved: any; const requests: string[] = [];
  globalThis.fetch = async (url, init) => {
    requests.push(String(url));
    const body = JSON.parse(String(init?.body));
    if (url === "/api/characters/draft") {
      assert.equal(body.draft_mode, "complete");
      return response({ character: { name: "林舟", setting_type: "sci_fi", bio: "生成经历", likes: ["星图"] },
        diagnostics: { source: "remote" } });
    }
    if (url === "/api/characters") {
      saved = { ...body, id: "saved-card", origin: "custom" };
      return response(saved);
    }
    assert.equal(url, "/api/sessions");
    assert.equal(body.character_id, saved.id);
    return response({ session_id: "chat", visitor_id: body.visitor_id, character_id: saved.id, character: saved });
  };
  await workshop.generateDraft();
  workshop.draft.bio = "作者最终修改"; workshop.draft.likes += "\n日志";
  const character = await workshop.save();
  const session = await createSession("owner", character!.id);
  assert.equal(session.character.bio, "作者最终修改");
  assert.deepEqual(session.character.likes, ["星图", "日志"]);
  assert.equal(session.character.setting_type, "sci_fi");
  assert.deepEqual(requests, ["/api/characters/draft", "/api/characters", "/api/sessions"]);
});
